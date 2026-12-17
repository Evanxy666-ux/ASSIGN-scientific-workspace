import csv
import io
import unittest

from skill_agent_phase1_2.backend.cpu_admet_comparison import compare, comparison_csv, same_contract, CONTRACT


def result(key, hia, clearance, valid=True):
    return {"contract_sha256":key, "endpoints":[
        {"endpoint_id":"HIA_Hou", "value":hia, "status":"SOURCE_RANGE_VALID" if valid else "OUT_OF_RANGE"},
        {"endpoint_id":"Clearance_Microsome_AZ", "value":clearance, "status":"SOURCE_RANGE_VALID"}]}


class PairedModelEvidence(unittest.TestCase):
    def test_probabilities_use_percentage_point_delta_and_regressions_keep_units(self):
        pair=compare(result("abc",.85,3.0),result("abc",.65,5.0))
        rows={r["endpoint_id"]:r for r in pair["rows"]}
        self.assertEqual(len(rows),41)
        self.assertAlmostEqual(rows["HIA_Hou"]["delta"],-20)
        self.assertEqual(rows["HIA_Hou"]["delta_units"],"pp")
        clearance=rows["Clearance_Microsome_AZ"]
        self.assertEqual((clearance["group"],clearance["delta"],clearance["delta_units"]),("Elimination",2.0,"uL/min/mg"))
        self.assertEqual(rows["Lipophilicity_AstraZeneca"]["group"],"Physicochemical")
        self.assertEqual(rows["hERG"]["status"],"NOT_AVAILABLE")
        self.assertIsNone(rows["hERG"]["delta"])

    def test_missing_flagged_and_incompatible_values_do_not_yield_deltas(self):
        for a,b,status in [(result("a",0.5,1),None,"NOT_AVAILABLE"),
                           (result("a",0.5,1),result("b",0.4,1),"CONTRACT_MISMATCH"),
                           (result("a",0.5,1),result("a",2,1,False),"ENDPOINT_NOT_QUALIFIED")]:
            row=next(r for r in compare(a,b)["rows"] if r["endpoint_id"]=="HIA_Hou")
            self.assertEqual(row["status"],status)
            self.assertIsNone(row["delta"])

    def test_csv_binds_every_endpoint_to_the_selected_pair(self):
        doc=compare(result("a",.2,3),result("a",.3,1))
        doc["binding"]={"proposal_id":"synthetic-pair","child_identity":"synthetic-child"}
        rows=list(csv.DictReader(io.StringIO(comparison_csv(doc).decode("utf-8-sig"))))
        self.assertEqual(len(rows),41)
        self.assertTrue(all(r["proposal_id"]=="synthetic-pair" and r["child_identity"]=="synthetic-child" for r in rows))
        self.assertEqual({r["applicability"] for r in rows},{"NOT_ESTABLISHED"})

    def test_reuse_requires_full_runtime_method_input_contract(self):
        verified={field:field+"-v1" for field in CONTRACT}
        self.assertTrue(same_contract(verified,dict(verified)))
        for field in CONTRACT:
            self.assertFalse(same_contract({k:v for k,v in verified.items() if k!=field},verified))
            self.assertFalse(same_contract(verified,{**verified,field:"changed"}))
