"""CNY limits and additive migration, exercised against a throwaway real PostgreSQL."""
import json
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import httpx
import psycopg
import pytest
from fastapi import HTTPException
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from skill_agent_phase1_2.backend import cny_ledger as costs, extension_migrations as extensions
from skill_agent_phase1_2.scientific.contracts import digest
from skill_agent_phase1_2.tests.test_m23_research_agent import cluster


def body(n=100, text="合成夹具"):
    return {"model":"deepseek-v4-pro","max_tokens":n,"messages":[{"role":"user","content":text}],"tools":[]}


def test_request_byte_bound_includes_multibyte_json_schema_and_protocol_margin():
    wire=body()
    bound=len(httpx.Request("POST","https://localhost/",json=wire).content)+256
    assert costs.wire_bounds(wire,"RESEARCH_ASSISTANT")[1:]==(bound,100,bound*9+2700)
    with pytest.raises(HTTPException,match="INPUT_BOUND_EXCEEDED"):
        costs.wire_bounds(body(text="测"*5500),"RESEARCH_ASSISTANT")
    for invalid in (2201,False,0):
        with pytest.raises(HTTPException,match="OUTPUT_BOUND_EXCEEDED"):
            costs.wire_bounds(body(invalid),"RESEARCH_ASSISTANT")
    assert costs.wire_bounds(body(4096),"SYNCRAFT_AI_EDIT")[2]==4096


@pytest.fixture
def isolated(cluster):
    # The DSN is minted by the test fixture; never borrow a running deployment.
    uri=cluster[0]
    dbname="ledger_test_"+uuid4().hex
    with psycopg.connect(uri+"postgres",autocommit=True) as conn:
        conn.execute(psycopg.sql.SQL("CREATE DATABASE {}").format(psycopg.sql.Identifier(dbname)))
        if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname='assign_unified_app'").fetchone():
            conn.execute("CREATE ROLE assign_unified_app")
    def db():
        return psycopg.connect(uri+dbname,row_factory=dict_row)
    study,gid=uuid4(),uuid4()
    with db() as conn:
        conn.execute("CREATE TABLE researches(id uuid PRIMARY KEY)")
        conn.execute("CREATE TABLE alembic_version(version_num text PRIMARY KEY)")
        conn.execute("INSERT INTO alembic_version VALUES('0034_research_management')")
        conn.execute("CREATE TABLE input_batches(id uuid PRIMARY KEY,research_id uuid,kind text,content_sha256 text,metadata jsonb,created_at timestamptz DEFAULT now())")
        conn.execute("GRANT SELECT ON alembic_version,input_batches,researches TO assign_unified_app")
        conn.execute("INSERT INTO researches VALUES(%s)",(study,))
        data={"response_model":"deepseek-flash","proposal_provenance":"REAL_COMPUTED","output_sha256":"2"*64,
              "usage":{"prompt_tokens":120,"completion_tokens":50,"total_tokens":170}}
        for kind,meta in [("CPU_AI_GENERATION",{"model":"deepseek-flash"}),("CPU_AI_DISPATCH",{"input_sha256":"1"*64}),
                          ("CPU_AI_RESPONSE",data),("CPU_AI_FINAL",{**data,"status":"COMPLETED"})]:
            conn.execute("INSERT INTO input_batches(id,research_id,kind,content_sha256,metadata) VALUES(%s,%s,%s,%s,%s)",
                (gid if kind=="CPU_AI_GENERATION" else uuid4(),study,kind,digest(str(gid)),Jsonb(meta)))
        result=extensions.verify_or_apply(conn)
        assert result["applied"]
    yield db,study


def call(conn,study,purpose="RESEARCH_ASSISTANT",run=None,step="1",wire=None):
    return costs.reserve(conn,purpose=purpose,study_id=study,run_or_generation_id=run or uuid4(),step_key=step,
                         body=wire or body())


def test_reopen_fingerprint_privileges_and_exact_historic_totals(isolated):
    db,study=isolated
    with db() as conn:
        conn.execute("SET LOCAL ROLE assign_unified_app")
        conn.execute("SET TRANSACTION READ ONLY")
        second=extensions.verify_or_apply(conn,verify_only=True)
        assert second["applied"] is False
        report=second["budget"]
        assert report["total_charged_or_reserved_micro_cny"]==1841022+120*9+50*27
        assert report["unsettled_micro_cny"]==287757
        assert report["assistant_settled_micro_cny"]==1553265
        assert report["remaining_micro_cny"]==100000000-report["total_charged_or_reserved_micro_cny"]
        assert conn.execute("SELECT count(*) AS n FROM cny_unknown_fence").fetchone()["n"]==3
    with db() as conn:
        conn.execute("ALTER TABLE assistant_run ADD COLUMN drift integer")
    with pytest.raises(RuntimeError,match="FINGERPRINT"):
        with db() as conn: extensions.verify_or_apply(conn)


