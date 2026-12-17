import base64
import hashlib
import json
import subprocess
import sys
import unittest

try:
    from rdkit import Chem
    from skill_agent_phase1_2.scientific.m1_chemistry import dispatch
    from skill_agent_phase1_2.scientific.rdkit_properties import identity
except ImportError:
    Chem = None


@unittest.skipIf(Chem is None, "Run in the M1 chemistry environment")
class LocalChemistryTests(unittest.TestCase):
    def test_profiles_and_stereo_failures_are_per_structure(self):
        p = dispatch({"op": "profiles", "smiles": ["CCO", "OCC", "CC(O)C(=O)O", "???", "CCO label"]})["profiles"]
        ethanol = p["CCO"]
        self.assertEqual(ethanol["identity"]["identity_hash"], identity("CCO")[1]["identity_hash"])
        self.assertEqual(ethanol["identity"]["identity_hash"], p["OCC"]["identity"]["identity_hash"])
        self.assertEqual(ethanol["descriptors"]["Formula"], "C2H6O")
        self.assertAlmostEqual(ethanol["descriptors"]["MW"], 46.069, places=3)
        self.assertIn("<svg", ethanol["svg"])
        self.assertEqual(p["CC(O)C(=O)O"]["error"], "UNDEFINED_STEREO")
        self.assertIn("error", p["???"])
        self.assertIn("error", p["CCO label"])

    def test_sdf_records_isolated_and_original_hash_preserved(self):
        def block(smiles, name, external=None):
            m = Chem.MolFromSmiles(smiles)
            m.SetProp("_Name", name)
            text = Chem.MolToMolBlock(m)
            if external:
                text += ">  <mol_id>\n" + external + "\n\n"
            return (text + "$$$$\n").encode()
        data = block("C[C@H](O)C(=O)O", "first", "MOL-A") + b"bad\nnot a structure\n$$$$\n" + block("CCN", "last")
        result = dispatch({"op": "sdf", "content_base64": base64.b64encode(data).decode()})
        self.assertEqual(result["source_sha256"], hashlib.sha256(data).hexdigest())
        self.assertEqual([r["mol_id"] for r in result["rows"]], ["MOL-A", "SDF-0002", "last"])
        self.assertIn("error", result["rows"][1])
        self.assertEqual(result["rows"][0]["full_inchikey"], identity("C[C@H](O)C(=O)O")[1]["full_inchikey"])
        self.assertEqual(result["rows"][2]["smiles"], "CCN")
        with self.assertRaisesRegex(ValueError, "SDF_RECORD_BOUNDARIES_INVALID"):
            dispatch({"op": "sdf", "content_base64": base64.b64encode(data+b"truncated record").decode()})

    def test_deterministic_edit_and_stereo_roundtrip(self):
        for origin in ("MANUAL", "RULE"):
            for smi in ("FCC", "C[C@H](O)CF", "F/C=C/Br"):
                p = dispatch({"op":"profiles", "smiles":[smi]})["profiles"][smi]
                site = next(s for s in p["edit_sites"] if s["rule"] == "TERMINAL_F_TO_CL")
                r = dispatch({"op":"edit", "smiles":smi, "origin":origin, "atom_index":site["atom_index"], "rule":site["rule"]})
                self.assertEqual(r["status"], "PASS")
                self.assertEqual(r["origin"], origin)
                self.assertFalse(r["new_affinity_prediction"])
                self.assertEqual(r["stereo"]["altered_stereo"], [])
                self.assertNotEqual(r["parent_identity_hash"], r["child_identity_hash"])
                self.assertIn("Cl", r["child"]["identity"]["canonical_isomeric_smiles"])
                indexes = [v["child_index"] for v in r["atom_mapping"]]
                self.assertEqual(sorted(indexes), list(range(len(indexes))))
                undo_site = r["atom_mapping"][site["atom_index"]]["child_index"]
                back = dispatch({"op":"edit", "smiles":r["child"]["identity"]["canonical_isomeric_smiles"],
                                 "origin":"RULE", "rule":"TERMINAL_CL_TO_F", "atom_index":undo_site})
                self.assertEqual(r["parent_identity_hash"], back["child_identity_hash"])

    def test_demo_ethanol_edit_is_available_without_a_model(self):
        p = dispatch({"op":"profiles", "smiles":["CCO", "CC(=O)O", "c1ccccc1O"]})["profiles"]
        self.assertEqual(p["CCO"]["edit_sites"], [{"atom_index":2, "rule":"ALCOHOL_OH_TO_F", "element":"O"}])
        self.assertEqual(p["CC(=O)O"]["edit_sites"], [])
        phenol_sites=p["c1ccccc1O"]["edit_sites"]
        self.assertEqual(len(phenol_sites),5)
        self.assertTrue(all(s["rule"]=="AROMATIC_CH_TO_N" and s["element"]=="C" for s in phenol_sites))
        r = dispatch({"op":"edit", "smiles":"CCO", "origin":"MANUAL", "rule":"ALCOHOL_OH_TO_F", "atom_index":2})
        self.assertEqual(r["child"]["identity"]["canonical_isomeric_smiles"], "CCF")
        self.assertEqual(r["child"]["descriptors"]["Formula"], "C2H5F")

    def test_edit_rejections(self):
        for smi, index, rule, origin in [
            ("CCO", 0, "TERMINAL_F_TO_CL", "RULE"), ("FC", 9, "TERMINAL_F_TO_CL", "MANUAL"),
            ("FC", True, "TERMINAL_F_TO_CL", "MANUAL"), ("FC", 0, "custom", "RULE"),
            ("FC", 0, "TERMINAL_F_TO_CL", "MODEL"), ("[18F]C", 0, "TERMINAL_F_TO_CL", "RULE"),
            ("FC.C", 0, "TERMINAL_F_TO_CL", "RULE"),
            ("F[C@H](Cl)C", 0, "TERMINAL_F_TO_CL", "RULE"),
        ]:
            with self.subTest(smiles=smi, index=index, rule=rule, origin=origin):
                with self.assertRaises(ValueError):
                    dispatch({"op":"edit", "smiles":smi, "origin":origin, "rule":rule, "atom_index":index})

    def test_cli_error_does_not_echo_input(self):
        p = subprocess.run([sys.executable, "-B", "-m", "skill_agent_phase1_2.scientific.m1_chemistry"],
                           input=b'{"op":"UNTRUSTED_MARKER"}', capture_output=True)
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(json.loads(p.stdout), {"error": "UNSUPPORTED_CHEMISTRY_OPERATION"})
        self.assertNotIn(b"UNTRUSTED_MARKER", p.stdout+p.stderr)


if __name__ == "__main__":
    unittest.main()
