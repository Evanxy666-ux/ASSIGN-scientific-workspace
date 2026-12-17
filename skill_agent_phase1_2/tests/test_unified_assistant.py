"""Zero-network checks for the unified Run protocol, budget boundary and live evidence bindings."""
from copy import deepcopy
import json
from types import SimpleNamespace
from uuid import uuid4

from fastapi import HTTPException
import pytest

from skill_agent_phase1_2.backend import unified_assistant as api
from skill_agent_phase1_2.backend import unified_assistant_decision as decision
from skill_agent_phase1_2.backend import unified_assistant_actions as actions
from skill_agent_phase1_2.backend import unified_assistant_tools as data
from skill_agent_phase1_2.backend import cny_ledger


def state():
    return {"allow_local_action":False,"checkpoint":0,"side_effects_used":0,"platform_preload":{"origin":"preload","counts":{"runs":3}},
            "objective":"检查本研究进度与证据。","action_audit":{},"actual_observations":[]}


def delivered(body, ref):
    groups=json.loads(body["messages"][-1]["content"])["observations"]
    return next(x["statements"] for x in groups if x["ref"]==ref)


def test_real_request_budget_and_final_evidence_without_preload_citation():
    s=state()
    s["actual_observations"]=[{"tool":"read_binding_predictions","evidence":[{"statements":["该分子的 Run 级模型预测 IC50-like 为 53 nM。"]}]}]
    body=decision.request_body(s)
    bounds=cny_ledger.wire_bounds(body,"RESEARCH_ASSISTANT")
    assert bounds and len(json.dumps(body))>1
    sid=delivered(body,"E1.1")[0]["id"]
    args={"claims":[sid],"limitations":[],
          "next_step":"查看历史记录。","reason":"已读登记证据"}
    assert decision.judgment(args,s,body)["claims"][0]["refs"]==["E1.1"]
    for changed in ("preload",{"statement_id":sid,"text":"该分子的实验 IC50 为 53 nM。"}):
        with pytest.raises(HTTPException,match="SELECTION"):
            decision.judgment(dict(args,claims=[changed]),s,body)


def test_compaction_retains_scientific_fact_and_keeps_private_fields_local():
    s=state()
    s["actual_observations"]=[{"tool":"read_binding_predictions","evidence":[{"source_sha256":"b"*64,"href":"https://local.invalid/",
        "statements":[f"对象 {i} 的研究内来源已核验。"+"补充观测"*42]} for i in range(45)]},
        {"tool":"read_contact_comparisons","evidence":[{"statements":["两个构象的受体拟合 RMSD 为 1.5 Å。"]}]}]
    s["platform_preload"].update(name="https://local.invalid/private",extra="not-for-provider")
    s["actual_observations"][0]["targets"]=[{"job_id":"INTERNAL","label":"https://local.invalid/private"}]
    body=decision.request_body(s)
    wire=json.dumps(body,ensure_ascii=False)
    assert "not-for-provider" not in wire and "INTERNAL" not in wire
    assert "local.invalid" not in wire and "b"*64 not in wire and "1.5 Å" in wire
    cny_ledger.wire_bounds(body,"RESEARCH_ASSISTANT")
    line={"claims":[{"statement_id":delivered(body,"E2.1")[0]["id"],"text":"两个构象的配体拟合 RMSD 为 1.5 Å。"}],"limitations":[],"next_step":"查看结构。"}
    with pytest.raises(HTTPException,match="SELECTION"):
        decision.judgment(line,s,body)


def test_tool_scope_requires_current_run_observation_and_user_intent():
    s=state();s["actual_observations"]=[{"tool":"inspect_jobs_and_registrations","evidence":[],"targets":[
        {"job_id":"job-a","label":"任务"},{"job_id":"job-b","label":"任务"}]}]
    names=lambda s:decision.request_body(s)["tools"][0]["function"]["parameters"]["properties"]["action"]["enum"]
    assert not set(names(s))&decision.WRITES
    s["allow_local_action"]=True
    tag=next(iter(decision.targets(s)))
    with pytest.raises(HTTPException,match="AMBIGUOUS"):
        api.resolve_target(s,"recover_interrupted_registration",tag)
    s["objective"]="请核对 job-a"
    assert api.resolve_target(s,"recover_interrupted_registration",tag)["job_id"]=="job-a"
    assert "recover_interrupted_registration" in names(s)
    with pytest.raises(HTTPException,match="NOT_OBSERVED"):
        api.resolve_target(s,"recover_interrupted_registration","other-study-token")
    s["side_effects_used"]=1
    assert not set(names(s))&decision.WRITES
    s["checkpoint"]=7
    assert names(s)==["finish"]


