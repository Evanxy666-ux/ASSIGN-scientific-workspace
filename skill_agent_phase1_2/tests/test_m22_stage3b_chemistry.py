"""Stage 3B synthetic QA only. No scientific registration, real ligand or model."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from skill_agent_phase1_2.scientific import m22_native_pose_chemistry as chemistry
from skill_agent_phase1_2.scientific.m22_native_stereo import StereoReviewError, coordinate_stereo
from skill_agent_phase1_2.tests.test_m22_native_chemistry import coords_cif, input_bytes
import base64


try:
    from rdkit import Chem
except ImportError:
    Chem = None


@unittest.skipUnless(Chem is not None, "Requires the ASSIGN offline chemistry interpreter.")
class Stage3bChemistry(unittest.TestCase):
    def setUp(self):
        self.mol = Chem.MolFromSmiles("C[C@H](F)Cl")
        self.names = ["C7", "C8", "F4", "CL2"]
        for atom, name in zip(self.mol.GetAtoms(), self.names):
            atom.SetProp("name", name)
        # RDKit indexes 0..3 correspond to actual rows 7,6,5,8. A protein precedes ligand B.
        self.rows = [7,6,5,8]
        ligand = [self.names[self.rows.index(i)] for i in range(5,9)]
        structure = SimpleNamespace(atoms=[{"name":"CA"}]*5+[{"name":n} for n in ligand],
            bonds=[{"atom_1":self.rows[b.GetBeginAtomIdx()],"atom_2":self.rows[b.GetEndAtomIdx()],"type":1}
                   for b in self.mol.GetBonds()],
            residues=[{"name":"ALA"}, {"name":"LIG1","atom_idx":5,"atom_num":4}],
            chains=[{"name":"B","res_num":1,"res_idx":1,"asym_id":3,"atom_idx":5,"atom_num":4}])
        label = Chem.FindMolChiralCenters(self.mol)[0][1]
        self.target = SimpleNamespace(record=SimpleNamespace(id="case"),extra_mols={"LIG1":self.mol},structure=structure,
            residue_constraints=SimpleNamespace(chiral_atom_constraints=[
                {"atom_idxs":[0,1,2,3],"is_reference":True,"is_r":False},
                {"atom_idxs":[7,8,5,6],"is_reference":True,"is_r":label=="R"}], stereo_bond_constraints=[]))
        self.capture,self.graph = self.capture_target()
        self.scope = dict(job="case", rank=0, input_sha256=chemistry.sha(input_bytes()), smiles="C[C@H](F)Cl",ligand_chain="B")
        for sign in (False,True):
            self.cif = self.cif_with_ids(sign)
            try:
                self.map,self.posed = chemistry.pose_material(self.capture,self.graph,self.cif,**self.scope)
                self.mirror = self.cif_with_ids(not sign)
                break
            except StereoReviewError:
                pass
        else:
            self.fail("The original specified enantiomer must pass")

    def capture_target(self):
        with patch.object(chemistry,"installed_source",return_value=chemistry.SOURCE):
            return chemistry.capture_target(self.target,input_bytes(),run_id="r1",attempt_id="a1",stage3b=True)

    @staticmethod
    def cif_with_ids(sign):
        text = coords_cif(sign).decode().replace("_atom_site.group_PDB", "_atom_site.id\n_atom_site.group_PDB")
        for i, name in enumerate(("C7","C8","F4","CL2")):
            lines = text.splitlines()
            text = "\n".join((str(97-i*3)+" "+line if line.startswith("HETATM") and (" "+name+" ") in line else line)
                             for line in lines)+"\n"
        return text.encode()

    def test_crosswalk_keeps_actual_distinct_index_spaces_and_coverage(self):
        self.assertEqual([r["structure_index"] for r in self.map["atoms"]],self.rows)
        self.assertEqual([r["rdkit_index"] for r in self.map["atoms"]],[0,1,2,3])
        self.assertEqual([r["cif_atom_site_id"] for r in self.map["atoms"]],["97","94","91","88"])
        self.assertEqual(self.map["constraint_coverage"]["covered_chiral_centers"],1)
        self.assertEqual(self.map["constraint_coverage"]["chiral_centers"][0]["constraints"][0]["structure_indices"],
                         [7,8,5,6])
        self.assertEqual(self.map["stereo_review"]["status"],"MATCH")
        with patch.object(chemistry,"installed_source",return_value=chemistry.SOURCE):
            self.target.residue_constraints.chiral_atom_constraints = []
            cap,_ = self.capture_target()
            self.assertFalse(json.loads(cap)["constraint_coverage"]["chiral_centers"][0]["covered"])

    def test_conflicts_are_blocked_before_coordinates(self):
        self.target.structure.bonds[0]["type"]=2
        with self.assertRaisesRegex(ValueError,"BOND_CONFLICT"):
            self.capture_target()
        self.target.structure.bonds[0]["type"]=1
        self.target.residue_constraints.chiral_atom_constraints[1]["atom_idxs"]=[7,8,0,6]
        with self.assertRaisesRegex(ValueError,"CONSTRAINT_SCOPE"):
            self.capture_target()
        for invalid in (self.cif.replace(b"94 HETATM",b"97 HETATM"), self.cif.replace(b"91 HETATM B",b"91 HETATM X"),
                        self.cif.replace(b"88 HETATM B LIG1 B 1 CL CL2",b"88 HETATM B LIG1 B 1 CL C7")):
            with self.assertRaises(ValueError):
                chemistry.pose_material(self.capture,self.graph,invalid,**self.scope)

    def test_exchange_rechecks_actual_coordinates_topology_and_coverage(self):
        def verify(raw):
            request={"scope":self.scope, "expected_key":self.map["full_inchikey"], "run_id":"r1", "attempt_id":"a1",
                     "raw":{k:base64.b64encode(v).decode() for k,v in raw.items()}}
            return chemistry.verify_material(request)
        materials={"graph":self.graph, "capture":self.capture, "cif":self.cif, "posed":self.posed,
                   "map":chemistry.encoded({**self.map, "posed_sdf_sha256":chemistry.sha(self.posed)})}
        proof=verify(materials)
        self.assertEqual(proof["evidence_version"],2)
        self.assertEqual(proof["coordinate_stereo_status"],"MATCH")
        self.assertIn("atom",self.map["sdf_stereo_declarations"])
        for key, value in (("covered_chiral_centers",12), ("covered_chiral_centers",True), ("chiral_centers",[])):
            cap=json.loads(self.capture)
            cap["constraint_coverage"][key]=value
            with self.assertRaisesRegex(ValueError,"COVERAGE_CONFLICT"):
                verify({**materials,"capture":chemistry.encoded(cap)})
        with self.assertRaises(ValueError):
            verify({**materials,"posed":self.graph})
        with self.assertRaises(ValueError):
            verify({**materials,"cif":self.cif.replace(b"88 HETATM B LIG1 B 1 CL",b"88 HETATM B LIG1 B 1 F")})

    def test_mirror_saved_as_failed_review_without_qualified_sdf(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            for filename,data in (("input.yaml",input_bytes()),("preprocessed.sdf",self.graph),("capture.json",self.capture),
                                  ("case_model_0.cif",self.mirror)):
                (root/filename).write_bytes(data)
            with self.assertRaises(StereoReviewError):
                chemistry.export_pose(root/"out", input_path=root/"input.yaml",graph_path=root/"preprocessed.sdf",
                                      capture_path=root/"capture.json",cif_path=root/"case_model_0.cif",rank=0)
            failure=json.loads((root/"out/stereo-review.json").read_bytes())
            self.assertEqual(failure["coordinates_sha256"],hashlib.sha256(self.mirror).hexdigest())
            self.assertEqual(failure["sites"][0]["status"],"MISMATCH")
            self.assertFalse((root/"out/posed.sdf").exists())

    def test_nearly_degenerate_coordinates_are_unknown_with_intact_graph_labels(self):
        mol=Chem.Mol(self.mol)
        conf=Chem.Conformer(4)
        for i,p in enumerate(((1.,1.,0.),(0.,0.,0.),(-1.,0.,0.),(0.,-1.,0.000001))):
            conf.SetAtomPosition(i,p)
        mol.AddConformer(conf)
        _,report=coordinate_stereo(mol)
        self.assertEqual(report["status"],"UNKNOWN")
        self.assertIsNone(report["sites"][0]["observed"])

    def test_ez_uses_coordinates_without_carried_bond_directions(self):
        for y,expected in ((-1.,"MATCH"),(1.,"MISMATCH")):
            mol=Chem.MolFromSmiles("F/C=C/Cl")
            conf=Chem.Conformer(4)
            for idx,point in enumerate(((0.,1.,0.),(0.,0.,0.),(1.,0.,0.),(1.,y,0.))):
                conf.SetAtomPosition(idx,point)
            mol.AddConformer(conf)
            observed,report=coordinate_stereo(mol)
            self.assertEqual(report["sites"][0]["kind"],"double_bond")
            self.assertEqual(report["sites"][0]["status"],expected)
            self.assertEqual(report["status"],expected)
            self.assertEqual(Chem.MolToSmiles(mol),"F/C=C/Cl")

    def test_one_of_two_sites_flips_but_original_tags_are_retained(self):
        skeleton=Chem.MolFromSmiles("CC(F)C(Br)I")
        points=[(0.,1.,1.), (0.,0.,0.),(0.,-1.,1.),(1.,0.,0.),(1.,1.,1.),(1.,-1.,1.)]
        conf=Chem.Conformer(6)
        for i,p in enumerate(points):
            conf.SetAtomPosition(i,p)
        skeleton.AddConformer(conf)
        Chem.AssignStereochemistryFrom3D(skeleton)
        before=Chem.MolToSmiles(skeleton)
        self.assertEqual(coordinate_stereo(skeleton)[1]["status"],"MATCH")
        skeleton.GetConformer().SetAtomPosition(0, points[2])
        skeleton.GetConformer().SetAtomPosition(2, points[0])
        _,review=coordinate_stereo(skeleton)
        self.assertEqual(Chem.MolToSmiles(skeleton),before)
        self.assertEqual(sorted(s["status"] for s in review["sites"]),["MATCH","MISMATCH"])


if __name__ == "__main__":
    unittest.main()
