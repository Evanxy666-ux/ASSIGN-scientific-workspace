import unittest

from skill_agent_phase1_2.scientific.structure_recommendation import component_role, ranked_view


class StructureRecommendation(unittest.TestCase):
    def test_deposited_target_region_and_identity_precede_resolution(self):
        small = {"entry":"1ABC","ligands":[{"ccd":"CL"}],"resolution":[1.0],"mapping_evidence":"A=409-413"}
        long = {"entry":"2ABC","ligands":[{"ccd":"LIG"}],"resolution":[2.5]}
        ion = {"id":"ion","pdb_entry":"1ABC","instance":{"ccd":"CL"},"coverage":[409,410,411,412,413]}
        organic = {"id":"drug","pdb_entry":"2ABC","instance":{"ccd":"LIG"},"mapped_scope":list(range(1,100)),
                   "coverage":list(range(1,90)), "qualifications":{"ligand_identity":"QUALIFIED"},
                   "ligand_identity":{"canonical_isomeric_smiles":"CCO"}}
        entries, poses = ranked_view([small,long], [ion,organic], [])
        self.assertEqual([e["entry"] for e in entries], ["2ABC","1ABC"])
        self.assertEqual([p["id"] for p in poses], ["drug","ion"])
        self.assertTrue(poses[1]["selection_evidence"]["short_segment"])
        self.assertNotIn("selection_evidence", small["ligands"][0])
        self.assertEqual(poses[0]["selection_evidence"]["role"], "ORGANIC_LIGAND")

    def test_component_and_chemical_control_do_not_confer_mechanism(self):
        self.assertEqual(component_role({"ccd":"ZN"}, None, False), "METAL")
        self.assertEqual(component_role({"ccd":"HEM"}, None, False), "COFACTOR_COMPONENT")
        self.assertEqual(component_role({"ccd":"GOL"}, None, False), "COMMON_ADDITIVE")
        self.assertEqual(component_role({"ccd":"TST"}, None, False), "UNCLASSIFIED")
        self.assertEqual(ranked_view([{"entry":"1ABC","title":"Target","ligands":[]}],[],[])[0][0]["component_status"],"NO_LISTED_NONPOLYMER")
