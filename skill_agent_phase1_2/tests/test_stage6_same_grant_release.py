import hashlib
import json
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException
from skill_agent_phase1_2.backend import m22_fresh_grant as fresh


def test_repair_requires_pinned_grant_source_release_and_unchanged_u1(monkeypatch, tmp_path):
    def pin(name, data):
        path = tmp_path / name
        path.write_text(json.dumps(data), encoding="utf8")
        monkeypatch.setenv(name, str(path))
        return hashlib.sha256(path.read_bytes()).hexdigest()
    source, target, tested = "a"*40, "b"*40, "c"*40
    ui, grant = "d"*64, "e"*64
    g = {"environment": "candidate", "phase": fresh.ANALYSIS_PHASE, "sha256": grant,
         "analysis_binding": {"ui_review_sha256": ui}}
    protected = {"file.py": "f"*40}
    original = {"deployed_commit": source, "tested_commit": tested, "protected_u1_git_blobs": protected}
    review = {**original, "source_comparison_sha256": pin("ASSIGN_M22_STAGE58_ORIGINAL_COMPARISON_FILE", original)}
    proof = {"schema": "assign.stage58.same-grant-repair.v1", "decision": "APPROVE_SAME_GRANT_CANDIDATE",
             "source_commit": source, "release_commit": target, "grant_sha256": grant, "u1_review_sha256": ui,
             "prestart_audit_sha256": "1"*64, "regression_sha256": "2"*64,
             "independent_review_sha256": "3"*64, "protected_u1_git_blobs": protected}
    def accept(data):
        monkeypatch.setenv("ASSIGN_M22_STAGE58_REPAIR_SHA256", pin("ASSIGN_M22_STAGE58_REPAIR_FILE", data))
        return fresh.checked_repair_release(g, review, target)
    assert accept(proof) == protected
    for key, value in (("grant_sha256", "0"*64), ("source_commit", target), ("release_commit", tested),
                       ("u1_review_sha256", "0"*64), ("protected_u1_git_blobs", {})):
        with pytest.raises(HTTPException):
            accept({**proof, key: value})
    assert accept(proof)
    monkeypatch.setenv("ASSIGN_M22_STAGE58_REPAIR_SHA256", "0"*64)
    with pytest.raises(HTTPException):
        fresh.checked_repair_release(g, review, target)


def test_repair_checkout_matches_byte_for_byte(tmp_path):
    path = tmp_path / "ui.tsx"
    path.write_bytes(b"abc")
    digest = hashlib.sha1(b"blob 3" + bytes([0]) + b"abc").hexdigest()
    fresh.verify_repair_ui_files(tmp_path, {"ui.tsx": digest})
    path.write_bytes(b"abd")
    with pytest.raises(HTTPException):
        fresh.verify_repair_ui_files(tmp_path, {"ui.tsx": digest})
    with pytest.raises(HTTPException):
        fresh.verify_repair_ui_files(tmp_path, {"../outside": digest})


def test_repair_cannot_install_a_new_deployment_pin(monkeypatch):
    g = {"environment": "candidate", "sha256": "e"*64, "_repair_ui_blobs": {"ui.tsx": "a"*40}}
    monkeypatch.setattr(fresh, "active", lambda **_: g)
    db = MagicMock()
    db.settings.dsn = "postgresql://127.0.0.1:35872/test"
    db.settings.origin = "http://127.0.0.1:35770"
    db.settings.api_host = "127.0.0.1:35771"
    query = db.transaction.return_value.__enter__.return_value.execute
    query.return_value.fetchall.return_value = []
    query.return_value.fetchone.return_value = {"port": 35872}
    with pytest.raises(HTTPException, match="EXISTING_DEPLOYMENT"):
        fresh.activate(db)
    assert all(call.args[0].startswith("SELECT") for call in query.call_args_list)
