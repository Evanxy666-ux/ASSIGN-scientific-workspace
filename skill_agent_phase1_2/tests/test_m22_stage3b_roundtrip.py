"""Cross-check both real sides of the exchange contract using temporary engineering fixtures."""
import os
import unittest

from skill_agent_phase1_2.scientific import m22_native_pose_chemistry as chemistry
from skill_agent_phase1_2.scientific import m22_standard_archive as archive
from skill_agent_phase1_2.scientific.m2_prediction_results import parse_native
from skill_agent_phase1_2.scientific.m2_uploads import strict_json, validate_inputs
from skill_agent_phase1_2.tests import test_m22_stage3b_archive as archive_fixture
from skill_agent_phase1_2.tests import test_m22_standard_observations as observation_fixture


@unittest.skipUnless(
    archive_fixture.fixture.Chem and os.environ.get("ASSIGN_RDKIT_PYTHON"),
    "Requires the configured isolated RDKit/YAML engineering environment",
)
class StandardRoundtripTests(unittest.TestCase):
    def test_raw_to_reviewed_import_with_independent_process_observations(self):
        case = archive_fixture.StandardArchiveTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        _, observations_trace, _, observations, completion = observation_fixture.proof()
        # Preserve the actual hashes, chemistry and input identities for this archive fixture.
        for name in (
            "cuda_visible_devices", "gpu_uuid", "pid", "process_start_ticks",
            "authorization_sha256", "stages", "checkpoint_sha256", "runtime_environment", "os_argv",
        ):
            case.trace[name] = observations_trace[name]
        for record in (observations, completion):
            for name in ("run_id", "attempt_id"):
                record[name] = case.trace[name]
        case.save(archive.TRACE, chemistry.encoded(case.trace))
        (case.witness / "process-observations.json").write_bytes(chemistry.encoded(observations))
        (case.witness / "completion.json").write_bytes(chemistry.encoded(completion))

        destination = case.archive()
        self.assertEqual(case.report["exchange_status"], "READY_FOR_REVIEW", case.report)
        transport = destination / case.report["exchange_name"]
        files = validate_inputs([(transport.name, transport.read_bytes())])
        context = strict_json(files["prediction-import.json"])
        # The engineering allowlist is local to this call. Archive creation cannot approve itself.
        unreviewed, = parse_native(files, context, [512 * 1024**2], research_id="fixture")
        self.assertEqual(unreviewed["execution_evidence"]["status"], "DECLARED")
        self.assertIsNone(unreviewed["verified_result_seed"])
        reviewed, = parse_native(
            files, context, [512 * 1024**2], research_id="fixture",
            reviewed_receipts=[case.report["runtime_receipt_sha256"]],
        )
        self.assertIs(reviewed["execution_evidence"]["standard_witness_verified"], True)
        self.assertEqual(reviewed["verified_result_seed"], 17)
        self.assertEqual(len(reviewed["poses"]), 1)
