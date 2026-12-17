import csv
import hashlib
import io
import json
import unittest
from zipfile import ZipFile

from skill_agent_phase1_2.backend.cpu_reports import render
from skill_agent_phase1_2.scientific.contracts import digest


def synthetic_study():
    return {
        "study":{"id":"00000000-0000-4000-8000-000000000001", "name":"CPU & example", "target_accession":"DEMO"},
        "source":{"filename":"demo.csv"},
        "screening":{"input_hash":"a"*64, "threshold":"-4.5", "row_count":3,"hit_count":2,"unique_count":1,
                     "error_count":0,"rdkit_version":"2026.3.4","candidates":[{"mol_id":"=1+1","descriptors":{
                         "Formula":"C2H6O","MW":46.069,"cLogP":-0.0014},"identity":{
                         "full_inchikey":"LFQSCWFLJHTTHZ-UHFFFAOYSA-N"},"provenance":"REAL_COMPUTED"}]},
        "selections":[],"derivatives":[],"contacts":[], "contact_comparisons":[],
        "demo":{"predicted_ic50_like_nm":123.4,"binder_probability":0.5},
        "admet_results":[{"mol_id":"DEMO-ETHANOL","provenance":"REPLAYED","model":"ADMET-AI","model_version":"2.0.1",
                          "source_sha256":"b"*64,"applicability":"NOT_ESTABLISHED","endpoints":[{"endpoint_id":"BBB_Martins",
                          "task_type":"classification", "status":"INVALID_OUTPUT_RANGE","units":"-", "value":3.5},
                          {"endpoint_id":"Half_Life_Obach","task_type":"regression","status":"NONFINITE_OUTPUT","units":"hr","value":None}]}],
    }


class ScientificReportReview(unittest.TestCase):
    def test_target_hypotheses_keep_query_return_hashes_and_source_order(self):
        snap = synthetic_study()
        snap["target_fishing"] = [{"mol_id": "SYNTH", "sdf_sha256": "c" * 64, "returns": [{
            "source_sha256": "d" * 64, "provenance": "SIMULATED", "binding_status": "UNVERIFIED",
            "records": [{"source_ordinal": 1, "model_pocket_identifier": "demo-pocket", "score": 0.7,
                         "target_accession_hint": None, "accession_status": "UNRESOLVED"}]}]}]
        rendered = render(snap, digest(snap), "en")
        report = rendered["report.csv"].decode("utf-8-sig")
        for expected in ("c" * 64, "d" * 64, "UNVERIFIED", "demo-pocket", "target hypotheses"):
            self.assertIn(expected, report)

    def test_exact_snapshot_and_checksums_in_both_archives(self):
        snap=synthetic_study()
        sid=digest(snap)
        for lang in ("en","zh"):
            result=render(snap,sid,lang)
            self.assertTrue(result["report.pdf"].startswith(b"%PDF-"))
            with ZipFile(io.BytesIO(result["report.zip"])) as package:
                self.assertEqual(set(package.namelist()),set(result)-{"report.zip"})
                index=json.loads(package.read("manifest.json"))
                self.assertEqual(index["snapshot_id"],sid)
                self.assertEqual(index["language"],lang)
                self.assertEqual(digest(json.loads(package.read("snapshot.json"))),sid)
                for name, sha in index["files"].items():
                    self.assertEqual(hashlib.sha256(package.read(name)).hexdigest(),sha)
            rows=list(csv.reader(io.StringIO(result["report.csv"].decode("utf-8-sig"))))
            self.assertIn("'=1+1",[s for row in rows for s in row])
            self.assertIn("CPU &amp; example",result["report.html"].decode())

    def test_human_readable_outputs_preserve_scientific_uncertainty(self):
        snap=synthetic_study()
        result=render(snap,digest(snap),"en")
        for name in ("report.html","report.csv"):
            text=result[name].decode("utf-8-sig")
            for fact in ("REAL_COMPUTED","SIMULATED","REPLAYED","NOT_AVAILABLE","INVALID_OUTPUT_RANGE",
                         "NONFINITE_OUTPUT","NOT_ESTABLISHED","2.0.1","BBB_Martins"):
                self.assertIn(fact,text,name)
            self.assertNotIn("None hr",text,name)