@pytest.mark.parametrize("calls",[[],[{"function":{"name":"sql","arguments":"{}"}}],
    [{"function":{"name":"inspect_study_progress","arguments":'{"extra":1,"reason":"test"}'}}]])
def test_reject_unoffered_or_malformed_tool(calls):
    with pytest.raises(HTTPException,match="DECISION_INVALID"):
        decision.select({"choices":[{"finish_reason":"tool_calls","message":{"tool_calls":calls}}]},decision.request_body(state()))


def test_disambiguate_exact_pair_ids_and_only_selected_observed_binding():
    a,b,c=(str(uuid4()) for _ in range(3))
    s=state();s["allow_local_action"]=True
    pairs=[{"left_pose_id":a,"right_pose_id":r,"left":"同名构象","right":"另一个构象"} for r in (b,c)]
    s["actual_observations"]=[{"tool":"read_contact_comparisons","targets":pairs}]
    s["objective"]="检查同一研究中的指定配对 "+a+" / "+b
    tags=list(decision.targets(s))
    assert api.resolve_target(s,"ensure_heavy_atom_distance_comparison",tags[0])==pairs[0]
    with pytest.raises(HTTPException,match="AMBIGUOUS"):
        api.resolve_target(s,"ensure_heavy_atom_distance_comparison",tags[1])


def test_readback_refuses_other_job_or_incomplete_scientific_result(monkeypatch):
    monkeypatch.setattr(actions.jobs,"owned_job",lambda c,r,j:{"id":str(j)})
    monkeypatch.setattr(actions.jobs,"latest_event",lambda *args:{"kind":actions.jobs.END,"metadata":{"status":"PARTIAL"}})
    with pytest.raises(HTTPException,match="TERMINAL_NOT_VERIFIED"):
        actions.readback(None,uuid4(),{"job_id":str(uuid4()),"effect":"NATIVE_DISTANCE_JOB"})


def test_full_offline_provider_action_observation_judgment_loop():
    s=state(); body=decision.request_body(s)
    def answer(fn,**args):
        return {"choices":[{"finish_reason":"tool_calls","message":{"tool_calls":[{"function":{"name":decision.SELECTOR,
              "arguments":json.dumps({"action":fn,**args},ensure_ascii=False)}}]}}]}
    action,args=decision.select(answer("read_contact_comparisons",reason="先读取该配对的真实观测"),body)
    assert action=="read_contact_comparisons"
    statement="这一配对 4.5 Å 下有 3 个共同可判定残基。"
    s["actual_observations"].append({"tool":action,"origin":"model","evidence":[data.fact("配对",statement,"/local",["fixture"])]})
    s["checkpoint"]=1
    body=decision.request_body(s)
    action,args=decision.select(answer("finish",claims=[delivered(body,"E1.1")[0]["id"]],limitations=[],
                                       next_step="查看配对原始结果。",reason="已读回接触结果"),body)
    assert action=="finish" and decision.judgment(args,s,body)["claims"][0]["text"]==statement

def test_recovered_experimental_source_keeps_reviewed_identity(monkeypatch):
    rid,jid,pid=(str(uuid4()) for _ in range(3))
    stored={"pose_id":pid,"id":str(uuid4()),"result_sha256":"a"*64}
    monkeypatch.setattr(actions.native,"experimental_result",lambda c,r,p,m:stored)
    source=actions.raw_distance(None,rid,pid,{pid:{"role":"reference"}})
    monkeypatch.setattr(actions,"lock_jobs",lambda c:None)
    monkeypatch.setattr(actions.jobs,"owned_job",lambda c,r,j:{"id":jid})
    terminal={}
    monkeypatch.setattr(actions.jobs,"latest_event",lambda *a:terminal)
    monkeypatch.setattr(actions,"job_material",lambda *a:([source],[],["verified pair"]))
    def ticket(c,r,kind,key,receipt):
        terminal.update(kind=kind,metadata=receipt)
    monkeypatch.setattr(actions,"ticket",ticket)
    result=actions.recover(None,rid,jid)
    stages=terminal["metadata"]["stages"]
    assert stages[0]["status"]=="EXISTING_EXPERIMENTAL_RESULT" and stages[0]["result"]==stored["id"]
    assert actions.readback(None,rid,result)==["verified pair"]
    stages[0]["result_sha256"]="b"*64
    with pytest.raises(HTTPException,match="RECOVERED_TERMINAL_SOURCE_UNVERIFIED"):
        actions.readback(None,rid,result)


