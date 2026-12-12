"""Stage 6 replay guards. Tests use no scientific workers, writes or live grants."""
import unittest
from contextlib import ExitStack
from unittest.mock import MagicMock, patch
from uuid import uuid4

from fastapi import HTTPException
from skill_agent_phase1_2.backend import m2_alignment as alignment
from skill_agent_phase1_2.backend import m2_analysis_jobs as jobs


class FreshRecovery(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.rid, self.jid = uuid4(), uuid4()
        self.grant = {"phase": "ANALYSIS_ONLY"}
        self.job = {"id": str(self.jid), "run_ids": ["run"], "pose_ids": ["native"], "methods": ["HEAVY_ATOM_DISTANCE"]}
        self.conn = MagicMock()
        self.db = MagicMock()
        self.db.transaction.return_value.__enter__.return_value = self.conn

    def patched(self, module, key, **kwargs):
        return self.stack.enter_context(patch.object(module, key, **kwargs))

    def test_control_never_creates_generic_resume_event(self):
        self.patched(jobs, "owned_job", return_value=self.job)
        self.patched(jobs.fresh, "active", return_value=self.grant)
        scope = self.patched(jobs.fresh, "select_job")
        write = self.patched(jobs, "ticket")
        with self.assertRaises(HTTPException) as e:
            jobs.control(self.conn, self.rid, self.jid, jobs.RESUME)
        self.assertEqual((e.exception.status_code, e.exception.detail),(409,"FRESH_ENGINEERING_RECOVERY_EVIDENCE_REQUIRED"))
        scope.assert_called_once()
        write.assert_not_called()

    def test_cancel_still_checks_scope_and_saves_cancel_for_same_job(self):
        self.patched(jobs, "owned_job", return_value=self.job)
        self.patched(jobs.fresh, "active", return_value=self.grant)
        scope = self.patched(jobs.fresh, "select_job")
        self.patched(jobs, "latest_event", return_value={})
        ticket = self.patched(jobs, "ticket", return_value=({"status":"CANCELLED"}, True))
        self.assertEqual(jobs.control(self.conn,self.rid,self.jid,jobs.STOP)["status"], "CANCELLED")
        self.assertEqual(ticket.call_args.args[2], jobs.STOP)
        self.assertEqual(ticket.call_args.args[4]["job_id"], str(self.jid))
        scope.assert_called_once()

    def test_stale_resume_cannot_enter_native_worker(self):
        self.patched(jobs.psycopg, "connect")
        self.patched(jobs, "owned_job", return_value=self.job)
        self.patched(jobs.fresh, "active", return_value=self.grant)
        self.patched(jobs.fresh, "select_job")
        self.patched(jobs, "latest_event", return_value={"kind":jobs.RESUME})
        get_pose = self.patched(jobs.predictions, "pose")
        execute = self.patched(jobs.native, "execute")
        with self.assertRaises(HTTPException) as e:
            jobs.run(self.db,self.rid,self.jid)
        self.assertEqual(e.exception.detail,"FRESH_ENGINEERING_RECOVERY_EVIDENCE_REQUIRED")
        execute.assert_not_called()
        get_pose.assert_not_called()

    def test_existing_scientific_start_blocks_another_distance_or_plip_claim(self):
        self.patched(jobs, "cached", return_value={"id":"existing-start"})
        write = self.patched(jobs, "ticket")
        for method in (jobs.science.DISTANCE, "NEW_PLIP"):
            with self.subTest(method=method), self.assertRaisesRegex(ValueError, "START_WITHOUT_QUALIFIED_RESULT"):
                jobs.claim(self.conn, self.rid, self.job, {"id":"native"}, method, "original-key")
        write.assert_not_called()

    def test_registered_distance_result_returns_without_a_new_reservation(self):
        pose={"id":"native","artifacts":{}}
        from skill_agent_phase1_2.backend import m22_native_preflight
        self.patched(m22_native_preflight, "contact_key", return_value="original-operation-key")
        stored = self.patched(jobs, "cached",return_value={"id":"result","artifact_hash":"content-hash"})
        self.patched(jobs, "get_blob", return_value=b'{"provenance":"REAL_COMPUTED"}')
        charge = self.patched(jobs, "claim")
        compute = self.patched(jobs.engine, "calculate")
        result, hit = jobs.analysis(self.db, self.rid, self.job, pose, jobs.science.DISTANCE)
        self.assertTrue(hit)
        self.assertEqual(result["result_sha256"],"content-hash")
        self.assertEqual(stored.call_args.args[-1],"original-operation-key")
        charge.assert_not_called()
        compute.assert_not_called()

    def test_unknown_or_partial_terminal_job_does_not_restart_on_duplicate_submit(self):
        self.patched(jobs.psycopg,"connect")
        self.patched(jobs,"owned_job",return_value=self.job)
        self.patched(jobs.fresh,"active",return_value=self.grant)
        self.patched(jobs.fresh,"select_job")
        self.patched(jobs,"latest_event",return_value={"kind":jobs.END,"metadata":{"status":"PARTIAL"}})
        worker=self.patched(jobs.native,"execute")
        charge=self.patched(jobs,"claim")
        jobs.run(self.db,self.rid,self.jid)
        worker.assert_not_called()
        charge.assert_not_called()

    def test_existing_alignment_success_failure_and_unknown_do_not_recompute(self):
        self.patched(alignment.psycopg,"connect")
        self.patched(alignment,"lookup")
        self.patched(alignment,"source",return_value={"mapping":[]})
        self.patched(alignment,"display_input",return_value={})
        self.patched(alignment,"get_blob",return_value=b"existing")
        worker=self.patched(alignment,"calculate")
        claim_write=self.patched(alignment,"ticket")
        cache=self.patched(alignment,"cached")
        for mode in ("GLOBAL","POCKET"):
            claim={"key":"original","member_ids":["reference","native"],"inputs":{"reference":{},"native":{}},"mapping_hashes":{p:alignment.digest([]) for p in ("reference","native")},"mode":mode}
            for kind,doc,expect in ((alignment.FRAME,{"status":"COMPLETED","metrics_sha256":"metrics","coordinates":{"reference":"r","native":"n"}},"COMPLETED"),
                                   (alignment.FAIL,{"status":"FAILED","reason":"QUALIFICATION_FAILED"},"FAILED"),
                                   (alignment.START,{"id":"started"},"UNKNOWN")):
                cache.side_effect=lambda c,r,k,key: doc if k==kind else None
                with self.subTest(mode=mode,kind=kind):
                    self.assertEqual(alignment.dispatch(self.db,self.rid,claim)["status"],expect)
        worker.assert_not_called()
        claim_write.assert_not_called()

    def test_legacy_resume_allowed_and_repeated_cancel_not_recharged(self):
        self.assertIsNone(jobs.check_resume(None, jobs.RESUME))
        self.assertIsNone(jobs.check_resume({"phase":"REVIEWED_RESULT"}, jobs.RESUME))
        self.patched(jobs,"owned_job",return_value=self.job)
        self.patched(jobs.fresh,"active",return_value=self.grant)
        self.patched(jobs.fresh,"select_job")
        self.patched(jobs,"latest_event",return_value={"kind":jobs.STOP,"metadata":{"status":"CANCELLED"}})
        write=self.patched(jobs,"ticket")
        self.assertEqual(jobs.control(self.conn,self.rid,self.jid,jobs.STOP)["status"],"CANCELLED")
        write.assert_not_called()

if __name__ == "__main__":
    unittest.main()
