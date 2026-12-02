"""Transactional CNY-metering boundary common to both loopback Agent applications."""
from contextlib import contextmanager
import os
import re
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from psycopg.rows import dict_row

from . import m23_ab_scope as authority, m23_agent_policy as policy, m23_reviewed_scope as scope
from . import m23_delivery_authority as delivery
from .db import bounded_connection
from ..scientific.contracts import digest

UNSETTLED = {"DISPATCHED","UNKNOWN","USAGE_UNKNOWN","LIMIT_EXCEEDED"}
SETTLED = {"ACCOUNTED","ACCOUNTED_UPPER"}
TERMINAL = {"COMPLETE","BLOCKED","FAILED","REVOKED"}
LOCK = "assign.m23.deepseek.shared-cny-accounting.v4"


@contextmanager
def connection(settings, *, write=True):
    address = urlsplit(settings.dsn)
    if settings.origin=="http://127.0.0.1:43770" or os.environ.get("ASSIGN_M23_AB_AUDIT_DSN"):
        dsn=os.environ.get("ASSIGN_M23_AB_AUDIT_DSN","")
    else:
        dsn=policy.audit_dsn(settings)
    target=urlsplit(dsn)
    scope.require(target.scheme in ("postgres","postgresql") and target.hostname=="127.0.0.1"
                  and not target.query and not target.fragment and target.path=="/"+policy.AUDIT_DATABASE,
                  "AB_SHARED_AUDIT_REQUIRED")
    candidate=settings.origin in {"http://127.0.0.1:39770","http://127.0.0.1:43770"}
    scope.require(target.port==40872 if candidate else target.port==address.port and target.port not in (20872,35872,40872),
                  "AB_WRONG_AUDIT_PORT")
    with bounded_connection(dsn,row_factory=dict_row) as c, c.transaction():
        if write:
            # Same lock order as transactions originating inside Research Agent A.
            c.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",(policy.CAMPAIGN,))
        else:
            c.execute("SET TRANSACTION READ ONLY")
        yield c


def check_database(c, mode):
    row=c.execute("SELECT current_database() AS db, current_setting('port')::int AS port").fetchone()
    scope.require(row["db"]==policy.AUDIT_DATABASE and
                  (row["port"]==40872 if mode=="candidate" else row["port"] not in (20872,35872,40872)),
                  "AB_AUDIT_DATABASE_MISMATCH")


def account(c):
    history=c.execute(
        "SELECT campaign, SUM(CASE WHEN state='CANCELLED_BEFORE_SEND' THEN 0 "
        "WHEN state='ACCOUNTED' AND jsonb_typeof(accounting->'conservative_cost_micro_CNY')='number' "
        "THEN greatest(0,(accounting->>'conservative_cost_micro_CNY')::bigint) ELSE reserve_micro_cny END) AS paid, "
        "count(*) FILTER (WHERE state NOT IN ('ACCOUNTED','CANCELLED_BEFORE_SEND')) AS open "
        "FROM m23_agent_invocation WHERE left(campaign,%s)<>%s GROUP BY campaign",
        (len(authority.FAMILY)+1,authority.FAMILY+".")).fetchall()
    past={r["campaign"]:int(r["paid"] or 0) for r in history}
    v1=max(171666,past.pop(policy.CAMPAIGN,0))
    reviewed=max(127656,past.pop(scope.MAIN,0)+past.pop(scope.REMEDY,0))
    current=c.execute("SELECT coalesce(sum(charged_micro),0) as charged,"
                      "count(*) FILTER (WHERE state IN ('DISPATCHED','UNKNOWN','USAGE_UNKNOWN','LIMIT_EXCEEDED')) AS open "
                      "FROM m23_ab_call").fetchone()
    previous=v1+reviewed+sum(past.values())
    return {"historical_upper_micro_cny":previous,"new_charged_or_reserved_micro_cny":int(current["charged"]),
            "total_charged_or_reserved_micro_cny":previous+int(current["charged"]),
            "unsettled":sum(r["open"] for r in history)+current["open"]}


