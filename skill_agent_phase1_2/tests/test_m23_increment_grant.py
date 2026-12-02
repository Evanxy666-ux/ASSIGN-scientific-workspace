"""Increment v3 authorization and accounting. Synthetic-only, no provider or live DB."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import json
from types import SimpleNamespace


import pytest
from fastapi import HTTPException

from skill_agent_phase1_2.backend import m23_reviewed_scope as scope, m23_reviewed_setup as setup
from skill_agent_phase1_2.backend import m23_reviewed_runtime as runtime

R="10000000-0000-4000-8000-000000000001"
P="10000000-0000-4000-8000-000000000002"
FIXTURE_RUN="20000000-0000-4000-8000-000000000001"

def emit(tmp,name,obj):
    p=tmp/(name+".json")
    raw=(json.dumps(obj,sort_keys=True)+"\n").encode()
    p.write_bytes(raw)
    return str(p),hashlib.sha256(raw).hexdigest()

@pytest.fixture
def signed_fixture(tmp_path,monkeypatch):
    now=datetime.now(timezone.utc)
    start=(now-timedelta(seconds=4)).isoformat()
    when=(now-timedelta(minutes=1)).isoformat()
    reg={"environment":"candidate","origin":"http://127.0.0.1:39770","studies":{"ror1":R,"p2y14r":P},"bindings":{},
         "views":{view:{"dataset_version":n*64} for view,n in (("before","1"),("after","2"))}}
    rp="3"*64
    quote={"status":"VERIFIED","source_url":"https://api-docs.deepseek.com/zh-cn/quick_start/pricing/",
           "model":scope.policy.official.MODEL_ID,"currency":"CNY","max_input_per_million":9,
           "max_output_per_million":27,"verified_at":when}
    path,qp=emit(tmp_path,"price",quote)
    monkeypatch.setenv("ASSIGN_M23_REVIEWED_PRICE_FILE",path)
    price={"verified_at":when,"sha256":qp}
    def pin(name,doc):
        file,digest=emit(tmp_path,name,doc)
        monkeypatch.setenv(name+"_FILE",file)
        monkeypatch.setenv(name+"_SHA256",digest)
        return digest
    main=setup.prepare(reg,rp,price,"a"*40,start)
    mp=pin("ASSIGN_M23_REVIEWED_MAIN",main)
    repairs=[{"view":c["view"],"research_id":c["research_id"],"trigger_view":"after","trigger_research_id":P,
              "failed_run":FIXTURE_RUN,"defect_sha256":"4"*64,"review_sha256":"5"*64} for c in main["cases"]]
    remedy=setup.prepare(reg,rp,price,"b"*40,start,main=(main,mp), repairs=repairs)
    ep=pin("ASSIGN_M23_INCREMENT_PREVIOUS_REMEDY",remedy)
    g=setup.prepare_increment(reg,rp,price,"c"*40,start,(main,mp),(remedy,ep))
    gp=pin("ASSIGN_M23_INCREMENT_GRANT",g)
    def approve(pin_sha):
        return pin("ASSIGN_M23_INCREMENT_OPERATOR_APPROVAL",
                   {"version":"assign.m23.increment-approval.v1","decision":"APPROVED",
                    "campaign":scope.INCREMENT,"environment":"candidate","grant_sha256":pin_sha,"release_sha":"c"*40})
    approve(gp)
    monkeypatch.setattr(scope,"_registry",lambda _: (reg,rp))
    monkeypatch.setenv("ASSIGN_RELEASE_SHA","c"*40)
    return g,pin,approve,SimpleNamespace(origin=reg["origin"])

def test_grant_grants_only_three_frozen_seats(signed_fixture):
    g,_,_,settings=signed_fixture
    for rid,view in ((R,"before"),(P,"before"),(P,"after")):
        assert scope.current_grant(settings,rid,view)[0]==g
    with pytest.raises(HTTPException): scope.current_grant(settings,R,"after")
    assert g["budget"]==scope.INCREMENT_BUDGET and g["budget"]["batch_micro_cny"]==1215000

@pytest.mark.parametrize("field",["GRANT","OPERATOR_APPROVAL","PREVIOUS_REMEDY"])
def test_missing_independent_document_denies_even_with_old_active(signed_fixture,monkeypatch,field):
    _,pin,_,settings=signed_fixture
    pin("ASSIGN_M23_REVIEWED_ACTIVE",{"campaign":scope.REMEDY})
    monkeypatch.delenv("ASSIGN_M23_INCREMENT_"+field+"_SHA256")
    with pytest.raises(HTTPException): scope.current_grant(settings,P,"after")

@pytest.mark.parametrize("field,change",[
    ("cases",lambda x: x.pop()),("cases",lambda x: x[0].update(dataset_version="f"*64)),
    ("budget",lambda x: x.update(batch_invocations=16)), ("budget",lambda x: x.update(batch_micro_cny=1215001)),
    ("predecessors",lambda x:x.update({scope.MAIN:"4"*64})),
])
def test_changed_scope_denied_even_with_own_pin(signed_fixture,field,change):
    g,pin,approve,s=signed_fixture; wrong=deepcopy(g);change(wrong[field])
    approve(pin("ASSIGN_M23_INCREMENT_GRANT",wrong))
    with pytest.raises(HTTPException): scope.current_grant(s,P,"after")

@pytest.mark.parametrize("field,value",[
    ("version","assign.m23.reviewed-grant.v2"), ("provider","alternative"),("model","wrong"),
    ("release_sha","d"*40),("credential_reference","env"),("price_evidence_sha256","7"*64),
    ("expires_at",(datetime.now(timezone.utc)-timedelta(minutes=1)).isoformat()),
    ("expires_at",(datetime.now(timezone.utc)+timedelta(hours=49)).isoformat())])
def test_changed_provider_build_price_or_time(signed_fixture,field,value):
    g,pin,approve,s=signed_fixture; wrong=dict(g);wrong[field]=value
    approve(pin("ASSIGN_M23_INCREMENT_GRANT",wrong))
    with pytest.raises(HTTPException): scope.current_grant(s,P,"after")

def test_independent_approval_must_pin_exact_bytes(signed_fixture):
    g,pin,_,s=signed_fixture
    wrong=dict(g); wrong["expires_at"]=(datetime.now(timezone.utc)+timedelta(hours=1)).isoformat()
    pin("ASSIGN_M23_INCREMENT_GRANT",wrong)
    with pytest.raises(HTTPException) as e: scope.current_grant(s,P,"after")
    assert e.value.detail=="INCREMENT_SEPARATE_APPROVAL_REQUIRED"

class HistoryRows:
    def __init__(self,records): self.records=records
    def execute(self,sql,params):
        assert sql.startswith("SELECT ") and tuple(params[0])==(scope.MAIN,scope.REMEDY)
        return self
    def fetchall(self): return self.records

def test_prior_unsettled_missing_or_other_lineage_stops_dispatch(monkeypatch):
    pins={scope.MAIN:"a"*64,scope.REMEDY:"b"*64}
    rows=[{"campaign":c,"grant_sha":p,"status":"BLOCKED","pending":None} for c,p in pins.items()]
    clean=lambda c,campaign,family:{"unsettled":0}
    monkeypatch.setattr(runtime,"rows_for_budget",clean)
    runtime.verify_increment_history(HistoryRows(rows),pins)
    for invalid in (rows[:1],[rows[0],dict(rows[1],grant_sha="d"*64)],
                    [dict(rows[0],pending=FIXTURE_RUN),rows[1]],[rows[0],dict(rows[1],status="READY")]):
        with pytest.raises(HTTPException):
            runtime.verify_increment_history(HistoryRows(invalid),pins)
    for which in (runtime.OLD_CAMPAIGN,scope.MAIN,scope.REMEDY):
        monkeypatch.setattr(runtime,"rows_for_budget",lambda c,scope_name,f:{"unsettled":int(scope_name==which)})
        with pytest.raises(HTTPException) as e: runtime.verify_increment_history(HistoryRows(rows),pins)
        assert e.value.detail=="AGENT_UNRECONCILED_DISPATCH"

@pytest.mark.parametrize("used,token,money,seat_calls,unsettled",[
    (15,0,0,0,0),(0,98001,0,0,0),(0,0,1134001,0,0),(0,0,0,5,0),(0,0,0,0,1)])
def test_new_budget_boundary_precedes_dispatch(monkeypatch,used,token,money,seat_calls,unsettled):
    monkeypatch.setattr(runtime,"rows_for_budget",lambda *a:{"calls":used,"tokens":token,"money":money,"unsettled":unsettled})
    with pytest.raises(HTTPException):
        runtime.reserve(None,{"campaign":scope.INCREMENT,"call_count":seat_calls}, {})


@pytest.mark.parametrize("campaign,status", [(scope.MAIN,"BLOCKED"),(scope.REMEDY,"BLOCKED"),(scope.INCREMENT,"READY")])
def test_expired_grant_real_http_history_reopens_without_dispatch(monkeypatch,signed_fixture,campaign,status):
    from contextlib import contextmanager
    from threading import Lock
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from skill_agent_phase1_2.backend import m23_reviewed_routes as routes
    g,pin,approve,settings=signed_fixture
    expired=dict(g,expires_at=(datetime.now(timezone.utc)-timedelta(seconds=1)).isoformat())
    gp=pin("ASSIGN_M23_INCREMENT_GRANT",expired)
    approve(gp)
    receipts=[]
    class Result:
        def __init__(self, rows): self.rows=rows
        def fetchall(self): return self.rows
        def fetchone(self): return self.rows[0] if self.rows else None
    row={"campaign":campaign,"view_name":"after","grant_sha":gp,
         "state":{"id":FIXTURE_RUN,"objective":setup.OBJECTIVE,"updated_at":"2026-01-01T00:00:00Z",
                  "research_id":P,"view":"after","campaign":campaign,"grant_sha":gp,"status":status,
                  "evidence":[],"dataset_version":"2"*64}}
    class ReadQueries:
        def execute(self,sql,params):
            receipts.append(sql)
            assert sql.startswith("SELECT ") and (P in map(str,params) or sql.startswith("SELECT i.ordinal"))
            if "m23_agent_invocation" in sql:
                return Result([])
            return Result([row])
    @contextmanager
    def audit(_,write=True):
        assert write is False
        yield ReadQueries()
    def forbidden(*args,**kwargs):
        pytest.fail("A history GET invoked an outbound provider or scheduler")
    vault=SimpleNamespace(status=lambda sid:{"configured":False})
    runner=SimpleNamespace(vault=vault,lock=Lock(),active=set(),schedule=forbidden)
    monkeypatch.setattr(scope.policy,"provider_probe",forbidden)
    monkeypatch.setattr(scope.policy,"call_provider",forbidden)
    monkeypatch.setattr(routes,"audit",audit)
    monkeypatch.setattr(scope,"archived_runs",lambda *_:[])
    app=FastAPI();app.include_router(routes.router(SimpleNamespace(settings=settings),runner))
    path=routes.ROOT.format(rid=P)+"/reviewed"
    with TestClient(app) as http:
        listing=http.get(path)
        assert listing.status_code==200 and not listing.json()["enabled"]
        assert all(not d["can_start"] for d in listing.json()["datasets"])
        view=http.get(path+"/runs/"+FIXTURE_RUN)
        assert view.status_code==200 and view.json()["status"]==status and not view.json()["can_resume"]
        assert view.json()["campaign"]==campaign and not view.json()["invocations"]
    assert len(receipts)==3