def test_commit_before_send_dedup_settlement_and_unknown_seal(isolated):
    db,study=isolated
    with db() as conn:
        conn.execute("SET LOCAL ROLE assign_unified_app")
        before=costs.summary(conn)
        first=call(conn,study)
    with db() as conn:
        pending=costs.summary(conn)
        assert pending["unsettled_micro_cny"]>before["unsettled_micro_cny"]
    with pytest.raises(HTTPException,match="ALREADY_DISPATCHED"):
        with db() as conn: call(conn,study)
    with db() as conn:
        row=costs.settle(conn,first,model="DeepSeek-V4-Pro-0813",usage={"prompt_tokens":20,"completion_tokens":5,"total_tokens":25})
        assert row["state"]=="ACCOUNTED" and row["charged_micro_cny"]==315
        assert costs.settle(conn,first,reason="LATE_FAILURE")["state"]=="ACCOUNTED"
    with db() as conn: other=call(conn,study,purpose="SYNCRAFT_AI_EDIT")
    with db() as conn:
        row=costs.settle(conn,other,model="deepseek-v4-pro",usage={"prompt_tokens":1})
        assert row["state"]=="USAGE_UNKNOWN" and row["charged_micro_cny"]==row["reserved_micro_cny"]
    with pytest.raises(HTTPException,match="FENCED"):
        with db() as conn: call(conn,study,purpose="SYNCRAFT_AI_EDIT")
    with db() as conn:
        assert costs.summary(conn)["unsettled_micro_cny"]==287757+row["reserved_micro_cny"]


def test_concurrent_budget_and_per_run_hard_limits(isolated):
    db,study=isolated
    run=uuid4()
    for i in range(8):
        with db() as conn:
            invocation=call(conn,study,run=run,step=str(i),wire=body(text=str(i)))
            costs.settle(conn,invocation,model="deepseek-v4-pro",usage={"prompt_tokens":2,"completion_tokens":1,"total_tokens":3})
    with pytest.raises(HTTPException,match="RUN_CALL_LIMIT"):
        with db() as conn:call(conn,study,run=run,step="8",wire=body(text="8"))
    with db() as conn:
        room=costs.wire_bounds(body(text="0"),"RESEARCH_ASSISTANT")[3]
        # Synthetic already-accounted liability leaves exactly one dispatch room.
        delta=costs.summary(conn)["remaining_micro_cny"]-room
        conn.execute("UPDATE cny_provider_call SET charged_micro_cny=charged_micro_cny+%s WHERE run_or_generation_id=%s AND step_key='0'",
                     (delta,run))
    def compete(i):
        purpose="SYNCRAFT_AI_EDIT" if i else "RESEARCH_ASSISTANT"
        try:
            with db() as conn:call(conn,study,purpose=purpose,wire=body(text=str(i)))
            return "claimed"
        except HTTPException as exc: return exc.detail
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(compete,[0,1]))==["DEEPSEEK_CNY_CAP_EXCEEDED","claimed"]
    with db() as conn: assert costs.summary(conn)["remaining_micro_cny"]==0


