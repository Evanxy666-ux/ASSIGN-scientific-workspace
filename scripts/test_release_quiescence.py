from contextlib import nullcontext
from types import SimpleNamespace

import pytest

import release_quiescence as guard


def sample():
    sha = "a" * 64
    manifest = {"contract": "LOCAL_CPU_FISHING_HANDOFF_V1", "external_submission": "NOT_VERIFIED",
                "handoff_id": "handoff", "research_id": "study", "version_id": "screen"}
    metadata = {"id": "return", "handoff_id": "handoff", "version_id": "screen", "source_sha256": sha,
                "source_kind": "WORKFLOW_FIXTURE", "binding_status": "WORKFLOW_FIXTURE_BOUND",
                "scientific_status": "TARGET_HYPOTHESES_ONLY_FIXTURE", "provider_attestation": "NOT_VERIFIED",
                "provenance": "WORKFLOW_FIXTURE", "issues": [], "records": [{"score": 1.0}], "row_count": 1}
    return {"handoff": {"id": "handoff", "research_id": "study", "state": "HOLD", "version": 2,
                        "manifest": manifest, "manifest_sha256": guard.digest(manifest),
                        "hold_reasons": [], "qualification": None, "continuation": None},
            "event": {"handoff_id": "handoff", "version": 2, "state": "HOLD", "kind": "CPU_FISHING_FILE_IMPORTED",
                      "payload": {"source_kind": "WORKFLOW_FIXTURE", "binding_status": "WORKFLOW_FIXTURE_BOUND",
                                  "return_id": "return"}},
            "batch": {"id": "return", "research_id": "study", "status": "REGISTERED", "kind": "CPU_FISHING_RETURN",
                      "content_sha256": guard.digest(["handoff", sha, None, "WORKFLOW_FIXTURE"]), "metadata": metadata},
            "has_result": False, "has_continuation": False}


def test_bound_fixture_preserves_evidence():
    row = sample()
    proof = guard.fixture_proof(row)
    assert proof["handoff_id"] == row["handoff"]["id"]
    assert proof["source_sha256"] == row["batch"]["metadata"]["source_sha256"]
    assert row["handoff"]["state"] == "HOLD"


@pytest.mark.parametrize(("section", "field", "value"), [
    ("handoff", "hold_reasons", ["CONFLICT"]), ("handoff", "continuation", {}),
    ("handoff", "qualification", {}), ("handoff", "manifest_sha256", "b" * 64),
    ("event", "version", 1), ("event", "kind", "OTHER"), ("batch", "research_id", "other"),
    ("batch", "content_sha256", "b" * 64), ("metadata", "source_kind", "USER_SUPPLIED"),
    ("metadata", "binding_status", "CONFLICT"), ("metadata", "issues", ["UNBOUND"]),
    ("metadata", "records", []), ("row", "has_result", True), ("row", "has_continuation", True)])
def test_unclassified_holds_remain_blocking(section, field, value):
    row = sample()
    target = row if section == "row" else row["batch"]["metadata"] if section == "metadata" else row[section]
    target[field] = value
    assert guard.fixture_proof(row) is None


def run(monkeypatch, before, after, **changes):
    marks = iter([before, after])
    monkeypatch.setattr(guard, "fixture_watermark", lambda conn: next(marks))
    doc = {"status": "HOLD", "stable": True, "first_digest": "old", "second_digest": "old",
           "blocking": [["external_handoffs", "HOLD", 1]] * 2, **changes}
    conn = SimpleNamespace(execute=lambda sql: None)
    return guard.snapshot(SimpleNamespace(snapshot=lambda: doc), lambda: nullcontext(conn))


def test_fixture_polling_still_rejects_other_work_and_changed_watermarks(monkeypatch):
    proof = [guard.fixture_proof(sample())]
    clean = run(monkeypatch, proof, proof)
    assert clean["status"] == "PASS" and clean["first_digest"] == clean["second_digest"] != "old"
    assert clean["stationary_workflow_fixtures"] == proof
    assert run(monkeypatch, proof, proof, blocking=[["tasks", "RUNNING", 1]])["status"] == "HOLD"
    assert run(monkeypatch, proof, proof, stable=False)["status"] == "HOLD"
    assert run(monkeypatch, proof, proof, second_digest="changed")["status"] == "HOLD"
    assert run(monkeypatch, proof, [{"version": 3}])["status"] == "HOLD"
    assert run(monkeypatch, None, None)["status"] == "HOLD"
    assert run(monkeypatch, [], [], status="PASS", blocking=[])["second_digest"] == "old"


def test_declared_offline_csv_requires_exact_source_and_is_still_held(tmp_path,monkeypatch):
    import hashlib,json
    def put(b):
        key=hashlib.sha256(b).hexdigest()
        (tmp_path/key[:2]).mkdir(exist_ok=True)
        (tmp_path/key[:2]/key).write_bytes(b)
        return key
    raw=("pdb ID,score\n"+"".join(f"AF-A{i%85}-F1-x,1\n" for i in range(100))).encode()
    key=put(raw)
    monkeypatch.setattr(guard,"ARTIFACTS",tmp_path)
    monkeypatch.setattr(guard,"DECLARED_SOURCE",key)
    row=sample()
    h,e,b=row["handoff"],row["event"],row["batch"]
    h["manifest"]["sdf_sha256"]=put(b"test structure")
    h["manifest_sha256"]=put(json.dumps(h["manifest"],sort_keys=True,separators=(",",":")).encode())
    e["payload"].update(source_kind="USER_SUPPLIED",binding_status="USER_DECLARED_QUERY")
    meta=b["metadata"]
    meta.update(source_sha256=key,source_kind="USER_SUPPLIED",binding_status="USER_DECLARED_QUERY",provenance="REPLAYED",
                issues=["NO_PROVIDER_QUERY_ATTESTATION"],scientific_status="TARGET_HYPOTHESES_ONLY",row_count=100,
                records=[dict(source_ordinal=i+1,model_pocket_identifier=f"AF-A{i%85}-F1-x",score=1.0,
                    target_accession_hint=f"A{i%85}",accession_status="UNVERIFIED_HINT",source_rank=None) for i in range(100)])
    b["content_sha256"]=guard.digest([guard.digest(["handoff",key,None,"USER_SUPPLIED"]),"USER_DECLARED_QUERY"])
    assert guard.fixture_proof(row) is None
    assert guard.declared_proof(row)["state"]==h["state"]=="HOLD"
    for obj,k,v in [(row,"has_continuation",True),(meta,"issues",[]),(row,"has_result",True),(meta,"row_count",99),
                    (meta["records"][0],"score",2.0),(meta,"provider_attestation","VERIFIED"),(h,"version",3)]:
        old=obj[k];obj[k]=v
        assert guard.declared_proof(row) is None
        obj[k]=old
    (tmp_path/key[:2]/key).write_bytes(b"drift")
    assert guard.declared_proof(row) is None
