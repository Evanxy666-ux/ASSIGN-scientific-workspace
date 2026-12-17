"""Exercise the audit with disposable Git repositories and no GitHub calls."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).with_name("pre-push-hygiene-audit.py")


class HygieneAuditTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        area = tempfile.TemporaryDirectory(prefix="assign-hygiene-")
        cls.addClassCleanup(area.cleanup)
        cls.repo = Path(area.name) / "repo"
        cls.repo.mkdir()
        cls.state_path = Path(area.name) / "handoff_state.json"
        cls.git("init", "-q")
        cls.git("config", "user.email", "synthetic@example.invalid")
        cls.git("config", "user.name", "Synthetic fixture")
        cls.git("config", "core.autocrlf", "false")
        cls.git("config", "core.hooksPath", str(Path(area.name) / "no-hooks"))
        (cls.repo / "readme.txt").write_bytes(b"baseline\n")
        cls.base = cls.commit("baseline")
        (cls.repo / "readme.txt").write_bytes(b"clean candidate\n")
        cls.clean = cls.commit("clean candidate")
        cls.clean_tree = cls.git("rev-parse", cls.clean + "^{tree}")

        # Assemble synthetic signatures at runtime so test source is safe to track.
        cls.fake_key = b"s" + b"k-" + b"SyntheticOnly_0123456789"
        fixtures = {
            "old key.txt": cls.fake_key,
            "archive pem.txt": b"-----BEGIN " + b"OPENSSH " + b"PRIVATE KEY-----",
            "test.dpapi": b"synthetic DPAPI",
            "trailer.MP4": b"mock video",
            "score.wav": b"mock audio",
            "score.m4a": b"mock audio",
            "score.aac": b"mock audio",
            "score.mp3": b"mock audio",
            "score.ogg": b"mock audio",
            "score.flac": b"mock audio",
            "temporary.ppk": b"synthetic PPK",
            "one.dump": b"synthetic dump",
            "two.ckpt": b"synthetic checkpoint",
            "qa/synthetic.txt": b"baseline\n",
            "large.blob": b"x" * 10_000_001,
            "github-fixture.txt": b"gh" + b"p_" + b"syntheticGithubOnly01928374",
            "workstation-fixture.txt": b"C:" + b"/Users/" + b"synthetic-dev-319" + b"/Desktop/source.txt",
        }
        for path, content in fixtures.items():
            target = cls.repo / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        cls.intermediate = cls.commit("add historical fixtures")
        for path in fixtures:
            (cls.repo / path).unlink()
        cls.commit("remove every fixture")

    @classmethod
    def git(cls, *args):
        return subprocess.check_output(
            ["git", "-C", str(cls.repo), *args], text=True, encoding="utf-8"
        ).strip()

    @classmethod
    def commit(cls, message):
        cls.git("add", "-A")
        cls.git("commit", "-qm", message)
        return cls.git("rev-parse", "HEAD")

    def setUp(self):
        self.assertTrue(SCRIPT.is_file(), "pre-push hygiene audit is not implemented")
        spec = importlib.util.spec_from_file_location("assign_hygiene_audit", SCRIPT)
        self.audit = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.audit)
        self.state_path.unlink(missing_ok=True)

    def run_audit(self, visibility="PRIVATE", head=None, *, auth=None):
        output = io.StringIO()
        args = ["--repo", str(self.repo)]
        if head is not None:
            args += ["--head", head]
        auth_file = self.state_path.with_name("test-public-authorization.json")
        auth_file.unlink(missing_ok=True)
        if auth is not None:
            auth_file.write_text(json.dumps(auth), encoding="utf-8")
            args += ["--public-auth-file", str(auth_file)]
        with (
            patch.object(self.audit, "PUBLIC_REPO_AUTH", auth_file),
            patch.object(self.audit, "BASELINE", self.base),
            patch.object(self.audit, "HANDOFF_STATE", self.state_path),
            patch.object(self.audit, "query_visibility", return_value=visibility),
            contextlib.redirect_stdout(output),
        ):
            code = self.audit.main(args)
        payload = output.getvalue()
        self.assertNotIn(self.fake_key.decode("ascii"), payload)
        return code, json.loads(payload)

    def approve(self, *, commit=None, review_manifest=None):
        sha = commit or self.clean
        manifest = "a" * 64
        self.state_path.write_text(
            json.dumps({
                "schema_version": "1.2",
                "status": "FORMAL_APPROVED",
                "phase": "PHASE_A",
                "gate": "TAG_AND_PUSH",
                "active_owner": "CODEX",
                "approved_artifact_lock": {
                    "approved_phase": "PHASE_A",
                    "commit_sha": sha,
                    "tree_sha": self.clean_tree,
                    "release_manifest_sha256": manifest,
                },
                "codex_submission": {
                    "phase": "PHASE_A",
                    "gate": "FORMAL_CUTOVER",
                    "commit_sha": sha,
                    "tree_sha": self.clean_tree,
                    "release_manifest_sha256": manifest,
                },
                "agy_review": {
                    "verdict": "FORMAL_APPROVED",
                    "reviewed_phase": "PHASE_A",
                    "reviewed_gate": "FORMAL_CUTOVER",
                    "reviewed_commit_sha": sha,
                    "approved_tree_sha": self.clean_tree,
                    "release_manifest_sha256": review_manifest or manifest,
                },
            }),
            encoding="utf-8",
        )

    def test_v2_accepts_configured_phase_and_explicit_state(self):
        self.approve()
        state = json.loads(self.state_path.read_bytes())
        state.update(schema_version="2.0", phase="PHASE_M31", active_lease_id="test-lease",
                     config={"phases":["PHASE_M31"]})
        state["approved_artifact_lock"]["approved_phase"] = "PHASE_M31"
        state["codex_submission"].update(phase="PHASE_M31", submitted_with_lease_id="test-lease")
        state["agy_review"]["reviewed_phase"] = "PHASE_M31"
        self.state_path.write_text(json.dumps(state),encoding="utf-8")
        self.assertTrue(self.audit.formally_approved(self.clean,self.clean_tree,self.state_path))
        state["config"]["phases"] = ["PHASE_OTHER"]
        self.state_path.write_text(json.dumps(state),encoding="utf-8")
        self.assertFalse(self.audit.formally_approved(self.clean,self.clean_tree,self.state_path))

    def test_removed_history_is_detected_including_baseline_blob_at_new_path(self):
        self.assertEqual(self.git("ls-tree", "-r", "--name-only", "HEAD"), "readme.txt")
        code, report = self.run_audit()
        self.assertNotEqual(code, 0)
        self.assertEqual(report["history_status"], "BLOCKED")
        self.assertEqual(report["commits_scanned"], 3)
        self.assertIn("HISTORY_FINDINGS", report["push_blockers"])
        hits = {
            (finding["path"], finding["rule"])
            for finding in report["findings"]
            if finding["commit"] == self.intermediate
        }
        self.assertTrue({
            ("old key.txt", "API_KEY"),
            ("archive pem.txt", "PRIVATE_KEY"),
            ("test.dpapi", "FORBIDDEN_EXTENSION"),
            ("trailer.MP4", "FORBIDDEN_EXTENSION"),
            ("score.wav", "FORBIDDEN_EXTENSION"),
            ("score.m4a", "FORBIDDEN_EXTENSION"),
            ("score.aac", "FORBIDDEN_EXTENSION"),
            ("score.mp3", "FORBIDDEN_EXTENSION"),
            ("score.ogg", "FORBIDDEN_EXTENSION"),
            ("score.flac", "FORBIDDEN_EXTENSION"),
            ("temporary.ppk", "FORBIDDEN_EXTENSION"),
            ("one.dump", "FORBIDDEN_EXTENSION"),
            ("two.ckpt", "FORBIDDEN_EXTENSION"),
            ("qa/synthetic.txt", "FORBIDDEN_DIRECTORY"),
            ("large.blob", "BLOB_TOO_LARGE"),
            ("github-fixture.txt", "GITHUB_TOKEN"),
            ("workstation-fixture.txt", "LOCAL_USER_HOME_PATH"),
        } <= hits)

    def test_public_repository_blocks_even_with_clean_approved_history(self):
        self.approve()
        code, report = self.run_audit("PUBLIC", self.clean)
        self.assertNotEqual(code, 0)
        self.assertFalse(report["push_allowed"])
        self.assertEqual(report["history_status"], "CLEAN")
        self.assertEqual(report["push_blockers"], ["PUBLIC_REPO_REQUIRES_USER_CONFIRMATION"])

    def test_clean_formally_approved_public_push_requires_a_matching_authorization(self):
        self.approve()
        auth = {"schema_version": "1.0", "target_repository": self.audit.TARGET.lower(), "allow_public_push": True}
        code, report = self.run_audit("PUBLIC", self.clean, auth=auth)
        self.assertEqual(code, 0)
        self.assertTrue(report["public_push_authorized"])
        self.assertTrue(report["push_allowed"])

        for invalid in ({"target_repository": "example/wrong"}, {"allow_public_push": False},
                        {"allow_public_push": 1}, {"schema_version": "2.0"}, []):
            candidate = {**auth, **invalid} if isinstance(invalid, dict) else invalid
            with self.subTest(invalid=invalid):
                code, report = self.run_audit("PUBLIC", self.clean, auth=candidate)
                self.assertEqual(code, 2)
                self.assertIn("PUBLIC_REPO_REQUIRES_USER_CONFIRMATION", report["push_blockers"])

        self.state_path.unlink()
        code, report = self.run_audit("PUBLIC", self.clean, auth=auth)
        self.assertEqual(code, 2)
        self.assertEqual(report["push_blockers"], ["FORMAL_APPROVAL_REQUIRED"])
        code, report = self.run_audit("PUBLIC", auth=auth)
        self.assertEqual(code, 2)
        self.assertIn("HISTORY_FINDINGS", report["push_blockers"])

    def test_unknown_or_internal_visibility_keeps_push_blocked(self):
        self.approve()
        for visibility in ("UNKNOWN", "INTERNAL"):
            with self.subTest(visibility=visibility):
                code, report = self.run_audit(visibility, self.clean)
                self.assertNotEqual(code, 0)
                self.assertFalse(report["push_allowed"])

    def test_private_repository_requires_current_commit_and_manifest_approval(self):
        for approval in ({}, {"commit": self.intermediate}, {"review_manifest": "b" * 64}):
            with self.subTest(approval=approval):
                if approval:
                    self.approve(**approval)
                code, report = self.run_audit(head=self.clean)
                self.assertNotEqual(code, 0)
                self.assertIn("FORMAL_APPROVAL_REQUIRED", report["push_blockers"])

        self.approve()
        code, report = self.run_audit(head=self.clean)
        self.assertEqual(code, 0)
        self.assertTrue(report["push_allowed"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