def test_single_action_envelope_and_replay_compatibility():
    body=decision.request_body(state())
    assert body["thinking"]=={"type":"disabled"}
    assert body["tool_choice"]=={"type":"function","function":{"name":decision.SELECTOR}}
    assert [t["function"]["name"] for t in body["tools"]]==[decision.SELECTOR]
    def response(args,n=1,fn=decision.SELECTOR,finish="tool_calls"):
        call={"function":{"name":fn,"arguments":json.dumps(args)}}
        return {"choices":[{"finish_reason":finish,"message":{"tool_calls":[call]*n}}]}
    args={"action":"inspect_study_progress","reason":"查登记信息"}
    assert decision.select(response(args),body)==("inspect_study_progress",{"reason":"查登记信息"})
    for fields,n,fn,category in [(args,2,decision.SELECTOR,"SINGLE_TOOL_REQUIRED"),
            ({**args,"action":"recover_interrupted_registration"},1,decision.SELECTOR,"ACTION_NOT_OFFERED"),
            ({**args,"unknown":"private-sentinel"},1,decision.SELECTOR,"ACTION_FIELDS"),
            (args,1,"untrusted-name","FUNCTION_NOT_OFFERED")]:
        answer=response(fields,n,fn)
        with pytest.raises(HTTPException,match=category) as rejected:decision.select(answer,body)
        assert "private-sentinel" not in str(rejected.value)
    truncated=response(args,finish="length")
    assert decision.response_shape(truncated)=={"choices":1,"tool_calls":1,"finish_reason":"length"}
    with pytest.raises(HTTPException,match="TRUNCATED"):decision.select(truncated,body)
    old={"tools":[{"type":"function","function":{"name":"inspect_study_progress",
        "parameters":{"properties":{"reason":{"type":"string"}}}}}]}
    old_answer=response({"reason":"先读"},fn="inspect_study_progress")
    assert decision.select(old_answer,old)==("inspect_study_progress",{"reason":"先读"})
    with pytest.raises(HTTPException,match="FUNCTION_NOT_OFFERED"):decision.select(old_answer,body)


def test_registered_transport_forwards_exact_choice_envelope(monkeypatch):
    import httpx
    from skill_agent_phase1_2.backend.unified_assistant import call_provider
    wire=decision.request_body(state())
    client=httpx.Client
    def intercept(req):
        assert str(req.url)==decision.ENDPOINT
        assert req.headers["Idempotency-Key"]=="offline-invocation"
        assert json.loads(req.content)==wire
        args={"action":"inspect_jobs_and_registrations","reason":"按研究登记查证"}
        return httpx.Response(200,json={"choices":[{"finish_reason":"tool_calls","message":{
            "tool_calls":[{"type":"function","function":{"name":decision.SELECTOR,"arguments":json.dumps(args)}}]}}]})
    def factory(**kwargs):
        assert kwargs["follow_redirects"] is False and kwargs["trust_env"] is False
        return client(transport=httpx.MockTransport(intercept),**kwargs)
    monkeypatch.setattr(httpx,"Client",factory)
    response=call_provider(lambda _: "OFFLINE-FIXTURE",wire,"offline-invocation")
    assert decision.select(response,wire)[0]=="inspect_jobs_and_registrations"