def bind_case(c, grant, pin, track, run_id, rid, view):
    scope.require(scope.canonical_uuid(str(run_id)) and scope.canonical_uuid(str(rid)), "AB_CASE_ID_INVALID")
    existing=c.execute("SELECT run_id::text,campaign,track,research_id::text,view_name,grant_sha,case_state "
                       "FROM m23_ab_case WHERE run_id=%s OR "
                       "(campaign=%s AND track=%s AND research_id=%s AND view_name=%s)",
                       (run_id,grant["campaign"],track,rid,view)).fetchall()
    if existing:
        scope.require(len(existing)==1 and existing[0]["run_id"]==str(run_id) and existing[0]["grant_sha"]==pin
                      and existing[0]["campaign"]==grant["campaign"] and existing[0]["track"]==track
                      and existing[0]["research_id"]==str(rid) and existing[0]["view_name"]==view,
                      "AB_CASE_ALREADY_CLAIMED",409)
        scope.require(existing[0]["case_state"]=="OPEN","AB_CASE_TERMINAL",409)
        return
    prior=None
    repair=next((item for item in grant["repairs"] if item["track"]==track and item["view"]==view and
                 grant["studies"][item["study"]]==str(rid)),None)
    if grant.get("version")==delivery.VERSION:
        prior=delivery.bind_prior(c,grant,track,rid,view,run_id)
    elif repair is None:
        other=c.execute("SELECT run_id FROM m23_ab_case WHERE track=%s AND research_id=%s AND view_name=%s",
                        (track,rid,view)).fetchone()
        scope.require(not other,"AB_EXISTING_CASE_REQUIRES_REVIEWED_REPAIR",409)
    else:
        prior=repair["prior_run_id"]
        predecessor = repair["prior_campaign"]
        prior_grant = repair["prior_grant_sha256"]
        row = c.execute("SELECT campaign, grant_sha, case_state FROM m23_ab_case WHERE run_id=%s AND "
                        "track=%s AND research_id=%s AND view_name=%s", (prior, track, rid, view)).fetchone()
        scope.require(row and row["case_state"] == repair["prior_state"] and row["grant_sha"] == prior_grant
                      and row["campaign"] == predecessor, "AB_REPAIR_PARENT_MISMATCH", 409)
        trigger = c.execute("SELECT case_state FROM m23_ab_case WHERE run_id=%s AND campaign=%s "
                            "AND grant_sha=%s AND track=%s AND research_id=%s",
                            (repair["trigger_run_id"], predecessor, prior_grant, track, rid)).fetchone()
        valid_states = {"COMPLETE"} if repair["reason"] == "reviewed_finding_defect" else {"BLOCKED", "FAILED"}
        scope.require(trigger and trigger["case_state"] in valid_states, "AB_GENUINE_FAILED_TRIGGER_REQUIRED", 409)
        other=c.execute("SELECT run_id FROM m23_ab_case WHERE prior_run_id=%s",(prior,)).fetchone()
        scope.require(not other,"AB_REPAIR_ALREADY_CLAIMED",409)
    c.execute("INSERT INTO m23_ab_case(run_id,campaign,track,research_id,view_name,grant_sha,prior_run_id)"
              " VALUES (%s,%s,%s,%s,%s,%s,%s)",(run_id,grant["campaign"],track,rid,view,pin,prior))


