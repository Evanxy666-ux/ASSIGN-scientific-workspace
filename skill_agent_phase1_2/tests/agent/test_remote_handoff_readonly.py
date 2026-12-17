"""The reserved Agent interface never dispatches jobs."""
import unittest

from skill_agent_phase1_2.agent.remote_handoff import handoff_disposition


class RemoteHandoffContractTests(unittest.TestCase):
    def test_no_lookup_cannot_submit(self):
        self.assertEqual(handoff_disposition(None), "SEPARATE_EXECUTOR_AUTHORIZATION_REQUIRED")

    def test_existing_attempts_are_not_claimed_again(self):
        expected = {"SUBMIT_INTENT": "RECONCILE", "EXTERNAL_JOB_UNKNOWN": "RECONCILE",
                    "SUBMITTED": "QUERY_EXISTING", "RUNNING": "QUERY_EXISTING",
                    "CANCEL_REQUESTED": "VERIFY_REMOTE_STOP", "COMPLETED": "VERIFY_RETURNED_ARTIFACTS",
                    "FAILED": "PRESERVE_TERMINAL_RECEIPT", "CANCELLED": "PRESERVE_TERMINAL_RECEIPT"}
        for state, disposition in expected.items():
            with self.subTest(state=state):
                record = {"job_id": "fixture-job", "attempt_id": "attempt_0001", "state": state}
                self.assertEqual(handoff_disposition(record), disposition)
                self.assertEqual(handoff_disposition(record), disposition)

    def test_missing_identity_and_unknown_state_need_reconciliation(self):
        for value in ({}, {"state": "COMPLETED"}, {"job_id": "job", "attempt_id": "a", "state":"LATE"}):
            self.assertEqual(handoff_disposition(value), "RECONCILE")