def test_only_model_selected_statements_can_be_rendered_or_cited():
    s=state();s.update(id=str(uuid4()),study_id=str(uuid4()))
    item={"source_sha256":"1"*64,"statements":["已记录一个预测 Run。","可用的预测仅有一个 Seed。","囿"*20000]}
    s["actual_observations"]=[{"tool":"read_binding_predictions","evidence":[item]}]
    body=decision.request_body(s);parts=delivered(body,"E1.1")
    assert len(parts)==2 and parts[0]["id"]!=parts[1]["id"]
    args={"claims":[parts[0]["id"]],"limitations":[],"next_step":"核查原记录。"}
    result=decision.judgment(args,s,body)
    assert result["limitations"]==[] and [c["text"] for c in result["claims"]]==[item["statements"][0]]
    hidden=next(code for code,entry in body.bindings.items() if entry[1]==2)
    for bad in (hidden,"S000000000000",
                {"statement_id":parts[0]["id"],"text":parts[1]["text"]},{"ref":"E1.1","text":parts[0]["text"]}):
        with pytest.raises(HTTPException):
            decision.judgment(dict(args,claims=[bad]),s,body)
    for field in ("id","study_id","source_sha256"):
        other=deepcopy(s)
        if field=="source_sha256":other["actual_observations"][0]["evidence"][0][field]="2"*64
        else:other[field]=str(uuid4())
        with pytest.raises(HTTPException,match="SELECTION"):
            decision.judgment(args,other,body)
    old_body=deepcopy(body)
    old_body["tools"][0]["function"]["parameters"]["properties"]["claims"]["items"]={"type":"object","properties":{"ref":{},"text":{}}}
    historic=json.loads(old_body["messages"][-1]["content"])
    historic["observations"][0]["statements"]=[x["text"] for x in parts]
    old_body["messages"][-1]["content"]=json.dumps(historic)
    assert decision.judgment(dict(args,claims=[{"ref":"E1.1","text":parts[0]["text"]}]),s,old_body)["claims"]==[
        {"text":parts[0]["text"],"refs":["E1.1"]}]


def test_no_duplicate_read_until_mutation_readback_and_two_final_chances():
    s=state()
    read="inspect_study_progress"
    s["actual_observations"]=[{"tool":read,"evidence":[{"statements":["已记录一项任务。"]}]}]
    offered=lambda b:b["tools"][0]["function"]["parameters"]["properties"]["action"]["enum"]
    assert read not in offered(decision.request_body(s))
    s["actual_observations"].append({"origin":"platform_after_model_action","tool":"readback","evidence":[]})
    assert read in offered(decision.request_body(s))
    for step in (6,7):
        s["checkpoint"]=step
        body=decision.request_body(s)
        assert offered(body)==["finish"]
        sid=delivered(body,"E1.1")[0]["id"]
        args={"claims":[sid if step==7 else "Sinvalid"],"limitations":[],"next_step":"复核已登记任务。"}
        if step==6:
            with pytest.raises(HTTPException,match="SELECTION"):
                decision.judgment(args,s,body)
        else:
            assert decision.judgment(args,s,body)["claims"][0]["text"]=="已记录一项任务。"


def test_wire_enum_only_contains_delivered_short_codes_and_rejections_are_distinct():
    s=state();s.update(id=str(uuid4()),study_id=str(uuid4()))
    source={"source_sha256":"f"*64,"href":"/local/study/evidence","statements":["已登记一项。","长"*25000]}
    s["actual_observations"]=[{"tool":"inspect_study_progress","evidence":[source]}]
    body=decision.request_body(s)
    schema=body["tools"][0]["function"]["parameters"]["properties"]
    assert schema["claims"]["items"]==schema["limitations"]["items"]=={"type":"string","enum":["S1"]}
    assert "S2" not in json.dumps(body) and s["study_id"] not in json.dumps(body) and source["href"] not in json.dumps(body)
    args={"claims":["S1"],"limitations":[],"next_step":"检查登记。"}
    for foreign,error in [("S2","NOT_DELIVERED"),("S9999","UNKNOWN"),({"text":"改写原文"},"REWRITTEN_TEXT"),({"statement_id":"S1"},"EXPECTED_CODE")]:
        bad=dict(args,claims=["S1",foreign])
        assert decision.selection_counts(bad,body)=={"offered":1,"submitted":2,"recognized":1}
        with pytest.raises(HTTPException,match=error):decision.judgment(bad,s,body)
    s["checkpoint"]+=1
    assert decision.judgment(args,s,body,dispatch_step=1)["claims"][0]["text"]==source["statements"][0]
    with pytest.raises(HTTPException,match="STEP_CHANGED"):decision.judgment(args,s,body,dispatch_step=2)
    old_study=s["study_id"];s["study_id"]=str(uuid4())
    with pytest.raises(HTTPException,match="SCOPE_CHANGED"):decision.judgment(args,s,body,dispatch_step=1)
    s["study_id"]=old_study;source["href"]="/wrong-original"
    with pytest.raises(HTTPException,match="SOURCE_CHANGED"):decision.judgment(args,s,body,dispatch_step=1)
