"""Bounded, research-owned ADMET batches and immutable screening contracts."""
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi import HTTPException
from pydantic import ValidationError

from skill_agent_phase1_2.backend import cpu_admet, cpu_admet_comparison
from skill_agent_phase1_2.scientific import m1_admet


class BatchTests(TestCase):
    def setUp(self):
        self.rid, self.version = uuid4(), uuid4()
        self.rows = [{"identity_hash":f"{i:064x}", "identity":{"full_inchikey":str(i),"canonical_isomeric_smiles":"C"*(i+1)}}
                     for i in range(24)]
        self.ids = [m["identity_hash"] for m in self.rows]
        self.db = Mock()

    def request(self, **kwargs):
        return cpu_admet.BatchPrediction(version_id=self.version, **kwargs)

    def test_explicit_hashes_or_automatic_selection(self):
        for payload in [{}, {"identity_hashes":[]}, {"identity_hashes":self.ids[:21]},
                        {"identity_hashes":[self.ids[0]]*2}, {"identity_hashes":self.ids[:1],"include_uncomputed":True},
                        {"include_uncomputed":"true"}, {"identity_hashes":["invalid"]}]:
            with self.subTest(payload=tuple(payload)):
                with self.assertRaises(ValidationError):
                    self.request(**payload)

    def test_screening_ownership_is_checked_before_inference(self):
        with patch.object(cpu_admet,"owned",return_value={"candidates":self.rows[:1]}) as owned, patch.object(m1_admet,"invoke_batch") as worker:
            with self.assertRaises(HTTPException):
                cpu_admet.predict_batch(self.db,self.rid,self.request(identity_hashes=[self.ids[-1]]))
            owned.assert_called_once_with(self.db,self.rid,self.version,"CPU_SCREEN")
            worker.assert_not_called()

    def test_verified_existing_and_one_worker_for_twenty_new(self):
        saved={"model":"ADMET-AI","model_version":"2.0.1","identity_hash":self.ids[0]}
        contract={k:k for k in cpu_admet_comparison.CONTRACT}
        def old(_conn,_rid,molecule,version):
            self.assertEqual(version,str(self.version))
            return [saved] if molecule["identity_hash"]==self.ids[0] else []
        def predict(items):
            return {"results":[{"provenance":contract} for _ in items],"provenance":contract}
        with patch.object(cpu_admet,"owned",return_value={"candidates":self.rows}), \
             patch.object(cpu_admet_comparison,"real_results",side_effect=old), \
             patch.object(cpu_admet_comparison,"verify_source") as verify, \
             patch.object(m1_admet,"invoke_batch",side_effect=predict) as worker, \
             patch.object(cpu_admet_comparison,"persist_result",side_effect=lambda *args:args[2]) as save:
            result=cpu_admet.predict_batch(self.db,self.rid,self.request(include_uncomputed=True))
            self.assertEqual((result["computed_count"],result["skipped_count"],result["remaining_count"]),(20,1,3))
            self.assertEqual([r["identity_hash"] for r in result["results"]],self.ids[1:21])
            self.assertEqual(len(worker.call_args.args[0]),20)
            worker.assert_called_once()
            verify.assert_called_once_with(saved,self.rows[0])
            self.assertEqual(save.call_count,20)
            worker.reset_mock()
            receipt=cpu_admet.predict_batch(self.db,self.rid,self.request(identity_hashes=self.ids[:1]))
            self.assertEqual(receipt["results"],[saved])
            worker.assert_not_called()

    def test_model_filter_tuple_keeps_exact_order_and_stereo_key(self):
        items = [{"smiles":"CCO","key":"ethanol"},{"smiles":"CCN","key":"ethylamine"}]
        m1_admet.verify_model_inputs(items, ("CCO","CCN"), iter(("ethanol","ethylamine")))
        for smiles, keys in [(("CCN","CCO"),("ethylamine","ethanol")), (("CCO","CCN"),("ethanol","changed"))]:
            with self.assertRaisesRegex(ValueError, "IDENTITY_CHANGED"):
                m1_admet.verify_model_inputs(items, smiles, keys)

    def test_worker_batch_requires_valid_bound_and_contract(self):
        for payload in ([], [{}]*21):
            with self.assertRaises(ValueError):
                m1_admet.invoke_batch(payload)
        with patch.object(cpu_admet,"owned",return_value={"candidates":self.rows}), \
             patch.object(cpu_admet_comparison,"real_results",return_value=[]), \
             patch.object(m1_admet,"invoke_batch",return_value={"results":[]}), \
             patch.object(cpu_admet_comparison,"persist_result") as save:
            with self.assertRaises(HTTPException):
                cpu_admet.predict_batch(self.db,self.rid,self.request(identity_hashes=self.ids[:1]))
            save.assert_not_called()
