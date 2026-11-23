"""Offline hash-bound configuration checks; never SSH or scientific execution."""
import os
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from skill_agent_phase1_2.scientific import cloud_attestation, cloud_deployment, cloud_ssh
from skill_agent_phase1_2.scientific import remote_boltz_wrapper as remote
from skill_agent_phase1_2.scientific import new_output_evidence
from skill_agent_phase1_2.scientific.contracts import ScientificError
from skill_agent_phase1_2.tests.scientific.test_cloud_transport import (
    synthetic_record, synthetic_registration_and_spec, SyntheticSSH,
)


class CloudDeploymentTests(unittest.TestCase):
    def standalone(self, *, wrong_hash=False, wrong_location=False, detached=False):
        source = Path(remote.__file__).read_text(encoding="utf-8")
        document = json.loads(cloud_deployment.DEPLOYMENT.raw_bytes)
        # Local synthetic path: only configuration is evaluated, never main().
        job_root = Path.cwd() / "assign_runs/synthetic-deployment-root"
        document["storage"]["job_root"] = str(job_root)
        raw = json.dumps(document).encode("utf-8")
        digest = hashlib.sha256(raw).hexdigest()
        wrapper = job_root / "_control/remote_boltz_wrapper.py"
        namespace = {"__name__": "standalone_fixture", "__package__": None,
                     "__file__": str(wrapper if not wrong_location else job_root / "elsewhere/remote_boltz_wrapper.py")}
        if not detached:
            namespace.update(_ASSIGN_DEPLOYMENT_BYTES=raw,
                             _ASSIGN_DEPLOYMENT_SHA256="0" * 64 if wrong_hash else digest)
            exec(compile(source, str(wrapper), "exec"), namespace)
        else:
            manifest = wrapper.parent / "cloud_deployment_v1.json"

            def read_fixed(path):
                self.assertEqual(path, manifest)
                return raw

            argv = [str(wrapper), "--deployment-sha256", "0" * 64 if wrong_hash else digest,
                    "--worker", "a" * 64]
            with patch.object(Path, "read_bytes", read_fixed), patch.object(sys, "argv", argv):
                exec(compile(source, str(wrapper), "exec"), namespace)
                self.assertEqual(sys.argv, [str(wrapper), "--worker", "a" * 64])
        return namespace, digest

    def test_all_execution_paths_share_one_exact_manifest(self):
        deployment = cloud_deployment.DEPLOYMENT
        self.assertEqual(hashlib.sha256(cloud_deployment.MANIFEST_PATH.read_bytes()).hexdigest(), deployment.sha256)
        self.assertEqual(cloud_attestation.PYTHON, deployment.python)
        self.assertEqual(cloud_ssh.PYTHON, deployment.python)
        self.assertEqual(remote.PYTHON, deployment.python)
        self.assertEqual(cloud_attestation.JOB_ROOT, deployment.job_root)
        self.assertEqual(cloud_ssh.JOB_ROOT, deployment.job_root)
        self.assertEqual(str(remote.JOB_ROOT).replace("\\", "/"), deployment.job_root)
        self.assertEqual(remote.CACHE, deployment.cache)
        self.assertEqual(remote.SITE_PACKAGES, deployment.site_packages)
        self.assertEqual(remote.DEPLOYMENT_MANIFEST_SHA256, deployment.sha256)
        self.assertEqual(new_output_evidence.DEPLOYMENT.site_packages, deployment.site_packages)

    def test_environment_cannot_select_a_different_manifest(self):
        with patch.dict("os.environ", {"ASSIGN_CLOUD_MANIFEST": "SYNTHETIC_UNTRUSTED_PATH"}):
            self.assertEqual(cloud_deployment.load_deployment(), cloud_deployment.DEPLOYMENT)

    def test_traversal_and_project_root_escape_rejected(self):
        original = json.loads(cloud_deployment.DEPLOYMENT.raw_bytes)
        for path in ("/srv/assign/jobs/other/assign_platform_runs", "/assign_platform_runs", "/mnt/another/assign_platform_runs"):
            changed = deepcopy(original)
            changed["storage"]["job_root"] = path
            with self.subTest(path=path), patch.object(Path, "read_bytes", return_value=json.dumps(changed).encode()):
                with self.assertRaises(ValueError):
                    cloud_deployment.load_deployment()

    def test_standalone_uses_verified_bytes_without_package_imports(self):
        namespace, digest = self.standalone()
        self.assertEqual(namespace["DEPLOYMENT_MANIFEST_SHA256"], digest)
        self.assertEqual(namespace["PYTHON"], cloud_deployment.DEPLOYMENT.python)
        self.assertIsNone(namespace["__package__"])

    def test_standalone_hash_mismatch_and_wrong_location_rejected(self):
        with self.assertRaisesRegex(ValueError, "DEPLOYMENT_MANIFEST_HASH_MISMATCH"):
            self.standalone(wrong_hash=True)
        with self.assertRaisesRegex(ValueError, "DEPLOYMENT_WRAPPER_LOCATION_MISMATCH"):
            self.standalone(wrong_location=True)

    def test_detached_worker_requires_same_fixed_adjacent_manifest_hash(self):
        self.standalone(detached=True)
        with self.assertRaisesRegex(ValueError, "DEPLOYMENT_MANIFEST_HASH_MISMATCH"):
            self.standalone(detached=True, wrong_hash=True)

    def test_unregistered_manifest_blocks_before_network(self):
        reg, spec = synthetic_registration_and_spec()
        reg["deployment_manifest_sha256"] = "0" * 64
        runner = SyntheticSSH()
        transport = cloud_ssh.FixedSshBoltzTransport(reg, runner=runner, allow_test_double=True)
        self.assertIn("FIXED_DEPLOYMENT_MANIFEST_NOT_REGISTERED_AND_VERIFIED", [i["message"] for i in transport.preflight(spec)["issues"]])
        with self.assertRaises(ScientificError):
            transport.status(synthetic_record())
        self.assertEqual(runner.calls, [])

    def test_bootstrap_checks_manifest_hash_before_exec(self):
        reg, _ = synthetic_registration_and_spec()
        runner = SyntheticSSH()
        cloud_ssh.FixedSshBoltzTransport(reg, runner=runner, allow_test_double=True).status(synthetic_record())
        command = runner.calls[0][0][-1]
        self.assertIn("cloud_deployment_v1.json", command)
        self.assertIn(cloud_deployment.DEPLOYMENT.sha256, command)
        self.assertIn("_ASSIGN_DEPLOYMENT_BYTES", command)


if __name__ == "__main__":
    unittest.main()
