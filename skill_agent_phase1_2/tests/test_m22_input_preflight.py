"""Candidate contract checks using synthetic research inputs. No external execution."""
import io
import json
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4
from zipfile import ZipFile

from fastapi import HTTPException

from skill_agent_phase1_2.backend import m2_intake, m22_input_preflight as preview
from skill_agent_phase1_2.scientific.m2_boltz_yaml import load_sequences
from skill_agent_phase1_2.tests.test_m2_prediction_results import native_input
from skill_agent_phase1_2.scientific import m2_prediction_package as packages


class NativeInputChecks(TestCase):
    def setUp(self):
        from skill_agent_phase1_2.tests.test_m2_prediction_package import PredictionPackages
        fixture = PredictionPackages("test_native_contract")
        fixture.setUp()
        self.raw, self.manifest = packages.compile_input(fixture.s, fixture.m, fixture.c, fixture.cfg)
        with ZipFile(io.BytesIO(self.raw)) as z:
            self.files = {name: z.read(name) for name in z.namelist()}
        self.spec = {
            "package_id": "package", "package_sha256": packages.fingerprint(self.raw),
            "specification_sha256": "spec", "molecule_id": "m", "role": "UNSCORED", "construct_id": "c",
            "requested_seed": 17, **{k: self.manifest["molecule"][k] for k in ("full_inchikey", "smiles")},
            "sequence_sha256": self.manifest["construct"]["sequence_sha256"],
            "member_hashes": self.manifest["member_hashes"],
        }

    def test_original_bytes_and_study_owned_input_binding(self):
        with patch.object(preview, "registered_standard_input", return_value=self.spec) as lookup:
            result = preview.input_preview(None, "study", self.files)
        sha = packages.fingerprint(self.files["input.yaml"])
        self.assertEqual(result["input_yaml_sha256"], sha)
        self.assertEqual(result["run_count"], 0)
        self.assertTrue(result["input_validation_only"])
        self.assertEqual(result["input_binding"], "REGISTERED_SPECIFICATION")
        self.assertEqual(result["specification"]["molecule_id"], "m")
        lookup.assert_called_once_with(None, "study", sha,
                                      manifest_sha256=packages.fingerprint(self.files["manifest.json"]))

    def test_result_member_stays_on_result_path_and_damaged_input_cannot_pass(self):
        with patch.object(preview, "registered_standard_input") as lookup:
            self.assertIsNone(preview.input_preview(None, "study", {**self.files, "affinity_input.json": b"{}"}))
            for corruption, code in [({"input.yaml": self.files["input.yaml"] + b" "}, "MEMBER_MISMATCH"),
                                     ({"checksums.sha256": b"wrong"}, "CHECKSUM_MISMATCH")]:
                with self.assertRaisesRegex(ValueError, code):
                    preview.input_preview(None, "study", {**self.files, **corruption})
            with self.assertRaisesRegex(ValueError, "RESEARCH_SCOPE_MISMATCH"):
                preview.input_preview(None, "other", self.files)
            lookup.assert_not_called()

    def test_single_yaml_without_registered_identity_only_validates_layout(self):
        with patch.object(preview, "registered_standard_input", return_value=None):
            result = preview.input_preview(None, "study", {"original.yaml": native_input()})
        self.assertEqual(result["input_binding"], "NO_REGISTERED_SPECIFICATION")
        self.assertIsNone(result["specification"])
        self.assertEqual(result["run_count"], 0)

    def test_input_only_commit_is_rejected_before_any_blob_or_task(self):
        sid, pid = uuid4(), uuid4()
        body = m2_intake.Confirm(preview_id=pid, preview_sha256="a" * 64)
        checked = {"session_id": str(sid), "preview_sha256": body.preview_sha256,
                   "preview": {"input_validation_only": True}}
        with patch.object(m2_intake, "by_session", return_value=None), patch.object(m2_intake, "get_session"), \
                patch.object(m2_intake, "owned", return_value=checked), patch.object(m2_intake, "members") as members:
            with self.assertRaises(HTTPException) as error:
                m2_intake.confirm(Mock(), uuid4(), sid, body)
            self.assertEqual((error.exception.status_code, error.exception.detail), (409, "INPUT_ONLY_NO_PREDICTION_RESULT"))
            members.assert_not_called()

    def test_json_block_and_resource_limits(self):
        data = json.loads(self.files["input.yaml"])
        self.assertEqual(load_sequences(self.files["input.yaml"])["sequence"], "AGS")
        self.assertEqual(load_sequences(native_input())["sequence"], "ACDE")
        self.assertEqual(load_sequences(native_input().replace(b"smiles: CCO", b"smiles: NO"))["smiles"], "NO")
        self.assertEqual(load_sequences(json.dumps(data, separators=(",", ":")).encode())["smiles"], "CCO")
        for blob, code in [(b"version: 1\nversion: 1\n", "DUPLICATE_YAML_FIELD"),
                           (b"v: &a 1\n", "UNSUPPORTED_YAML_CONSTRUCT"),
                           (b"v: !!python/object/apply:example []", "UNSUPPORTED_YAML_CONSTRUCT"),
                           (b"v: " + b"[" * 40 + b"0" + b"]" * 40, "YAML_COMPLEXITY_LIMIT"),
                           (b"v: " + b"x" * 1048576, "YAML_SIZE_LIMIT"),
                           (native_input().replace(b"    sequence:", b"    msa: https://invalid.example/a3m\n    sequence:"),
                            "INVALID_MEMBER_PATH")]:
            with self.subTest(code=code), self.assertRaisesRegex(ValueError, code):
                load_sequences(blob)
