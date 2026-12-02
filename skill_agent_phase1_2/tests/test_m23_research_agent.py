"""Synthetic tests. The optional PG suite starts its own empty loopback-only cluster."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime,timezone,timedelta
import hashlib
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import threading
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from fastapi import HTTPException

from skill_agent_phase1_2.backend import m23_agent_evidence as evidence
from skill_agent_phase1_2.backend import m23_agent_policy as pol
from skill_agent_phase1_2.backend import m23_research_agent as core
from skill_agent_phase1_2.backend.db import Database

A="10000000-0000-4000-8000-000000000001"
B="10000000-0000-4000-8000-000000000002"
DOC="本研究证据有哪些，尚缺什么？"
REF={"run_id":str(uuid4()),"pose_id":str(uuid4()),"reference_pose_id":str(uuid4())}
CRED=pol.official.CREDENTIAL_REFERENCE


def config_at(tmp,monkeypatch,port=39882,dsn=None):
    now=datetime.now(timezone.utc)
    quote={"status":"VERIFIED","source_url":"https://api-docs.deepseek.com/zh-cn/quick_start/pricing/",
           "model":pol.official.MODEL_ID,"currency":"CNY","max_input_per_million":9,"max_output_per_million":27,
           "verified_at":now.isoformat()}
    qp=tmp/"quote.json";qp.write_bytes(json.dumps(quote).encode())
    settings=SimpleNamespace(dsn=dsn or f"postgresql://localhost:{port}/before_data",api_host="127.0.0.1:39881",
                             origin="http://127.0.0.1:39880",instance_mode="local-review")
    scope={"version":"assign.m23.readonly-grant.v1","campaign":pol.CAMPAIGN,
           "release_sha":"a"*40,"approved_at":(now-timedelta(minutes=1)).isoformat(),
           "expires_at":(now+timedelta(hours=3)).isoformat(),"price_verified_at":quote["verified_at"],
           "price_evidence_sha256":hashlib.sha256(qp.read_bytes()).hexdigest(),
           "objectives_sha256":[hashlib.sha256(DOC.encode()).hexdigest()],
           "bindings":{B:REF},"cases":[{"view":"before","research_id":s} for s in [A,B]]+[{"view":"after","research_id":B}],
           "views":{v:{"pg_port":port,"origin":settings.origin,"api_host":settings.api_host,"database":v+"_data"} for v in ("before","after")},
           "currency":"CNY","credential_reference":CRED,"provider":"DeepSeek Official API",
           "model":pol.official.MODEL_ID,"endpoint":pol.official.ENDPOINT,"input_microyuan_per_token":9,
           "output_microyuan_per_token":27,"allowed_fields":sorted(pol.FIELDS)}
    gp=tmp/"grant.json"
    def pin():
        gp.write_bytes(json.dumps(scope).encode())
        monkeypatch.setenv("ASSIGN_M23_AGENT_GRANT_SHA256",hashlib.sha256(gp.read_bytes()).hexdigest())
    pin()
    for k,v in {"ASSIGN_M23_AGENT_GRANT_FILE":str(gp),"ASSIGN_M23_AGENT_PRICE_EVIDENCE_FILE":str(qp),
                "ASSIGN_RELEASE_SHA":scope["release_sha"],"ASSIGN_M23_AGENT_VIEW":"before"}.items():
        monkeypatch.setenv(k,v)
    return settings,scope,pin


def test_scope_port_research_expiry_and_price(tmp_path,monkeypatch):
    cfg,scope,pin=config_at(tmp_path,monkeypatch)
    assert pol.grant(cfg,A)[1]=="before"
    with pytest.raises(HTTPException):pol.grant(cfg,uuid4())
    scope["views"]["after"]["pg_port"]+=1;pin()
    with pytest.raises(HTTPException,match="SHARED_AUDIT"):pol.grant(cfg,A)
    scope["views"]["after"]["pg_port"]-=1;scope["price_evidence_sha256"]="0"*64;pin()
    with pytest.raises(HTTPException,match="PRICE_PIN"):pol.grant(cfg,B)
    scope["price_evidence_sha256"]=hashlib.sha256((tmp_path/"quote.json").read_bytes()).hexdigest()
    scope["expires_at"]=scope["approved_at"];pin()
    with pytest.raises(HTTPException):pol.grant(cfg,A)


def test_action_validation_and_minimal_outbound_projection():
    state={"objective":DOC,"inventory":{"known_seeds":1,"runs":1},"receipts":[{"tool":"inventory"}],
           "evidence":[{"id":"e1","text":"证据有限","href":"LOCAL_ONLY_URL","source_sha256":"PRIVATE_HASH"}],"call_count":1}
    wire=json.dumps(pol.request_body(state),ensure_ascii=False)
    assert "PRIVATE_HASH" not in wire and "LOCAL_ONLY_URL" not in wire and "seed_comparison" not in pol.offered(state)
    for obj in ({"action":"TOOL","summary":"x","tool":"shell","arguments":{}},
                {"action":"TOOL","summary":"x","tool":"pair_evidence","arguments":{"study":B}},
                {"action":"COMPLETE","summary":"x","evidence_ids":["other"]}):
        with pytest.raises(HTTPException):pol.decision(obj,state)
    assert pol.decision({"action":"COMPLETE","summary":"说明证据","evidence_ids":["e1"]},state)[1]==["e1"]
    state["inventory"]["known_seeds"]=3;assert "seed_comparison" in pol.offered(state)
    state["objective"]="有"*2600
    with pytest.raises(HTTPException,match="INPUT_BOUND"):pol.request_body(state)


def test_coverage_reports_three_uncomputed_thresholds(monkeypatch):
    nid,aid,run=REF["pose_id"],REF["reference_pose_id"],REF["run_id"]
    batches={"runs":[{"id":run,"adapter":"BOLTZ_NATIVE_V1","poses":[{"pose_id":nid}]}],
             "pairs":[{"id":str(uuid4()),"left_pose":nid,"right_pose":aid,"artifact_hash":"1"*64,"method":"HEAVY_ATOM_DISTANCE","threshold":4.0}],
             "results":[],"frames":[{"coordinates":{nid:"1",str(uuid4()):"2"},"anchor_id":str(uuid4())}]}
    monkeypatch.setattr(evidence,"rows",lambda c,r,k:(batches[k],False))
    monkeypatch.setattr(evidence,"get_blob",lambda h:json.dumps({"research_id":B,"jaccard":0.0,"intersection_size":0,
        "union_size":20,"common_coverage":[1,2]}).encode())
    facts,_=evidence.pair_facts(SimpleNamespace(execute=lambda *x:SimpleNamespace(fetchall=lambda:[])),B,REF)
    txt=" ".join(x["text"] for x in facts)
    assert "3.5, 4.5, 5" in txt and "Jaccard 0.0000" in txt and "GLOBAL 结果尚未登记" in txt


@pytest.fixture(scope="module")
def cluster(tmp_path_factory):
    binary=os.environ.get("ASSIGN_M23_TEST_PG_BIN")
    if not binary:pytest.skip("Enable with the path to an already installed PostgreSQL bin directory")
    root=tmp_path_factory.mktemp("m23_owned_pg")
    port=39882
    with socket.socket() as sock:sock.bind(("127.0.0.1",port))
    password=secrets.token_hex(24)
    def invoke(name,*args,input=None):
        path=root/"pg-tools.log"
        with path.open("ab",buffering=0) as log:
            res=subprocess.run([str(Path(binary)/(name+".exe" if os.name=="nt" else name)),*map(str,args)],
                stdin=subprocess.DEVNULL,stdout=log,stderr=log,timeout=80,
                creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        if res.returncode:
            raise RuntimeError(name+": "+path.read_bytes()[-500:].decode("utf-8","replace").replace(password,"[redacted]"))
    # This throwaway synthetic role has no access to any ASSIGN deployment.
    pwfile=root/"bootstrap-password"
    try:
        with pwfile.open("x",encoding="ascii") as stream:stream.write(password)
        invoke("initdb","-D",root/"data","-U","m23_test","-A","scram-sha-256","--pwfile="+str(pwfile),"--no-locale","-E","UTF8")
    finally:pwfile.unlink(missing_ok=True)
    invoke("pg_ctl","-D",root/"data","-w","-l",root/"server.log","-o",f"-h 127.0.0.1 -p {port} -c shared_buffers=16MB","start")
    stem=f"postgresql://m23_test:{password}@127.0.0.1:{port}/"
    try:
        with psycopg.connect(stem+"postgres",autocommit=True) as c:
            for db in ("before_data","after_data",pol.AUDIT_DATABASE):
                c.execute(psycopg.sql.SQL("CREATE DATABASE {}").format(psycopg.sql.Identifier(db)))
        yield stem,port
    finally:invoke("pg_ctl","-D",root/"data","-m","fast","-w","stop")


def test_real_pg_atomic_budget_recovery_revocation_and_scope(tmp_path,monkeypatch,cluster):
    stem,port=cluster
    cfg,scope,pin=config_at(tmp_path,monkeypatch,port,stem+"before_data")
    db=Database(cfg);core.install_schema(cfg)
    def observe(db,rid,tool,focus=None):
        if tool=="inventory":return "TEST",{"known_seeds":1,"runs":1}
        return [evidence.fact("测试","合成来源",evidence.href(rid,"overview"),[rid,tool])],False
    monkeypatch.setattr(evidence,"read_tool",observe)
    monkeypatch.setattr(pol,"provider_probe",lambda *a:{"model":"TEST_DOUBLE"})
    calls=[]
    def answer(resolve,body,invocation):
        calls.append(invocation)
        if len(calls)==1:o={"action":"TOOL","tool":"run_sources","arguments":{},"summary":"先查来源"}
        else:
            import json as J
            observations=J.loads(body["messages"][1]["content"])["observations"]
            o={"action":"COMPLETE","summary":"证据已登记","evidence_ids":[observations[0]["id"]]}
        return {"model":pol.official.MODEL_ID,"usage":{"prompt_tokens":50,"completion_tokens":13,"total_tokens":63},
                "choices":[{"finish_reason":"stop","message":{"content":json.dumps(o)}}]}
    monkeypatch.setattr(pol,"call_provider",answer)
    fake=SimpleNamespace(cookies={})
    run=core.create(db,A,DOC,"create-0001")
    assert core.create(db,A,DOC,"create-0002")["id"]==run["id"]
    state=core.step(db,None,fake,A,run["id"],"step-test1")
    assert len(calls)==1 and state["status"]=="READY" and "sources/" in state["evidence"][0]["href"]
    reference=next(r.endpoint for r in core.router(db,None).routes if r.name=="reference")
    ref=state["evidence"][0]["id"]
    assert reference(A,run["id"],ref).status_code==303
    with pytest.raises(HTTPException,match="RUN_NOT_FOUND"):reference(B,run["id"],ref)
    with pytest.raises(HTTPException,match="SOURCE_NOT_FOUND"):reference(A,run["id"],"unknown")
    assert core.step(db,None,fake,A,run["id"],"step-test1")["checkpoint"]==state["checkpoint"] and len(calls)==1
    with pytest.raises(HTTPException,match="RUN_NOT_FOUND"):core.step(db,None,fake,B,run["id"],"cross-test")
    restored=Database(cfg)
    assert core.control(restored,A,run["id"],"pause","pause001")["status"]=="PAUSED"
    assert core.control(restored,A,run["id"],"resume","resume01")["status"]=="READY"
    assert core.step(restored,None,fake,A,run["id"],"step-test2")["status"]=="COMPLETE"
    assert core.control(db,A,run["id"],"revoke","revoke-finished1")["status"]=="REVOKED"
    with pytest.raises(HTTPException,match="RUN_REVOKED"):reference(A,run["id"],ref)
    b=core.create(db,B,DOC,"create-other")
    started=threading.Event();finish=threading.Event()
    def delayed(*args):
        started.set();assert finish.wait(8)
        return {"model":pol.official.MODEL_ID,"usage":{"prompt_tokens":80,"completion_tokens":20,"total_tokens":100}}
    monkeypatch.setattr(pol,"call_provider",delayed)
    with ThreadPoolExecutor(1) as pool:
        fut=pool.submit(core.step,db,None,fake,B,b["id"],"step-late1")
        assert started.wait(8)
        with pytest.raises(HTTPException,match="AGENT_NOT_READY"):
            core.step(db,None,fake,B,b["id"],"no-second-dispatch")
        assert core.control(db,B,b["id"],"revoke","revoke01")["status"]=="REVOKED"
        finish.set();assert fut.result(timeout=8)["status"]=="REVOKED"
    monkeypatch.setenv("ASSIGN_M23_AGENT_VIEW","after");cfg.dsn=stem+"after_data"
    final=core.create(db,B,DOC,"create-after")
    def lost(*args):raise TimeoutError("synthetic")
    monkeypatch.setattr(pol,"call_provider",lost)
    unknown=core.step(db,None,fake,B,final["id"],"unknown-01")
    assert unknown["status"]=="RECONCILE"
    unknown_call,=unknown["invocations"]
    assert unknown_call["state"]=="UNKNOWN" and unknown_call["usage"] is None
    assert unknown_call["unsettled_reserved_tokens"]==pol.TOKEN_RESERVE
    assert unknown_call["unsettled_reserved_micro_CNY"]==pol.MICRO_YUAN_RESERVE
    with pytest.raises(HTTPException):core.step(db,None,fake,B,final["id"],"unknown-02")
    with core.audit(cfg,False) as c:
        assert c.execute("select count(*) n from m23_agent_run").fetchone()["n"]==3
        assert c.execute("select count(*) n from m23_agent_invocation").fetchone()["n"]==4
        assert c.execute("select count(*) n from m23_agent_invocation where state='UNKNOWN'").fetchone()["n"]==1
        assert c.execute("select count(*) n from m23_agent_event where action='LATE_RESPONSE_DISCARDED'").fetchone()["n"]==1


def test_expiry_between_intent_and_dispatch(tmp_path,monkeypatch,cluster):
    stem,port=cluster
    # New view of the same schema type in an independent synthetic audit database.
    audit_name="m23_synthetic_expiry_audit"
    with psycopg.connect(stem+"postgres",autocommit=True) as c:
        c.execute(psycopg.sql.SQL("CREATE DATABASE {}").format(psycopg.sql.Identifier(audit_name)))
    monkeypatch.setattr(pol,"AUDIT_DATABASE",audit_name)
    settings,_,_=config_at(tmp_path,monkeypatch,port,stem+"before_data")
    db=Database(settings)
    core.install_schema(settings)
    monkeypatch.setattr(evidence,"read_tool",lambda *a:("TEST",{"runs":1,"known_seeds":1}))
    item=core.create(db,A,DOC,"expiry-create")
    original=pol.grant
    stages=[]
    def expires(*args,**kw):
        stages.append("check")
        if len(stages)==2:raise HTTPException(403,"AGENT_GRANT_EXPIRED")
        return original(*args,**kw)
    monkeypatch.setattr(pol,"grant",expires)
    monkeypatch.setattr(pol,"provider_probe",lambda *a:{"model":"TEST_DOUBLE"})
    monkeypatch.setattr(pol,"call_provider",lambda *a:pytest.fail("Expired intent reached the provider"))
    state=core.step(db,None,SimpleNamespace(cookies={}),A,item["id"],"expiry-step")
    assert state["status"]=="REVOKED"
    with core.audit(settings,False) as c:
        row=c.execute("SELECT state,reserve_micro_cny,reserve_tokens FROM m23_agent_invocation").fetchone()
    assert row=={"state":"CANCELLED_BEFORE_SEND","reserve_micro_cny":0,"reserve_tokens":0}


@pytest.mark.parametrize(("value","category"),[
    (["hidden"], "OBJECT_REQUIRED"),
    ({"action":"never-expose-value"}, "UNSUPPORTED_ACTION"),
    ({"action":"TOOL","secret-field":123}, "UNEXPECTED_FIELDS"),
    ({"action":"TOOL","summary":"x"}, "MISSING_FIELDS"),
    ({"action":"TOOL","tool":"run_sources","arguments":{},"summary":"x"*601}, "INVALID_SUMMARY"),
    ({"action":"TOOL","tool":"run_sources","arguments":"hidden","summary":"x"}, "INVALID_TOOL_FIELD_TYPES"),
    ({"action":"COMPLETE","summary":"x","evidence_ids":["foreign"]}, "INVALID_EVIDENCE_REFERENCES"),
])
def test_rejected_decision_shape_never_discloses_values(value,category):
    state={"evidence":[],"receipts":[],"inventory":{"runs":1,"known_seeds":1}}
    with pytest.raises(HTTPException) as caught:pol.decision(value,state)
    assert pol.decision_issue(value,caught.value.detail)=={
        "shape":"array" if isinstance(value,list) else "object", "category":category}


def test_rejected_invocation_accounting_survives_reopen_with_strict_scope(tmp_path,monkeypatch,cluster):
    stem,port=cluster
    name="m23_synthetic_invalid_decision"
    with psycopg.connect(stem+"postgres",autocommit=True) as c:
        c.execute(psycopg.sql.SQL("CREATE DATABASE {}").format(psycopg.sql.Identifier(name)))
    monkeypatch.setattr(pol,"AUDIT_DATABASE",name)
    cfg,_,_=config_at(tmp_path,monkeypatch,port,stem+"before_data")
    db=Database(cfg)
    core.install_schema(cfg)
    monkeypatch.setattr(evidence,"read_tool",lambda *args:("TEST",{"runs":1,"known_seeds":1}))
    monkeypatch.setattr(pol,"provider_probe",lambda *_:{"model":"TEST_DOUBLE"})
    sample={"model":pol.official.MODEL_ID,"usage":{"prompt_tokens":50,"completion_tokens":13,"total_tokens":63},
            "choices":[{"finish_reason":"stop","message":{"content":json.dumps(
                {"action":"TOOL","summary":"private synthetic text","private-unexpected-key":True})}}]}
    calls=[]
    def fixture_call(*args):
        calls.append(1)
        return sample
    monkeypatch.setattr(pol,"call_provider",fixture_call)
    initial=core.create(db,A,DOC,"test-create-001")
    assert initial["invocations"]==[] and initial["decision_issue"] is None
    state=core.step(db,None,SimpleNamespace(cookies={}),A,initial["id"],"test-step-001")
    assert state["status"]=="BLOCKED" and state["reason"]=="AGENT_DECISION_INVALID" and state["decisions"]==[]
    assert state["decision_issue"]=={"shape":"object","category":"UNEXPECTED_FIELDS"}
    get=next(r.endpoint for r in core.router(db,None).routes if r.name=="get")
    reopened=get(A,state["id"])
    call,=reopened["invocations"]
    assert call["ordinal"]==1 and call["state"]=="ACCOUNTED" and len(call["response_sha256"])==64
    assert call["usage"]=={"input_tokens":50,"output_tokens":13,"conservative_cost_micro_CNY":801}
    assert call["unsettled_reserved_tokens"]==0 and call["unsettled_reserved_micro_CNY"]==0
    assert reopened["checkpoint"]==3 and reopened["invocations"]==state["invocations"]
    with pytest.raises(HTTPException,match="RUN_NOT_FOUND"):get(B,state["id"])
    with core.audit(cfg,False) as c:
        record=c.execute("select record from m23_agent_event where run_id=%s and action='VERIFY'",(state["id"],)).fetchone()["record"]
    assert record["decision_issue"]==state["decision_issue"] and record["usage"]==call["usage"]
    assert "private" not in json.dumps([record,state],ensure_ascii=False)
    # A pre-upgrade BLOCKED row has no shape information, but the original invocation already has its usage.
    with core.audit(cfg) as c:
        c.execute("update m23_agent_run set state=state-'decision_issue' where id=%s",(state["id"],))
    legacy=get(A,state["id"])
    assert legacy["decision_issue"] is None and legacy["invocations"]==state["invocations"]
    assert len(calls)==1

def test_offered_decisions_follow_available_evidence_and_remaining_steps():
    known={"id":"synthetic-source-5","text":"合成证据"}
    state={"objective":DOC,"inventory":{"runs":1,"known_seeds":1},"receipts":[{"tool":"inventory"}],
           "evidence":[],"call_count":0}
    def prompt():
        body=pol.request_body(state)
        return body["messages"][0]["content"],json.loads(body["messages"][1]["content"])
    sys,data=prompt()
    assert data["allowed_actions"]==["TOOL","REVIEW"] and data["decisions_remaining"]==3
    assert "COMPLETE" not in sys and "evidence_ids" not in sys
    assert data["allowed_tools"] and "seed_comparison" not in data["allowed_tools"]
    assert "REVIEW" in sys and "REVIEW" in data["allowed_actions"]
    state["evidence"]=[known];state["call_count"]=1
    sys,data=prompt()
    assert data["allowed_actions"]==["TOOL","COMPLETE","REVIEW"]
    assert data["observations"]==[{"id":known["id"],"finding":known["text"]}]
    state["call_count"]=2
    sys,data=prompt()
    assert data["allowed_actions"]==["COMPLETE","REVIEW"] and data["allowed_tools"]=={} and "TOOL:" not in sys
    with pytest.raises(HTTPException,match="AGENT_FINAL_DECISION_REQUIRED"):
        pol.decision({"action":"TOOL","tool":"run_sources","arguments":{},"summary":"x"},state,remaining=1)
    state["evidence"]=[]
    sys,data=prompt()
    assert data["allowed_actions"]==["REVIEW"] and "COMPLETE" not in sys and "TOOL:" not in sys
    review={"action":"REVIEW","summary":"目前无可引用的正式结果。"}
    assert pol.decision(review,state,remaining=1)[0]==review
    with pytest.raises(HTTPException,match="AGENT_CITATION_INVALID"):
        pol.decision({**review,"evidence_ids":[]},state,remaining=1)


def test_json_transport_and_actual_research_step_path(tmp_path,monkeypatch,cluster):
    import httpx
    stem,port=cluster
    name="m23_http_transport_shape"
    with psycopg.connect(stem+"postgres",autocommit=True) as c:
        c.execute(psycopg.sql.SQL("CREATE DATABASE {}").format(psycopg.sql.Identifier(name)))
    monkeypatch.setattr(pol,"AUDIT_DATABASE",name)
    cfg,_,_=config_at(tmp_path,monkeypatch,port,stem+"before_data")
    db=Database(cfg);core.install_schema(cfg)
    def facts(db,rid,tool,focus=None):
        if tool=="inventory":return "EXAMPLE",{"runs":1,"known_seeds":1}
        return [evidence.fact("示例","合成证据可回查",evidence.href(rid,"overview"),[tool,str(rid)])],False
    monkeypatch.setattr(evidence,"read_tool",facts)
    monkeypatch.setattr(core,"resolver",lambda *_:lambda _ref:"SYNTHETIC_TRANSPORT_ONLY")
    monkeypatch.setattr(pol,"provider_probe",lambda *_:{"model":"TEST_DOUBLE"})
    original_client=httpx.Client
    received=[]
    def reply(req):
        assert req.method=="POST" and str(req.url)==pol.official.ENDPOINT
        req_body=json.loads(req.content);data=json.loads(req_body["messages"][1]["content"])
        received.append(data)
        if len(received)==1:
            assert data["allowed_actions"]==["TOOL","REVIEW"]
            decision={"action":"TOOL","summary":"先核对来源。","tool":"run_sources","arguments":{}}
        elif len(received)==2:
            assert "COMPLETE" in data["allowed_actions"] and len(data["observations"])==1
            decision={"action":"COMPLETE","summary":"引用已核对来源。","evidence_ids":[data["observations"][0]["id"]]}
        else:
            # Repeat the historical error class with a known synthetic cause.
            assert "COMPLETE" not in data["allowed_actions"]
            decision={"action":"COMPLETE","summary":"过早结束。","evidence_ids":["made-up-id"]}
        return httpx.Response(200,json={"model":pol.official.MODEL_ID,"usage":{"prompt_tokens":50,
            "completion_tokens":13,"total_tokens":63},"choices":[{"finish_reason":"stop","message":{
                "role":"assistant","content":json.dumps(decision,ensure_ascii=False)}}]})
    mocked=httpx.MockTransport(reply)
    monkeypatch.setattr(httpx,"Client",lambda **kwargs:original_client(transport=mocked,**kwargs))
    a=core.create(db,A,DOC,"create-wire-a")
    req=SimpleNamespace(cookies={})
    first=core.step(db,None,req,A,a["id"],"wire-first-a")
    assert first["status"]=="READY" and first["receipts"][-1]["tool"]=="run_sources"
    final=core.step(db,None,req,A,a["id"],"wire-finish-a")
    assert final["status"]=="COMPLETE" and final["claims"][0]["evidence_ids"]==[first["evidence"][0]["id"]]
    b=core.create(db,B,DOC,"create-wire-b")
    premature=core.step(db,None,req,B,b["id"],"wire-first-b")
    assert premature["reason"]=="AGENT_CITATION_INVALID" and premature["checkpoint"]==3
    assert premature["decisions"]==[] and len(premature["receipts"])==1 and len(received)==3
