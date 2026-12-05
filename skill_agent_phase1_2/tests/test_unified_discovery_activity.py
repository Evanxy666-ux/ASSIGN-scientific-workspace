"""Reconcile discovery state using actual lock/artefact evidence on synthetic records."""
import json
from uuid import uuid4

import pytest

from skill_agent_phase1_2.backend import cpu_storage,discovery_activity as activity
from skill_agent_phase1_2.scientific.public_evidence_transport import try_lock


@pytest.fixture
def scoped(tmp_path,monkeypatch):
    monkeypatch.setattr(activity,"PLATFORM_ROOT",tmp_path)
    monkeypatch.setattr(cpu_storage,"PLATFORM_ROOT",tmp_path)
    (tmp_path/"m18-public-cache").mkdir()
    return tmp_path,str(uuid4()),str(uuid4())


def test_live_and_released_job_lock_render_different_status_without_writes(scoped):
    root,rid,jid=scoped
    path=root/"m18-public-cache"/(jid+".lock")
    stage={"status":"RUNNING","stage":"checking"}
    assert activity.resolve_discovery_job_status(rid,jid,stage,None)["status"]=="LEASE_EXPIRED_NEEDS_REVIEW"
    assert not path.exists()
    with try_lock(path) as worker:
        assert worker
        assert activity.resolve_discovery_job_status(rid,jid,stage,None)["status"]=="RUNNING"
    before=path.stat().st_mtime_ns,path.read_bytes()
    assert activity.resolve_discovery_job_status(rid,jid,stage,None)["status"]=="LEASE_EXPIRED_NEEDS_REVIEW"
    assert before==(path.stat().st_mtime_ns,path.read_bytes())


def test_only_matching_signed_artifact_and_final_can_confirm_registration(scoped):
    root,rid,jid=scoped
    doc={"job_id":jid,"research_id":rid,"papers":[{"id":"fixture"}],"references":[]}
    raw=json.dumps(doc).encode("utf-8")
    sha=cpu_storage.put_blob(raw)
    evidence={"artifact_hash":sha}
    receipt={"status":"COMPLETED","stage":"registered","detail":{"papers":1,"references":0}}
    checked=activity.resolve_discovery_job_status(rid,jid,receipt,evidence)
    assert checked=={"status":"COMPLETED","papers":1,"references":0,"artifact_sha256":sha}
    for different in ((str(uuid4()),jid,receipt,evidence),(rid,str(uuid4()),receipt,evidence),
                      (rid,jid,dict(receipt,stage="downloading"),evidence),
                      (rid,jid,dict(receipt,detail={"papers":0,"references":0}),evidence),
                      (rid,jid,receipt,{}),(rid,jid,receipt,None)):
        assert activity.resolve_discovery_job_status(*different)["status"]=="LEASE_EXPIRED_NEEDS_REVIEW"
    cpu_storage.blob_path(sha).write_bytes(b"deliberately damaged isolated fixture")
    assert activity.resolve_discovery_job_status(rid,jid,receipt,evidence)["status"]=="LEASE_EXPIRED_NEEDS_REVIEW"


def test_database_query_joins_only_current_study_and_leaves_events_immutable(scoped,isolated):
    _,_,jid=scoped
    db,study=isolated
    other=uuid4()
    index={"job_id":jid,"status":"COMPLETED","stage":"registered","detail":{"papers":0,"references":0}}
    sha=cpu_storage.put_blob(json.dumps({"job_id":jid,"research_id":str(study),"papers":[],"references":[]}).encode())
    with db() as conn:
        from psycopg.types.json import Jsonb
        conn.execute("INSERT INTO researches VALUES(%s)",(other,))
        def add(rid,id_,kind,meta):
            conn.execute("INSERT INTO input_batches(id,research_id,kind,content_sha256,metadata,created_at) VALUES(%s,%s,%s,%s,%s,clock_timestamp())",
                         (id_,rid,kind,cpu_storage.sha(json.dumps(meta).encode()),Jsonb(meta)))
        add(study,jid,"CPU_DISCOVERY_JOB",{})
        add(study,uuid4(),"CPU_DISCOVERY_STAGE",{"job_id":jid,"status":"RUNNING"})
        add(study,uuid4(),"CPU_DISCOVERY_STAGE",index)
        add(study,uuid4(),"CPU_DISCOVERY_EVIDENCE",{"job_id":jid,"artifact_hash":sha})
        add(other,uuid4(),"CPU_DISCOVERY_JOB",{})
        add(other,uuid4(),"CPU_DISCOVERY_STAGE",{"job_id":jid,"status":"FAILED"})
    with db() as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        before=conn.execute("SELECT id,content_sha256,metadata FROM input_batches ORDER BY id").fetchall()
        got=activity.discovery_jobs(conn,study)
        assert len(got)==1 and got[0]["id"]==jid and got[0]["status"]=="COMPLETED"
        assert all(row["id"]!=jid for row in activity.discovery_jobs(conn,other))
        assert conn.execute("SELECT id,content_sha256,metadata FROM input_batches ORDER BY id").fetchall()==before


from skill_agent_phase1_2.tests.test_m23_research_agent import cluster
from skill_agent_phase1_2.tests.test_unified_cny_ledger import isolated
