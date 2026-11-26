import json
import unittest
from contextlib import ExitStack, nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from skill_agent_phase1_2.backend import m2_plip, m2_analysis_jobs as jobs
from skill_agent_phase1_2.scientific import m2_plip_qualification as strict


class StrictPlipContract(unittest.TestCase):
    def setUp(self):
        self.sdf=b"synthetic placeholder"
        self.raw=b""
        self.rid=str(uuid4())
        self.pid=str(uuid4())
        self.job={"id":str(uuid4()),"seed":17,"pose_ids":[self.pid]}
        self.molecule={"id":"m","identity_hash":"identity","full_inchikey":"match","canonical_isomeric_smiles":"CCO"}
        self.pose={"scope_type":"M2_PREDICTION","format":"pdb","source_type":"M2_HISTORICAL_D2",
            "layer":"SELECTED_AFFINITY_SAMPLE_RECONSTRUCTED_COMPLEX","molecule_id":"m","ligand_inchikey":"match",
            "coordinates_sha256":strict.sha(self.raw),"artifacts":{"structure":strict.sha(self.raw),"ligand":strict.sha(self.sdf)},
            "identity_hash":"identity","sequence":"AAA","sequence_sha256":strict.sha(b"AAA"),"canonical_positions":[1,2,3],
            "coverage":[1,3],"mapping":[{"canonical_position":i,"aa":"A","auth_seq_id":i if i!=2 else None}
                                      for i in [1,2,3]],"id":self.pid,"research_id":self.rid,
            "seed":17,"prediction_signature":"sig"}

    def test_missing_polymer_position_rejected_before_runtime(self):
        with self.assertRaisesRegex(ValueError,"DISCONTIGUOUS_RECEPTOR"):
            strict.prepare(self.pose,self.molecule,self.raw,self.sdf)

    def test_wrong_layer_identity_and_bytes(self):
        for changed,expected in (({"layer":"STRUCTURE_STAGE"},"SELECTED_AFFINITY"),
                                 ({"ligand_inchikey":"different"},"IDENTITY_MISMATCH"),
                                 ({"coordinates_sha256":"different"},"COORDINATE_BINDING")):
            with self.subTest(changed=changed),self.assertRaisesRegex(ValueError,expected):
                strict.prepare({**self.pose,**changed},self.molecule,self.raw,self.sdf)

    def test_failed_started_attempt_cannot_start_another(self):
        db=SimpleNamespace(transaction=lambda:nullcontext(Mock()))
        rows={}
        def get_cached(c,rid,kind,key): return rows.get(kind)
        def claim(c,rid,job,pose,method,key): rows[jobs.START] = True
        def ticket(c,rid,kind,key,entry): rows[kind]=entry
        def invoke(directory, mode):
            if mode=="qualify":
                return {"phase":"STRICT_INPUT_ONLY","request_sha256":strict.sha((directory/"input.json").read_bytes())}
            raise ValueError("PLIP_RUNTIME_FAILED")
        with TemporaryDirectory() as work, ExitStack() as stack:
            for target, attr, side in ((m2_plip,"owned",lambda *_: self.job),
                                        (m2_plip.predictions,"pose",lambda *_:self.pose),
                                        (m2_plip.history,"project",lambda *_:{"molecules":[self.molecule]}),
                                        (jobs,"cached",get_cached),(jobs,"claim",claim),
                                        (jobs,"cancelled",lambda *_:False),(m2_plip,"ticket",ticket),
                                        (m2_plip,"get_blob",lambda *_:b"source"),(strict,"prepare",lambda *_:({"test":1},{})),
                                        (strict,"resource_preflight",lambda *_:4*1024**3)):
                stack.enter_context(patch.object(target,attr,side_effect=side))
            stack.enter_context(patch.object(m2_plip,"PLATFORM_ROOT",Path(work)))
            calls=stack.enter_context(patch.object(strict,"invoke",side_effect=invoke))
            first=m2_plip.run_one(db,self.rid,self.job,[self.pose])
            again=m2_plip.run_one(db,self.rid,self.job,[self.pose])
        self.assertTrue(first["started"] and again["started"])
        self.assertEqual(first["reason"],again["reason"])
        self.assertEqual([c.args[1] for c in calls.call_args_list],["qualify","execute"])


if __name__=="__main__":
    unittest.main()