def test_syncraft_shares_session_and_cny_budget_with_assistant(isolated,monkeypatch):
    from types import SimpleNamespace
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from skill_agent_phase1_2.backend import cpu_byok,cpu_syncraft_generation as syn
    from skill_agent_phase1_2.backend.security import COOKIE,Sessions
    from skill_agent_phase1_2.tests.test_cpu_byok import synthetic_response

    db,study=isolated
    with db() as conn:
        conn.execute("ALTER TABLE input_batches ADD COLUMN status text")
        conn.execute("CREATE TABLE idempotency_keys(key text,endpoint text,body_sha256 text,response jsonb,status_code integer,PRIMARY KEY(key,endpoint))")
    sessions=Sessions()
    sid,_=sessions.issue()
    vault=cpu_byok.SessionVault(sessions)
    api=FastAPI()
    api.include_router(cpu_byok.router(vault,SimpleNamespace(transaction=db)))
    api.include_router(syn.router(SimpleNamespace(transaction=db),vault))
    monkeypatch.setenv("ASSIGN_AGENT_AUTH_MODE","local-byok")
    identity="a"*64
    parent=dict(identity_hash=identity,smiles="CO",input_hash="b"*64)
    monkeypatch.setattr(syn.research,"current_candidate",lambda *args: parent)
    def chem(req):
        if req["op"]=="byok_edit":
            raise HTTPException(422,"SYNTHETIC_QC_STOP")
        assert req["op"]=="byok_parent"
        return dict(parent_identity_hash=identity,mapped_smiles="[CH3:1][OH:2]",allowed_map_ids=[2],anchors=[],map_sha256="c"*64)
    monkeypatch.setattr(syn.research,"chemistry",chem)
    native=syn.provider.generate_once
    sent=[]
    def offline(secret,wire,n):
        assert vault.status(sid)["configured"]
        with db() as conn:
            row=conn.execute("SELECT state,input_bound_bytes FROM cny_provider_call WHERE model_id=%s AND state='DISPATCHED'",
                             (wire['model'],)).fetchone()
            assert row["state"]=="DISPATCHED"
            assert row["input_bound_bytes"]==costs.wire_bounds(wire,"SYNCRAFT_AI_EDIT")[1]
        sent.append(True)
        return native(secret,wire,n,transport=httpx.MockTransport(synthetic_response))
    monkeypatch.setattr(syn.provider,"generate_once",offline)
    path=f"/api/v1/researches/{study}/cpu/syncraft/generations"
    requested={"identity_hash":identity,"version_id":str(uuid4()),"objective":"synthetic acceptance"}
    token="sk-"+"local-fixture-only"
    with db() as conn: previous=costs.summary(conn)
    with TestClient(api) as client:
        client.cookies.set(COOKIE,sid)
        assert client.post("/api/v1/providers/deepseek/configure",json={"key":token}).json()["configured"]
        headers={"Idempotency-Key":uuid4().hex}
        reply=client.post(path,json=requested,headers=headers)
        assert reply.status_code==200 and reply.json()["status"]=="COMPLETED"
        duplicate=client.post(path,json=requested,headers=headers)
        assert duplicate.json()["id"]==reply.json()["id"] and len(sent)==1
        stored=client.get("/api/v1/providers/deepseek/status").json()
        assert stored["configured"] and stored["cny_budget"]["remaining_micro_cny"]==previous["remaining_micro_cny"]-(13*9+8*27)
        assert client.post("/api/v1/providers/deepseek/clear",json={}).json()["configured"] is False
    with db() as conn:
        now=costs.summary(conn)
        expected=13*9+8*27
        assert previous["remaining_micro_cny"]-now["remaining_micro_cny"]==expected
        assert now["syncraft_settled_micro_cny"]-previous["syncraft_settled_micro_cny"]==expected
        assert now["assistant_settled_micro_cny"]==previous["assistant_settled_micro_cny"]


def test_syncraft_real_exited_owner_seals_without_resending(isolated):
    import os
    import subprocess
    import sys
    from types import SimpleNamespace
    from skill_agent_phase1_2.backend import cpu_syncraft_generation as syn
    from skill_agent_phase1_2.runtime_windows import process_identity
    if os.name!="nt":
        pytest.skip("Deployment records native Windows process creation times")
    open_db,study=isolated
    db=SimpleNamespace(transaction=open_db)
    child=subprocess.Popen([sys.executable,"-B","-c","import sys;sys.stdin.buffer.read(1)"],
        stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW)
    gid=uuid4()
    wire=body(text="合成的已派发步骤")
    try:
        owner=process_identity(child.pid)
        assert owner and not syn.owner_provably_exited(owner)
        with open_db() as conn:
            key=costs.reserve(conn,purpose="SYNCRAFT_AI_EDIT",study_id=study,
                run_or_generation_id=gid,step_key="generate",body=wire)
            conn.execute("INSERT INTO input_batches(id,research_id,kind,content_sha256,metadata) VALUES(%s,%s,%s,%s,%s)",
                (uuid4(),study,syn.CLAIM,digest(str(gid)),Jsonb({"dispatch_owner":owner})))
        assert syn.reconcile_orphaned_dispatches(db)==0
    finally:
        child.communicate(b"x",timeout=10)
    assert child.returncode==0 and syn.owner_provably_exited(owner)
    assert not syn.owner_provably_exited(None)
    assert syn.reconcile_orphaned_dispatches(db)==1 and syn.reconcile_orphaned_dispatches(db)==0
    with open_db() as conn:
        row=conn.execute("SELECT state,reserved_micro_cny,charged_micro_cny FROM cny_provider_call WHERE id=%s",(key,)).fetchone()
        assert row["state"]=="UNKNOWN" and row["charged_micro_cny"]==row["reserved_micro_cny"]>0
        assert conn.execute("SELECT reason FROM cny_unknown_fence WHERE invocation_id=%s",(key,)).fetchone()["reason"]=="SYNCRAFT_OWNER_EXITED_AFTER_DISPATCH"
        with pytest.raises(HTTPException,match="FENCED"):
            costs.reserve(conn,purpose="SYNCRAFT_AI_EDIT",study_id=study,run_or_generation_id=uuid4(),
                          step_key="generate",body=wire)
