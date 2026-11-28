"""Report contracts for scope, units, immutable data, and missing results."""
import json
import unittest
from xml.etree import ElementTree as ET

from skill_agent_phase1_2.backend import m2_output_figures as f, m2_output_reports as reports
from skill_agent_phase1_2.scientific.m2_prediction_results import summarizes


def run(id_,key,concentration,protocol="p"):
    return {"id":id_,"full_inchikey":key,"ligand_name":key,"role":"PARENT" if key=="a" else "DERIVATIVE",
        "sequence_sha256":"seq","comparison_protocol":protocol,"seed":17,"selected_index":2,
        "confidence_scope":"AFFINITY_INTERNAL_SAMPLE","confidence":{"selected_iptm":0.8},
        "affinity":{"ic50_like_nm":concentration,"raw":{}},"poses":[{"pose_id":id_+"-pose"}],
        "provenance":"PARTIAL_RUN_PROVENANCE","limitations":["PREDICTED_ONLY"],"external_job_id":id_,"model_version":"2.2.1","artifacts":{}}


def snap(runs):
    return {"study":{"display_name":"Study <sample>","objective":"Verification","target_accession":"X","species":"Human"},
            "runs":runs,"summaries":summarizes(runs),"lineage":[{"parent_inchikey":"a","child_inchikey":"b"}],
            "evidence":[],"alignments":[],"groups":[]}


class OutputContracts(unittest.TestCase):
    def test_native_report_uses_only_the_bound_structure_sample(self):
        native = run("run", "parent", 1.5)
        native.update(adapter="BOLTZ_NATIVE_V1", confidence_scope="STRUCTURE_STAGE_SAMPLE",
                      pose_id="second", selected_index=None, confidence={"0":{"iptm":0.92},"1":{"iptm":0.0}},
                      poses=[{"pose_id":"first","layer":"STRUCTURE_STAGE","sample_index":0},
                             {"pose_id":"second","layer":"STRUCTURE_STAGE","sample_index":1}],
                      requested_seed=17, executed_seed=17, verified_result_seed=17, result_binding="VERIFIED_EXECUTION",
                      execution_evidence={"status":"INDEPENDENTLY_REVIEWED","receipt_sha256":"1"*64})
        for lang in ("en","zh"):
            for kind in ("summary","archive"):
                tables = reports.report(snap([native]), [], lang, kind)[2]
                row = next(rows[0] for header, rows in tables if "iPTM" in header)
                self.assertEqual(row[3:6], ["—", "1.5", "0"])
                self.assertTrue(any("1"*64 in cell for _, rows in tables for line in rows for cell in line))
        native["pose_id"] = "absent"
        self.assertIsNone(reports.bound_iptm(native))
        native["confidence"]["selected_iptm"] = 0.71
        self.assertIsNone(reports.bound_iptm(native))
        native["poses"] = [{"layer":"STRUCTURE_STAGE", "sample_index":0}]
        native.pop("pose_id")
        self.assertIsNone(reports.bound_iptm(native))
        self.assertEqual(reports.bound_iptm(native, preview=True), 0.92)
        native["confidence"]["0"] = {}
        self.assertIsNone(reports.bound_iptm(native, preview=True))
        self.assertEqual(reports.bound_iptm(run("d2", "parent", 1.5)), 0.8)

    def test_ratio_requires_shared_protocol(self):
        mismatched=snap([run("1","a",2,"p"),run("2","b",6,"q")])
        self.assertNotIn("derivative-affinity",f.build(mismatched,[],[]))
        mixed=snap([run("1","a",2,"p"),run("2","b",6,"p"),run("3","a",5000,"q")])
        self.assertEqual(f.build(mixed,[],[])["derivative-affinity"]["rows"],[["b","a",3.0]])

    def test_nullable_cells_keep_known_zero_separate(self):
        series=f.fig("Jaccard","Test",["L","R","J"],[["A","B",None],["A","C",0.0]],"heat")
        series["role_colors"]={}
        doc=ET.fromstring(f.render(series,"f"*64))
        ns={"s":"http://www.w3.org/2000/svg"}
        self.assertEqual(json.loads(doc.findtext("s:metadata",namespaces=ns))["rows"],series["rows"])
        labels=[n.text for n in doc.findall(".//s:text",ns)]
        self.assertIn("N/A",labels);self.assertIn("0.000",labels)
        self.assertIn("A,B,\r\n",f.csv_data(series).decode("utf-8-sig"))

    def test_csv_labels_are_literal_and_negative_numbers_stay_numeric(self):
        spec=f.fig("Labels","Test",["+label","Units"],[["@reference",-1.25]])
        raw=f.csv_data(spec).decode("utf-8-sig")
        self.assertEqual(raw.splitlines(),["'+label,Units","'@reference,-1.25"])
        self.assertEqual(spec["rows"],[["@reference",-1.25]])

    def test_ternary_canonical_position_gaps_are_preserved(self):
        series=f.fig("States","Test",["Canonical","A"],[[9,"UNKNOWN"],[11,"CONFIRMED_NON_CONTACT"],[16,"OBSERVED_CONTACT"]],"fingerprint")
        doc=f.render(series,"a"*64).decode()
        for c in f.STATES.values():self.assertIn(c,doc)
        self.assertIn("16,OBSERVED_CONTACT",f.csv_data(series).decode("utf-8-sig"))

    def test_report_snapshot_and_language(self):
        v=snap([run("1","a",2),run("2","b",6)])
        for lang in ("en","zh"):
            title,note,tables=reports.report(v,[],lang,"summary")
            output=reports.html_doc(title,note,tables,[],lang,"a"*64).decode()
            self.assertIn("3×",output);self.assertIn("a"*64,output)
            self.assertIn("&lt;sample&gt;",output)
            self.assertIn("Seed",output)
        self.assertTrue(reports.report(v,[],"en","archive")[2])

if __name__=="__main__":unittest.main()

