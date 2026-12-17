"""Run in the approved RDKit environment. Uses only synthetic molecular identities."""
import unittest
from ..scientific.reference_comparison import describe, compare
from ..scientific.m1_chemistry import profile


class ScientificComparison(unittest.TestCase):
    def test_identity_chirality_and_delta_direction(self):
        a=profile("C[C@H](O)c1ccccc1")["identity"]
        b=profile("C[C@@H](O)c1ccccc1")["identity"]
        c=profile("CCOc1ccccc1")["identity"]
        req={"subjects":[{"name":"same","identity":a},{"name":"opposite","identity":b},{"name":"ether","identity":c}],
             "references":[{"id":"ref","name":"Synthetic","identity":a}]}
        result=compare(req)
        same,opposite,ether=result["comparisons"]
        self.assertEqual(same["similarity"],1.0)
        self.assertTrue(0 <= opposite["similarity"] < 1)
        self.assertTrue(ether["scaffold_match"])
        self.assertEqual(len(ether["properties"]),11)
        for row in ether["properties"]:
            if row["key"]!="Formula":
                self.assertEqual(row["delta"],row["subject"]-row["reference"])
        self.assertFalse(result["method"]["activity_inference"])

    def test_mismatch_or_unspecified_stereo_never_admitted(self):
        a=profile("C[C@H](O)c1ccccc1")["identity"]
        wrong={**a,"full_inchikey":"INVALID"}
        undefined={**a,"canonical_isomeric_smiles":"CC(O)c1ccccc1"}
        result=compare({"subjects":[],"references":[{"id":"wrong","identity":wrong},{"id":"undefined","identity":undefined}]})
        self.assertEqual(result["references"],[])
        self.assertIn("UNDEFINED_STEREO",result["limitations"][1])


if __name__=="__main__":
    unittest.main()
