import hashlib
import json
from uuid import uuid4

import pytest
from fastapi import HTTPException
from skill_agent_phase1_2.backend.archived_provenance import resolve


def put(root, raw):
    digest = hashlib.sha256(raw).hexdigest()
    path = root / "blobs" / digest[:2] / digest
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    return digest, path


@pytest.fixture
def archive(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSIGN_ARCHIVED_PROVENANCE_ROOT", str(tmp_path))
    rid, left, right, job, pair, run = (str(uuid4()) for _ in range(6))
    doc = {"research_id": rid, "contract": "assign.method-specific-contact-comparison.v1",
           "method": "HEAVY_ATOM_DISTANCE", "threshold": 4.0,
           "left": {"pose_id": left}, "right": {"pose_id": right}}
    raw = json.dumps(doc).encode()
    sha, path = put(tmp_path, raw)
    version = hashlib.sha256(b"fixture-before").hexdigest()
    ticket = {"id": pair, "job_id": job, "left_pose_id": left, "right_pose_id": right,
              "threshold": 4.0, "method": doc["method"], "artifact_hash": sha}
    evidence = {"id": "E1", "object_id": pair, "object_kind":"pair", "dataset_version": version,
                "source_scope": "M23_B2_ISOLATED", "sha256": sha, "content_type":"application/json",
                "comparison": {"pair_sha256": sha, "ticket": ticket}}
    state = {"id": run, "study_id": rid, "dataset_version": version, "is_archived_m23": True,
             "provenance_source":"M23_B2_ISOLATED", "provenance_badge":"B2 隔离验收副本",
             "actual_observations":[{"evidence":[evidence]}]}
    return state, evidence, path, raw


def test_same_bytes_and_original_ticket(archive):
    state, ev, path, raw = archive
    assert resolve(state, 0, 0).body == raw
    roll = json.loads(resolve(state, 0, 0, view="comparison").body)
    assert roll["archived"] and roll["run_id"] == state["id"]
    assert roll["ticket"] == ev["comparison"]["ticket"]


@pytest.mark.parametrize("failure", ["missing", "tampered", "version", "scope", "kind", "negative", "wrong_study",
                                     "wrong_pose", "wrong_ticket_hash", "relative_path", "known_missing", "live"])
def test_wrong_boundaries_fail_closed(archive, failure):
    state, ev, path, raw = archive
    idx = 0
    if failure == "missing": path.unlink()
    elif failure == "tampered": path.write_bytes(raw+b" ")
    elif failure == "version": ev["dataset_version"] = "after"
    elif failure == "scope": ev["source_scope"] = "M23_AFTER"
    elif failure == "kind": del ev["object_kind"]
    elif failure == "negative": idx = -1
    elif failure == "wrong_study": state["study_id"] = str(uuid4())
    elif failure == "wrong_pose": ev["comparison"]["ticket"]["left_pose_id"] = str(uuid4())
    elif failure == "wrong_ticket_hash": ev["comparison"]["pair_sha256"] = "1"*64
    elif failure == "relative_path": ev["sha256"] = "../elsewhere"
    elif failure == "known_missing": ev["missing_reason"] = "缺少原件"
    elif failure == "live": state["is_archived_m23"] = False
    with pytest.raises(HTTPException) as result:
        resolve(state, idx, 0, view="comparison")
    if failure in ("negative","live"):
        assert result.value.status_code == 404
    else:
        assert result.value.status_code == 409
        assert result.value.detail["code"] == "ARCHIVED_PROVENANCE_OBJECT_MISSING"
