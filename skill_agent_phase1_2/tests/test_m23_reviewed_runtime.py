"""Persistence and concurrency checks against a disposable PostgreSQL and fake transport."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from skill_agent_phase1_2.backend import m23_reviewed_runtime as service
from skill_agent_phase1_2.backend import m23_reviewed_routes as routes
from skill_agent_phase1_2.backend.m23_reviewed_receipt import response_receipt
from skill_agent_phase1_2.backend.m23_research_agent import install_schema, audit
from skill_agent_phase1_2.tests.test_m23_research_agent import cluster, config_at


def response(content, finish="stop", usage=True):
    value = {"id":"test-reply-id", "model":service.policy.official.MODEL_ID,
             "choices":[{"finish_reason":finish,"message":{"content":content,"reasoning_content":"omit me"}}]}
    if usage:
        value["usage"]={"prompt_tokens":15,"completion_tokens":5,"total_tokens":20}
    return value


@pytest.mark.parametrize("content,finish,issue", [
    (" ", "stop", "RESPONSE_EMPTY"), ("{", "length", "RESPONSE_TRUNCATED"),
    ("{", "stop", "RESPONSE_INVALID_JSON"), (None, "stop", "RESPONSE_EMPTY"),
])
def test_unusable_response_preserves_metering(content,finish,issue):
    result=response_receipt(response(content,finish))
    assert result["format_issue"]==issue and result["usage"]["total_tokens"]==20
    assert result["provider_id_sha256"]==hashlib.sha256(b"test-reply-id").hexdigest()
    assert "omit me" not in json.dumps(result) and "test-reply-id" not in json.dumps(result)


def test_ambiguous_or_sensitive_decisions_keep_only_safe_receipts():
    duplicate = response_receipt(response('{"action":"TOOL","action":"COMPLETE"}'))
    assert duplicate["format_issue"] == "RESPONSE_INVALID_JSON" and duplicate["usage"] is not None
    remote = response_receipt(response('{"summary":"https://example.invalid/private"}'))
    assert "example.invalid" not in json.dumps(remote)
    multiple = response("{}")
    multiple["choices"].append(multiple["choices"][0])
    assert response_receipt(multiple)["format_issue"] == "RESPONSE_CHOICE_COUNT"


def test_missing_usage_and_overrun():
    unmetered=response_receipt(response("{}",usage=False))
    assert unmetered["usage"] is None and unmetered["candidate"]=={}
    raw=response("{}")
    raw["usage"]={"prompt_tokens":6001,"completion_tokens":2,"total_tokens":6003}
    assert response_receipt(raw)["over_limit"] is True


def test_commit_response_before_citation_validation_and_recover_without_resend(tmp_path,monkeypatch,cluster):
    stem,port=cluster
    settings,_,_=config_at(tmp_path,monkeypatch,port,stem+"before_data")
    db=SimpleNamespace(settings=settings)
    install_schema(settings)
    rid=str(uuid4()); q="请核对已有证据。"
    g={"campaign":service.scope.MAIN,"release_sha":"a"*40,"objectives_sha256":[hashlib.sha256(q.encode()).hexdigest()]}
    monkeypatch.setattr(service.scope,"archive_scope",lambda *args:{"dataset_version":"d"*64})
    monkeypatch.setattr(service.scope,"current_grant",lambda *args:(g,"b"*64))
    inv={"runs":1,"known_seeds":1,"reports":0,"frames":0,"pairs":0,"results":0}
    def read(*args,**kw):
        if args[3]=="inventory":return "TEST",inv
        return [{"id":"e123456789012","text":"合成研究有已登记来源。","label":"fixture","href":"/e","source_sha256":"f"*64}],False
    monkeypatch.setattr(service.scope,"read_science",read)
    active=[True]
    vault=SimpleNamespace(status=lambda s:{"configured":active[0]},acquire=lambda s:"fixture-unused")
    agent=service.Runner(db,vault)
    monkeypatch.setattr(service.policy,"provider_probe",lambda r:None)
    called=[]
    def call(*args):
        called.append(args[-1])
        return response(json.dumps({"action":"TOOL","tool":"run_sources","arguments":{},"summary":"读取"}))
    monkeypatch.setattr(service.policy,"call_provider",call)
    monkeypatch.setattr(service.planner,"request_body",lambda s:{"messages":[{"content":"fixture"}],"max_tokens":1000})
    def decide(candidate,state):
        return {**candidate,"status":"ACCEPTED","feedback":"",
                "action":"TOOL" if state["call_count"]==0 else "REVIEW"}
    monkeypatch.setattr(service.planner,"validate",decide)
    with ThreadPoolExecutor(2) as pool:
        joined=list(pool.map(lambda key: service.create(db,rid,"before",q,key),["command-a","command-b"]))
    assert len({item[0]["id"] for item in joined})==1 and sum(item[1] for item in joined)==1
    aid=joined[0][0]["id"]
    def saved():
        with audit(settings,False) as c:
            return routes.visible_run(db,rid,service.load_run(c,rid,aid),c)
    real_verify=service.verify_response
    def crash(*args):
        assert saved()["invocations"][0]["state"]=="ACCOUNTED"
        raise RuntimeError("simulate crash after durable receipt")
    monkeypatch.setattr(service,"verify_response",crash)
    try:
        agent.drive(rid,aid,"fixture-session")
        first=saved()
        assert first["status"]=="PAUSED" and first["call_count"]==1
        assert first["invocations"][0]["finish_reason"]=="stop"
        assert first["receipts"][0]["origin"]=="preload"
        paths=routes.router(db,agent)
        control=next(r.endpoint for r in paths.routes if r.name=="control")
        req=SimpleNamespace(headers={"idempotency-key":"resume-001"},cookies={})
        # Simulate a newly bound worker and an expired vault, with ordinary HTTP control rules.
        active[0]=False
        with pytest.raises(routes.HTTPException,match="SESSION_CREDENTIAL"):
            control(rid,aid,"resume",req)
        assert saved()["status"]=="PAUSED" and len(called)==1
        active[0]=True
        monkeypatch.setattr(service,"verify_response",real_verify)
        monkeypatch.setattr(agent,"schedule",lambda *args:None)
        control(rid,aid,"resume",req)
        agent.drive(rid,aid,"new-fixture-session")
        final=saved()
        assert final["status"]=="BLOCKED" and final["call_count"]==2
        assert len(called)==len(set(called))==2
        assert [r["origin"] for r in final["receipts"]]==["preload","model"]
    finally:
        agent.shutdown()


def test_candidate_web_allows_reviewed_start_and_blocks_scientific_writes(monkeypatch, tmp_path):
    import asyncio
    import httpx
    from skill_agent_phase1_2.backend.config import Settings
    from skill_agent_phase1_2.backend.cpu_app import create_app

    from skill_agent_phase1_2.backend import config
    monkeypatch.setenv("ASSIGN_M23_REVIEWED_ENABLED", "1")
    monkeypatch.setenv("ASSIGN_INSTANCE_DATA_ROOT", str(tmp_path))
    monkeypatch.setattr(config, "PLATFORM_ROOT", tmp_path)
    settings = Settings(dsn="postgresql://127.0.0.1:40772/assign_reviewed_after",
                        origin="http://127.0.0.1:40770", api_host="127.0.0.1:40771", instance_mode="local-review")
    app = create_app(settings)
    async def check():
        transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 31000))
        async with httpx.AsyncClient(transport=transport, base_url=settings.origin) as browser:
            csrf = (await browser.get("/api/v1/session")).json()["csrf"]
            headers = {"x-csrf-token":csrf, "origin":settings.origin}
            p = f"/api/v1/researches/{uuid4()}/cpu"
            body = {"objective":"核对证据", "view":"before"}
            response = await browser.post(p+"/research-agent/reviewed/runs", json=body, headers=headers)
            assert (response.status_code, response.json()["detail"]) == (409,"AGENT_SESSION_CREDENTIAL_REQUIRED")
            denied = await browser.post(p+"/binding-predictions/analysis-jobs", json={}, headers=headers)
            assert (denied.status_code, denied.json()["detail"]) == (403,"LOCAL_CPU_REVIEW_ACTION_UNAVAILABLE")
            csrf_missing = await browser.post(p+"/research-agent/reviewed/runs", json=body)
            assert csrf_missing.status_code == 403 and csrf_missing.json()["detail"] == "CSRF_TOKEN_REQUIRED"
    asyncio.run(check())


def test_remedy_checks_original_trigger_and_main_reconciliation():
    from unittest.mock import Mock
    rid, trigger = str(uuid4()), str(uuid4())
    grant = {"main_grant_sha256":"a"*64, "remediation":[{"view":"before","research_id":rid,
             "trigger_view":"after","trigger_research_id":rid,"failed_run":trigger}]}
    def connection(trigger_state, active=0, unsettled=0):
        c = Mock()
        c.execute.side_effect = [Mock(fetchone=lambda: {"state":trigger_state} if trigger_state else None),
                                 Mock(fetchone=lambda: {"n":active}), Mock(fetchone=lambda: {"unsettled":unsettled})]
        return c
    failed = {"status":"BLOCKED", "reason":"ENGINEERING_DEFECT_VERIFIED", "pending":None}
    c = connection(failed)
    service.verify_remedy_ledger(c,grant,rid,"before")
    assert c.execute.call_args_list[0].args[1] == (trigger,service.scope.MAIN,grant["main_grant_sha256"],rid,"after")
    for c in (connection(None), connection(dict(failed,status="COMPLETE")), connection(failed,active=1),
              connection(failed,unsettled=1)):
        with pytest.raises(routes.HTTPException):
            service.verify_remedy_ledger(c,grant,rid,"before")


@pytest.mark.parametrize("operation,expected,late_reply", [
    ("pause","RECONCILE",False), ("revoke","REVOKED",False), ("revoke","REVOKED",True)
])
def test_dispatch_after_control_cannot_be_replayed(tmp_path, monkeypatch, cluster, operation, expected, late_reply):
    stem, port = cluster
    settings, _, _ = config_at(tmp_path, monkeypatch, port, stem+"before_data")
    db = SimpleNamespace(settings=settings)
    install_schema(settings)
    rid, question = str(uuid4()), "核对暂停和失联"
    monkeypatch.setattr(service.scope, "MAIN", service.scope.MAIN + ".fixture." + operation + str(late_reply))
    grant = {"campaign":service.scope.MAIN, "release_sha":"d"*40,
             "objectives_sha256":[hashlib.sha256(question.encode()).hexdigest()]}
    monkeypatch.setattr(service.scope, "archive_scope", lambda *a: {"dataset_version":"1"*64})
    monkeypatch.setattr(service.scope, "current_grant", lambda *a: (grant, "2"*64))
    monkeypatch.setattr(service.scope, "read_science", lambda *a: ("fixture", {"runs":1}))
    state, _ = service.create(db, rid, "before", question, "start-unknown-001")
    aid = state["id"]
    agent = service.Runner(db, SimpleNamespace(status=lambda sid: {"configured":True}))
    routes_by_name = {r.name:r.endpoint for r in routes.router(db, agent).routes}
    def request(key):
        return SimpleNamespace(headers={"idempotency-key":key}, cookies={})
    try:
        with audit(settings) as c:
            s = service.load_run(c, rid, aid)["state"]
            invocation = service.reserve(c, s, {"max_tokens":1000, "messages":[]})
        routes_by_name["control"](rid, aid, operation, request("control-unknown-001"))
        if late_reply:
            service.record_response(db, rid, aid, invocation, response("{}"))
            with audit(settings, False) as c:
                revoked = service.load_run(c, rid, aid)["state"]
                assert revoked["pending"] is None and not revoked["decisions"]
        else:
            agent.fail(rid, aid, "TRANSPORT_TIMEOUT")
        current = routes_by_name["get"](rid, aid)
        assert current["status"] == expected
        assert current["reason"] == ("AGENT_PROVIDER_UNKNOWN_NO_RESEND" if operation=="pause" else "AGENT_RUN_REVOKED")
        assert current["invocations"][0]["state"] == ("ACCOUNTED" if late_reply else "UNKNOWN")
        assert current["call_count"] == 1 and not current["can_resume"]
        with pytest.raises(routes.HTTPException, match="RECONCILE_BEFORE_RESUME"):
            routes_by_name["control"](rid, aid, "resume", request("resume-unknown-001"))
        assert routes_by_name["get"](rid, aid)["call_count"] == 1
    finally:
        agent.shutdown()

def function_response(name, args):
    reply = response(None, "tool_calls")
    reply["choices"][0]["message"]["tool_calls"] = [{
        "id": "synthetic-function-id",
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
    }]
    return reply


@pytest.mark.parametrize("name,args,action", [
    ("pair_evidence", {"summary": "核对配对来源"}, "TOOL"),
    ("submit_findings", {"summary": "整理已读证据", "claims": [], "limitations": []}, "COMPLETE"),
    ("request_review", {"summary": "存在来源冲突", "evidence_ids": ["e123456789012"]}, "REVIEW"),
])
def test_metered_single_native_function(name, args, action):
    result = response_receipt(function_response(name, args), offered_functions={name})
    assert result["format_issue"] is None
    assert result["candidate"]["action"] == action
    assert result["candidate"]["summary"] == args["summary"]
    assert result["usage"]["total_tokens"] == 20
    assert "synthetic-function-id" not in json.dumps(result)


def test_native_protocol_rejects_unoffered_ambiguous_or_unverified_output():
    reply = function_response("run_sources", {"summary": "核对"})
    assert response_receipt(reply, offered_functions={"pair_evidence"})["format_issue"] == "PROVIDER_FUNCTION_NOT_OFFERED"
    reply["choices"][0]["message"]["tool_calls"] *= 2
    receipt = response_receipt(reply, offered_functions={"run_sources"})
    assert receipt["format_issue"] == "PROVIDER_EXPECTED_ONE_FUNCTION" and receipt["usage"]
    invalid = function_response("run_sources", {"summary": "核对", "research_id": "another"})
    assert response_receipt(invalid, offered_functions={"run_sources"})["format_issue"] == "PROVIDER_FUNCTION_ARGUMENT_FIELDS_INVALID"
    other = function_response("submit_findings", {"summary": "核对", "claims": [], "limitations": []})
    other["choices"][0]["message"]["content"] = "另一项未经核验的断言"
    assert response_receipt(other, offered_functions={"submit_findings"})["format_issue"] == "PROVIDER_FINAL_HAS_UNVERIFIED_TEXT"
    assert response_receipt(response('{"action":"REVIEW"}'), offered_functions={"run_sources"})["format_issue"] == "PROVIDER_REQUIRED_FUNCTION_MISSING"
