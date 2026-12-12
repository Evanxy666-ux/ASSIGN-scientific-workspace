"""Engineering-only inputs for Gate P; no model execution or scientific registration."""
import base64
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from skill_agent_phase1_2.scientific import m22_native_pose_chemistry as chemistry
from skill_agent_phase1_2.scientific.m2_prediction_results import native_device_and_chemistry
try:
    from rdkit import Chem
except ImportError:
    Chem = None


def input_bytes():
    return chemistry.encoded({"version":1,"sequences":[{"protein":{"id":"A","sequence":"AG"}},
            {"ligand":{"id":"B","smiles":"C[C@H](F)Cl"}}]})


def coords_cif(reverse=False):
    # A reflected asymmetric tetrahedron supplies the negative stereo case.
    x = -1 if reverse else 1
    return ("data_test\nloop_\n" + "\n".join("_atom_site." + f for f in (
        "group_PDB","label_asym_id","label_comp_id","auth_asym_id","auth_seq_id","type_symbol",
        "label_atom_id","Cartn_x","Cartn_y","Cartn_z","occupancy","pdbx_PDB_model_num"))
        + f"\nHETATM B LIG1 B 1 C C7 {x} 1 1 1 1\nHETATM B LIG1 B 1 C C8 0 0 0 1 1\n"
          f"HETATM B LIG1 B 1 F F4 {-x} -1 1 1 1\nHETATM B LIG1 B 1 CL CL2 {-x} 1 -1 1 1\n").encode()


@unittest.skipUnless(Chem is not None, "Run using the ASSIGN RDKit interpreter to validate pose chemistry.")
class NativeChemistry(unittest.TestCase):
    def setUp(self):
        self.smiles = "C[C@H](F)Cl"
        mol = Chem.MolFromSmiles(self.smiles)
        self.names = ["C7","C8","F4","CL2"]
        for atom,name in zip(mol.GetAtoms(), self.names):
            atom.SetProp("name", name)
        self.target = SimpleNamespace(record=SimpleNamespace(id="case"),extra_mols={"LIG1":mol},
            structure=SimpleNamespace(chains=[{"name":"B","res_num":1,"res_idx":0}],
            residues=[{"name":"LIG1","atom_idx":0,"atom_num":4}],atoms=[{"name":n} for n in self.names]))
        with patch.object(chemistry, "installed_source", return_value=chemistry.SOURCE):
            self.capture,self.graph=chemistry.capture_target(self.target,input_bytes(),run_id="r1",attempt_id="a1")
        self.scope = dict(job="case", rank=0, input_sha256=chemistry.sha(input_bytes()), smiles=self.smiles, ligand_chain="B")
        # Select the engineering coordinate fixture with the specified stereo convention.
        for sign in (False,True):
            try:
                self.cif=coords_cif(sign)
                self.mapped,self.posed=chemistry.pose_material(self.capture,self.graph,self.cif,**self.scope)
                self.mirror=coords_cif(not sign)
                break
            except ValueError as exc:
                if str(exc) != "NATIVE_CHEM_POSE_STEREOCHEMISTRY_MISMATCH":
                    raise
        else:
            self.fail("one engineering tetrahedron must match the input stereoisomer")
        self.map_bytes=chemistry.encoded({**self.mapped,"posed_sdf_sha256":chemistry.sha(self.posed)})
        self.raw={"capture":self.capture,"graph":self.graph,"cif":self.cif,"map":self.map_bytes,"posed":self.posed}

    def args(self, raw):
        return {"raw":{k:base64.b64encode(v).decode() for k,v in raw.items()},
                "scope":self.scope,"expected_key":self.mapped["full_inchikey"],"run_id":"r1","attempt_id":"a1"}

    def test_native_capture_and_full_same_pose_binding(self):
        result=chemistry.verify_material(self.args(self.raw))
        self.assertEqual(result["map_sha256"],chemistry.sha(self.map_bytes))
        self.assertEqual(result["named_heavy_atoms"],4)
        self.assertEqual(result["instance"]["author_chain"],"B")
        self.assertEqual(result["posed_sdf_sha256"],chemistry.sha(self.posed))
        self.assertNotEqual(self.graph,self.posed)

    def test_capture_source_identity_and_coordinate_conflicts(self):
        for raw in ({**self.raw,"cif":self.mirror}, {**self.raw,"cif":self.cif.replace(b" B LIG1 ",b" C LIG1 ")},
                    {**self.raw,"map":self.map_bytes.replace(b'"sample_index":0',b'"sample_index":1')},
                    {**self.raw,"capture":self.capture.replace(b'"name":"C8"',b'"name":"C7"')},
                    {**self.raw,"capture":self.capture.replace(b'"job_id":"case"',b'"job_id":"other"')},
                    {**self.raw,"capture":self.capture.replace(b'"attempt_id":"a1"',b'"attempt_id":"a2"')},
                    {**self.raw,"posed":self.graph}):
            with self.subTest(changed=[k for k in raw if raw[k]!=self.raw[k]]), self.assertRaises(ValueError):
                chemistry.verify_material(self.args(raw))
        with self.assertRaisesRegex(ValueError,"IDENTITY_CONFLICT"):
            chemistry.pose_material(self.capture,self.graph,self.cif,**{**self.scope,"smiles":"C[C@@H](F)Cl"})

    def test_offline_export_exclusive_output_and_full_atom_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            paths={k:root / v for k,v in {"input_path":"input.yaml","graph_path":"graph.sdf",
                        "capture_path":"capture.json","cif_path":"case_model_0.cif"}.items()}
            for key,data in zip(paths,(input_bytes(),self.graph,self.capture,self.cif)):
                paths[key].write_bytes(data)
            dest=root/"bundle"
            binding=chemistry.export_pose(dest,rank=0,**paths)
            self.assertEqual(binding["sha256"],chemistry.sha((dest/"posed.sdf").read_bytes()))
            self.assertEqual(binding["map_sha256"],chemistry.sha((dest/"atom-map.json").read_bytes()))
            self.assertEqual([a["name"] for a in json.loads((dest/"atom-map.json").read_bytes())["atoms"]],self.names)
            with self.assertRaises(FileExistsError):
                chemistry.export_pose(dest,rank=0,**paths)


