"""Independent acceptance preserves the original UNKNOWN requests at the SQL write boundary."""
from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4
import hashlib
import json

from fastapi import HTTPException
import psycopg
import pytest

from skill_agent_phase1_2.backend import m23_ab_budget as meter, m23_ab_scope as auth, m23_delivery_authority as delivery
from skill_agent_phase1_2.backend.m23_research_agent import install_schema
from skill_agent_phase1_2.tests.test_m23_ab_scope import authority
from skill_agent_phase1_2.tests.test_m23_ab_budget import wire
from skill_agent_phase1_2.tests.test_m23_research_agent import cluster


def fixtures(g):
    held=[]
    repairs=[]
    for study in ("ror1","p2y14r"):
        prior=str(uuid4()); uid=str(uuid4())
        prompt=meter.digest(wire()) if study=="ror1" else "1"*64
        record=dict(track="A", study=study, view="before", run_id=prior, invocation_id=uid,
                    campaign=auth.name(1), step_key="A:2", grant_sha256="f"*64, prompt_sha256=prompt,
                    reserved_micro=1000,local_reconciliation_sha256="8"*64)
        held.append(record)
        repairs.append(dict(track="A",study=study,view="before",reason="independent_unknown_acceptance",
                            prior_run_id=prior,prior_invocation_id=uid,prior_campaign=record["campaign"],
                            prior_grant_sha256="f"*64,source_receipt_sha256="8"*64,acceptance_protocol_sha256="e"*64))
    repairs.append(dict(track="A",study="p2y14r",view="after",reason="affected_acceptance",
                        prior_run_id=str(uuid4()),prior_invocation_id=None,prior_campaign=auth.name(3),
                        prior_grant_sha256="b"*64,source_receipt_sha256="9"*64,acceptance_protocol_sha256="e"*64))
    g.update(version=delivery.VERSION,revision=6,campaign=auth.name(6),parent_grant_sha256="2"*64,
             repairs=repairs, independent_unknown_holds=held)
    return held


def test_new_seats_are_explicit_and_track_scoped(authority,monkeypatch):
    g,approval,docs,_,check=authority
    parent=deepcopy(g);docs["ASSIGN_M23_AB_PARENT_GRANT"]=(parent,"2"*64)
    fixtures(g)
    g["cases"]=[row for row in g["cases"] if row["track"]=="A"]
    g["track_sites"]={"A":dict(parent["track_sites"]["A"],release_sha="d"*40)}
    g["limits"]={"A":parent["limits"]["A"]}
    approval["campaign"]=g["campaign"]
    monkeypatch.setenv("ASSIGN_RELEASE_SHA","d"*40)
    assert check("A","before")[0] is g
    with pytest.raises(HTTPException):
        check("B","B1")
    g["repairs"][1]["prior_invocation_id"]=g["repairs"][0]["prior_invocation_id"]
    with pytest.raises(HTTPException,match="UNKNOWN_PREDECESSOR"):
        check("A","before")


def test_project_site_scopes_and_target(authority,monkeypatch):
    g,approval,docs,_,_=authority
    parent=deepcopy(g);docs["ASSIGN_M23_AB_PARENT_GRANT"]=(parent,"2"*64)
    fixtures(g)
    site=dict(parent["track_sites"]["B"],release_sha="d"*40)
    g["track_sites"]={"P":site};g["limits"]={"P":delivery.PROJECT_LIMIT};g["repairs"]=[]
    g["inputs"]["scope_p_sha256"]="d"*64;g["cases"]=[];rows={}
    for track,study,view in delivery.PROJECT_VIEWS:
        dataset="5"*64 if study=="ror1" else "6"*64
        rows[g["studies"][study]]=dict(view=view,dataset_version=dataset)
        g["cases"].append(dict(track=track,study=study,view=view,dataset_version=dataset,
                               objective_sha256=hashlib.sha256(delivery.PROJECT_TARGET.encode()).hexdigest()))
    docs["ASSIGN_M23_PROJECT_SCOPE"]=(dict(schema="assign.project-progress.sources.v1",studies=rows),"d"*64)
    approval["campaign"]=g["campaign"]
    monkeypatch.setenv("ASSIGN_RELEASE_SHA","d"*40);monkeypatch.setenv("ASSIGN_M23_AB_WEB_BUILD_ID",site["web_build_id"])
    settings=SimpleNamespace(origin=site["origin"],api_host=site["api_host"],instance_mode="local-review",
                             dsn="postgresql://127.0.0.1:43772/assign_m23b_control")
    rid=g["studies"]["ror1"]
    assert auth.authorized(settings,"P",rid,"project_progress")[0] is g
    with pytest.raises(HTTPException):auth.authorized(settings,"P",rid,"project_recovery")
    rows[rid]["dataset_version"]="c"*64
    with pytest.raises(HTTPException):auth.authorized(settings,"P",rid,"project_progress")


