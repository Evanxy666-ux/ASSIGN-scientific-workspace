"""Actual disposable PostgreSQL; transport and scientific method are instrumented synthetic fixtures."""
import json
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace
from uuid import uuid4
from unittest.mock import Mock

from skill_agent_phase1_2.tests.test_m23_research_agent import cluster
from skill_agent_phase1_2.tests.test_m23b_agent import observation,measured,response
from skill_agent_phase1_2.backend import m23b_agent as core
from skill_agent_phase1_2.backend import m23b_agent_decision as dec


class FixtureMeter:
    def __init__(self):self.records={};self.terminals=[]
    def dispatch(self,settings,track,aid,key,wire,resolve,*,rid,view):
        assert (aid,key) not in self.records and track=="B" and rid==dec.STUDY
        fn=wire["tools"][0]["function"]["name"]
        if fn=="contact_step":
            step={"B1":"READ_EXISTING_COMPARISON","B2":"REQUEST_ONE_NATIVE_DISTANCE","B3":"ASK_RESEARCHER"}[view]
            if view=="B2" and "REQUEST_ONE_NATIVE_DISTANCE" in json.loads(wire["messages"][-1]["content"])["prior_actions"]:
                assert json.loads(wire["messages"][-1]["content"])["observed"]["evidence"] is None
                step="READ_EXISTING_COMPARISON"
            args={"action":step,"reason":"按当前位置的已保存比较、缺口及授权选择。","barrier":"MISSING_AUTHORIZATION" if view=="B3" else "NONE"}
            ctx=json.loads(wire["messages"][-1]["content"])
            if view=="B2" and not ctx["prior_actions"] and not ctx.get("previous_validation"):
                args={"action":"STOP","reason":"需要研究人员批准后才能继续。","barrier":"SCIENTIFIC_JUDGMENT"}
        else:
            args={"action":"REPORT","finding":"3 项共有接触，Jaccard 为 0.25。",
                  "limit":"受体距离接触不能证明实验亲和力。","common_decidable":81,
                  "intersection_size":3,"union_size":12,"jaccard":0.25}
        packet={"answer":response(fn,args),"invocation_id":str(uuid4()),"engineering_fixture":True,
            "accounting":{"state":"ACCOUNTED_UPPER" if view=="B2" else "ACCOUNTED",
                          "input_tokens":None if view=="B2" else 101,"output_tokens":None if view=="B2" else 21,"conservative_micro_cny":0,
                          "reserved_micro_cny":0,"response_sha256":"synthetic-response"}}
        self.records[aid,key]=packet
        return packet
    def lookup(self,settings,aid,key):
        p=self.records.get((aid,key))
        return p and {**p["accounting"],"invocation_id":p["invocation_id"]}
    def mark_terminal(self,settings,track,aid,status,*,rid,view):self.terminals.append((aid,status))


class FixtureScience:
    def __init__(self):self.calls=[];self.wait=Event();self.finish=Event()
    def inspect(self,settings,case):return observation(case)
    def submit(self,settings,case,**kwargs):
        assert case=="B2"
        self.calls.append((case,kwargs))
        return {**observation(case),"scientific_state":"QUEUED","task_id":"fixture-job","operation_id":"fixture-operation"}
    def status(self,settings,case,*,task_id):
        assert task_id=="fixture-job"
        self.wait.set();self.finish.wait(8)
        return {**observation(case),"scientific_state":"COMPLETED","task_id":"fixture-job",
                "allowed_actions":["READ_EXISTING_COMPARISON","ASK_RESEARCHER","STOP"]}
    def read(self,settings,case,*,task_id):return measured(observation(case))


def test_persistent_three_case_selection_and_reopen_without_resubmission(cluster,monkeypatch):
    stem,_=cluster
    monkeypatch.setattr(core,"control_dsn",lambda _:stem+"before_data")
    cfg=SimpleNamespace(origin="http://127.0.0.1:44770")
    core.install_control(cfg)
    vault=Mock();vault.status.return_value={"configured":True}
    science=FixtureScience();meter=FixtureMeter();runner=core.Runner(cfg,vault,science,meter)
    # Report only exception type and source line if a worker stops in the isolated fixture.
    failures=[]
    for method in ("predict","apply","poll","read"):
        original=getattr(runner,method)
        def trace(*args,_fn=original,**kw):
            try:return _fn(*args,**kw)
            except Exception as exc:
                import traceback
                failures.extend((type(exc).__name__,[(t.name,t.lineno) for t in traceback.extract_tb(exc.__traceback__)]))
                raise
        monkeypatch.setattr(runner,method,trace)
    try:
        for case in ("B1","B2","B3"):
            def factory(i):return core.create(cfg,science,dec.STUDY,case,dec.QUESTION,"fixture-"+str(i),grant_pin='0'*64)
            with ThreadPoolExecutor(max_workers=3) as ex:
                starts=list(ex.map(factory,range(3)))
            ids={s["id"] for s,_ in starts}
            assert len(ids)==1 and sum(int(created) for _,created in starts)==1
            aid=ids.pop();runner.schedule(aid,None)
            if case=="B2":
                assert science.wait.wait(5)
                old=runner.read(aid);assert old["phase"]=="POLL" and old["observation"]["task_id"]=="fixture-job"
                # Fresh independent reader after an unrelated page has closed.
                assert runner.resume(aid,None)["checkpoint"]==old["checkpoint"]
                independent=core.Runner(cfg,vault,science,meter)
                try:
                    independent.schedule(aid,None)
                    assert independent.read(aid)["id"]==old["id"]
                finally:independent.shutdown()
                science.finish.set()
            deadline=time.monotonic()+12
            while True:
                s=runner.read(aid)
                if s["status"] in core.TERMINAL:break
                assert time.monotonic()<deadline
                time.sleep(.025)
            assert s["status"]==("AWAIT_HUMAN" if case=="B3" else "COMPLETE"),(s["reason"],failures,s["checkpoint"])
            assert len(s["requests"])=={"B1":2,"B2":4,"B3":1}[case]
            assert all(d["source"]=="ENGINEERING_FIXTURE" for d in s["decisions"])
            if case=="B2":
                assert s["requests"][0]["error"]=="CONTACT_AUTHORIZATION_CONTRADICTED"
                assert s["requests"][0]["rejected_action"]["action"]=="STOP"
                assert "批准" in s["requests"][0]["rejected_action"]["reason"]
                assert s["observation"]["threshold_4"]["common_decidable"]==81
                assert [d["action"] for d in s["decisions"]]==["REQUEST_ONE_NATIVE_DISTANCE","READ_EXISTING_COMPARISON","REPORT"]
            with core.control(cfg,True) as c:
                assert c.execute("SELECT count(*) AS n FROM m23b_agent_event WHERE run_id=%s",(aid,)).fetchone()["n"]==s["checkpoint"]
        assert len(science.calls)==1 and len(meter.records)==7
    finally:science.finish.set();runner.shutdown()
