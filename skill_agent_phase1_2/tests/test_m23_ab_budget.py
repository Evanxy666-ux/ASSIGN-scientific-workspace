"""Shared Agent accounting. No model, server-side science, deployment or network provider."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from fastapi import HTTPException
import httpx
import pytest

from skill_agent_phase1_2.backend import m23_ab_budget as meter, m23_ab_scope as scope
from skill_agent_phase1_2.backend.m23_research_agent import install_schema
from skill_agent_phase1_2.tests.test_m23_research_agent import cluster

RID="10000000-0000-4000-8000-000000000041"

def wire(track="A"):
    return {"model":meter.policy.official.MODEL_ID,"max_tokens":2200 if track=="A" else 1000,
            "messages":[{"role":"user","content":"Synthetic lab fixture."}],"stream":False,
            "tools":[{"type":"function","function":{"name":"read_sources" if track=="A" else "contact_step",
                       "description":"A local tool.","parameters":{"type":"object","properties":{}}}}]}

def test_meter_includes_tools_and_full_transport_encoding():
    original=wire()
    i,o,cost=meter.wire_cost(original,"A")
    assert i==len(httpx.Request("POST",meter.policy.official.ENDPOINT,json=original).content)+256
    assert cost==9*i+27*o and o==2200
    larger=deepcopy(original);larger["tools"][0]["function"]["description"]+="娴嬭瘯"*3500
    with pytest.raises(HTTPException) as e:meter.wire_cost(larger,"A")
    assert e.value.detail=="AB_COMPLETE_INPUT_BOUND_EXCEEDED"
    with pytest.raises(HTTPException):meter.wire_cost(original,"B")
    with pytest.raises(HTTPException):meter.wire_cost(dict(original,max_tokens=2201),"A")

def test_simulated_ledger_reservations_across_agents_and_failures(tmp_path,monkeypatch,cluster):
    stem,port=cluster
    s=SimpleNamespace(dsn=stem+"after_data",origin=f"http://127.0.0.1:{port-2}",instance_mode="local-review")
    monkeypatch.setenv("ASSIGN_M23_AB_AUDIT_DSN",stem+meter.policy.AUDIT_DATABASE)
    install_schema(s)
    with meter.connection(s) as c:
        c.execute(Path(meter.__file__).with_suffix(".sql").read_text("utf8"))
    uid_a=str(uuid4());uid_b=str(uuid4());calls=[]
    grant={"mode":"engineering","revision":1,"campaign":scope.name(1),"studies":{"p2y14r":RID},
           "repairs":[],"family_micro_cny":100000000}
    monkeypatch.setattr(scope,"authorized",lambda *args:(grant,"a"*64))
    def response(*args):
        calls.append(1)
        return {"model":meter.policy.official.MODEL_ID,"usage":{"prompt_tokens":100,"completion_tokens":32,"total_tokens":132}}
    monkeypatch.setattr(meter.policy,"call_provider",response)
    # First reserve but hold the synthetic response while the second track attempts admission.
    with meter.connection(s) as c:
        first=meter.reserve_in(c,s,"A",uid_a,"step-1",wire(),RID,"before")
    with meter.connection(s,write=False) as c:
        assert meter.account(c)["total_charged_or_reserved_micro_cny"]==scope.BASELINE_MICRO+first["reserved_micro_cny"]
    with pytest.raises(HTTPException) as e:
        meter.dispatch(s,"B",uid_b,"step-1",wire("B"),None,rid=RID,view="B1")
    assert not calls and e.value.detail=="AB_PREVIOUS_CALL_REQUIRES_RECONCILIATION"
    with meter.connection(s) as c:
        val=meter.finish_in(c,first["invocation_id"],response(None))
        assert val["state"]=="ACCOUNTED" and val["conservative_micro_cny"]==1764
    def second(_):
        try:
            return meter.dispatch(s,"B",uid_b,"step-1",wire("B"),None,rid=RID,view="B1")["accounting"]["state"]
        except HTTPException as e:
            return e.detail
    with ThreadPoolExecutor(max_workers=2) as pool:states=list(pool.map(second,[1,2]))
    assert sorted(states)==["AB_STEP_ALREADY_DISPATCHED","ACCOUNTED"] and len(calls)==2
    assert meter.lookup(s,uid_b,"step-1")["conservative_micro_cny"]==1764
    with meter.connection(s,write=False) as c:
        assert meter.account(c)["total_charged_or_reserved_micro_cny"]==scope.BASELINE_MICRO+3528
    # A synchronous, identified completion without usage settles at the complete-wire reserve.
    received={"id":"synthetic-response","model":meter.policy.official.MODEL_ID,
              "choices":[{"finish_reason":"stop","message":{"role":"assistant","content":"Complete."}}]}
    monkeypatch.setattr(meter.policy,"call_provider",lambda *args:received)
    retained=meter.dispatch(s,"B",uid_b,"step-upper",wire("B"),None,rid=RID,view="B1")["accounting"]
    assert retained["state"]=="ACCOUNTED_UPPER" and retained["input_tokens"] is None
    assert retained["conservative_micro_cny"]==retained["reserved_micro_cny"]
    with meter.connection(s,write=False) as c:
        assert meter.account(c)["unsettled"]==0
    old=grant["family_micro_cny"]
    grant["family_micro_cny"]=scope.BASELINE_MICRO+3528
    with pytest.raises(HTTPException) as e:
        meter.dispatch(s,"A",uid_a,"step-2",wire(),None,rid=RID,view="before")
    assert e.value.detail=="AB_SHARED_CNY_CAP"
    grant["family_micro_cny"]=old
    def fail(*_):
        raise TimeoutError("Synthetic unknown outcome")
    monkeypatch.setattr(meter.policy,"call_provider",fail)
    with pytest.raises(TimeoutError):
        meter.dispatch(s,"A",uid_a,"step-2",wire(),None,rid=RID,view="before")
    got=meter.lookup(s,uid_a,"step-2");assert got["state"]=="UNKNOWN" and got["reserved_micro_cny"]==got["conservative_micro_cny"]
    with pytest.raises(HTTPException) as e:
        meter.dispatch(s,"A",uid_a,"step-2",wire(),None,rid=RID,view="before")
    assert e.value.detail=="AB_STEP_ALREADY_DISPATCHED"
