"""Seven-row archive install is transactional, scoped and idempotent on a synthetic PG database."""
from copy import deepcopy
import importlib.util
import json
from pathlib import Path
from uuid import uuid4

import pytest

from skill_agent_phase1_2.tests.test_m23_research_agent import cluster
from skill_agent_phase1_2.tests.test_unified_cny_ledger import isolated

_script=Path(__file__).resolve().parents[2]/"scripts/migrate-m23-provenance-and-runs.py"
_spec=importlib.util.spec_from_file_location("assign_freeze_seven",_script)
archive=importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(archive)


@pytest.fixture
def synthetic_index(tmp_path):
    records=[]
    for aid,(rid,rail,view,version,scope,_,badge) in archive.CASES.items():
        sample={"id":aid,"research_id":rid,"dataset_version":version,"status":"COMPLETE",
                "objective":"synthetic source verification","checkpoint":1,"updated_at":"2026-11-01T00:00:00+00:00"}
        receipt=archive.put(tmp_path,archive.encode(sample))
        item={"id":"fixture-1","label":"合成来源","object_kind":"raw","object_id":aid,"dataset_version":version,
              "source_scope":scope,"sha256":receipt,"content_type":"application/json",
              "href":f"/api/v1/researches/{rid}/cpu/assistant/runs/{aid}/sources/0/0"}
        if rid==archive.P and scope!="M23_BEFORE":
            left,right=str(uuid4()),str(uuid4())
            job=archive.B_JOB if "ISOLATED" in scope else archive.A_JOB
            raw={"research_id":rid,"threshold":4.0,"method":"HEAVY_ATOM_DISTANCE",
                 "left":{"pose_id":left},"right":{"pose_id":right}}
            psha=archive.put(tmp_path,archive.encode(raw))
            item.update(object_kind="contact_pair",sha256=psha,comparison={"pair_sha256":psha,"ticket":{
                "job_id":job,"threshold":4.0,"artifact_hash":psha,"left_pose_id":left,"right_pose_id":right}})
        records.append({"id":aid,"study_id":rid,"objective":sample["objective"],"status":"COMPLETE",
            "auth_mode":"archived-read-only","dataset_version":version,"provenance_source":scope,
            "provenance_badge":badge,"is_archived_m23":True,"allow_local_action":False,
            "side_effects_used":int(scope in {"M23_B2_ISOLATED","M23_PROJECT_RECOVERY_ISOLATED"}),
            "checkpoint":1,"legacy_kind":rail,"legacy_source_id":aid,"platform_preload_json":{},
            "model_selected_tools_json":[{"tool":"read"}],"actual_observations_json":[{"tool":"read","evidence":[item]}],
            "final_judgment_json":{"claims":[{"text":"合成来源","refs":["fixture-1"]}]},
            "action_audit_json":{"original_response_sha256":receipt},"evidence_json":[item],"updated_at":sample["updated_at"]})
    index={"schema":archive.INDEX,"records":records}
    raw=archive.encode(index)
    archive.write_once(tmp_path/"index.json",raw)
    archive.write_once(tmp_path/"index.sha256",archive.sha(raw).encode())
    return tmp_path,index


def test_archive_refuses_swapped_versions_same_looking_jobs_or_absent_bytes(synthetic_index):
    store,index=synthetic_index
    archive.validate(store,index)
    binding=next(row for row in index["records"] if row["provenance_source"]=="M23_B2_ISOLATED")
    swapped=deepcopy(index)
    forged=next(row for row in swapped["records"] if row["id"]==binding["id"])
    forged["actual_observations_json"][0]["evidence"][0]["comparison"]["ticket"]["job_id"]=archive.A_JOB
    with pytest.raises(ValueError,match="AUTHORITATIVE_JOB"):
        archive.validate(store,swapped)
    forged=deepcopy(index)
    forged["records"][0]["provenance_source"]="M23_AFTER"
    with pytest.raises(ValueError,match="SCOPE_MISMATCH"):
        archive.validate(store,forged)
    checksum=binding["evidence_json"][0]["sha256"]
    (store/"blobs"/checksum[:2]/checksum).unlink()
    with pytest.raises(FileNotFoundError):
        archive.validate(store,index)


def test_install_seven_once_and_reject_conflict_atomically(isolated,cluster,synthetic_index,monkeypatch,tmp_path):
    open_db,_=isolated
    store,index=synthetic_index
    env="ASSIGN_SYNTHETIC_ARCHIVE_TEST_TARGET"
    with open_db() as c:
        name=c.info.dbname
        monkeypatch.setenv(env,cluster[0]+name)
        c.execute("INSERT INTO researches VALUES (%s),(%s)",(archive.P,archive.R))
    first=tmp_path/"install-one.json"
    archive.install(store,name,env,first)
    assert all(x["status"]=="INSERTED" for x in json.loads(first.read_text("utf-8"))["records"])
    original=first.read_bytes()
    archive.install(store,name,env,first)
    assert first.read_bytes()==original
    again=tmp_path/"install-two.json"
    archive.install(store,name,env,again)
    assert all(x["status"]=="IDENTICAL" for x in json.loads(again.read_text("utf-8"))["records"])
    with open_db() as c:
        assert c.execute("SELECT count(*) AS n FROM assistant_run").fetchone()["n"]==7
        # Synthetic only: remove the first row and change a later row. The first insert must roll back.
        c.execute("DELETE FROM assistant_run WHERE id=%s",(index["records"][0]["id"],))
        c.execute("UPDATE assistant_run SET objective='collision' WHERE id=%s",(index["records"][1]["id"],))
    with pytest.raises(ValueError,match="EXISTING_RUN_DIFFERS"):
        archive.install(store,name,env,tmp_path/"failed.json")
    with open_db() as c:
        assert c.execute("SELECT count(*) AS n FROM assistant_run").fetchone()["n"]==6
    assert not (tmp_path/"failed.json").exists()


def test_archived_registration_health_requires_completed_and_linked_evidence():
    facts={"recoverable":False,"interrupted_registration":False,"completed_science_jobs":1,
           "registered_completed_jobs":1,"verified_artifact_count":1,
           "inflight_science_jobs":0,"unresolved_science_jobs":0}
    raw={"action":"inspect_progress","raw":{"status":"NORMAL_PROGRESS","facts":facts}}
    assert archive.registration_healthy(raw)
    for field in facts:
        case=deepcopy(raw)
        del case["raw"]["facts"][field]
        assert not archive.registration_healthy(case)
    case=deepcopy(raw)
    case["raw"]["facts"]["registered_completed_jobs"]=0
    assert not archive.registration_healthy(case)