def wire_cost(body, track):
    limits=delivery.PROJECT_LIMIT if track=="P" else authority.LIMITS[track]
    if track=="P":
        from .m23_project_decision import validate_wire
        validate_wire(body)
    kinds={"project_action"} if track=="P" else authority.KINDS[track]
    allowed={"model","messages","tools","tool_choice","thinking","stream","max_tokens","temperature","top_p"}
    scope.require(isinstance(body,dict) and set(body)<=allowed and body.get("model")==policy.official.MODEL_ID
                  and body.get("stream",False) is False and type(body.get("max_tokens")) is int
                  and 0<body["max_tokens"]<=limits["output_bound"],"AB_INVALID_MODEL_WIRE")
    tools=body.get("tools")
    scope.require(isinstance(tools,list) and 1<=len(tools)<=3 and all(isinstance(t,dict)
                  and t.get("type")=="function" and isinstance(t.get("function"),dict)
                  and t["function"].get("name") in kinds for t in tools),"AB_TOOL_WIRE_NOT_ALLOWED")
    messages=body.get("messages")
    scope.require(isinstance(messages,list) and 1<=len(messages)<=12 and all(isinstance(m,dict) and
                  set(m)=={"role","content"} and m["role"] in {"system","user","assistant"}
                  and isinstance(m["content"],str) for m in messages),"AB_MESSAGE_WIRE_INVALID")
    # The official transport sends this httpx JSON encoding; request creation performs no I/O.
    input_bound=len(httpx.Request("POST",policy.official.ENDPOINT,json=body).content)+256
    scope.require(input_bound<=limits["input_bound"],"AB_COMPLETE_INPUT_BOUND_EXCEEDED",409)
    output_bound=body["max_tokens"]
    return input_bound,output_bound,input_bound*9+output_bound*27


def reserve_in(c, settings, track, run_id, step_key, body, rid, view, *, invocation_id=None):
    scope.require(isinstance(step_key,str) and re.fullmatch("[a-zA-Z0-9_.:-]{1,96}",step_key),"AB_STEP_KEY_INVALID")
    grant,pin=authority.authorized(settings,track,rid,view)
    check_database(c,grant["mode"])
    c.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",(LOCK,))
    bind_case(c,grant,pin,track,run_id,rid,view)
    present=c.execute("SELECT state FROM m23_ab_call WHERE run_id=%s AND step_key=%s",(run_id,step_key)).fetchone()
    scope.require(not present,"AB_STEP_ALREADY_DISPATCHED",409)
    count=c.execute("SELECT count(*) AS n FROM m23_ab_call WHERE run_id=%s",(run_id,)).fetchone()["n"]
    scope.require(count<(delivery.PROJECT_LIMIT if track=="P" else authority.LIMITS[track])["max_calls"],"AB_CASE_CALL_LIMIT",409)
    inp,out,reserved=wire_cost(body,track)
    balance=account(c)
    from .m23_ab_holds import admit_independent
    admit_independent(c, grant, balance, str(run_id), track, str(rid), view)
    scope.require(balance["total_charged_or_reserved_micro_cny"]+reserved<=grant["family_micro_cny"],
                  "AB_SHARED_CNY_CAP",409)
    if grant.get("version")==delivery.VERSION:
        scope.require(all(digest(body)!=h["prompt_sha256"] for h in grant["independent_unknown_holds"]),
                      "DELIVERY_UNKNOWN_WIRE_REPLAY_FORBIDDEN",409)
    uid=invocation_id or str(uuid4())
    c.execute("INSERT INTO m23_ab_call(id,run_id,step_key,prompt_sha,state,input_bound,output_bound,"
              "reserved_micro,charged_micro) VALUES (%s,%s,%s,%s,'DISPATCHED',%s,%s,%s,%s)",
              (uid,run_id,step_key,digest(body),inp,out,reserved,reserved))
    return {"invocation_id":uid,"input_bound":inp,"output_bound":out,"reserved_micro_cny":reserved}


