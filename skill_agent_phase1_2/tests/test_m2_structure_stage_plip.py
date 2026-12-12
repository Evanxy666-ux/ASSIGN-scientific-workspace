import csv,io,json,unittest

from skill_agent_phase1_2.scientific import m2_plip_structure_stage as stage
from skill_agent_phase1_2.scientific.m2_plip_qualification import sha


class StageSourceQualification(unittest.TestCase):
    def test_stage_requires_matching_original_run_attempt_and_hashes(self):
        rows=[]
        for seed in (17,29):
            for key,suffix in (("stage","10_future_outputs/ID/attempt_0001/pred/model_0.cif"),("qc","qc/ID/attempt_0001/JOB_QC.json"),("trace","trace/ID/attempt_0001/trace.json")):
                rows.append(dict(path=suffix.replace("ID",f"T{seed}").replace("model_0","task_model_0"),sha256=sha(f"{seed}/{key}".encode())))
        raw=json.dumps({"files":rows}).encode();source={sha(raw):raw}
        a=dict(stage_recovery_receipt=sha(raw),structure_stage=rows[0]["sha256"],qc=rows[1]["sha256"],trace=rows[2]["sha256"])
        tr={"job_id":"T17","attempt":"attempt_0001","d2_binding":{"seed":17}};q={"job_id":"T17","seed":"17"}
        receipt=stage.check_stage_receipt(a,source.__getitem__,tr,q)
        self.assertEqual(receipt["job_id"],"T17")
        for changed in [dict(a,structure_stage=rows[3]["sha256"]),dict(a,qc=rows[4]["sha256"]),dict(a,trace=rows[5]["sha256"])]:
            with self.assertRaisesRegex(ValueError,"STAGE_JOB_RECEIPT_MISMATCH"):
                stage.check_stage_receipt(changed,source.__getitem__,tr,q)
        with self.assertRaisesRegex(ValueError,"STAGE_RUN_RECEIPT_REQUIRED"):
            stage.check_stage_receipt({},source.__getitem__,tr,q)
        with self.assertRaisesRegex(ValueError,"SEED"):
            stage.check_stage_receipt(a,source.__getitem__,tr,dict(q,seed=29))

    def test_unverified_layer_or_identity_excluded_before_reading(self):
        for p in ({},{"source_type":"M2_HISTORICAL_D2","layer":"STRUCTURE_STAGE"},
                  {"source_type":"M2_HISTORICAL_D2","layer":"SELECTED_AFFINITY_SAMPLE_RECONSTRUCTED_COMPLEX","molecule_id":"a"}):
            with self.assertRaisesRegex(ValueError,"IDENTITY_BINDING"):
                stage.from_selected(p,{"id":"b"},lambda _: self.fail("Unchecked artifact read"))