class DeviceWitness(unittest.TestCase):
    def test_only_independently_reviewed_same_run_and_outputs_identify_gpu(self):
        witness = {"schema":"assign.native-device-witness.v1","execution_device":"GPU","run_id":"a","attempt_id":"1",
                   "input_yaml_sha256":"h","output_hashes":{"coordinates_0":"c"},
                   "observation":"MODEL_EXECUTION_DEVICE","pid":42,"process_log_member":"log.json",
                   "process_log_sha256":chemistry.sha(b"engineering fixture")}
        raw=chemistry.encoded(witness)
        receipt=chemistry.encoded({"execution_device":"GPU","device_evidence":{"member":"w.json","sha256":chemistry.sha(raw)}})
        files={"r.json":receipt,"w.json":raw,"log.json":b"engineering fixture"}
        ctx={"runtime_receipt_member":"r.json"}
        ev={k:v for k,v in witness.items() if k not in ("schema","execution_device")}
        declared={**ev,"status":"DECLARED"}
        native_device_and_chemistry(files,ctx,declared)
        self.assertNotIn("execution_device",declared)
        reviewed={**ev,"status":"INDEPENDENTLY_REVIEWED"}
        native_device_and_chemistry(files,ctx,reviewed)
        self.assertEqual(reviewed["execution_device"],"GPU")
        with self.assertRaisesRegex(ValueError,"PROCESS_EVIDENCE_REQUIRED"):
            native_device_and_chemistry({**files,"log.json":b"changed evidence"},ctx,reviewed)
        with self.assertRaisesRegex(ValueError,"SCOPE_MISMATCH"):
            native_device_and_chemistry(files,ctx,{**reviewed,"attempt_id":"another"})


if __name__ == "__main__":
    unittest.main()