def test_predecessor_cannot_write_or_repeat_wire_new_case_is_accounted(cluster,monkeypatch,authority):
    g=authority[0];held=fixtures(g)
    stem,port=cluster;s=SimpleNamespace(dsn=stem+"before_data",origin=f"http://127.0.0.1:{port-2}",instance_mode="local-review")
    g["mode"]="engineering";monkeypatch.setenv("ASSIGN_M23_AB_AUDIT_DSN",stem+meter.policy.AUDIT_DATABASE)
    install_schema(s)
    monkeypatch.setattr(auth,"authorized",lambda *a:(g,"0"*64))
    with meter.connection(s) as c:
        for h in held:
            prior=h["run_id"];uid=h["invocation_id"];rid=g["studies"][h["study"]]
            c.execute("INSERT INTO m23_ab_case(run_id,campaign,track,research_id,view_name,grant_sha)"
                      " VALUES(%s,%s,'A',%s,'before',%s)",(prior,h["campaign"],rid,h["grant_sha256"]))
            c.execute("INSERT INTO m23_ab_call(id,run_id,step_key,prompt_sha,state,input_bound,output_bound,"
                      "reserved_micro,charged_micro,settled_at) VALUES(%s,%s,'A:2',%s,'UNKNOWN',500,100,1000,1000,now())",
                      (uid,prior,h["prompt_sha256"]))
            c.execute("INSERT INTO m23_agent_run(id,research_id,view_name,campaign,grant_sha,state) "
                      "VALUES(%s,%s,'before',%s,%s,%s)",(prior,rid,h["campaign"],h["grant_sha256"],json.dumps(
                          dict(status="RECONCILE",reason="AGENT_PROVIDER_UNKNOWN_NO_RESEND",pending=uid))))
            c.execute("INSERT INTO m23_agent_invocation(id,campaign,run_id,ordinal,state,prompt_sha,reserve_tokens,reserve_micro_cny)"
                      " VALUES(%s,%s,%s,2,'UNKNOWN',%s,600,1000)",(uid,h["campaign"],prior,h["prompt_sha256"]))
            c.execute("INSERT INTO m23_agent_event(run_id,revision,action,created_at,record) "
                      " VALUES(%s,2,'STOP',now()-interval '60 seconds',%s)",
                      (prior,json.dumps(dict(reason="AGENT_PROVIDER_UNKNOWN_NO_RESEND"))))
    rid=g["studies"]["ror1"];prior=held[0]["run_id"];new=str(uuid4())
    with pytest.raises(HTTPException,match="FENCE_REQUIRED"),meter.connection(s) as c:
        meter.bind_case(c,g,"0"*64,"A",new,rid,"before")
    with meter.connection(s) as c:
        for h in held:
            c.execute("INSERT INTO m23_ab_fenced_run(run_id,invocation_id,prompt_sha,reserved_micro,reconciliation_sha) "
                      "VALUES(%s,%s,%s,%s,%s)",(h["run_id"],h["invocation_id"],h["prompt_sha256"],
                                                h["reserved_micro"],h["local_reconciliation_sha256"]))
    for stmt,params in [
        ("UPDATE m23_agent_run SET state='{}' WHERE id=%s",(prior,)),
        ("UPDATE m23_ab_call SET charged_micro=0 WHERE id=%s",(held[0]["invocation_id"],)),
        ("DELETE FROM m23_ab_fenced_run WHERE run_id=%s",(prior,)),
        ("INSERT INTO m23_agent_event(run_id,revision,action,record) VALUES(%s,3,'WRITE','{}')",(prior,))]:
        with pytest.raises(psycopg.DatabaseError),meter.connection(s) as c:c.execute(stmt,params)
    assert meter.claim(s,"A",new,rid=rid,view="before")=="0"*64
    with pytest.raises(HTTPException,match="ALREADY_CLAIMED"):
        meter.claim(s,"A",str(uuid4()),rid=rid,view="before")
    with pytest.raises(HTTPException,match="WIRE_REPLAY"),meter.connection(s) as c:
        meter.reserve_in(c,s,"A",new,"A:1",wire(),rid,"before")
    changed=wire();changed["messages"][0]["content"]="Independent source inspection, synthetic fixture."
    with meter.connection(s) as c:
        ticket=meter.reserve_in(c,s,"A",new,"A:1",changed,rid,"before")
    with pytest.raises(HTTPException,match="RECONCILIATION"),meter.connection(s) as c:
        meter.reserve_in(c,s,"A",new,"A:2",changed,rid,"before")
    with meter.connection(s) as c:
        val=meter.finish_in(c,ticket["invocation_id"],{"model":meter.policy.official.MODEL_ID,
                         "usage":{"prompt_tokens":100,"completion_tokens":7,"total_tokens":107}})
        assert val["state"]=="ACCOUNTED" and meter.account(c)["total_charged_or_reserved_micro_cny"]==299322+2000+1089
        assert c.execute("SELECT count(*) AS n FROM m23_ab_call WHERE state='UNKNOWN' AND reserved_micro=charged_micro").fetchone()["n"]==2
