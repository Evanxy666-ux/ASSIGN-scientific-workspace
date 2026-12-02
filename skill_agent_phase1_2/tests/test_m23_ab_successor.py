"""Exercise parent binding, affected successful paths and conservative UNKNOWN holds, offline."""
from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4
from datetime import timedelta
import json

import pytest
from fastapi import HTTPException

from skill_agent_phase1_2.backend import m23_ab_scope as scope, m23_ab_holds as holds, m23_ab_budget as meter
from skill_agent_phase1_2.backend.m23_research_agent import install_schema
from skill_agent_phase1_2.tests.test_m23_ab_scope import authority
from skill_agent_phase1_2.tests.test_m23_research_agent import cluster

PARENT = "b" * 64
B1, B2, B3 = [str(uuid4()) for _ in range(3)]
OLD = dict(B1=(B1,"COMPLETE"),B2=(B2,"BLOCKED"),B3=(B3,"BLOCKED"))

def repair(view):
    return dict(track="B", study="p2y14r", view=view, prior_run_id=OLD[view][0], trigger_run_id=B2,
                reason="defect_repair" if view=="B2" else "affected_acceptance", prior_state=OLD[view][1],
                prior_grant_sha256=PARENT, prior_campaign=scope.name(1), prior_release_sha="a"*40,
                defect_sha256="d"*64,review_sha256="e"*64,impact_sha256="f"*64)

def make_successor(authority,monkeypatch):
    g,approval,docs,_,check = authority
    parent=deepcopy(g);docs["ASSIGN_M23_AB_PARENT_GRANT"]=(parent,PARENT)
    g.update(revision=2,campaign=scope.name(2),parent_grant_sha256=PARENT,independent_unknown_holds=[],
             cases=[c for c in g["cases"] if c["track"]=="B"],repairs=[repair(v) for v in OLD])
    g["track_sites"]["B"]["release_sha"]="f"*40
    docs["ASSIGN_M23_AB_GRANT"]=(g,"1"*64)
    approval.update(campaign=g["campaign"],grant_sha256="1"*64)
    monkeypatch.setenv("ASSIGN_RELEASE_SHA","f"*40)
    return g,check,parent

def test_b2_defect_b1_b3_affected_success(authority,monkeypatch):
    g,check,_=make_successor(authority,monkeypatch)
    assert all(check("B",v)[0] is g for v in OLD)

@pytest.mark.parametrize("edit",[
    lambda g:g.update(parent_grant_sha256="0"*64),
    lambda g:g.update(expires_at="2099-01-01T00:00:00+00:00"),
    lambda g:g["track_sites"]["A"].update(release_sha="c"*40),
    lambda g:g["repairs"].pop(), lambda g:g["repairs"][1].update(trigger_run_id=B1),
    lambda g:g["repairs"][0].update(impact_sha256=""),
    lambda g:g["repairs"][1].update(prior_campaign=scope.name(2)),
    lambda g:g["cases"][0].update(objective_sha256="0"*64)])
def test_successor_rejects_widening_or_missing_reviews(authority,monkeypatch,edit):
    g,check,_=make_successor(authority,monkeypatch);edit(g)
    with pytest.raises(HTTPException):check("B","B2")

def test_held_cost_and_scoped_retry_without_second_scientific_claim(cluster,monkeypatch,authority):
    g,_,parent=make_successor(authority,monkeypatch)
    stems,port=cluster
    s=SimpleNamespace(dsn=stems+"before_data",origin=f"http://127.0.0.1:{port-2}",instance_mode="local-review")
    monkeypatch.setenv("ASSIGN_M23_AB_AUDIT_DSN",stems+meter.policy.AUDIT_DATABASE);install_schema(s)
    rid=g["studies"]["p2y14r"];old_rid=g["studies"]["ror1"]
    unknown_run,unknown_inv=str(uuid4()),str(uuid4())
    reserve=107613;prompt="b"*64
    h=dict(run_id=unknown_run,invocation_id=unknown_inv,campaign=parent["campaign"],step_key="A:2",track="A",
           study="ror1",view="before",grant_sha256=PARENT,prompt_sha256=prompt,reserved_micro=reserve,
           local_reconciliation_sha256="6"*64)
    with meter.connection(s) as c:
        for v,(uid,status) in OLD.items():
            c.execute("INSERT INTO m23_ab_case(run_id,campaign,track,research_id,view_name,grant_sha,case_state)"
                      " VALUES (%s,%s,'B',%s,%s,%s,%s)",(uid,parent["campaign"],rid,v,PARENT,status))
        c.execute("INSERT INTO m23_ab_case(run_id,campaign,track,research_id,view_name,grant_sha)"
                  " VALUES(%s,%s,'A',%s,'before',%s)",(unknown_run,parent["campaign"],old_rid,PARENT))
        c.execute("INSERT INTO m23_ab_call(id,run_id,step_key,prompt_sha,state,input_bound,output_bound,"
                  "reserved_micro,charged_micro,settled_at) VALUES(%s,%s,'A:2',%s,'UNKNOWN',5357,2200,%s,%s,now())",
                  (unknown_inv,unknown_run,prompt,reserve,reserve))
        c.execute("INSERT INTO m23_agent_run(id,research_id,view_name,campaign,grant_sha,state) VALUES"
                  "(%s,%s,'before',%s,%s,%s)",(unknown_run,old_rid,parent["campaign"],PARENT,json.dumps(
                      dict(status="RECONCILE",reason="AGENT_PROVIDER_UNKNOWN_NO_RESEND",pending=unknown_inv))))
        c.execute("INSERT INTO m23_agent_invocation(id,campaign,run_id,ordinal,state,prompt_sha,reserve_tokens,"
                  "reserve_micro_cny) VALUES(%s,%s,%s,2,'UNKNOWN',%s,7557,%s)",(unknown_inv,parent["campaign"],unknown_run,prompt,reserve))
        c.execute("INSERT INTO m23_agent_event(run_id,revision,action,created_at,record) VALUES"
                  "(%s,2,'STOP',now()-interval '60 seconds',%s)",(unknown_run,json.dumps(dict(reason="AGENT_PROVIDER_UNKNOWN_NO_RESEND"))))
    g["independent_unknown_holds"]=[h]; holds.validate_holds(g,{("B","p2y14r",v) for v in OLD})
    with meter.connection(s) as c:
        balance=meter.account(c)
        assert balance["unsettled"]==1 and balance["total_charged_or_reserved_micro_cny"]==scope.BASELINE_MICRO+reserve
        for v in OLD:
            new=str(uuid4())
            holds.admit_independent(c,g,balance,new,"B",rid,v)
            meter.bind_case(c,g,"1"*64,"B",new,rid,v)
            with pytest.raises(HTTPException):meter.bind_case(c,g,"1"*64,"B",str(uuid4()),rid,v)
        with pytest.raises(HTTPException):holds.admit_independent(c,g,balance,str(uuid4()),"A",old_rid,"before")
        with pytest.raises(HTTPException):holds.admit_independent(c,g,dict(balance,unsettled=2),str(uuid4()),"B",rid,"B2")
        with pytest.raises(HTTPException):holds.admit_independent(c,parent,balance,str(uuid4()),"B",rid,"B2")
        with pytest.raises(HTTPException):holds.verify_abandoned(c,dict(h,reserved_micro=5),old_rid)
        state=c.execute("SELECT state,charged_micro FROM m23_ab_call WHERE id=%s",(unknown_inv,)).fetchone()
        assert state==dict(state="UNKNOWN",charged_micro=reserve)
