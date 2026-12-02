import json
from types import SimpleNamespace
from copy import deepcopy

import pytest
from fastapi import HTTPException
from skill_agent_phase1_2.backend import m23_project_agent as agent, m23_project_decision as policy
from skill_agent_phase1_2.backend.m23_project_routes import exposed
from skill_agent_phase1_2.backend.m23_ab_budget import wire_cost

goal="检查当前研究做到哪一步了，有哪些任务卡住？能安全恢复的请处理，完成后告诉我依据和下一步。"
limits={"max_calls":10,"output_bound":1000}
def state():
    return {"id":"run","study":"study","view":"v","version":"dataset","intents":policy.intentions(goal),
            "calls":[],"decisions":[],"observations":[],"status":"RUNNING","feedback":""}

def observation(status):
    present=status=="RECOVERED"
    return {"study_id":"study","view":"v","dataset_version":"dataset","status":status,"observation_id":"o",
            "stage":"review","job_id":"original","operation_id":"operation","result_id":"result","result_sha256":"immutable",
            "registration_receipt_id":"terminal" if present else None,
            "facts":{"interrupted_registration":not present,"result_present":True,"recoverable":not present,
                     "registration_complete":present,"verified_artifact_count":5},
            "tasks":[{"type":"scientific_analysis","status":"COMPLETED" if present else "PENDING","count":1}],
            "permissions":{"scientific_compute":False,"track_tasks":True,"read_result":True,
                           "reconcile_state":True,"recover_registration":not present},
            "links":[{"kind":"tasks","href":"http://127.0.0.1:43777/api/v1/researches/study/tasks","label":"原任务"}],
            "private_metadata":"local only"}
def response(action,**fields):
    return {"choices":[{"finish_reason":"tool_calls","message":{"tool_calls":[{"function":{
        "name":"project_action","arguments":json.dumps({"action":action,"why":"核对状态",**fields},ensure_ascii=False)}}]}}]}
class MemoryRunner(agent.Runner):
    def __init__(self,s):
        self.s=s;self.settings=None;self.registrations=0
        self.data=SimpleNamespace(inspect=lambda *a:observation("INTERRUPTED_REGISTRATION"),
             reconcile=lambda *a,**kw:observation("INTERRUPTED_REGISTRATION"),track=lambda *a,**kw:observation("INTERRUPTED_REGISTRATION"),recover_registration=self.recover,
             readback=lambda *a,**kw:observation("RECOVERED"))
    def recover(self,*args,**kw):
        self.registrations+=1
        assert kw["operation_id"]=="operation" and kw["decision_id"]
        return observation("RECOVERED")
    def save(self,rid,aid,event,detail,**fields):
        self.s.update(fields);return self.s
def run_steps(r,s,steps):
    for step in steps:
        wire=policy.build_wire(s,limits)
        assert wire_cost(wire,"P")[0]<=16384
        assert "private_metadata" not in str(wire) and "immutable" not in str(wire)
        assert step in policy.actions(s)
        summary={"summary":"已恢复登记并核对原任务","next_step":"查看结果","basis":["O4"]} if step=="report_progress" else {}
        s["received"]=response(step,**summary)
        s["calls"].append({"invocation_id":"call","step_key":"k","accounting":{"response_sha256":"h"}})
        r.decide(s);r.apply_decision(s)

def test_complete_model_loop_and_user_page_sources():
    s=state();r=MemoryRunner(s)
    run_steps(r,s,["inspect_progress","track_job","recover_registration","readback","report_progress"])
    assert r.registrations==1 and s["status"]=="COMPLETE" and s["observations"][3]["raw"]["result_sha256"]=="immutable"
    assert s["conclusion"]["basis"]==["O4"] and exposed(s)["observations"][0]["raw"]["evidence"][0]["href"].endswith("/sources/0/0")
def test_readback_cannot_substitute_close_or_wrong_job():
    s=state();r=MemoryRunner(s);run_steps(r,s,["inspect_progress","track_job","recover_registration"])
    assert policy.actions(s)==["readback","request_review"]
    r.data.readback=lambda *a,**kw:{**observation("RECOVERED"),"result_sha256":"unrelated"}
    with pytest.raises(HTTPException,match="PROJECT_READBACK_UNVERIFIED"):run_steps(r,s,["readback"])
@pytest.mark.parametrize("objective",["只查看进度，不要恢复","这个故障能否恢复？请检查进度","请检查进度并说明上次修复做了什么"])
def test_read_only_intent(objective):
    assert "safe_recovery" not in policy.intentions(objective)
def test_denial_scrub_and_report_validation():
    s=state();raw=observation("INTERRUPTED_REGISTRATION");s["observations"]=[{"action":"inspect_progress","raw":raw}]
    assert "recover_registration" not in policy.actions(s)
    s["observations"].append({"action":"track_job","raw":raw});raw["permissions"]["recover_registration"]=False
    assert "recover_registration" not in policy.actions(s)
    with pytest.raises(HTTPException):policy.decode(response("report_progress",summary="恢复",next_step="完成",basis=["O8"]),s)
    wire=policy.build_wire(s,limits);u=json.loads(wire["messages"][1]["content"])
    u["observations"][0]["tasks"][0][1]="private_note";wire["messages"][1]["content"]=json.dumps(u)
    with pytest.raises(HTTPException):policy.validate_wire(wire)