def finish_in(c, invocation_id, answer):
    r=c.execute("SELECT state,input_bound,output_bound,reserved_micro FROM m23_ab_call WHERE id=%s FOR UPDATE",
                (invocation_id,)).fetchone()
    scope.require(r and r["state"]=="DISPATCHED","AB_INVALID_OR_SETTLED_TICKET",409)
    usage=answer.get("usage",{}) if isinstance(answer,dict) else {}
    if not isinstance(usage,dict):usage={}
    i,o,total=(usage.get(k) for k in ("prompt_tokens","completion_tokens","total_tokens"))
    known=all(type(n) is int and 0<=n<2**42 for n in (i,o,total)) and i+o==total and i>0
    model_ok=isinstance(answer,dict) and answer.get("model")==policy.official.MODEL_ID
    confirmed=known and model_ok
    choices=answer.get("choices") if isinstance(answer,dict) else None
    attributable=(model_ok and isinstance(answer.get("id"),str) and 1<=len(answer["id"])<=256
                  and isinstance(choices,list) and len(choices)==1 and isinstance(choices[0],dict)
                  and choices[0].get("finish_reason") in {"stop","tool_calls","length","content_filter"}
                  and isinstance(choices[0].get("message"),dict))
    input_hint=i if type(i) is int and 0<=i<2**42 else 0
    output_hint=o if type(o) is int and 0<=o<2**42 else 0
    over=model_ok and (input_hint>r["input_bound"] or output_hint>r["output_bound"])
    if over:
        state="LIMIT_EXCEEDED"
    elif confirmed:
        state="ACCOUNTED"
    elif attributable:
        state="ACCOUNTED_UPPER"
    else:
        state="USAGE_UNKNOWN" if answer is not None else "UNKNOWN"
    upper=input_hint*9+output_hint*27
    charged=upper if confirmed and not over else max(upper,r["reserved_micro"])
    sha=digest(answer) if answer is not None else None
    c.execute("UPDATE m23_ab_call SET state=%s,charged_micro=%s,input_tokens=%s,output_tokens=%s,response_sha=%s,"
              "settled_at=now() WHERE id=%s",(state,charged,i if known else None,o if known else None,sha,invocation_id))
    return {"state":state,"input_tokens":i if known else None,"output_tokens":o if known else None,
            "conservative_micro_cny":charged,"reserved_micro_cny":r["reserved_micro"],"response_sha256":sha}


def dispatch(settings,track,run_id,step_key,body,resolve,*,rid,view):
    with connection(settings) as c:
        ticket=reserve_in(c,settings,track,run_id,step_key,body,rid,view)
    uid=ticket["invocation_id"]
    try:
        answer=policy.call_provider(resolve,body,uid)
    except Exception:
        with connection(settings) as c:
            finish_in(c,uid,None)
        raise
    with connection(settings) as c:
        result=finish_in(c,uid,answer)
    scope.require(result["state"] in SETTLED,"AB_UNRECONCILED_PROVIDER_RESULT",409)
    return {"answer":answer,"invocation_id":uid,"accounting":result}


def lookup(settings,run_id,step_key):
    """Internal operator/worker lookup. HTTP callers must first authorize the study and run."""
    with connection(settings,write=False) as c:
        return c.execute("SELECT id::text AS invocation_id,state,input_tokens,output_tokens,"
                         "reserved_micro AS reserved_micro_cny,charged_micro AS conservative_micro_cny,"
                         "response_sha AS response_sha256 FROM m23_ab_call WHERE run_id=%s AND step_key=%s",
                         (run_id,step_key)).fetchone()


def mark_terminal(settings,track,run_id,status,*,rid,view):
    scope.require(track in {*authority.SITES,"P"} and status in TERMINAL,"AB_TERMINAL_STATE_INVALID")
    with connection(settings) as c:
        c.execute("UPDATE m23_ab_case SET case_state=%s WHERE run_id=%s AND track=%s AND research_id=%s "
                  "AND view_name=%s AND case_state='OPEN'",(status,run_id,track,rid,view))


def claim_in(c, settings, track, run_id, *, rid, view):
    grant,pin = authority.authorized(settings,track,rid,view)
    check_database(c,grant["mode"])
    c.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",(LOCK,))
    bind_case(c,grant,pin,track,run_id,rid,view)
    return pin


def claim(settings, track, run_id, *, rid, view):
    with connection(settings) as c:
        return claim_in(c,settings,track,run_id,rid=rid,view=view)
