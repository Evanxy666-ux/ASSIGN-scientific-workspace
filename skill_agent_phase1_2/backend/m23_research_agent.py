"""Loopback, study-scoped read-only agent with a separate durable audit/budget authority."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
from uuid import UUID,uuid4

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse
from psycopg.rows import dict_row
from pydantic import Field

from . import m23_agent_policy as policy
from . import m23_agent_evidence as evidence
from .config import Settings
from .db import bounded_connection,json_value
from .models import StrictModel
from .security import COOKIE
from ..providers import deepseek_official as official
from ..scientific.contracts import digest

ROOT="/api/v1/researches/{rid}/cpu/research-agent"


@contextmanager
def audit(settings,write=True):
    with bounded_connection(policy.audit_dsn(settings),row_factory=dict_row) as c:
        with c.transaction():
            if write:
                c.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",(policy.CAMPAIGN,))
            else:
                c.execute("SET TRANSACTION READ ONLY")
            yield c


def install_schema(settings):
    with audit(settings) as c:
        c.execute(Path(__file__).with_name("m23_agent_schema.sql").read_text("utf-8"))
        c.execute(Path(__file__).with_name("m23_ab_budget.sql").read_text("utf-8"))


class Objective(StrictModel):
    objective:str=Field(min_length=1,max_length=600)


def command_key(request):
    key=request.headers.get("idempotency-key","")
    policy.reject(re.fullmatch(r"[A-Za-z0-9_-]{8,120}",key),"IDEMPOTENCY_KEY_REQUIRED",422)
    return key


def claim_command(c,rid,action,key,body):
    sha=digest(body)
    stored=c.execute("INSERT INTO m23_agent_command(run_id,action,key,content_sha) VALUES(%s,%s,%s,%s) "
        "ON CONFLICT DO NOTHING RETURNING content_sha",(rid,action,key,sha)).fetchone()
    if not stored:
        existing=c.execute("SELECT content_sha FROM m23_agent_command WHERE run_id=%s AND action=%s AND key=%s",
            (rid,action,key)).fetchone()
        policy.reject(existing and existing["content_sha"]==sha,"AGENT_COMMAND_KEY_CONFLICT",409)
    return bool(stored)


def save(c,s,action,detail):
    s["checkpoint"]+=1
    s["updated_at"]=policy.timestamp()
    c.execute("UPDATE m23_agent_run SET state=%s,updated_at=now() WHERE id=%s",(json_value(s),s["id"]))
    c.execute("INSERT INTO m23_agent_event(run_id,revision,action,record) VALUES(%s,%s,%s,%s)",
              (s["id"],s["checkpoint"],action,json_value(detail)))


def load(c,rid,aid,view,pin):
    row=c.execute("SELECT state FROM m23_agent_run WHERE id=%s AND research_id=%s AND view_name=%s "
                  "AND campaign=%s AND grant_sha=%s",(aid,rid,view,policy.CAMPAIGN,pin)).fetchone()
    policy.reject(row,"AGENT_RUN_NOT_FOUND",404)
    return row["state"]


def public(c,state):
    value={k:v for k,v in state.items() if k!="pending"}
    # A billed invocation can finish without an accepted decision. Scope its receipt to this run.
    rows = c.execute("""
        SELECT i.id::text, i.ordinal, i.state, i.response_sha AS response_sha256,
               i.accounting->'input_tokens' AS input_tokens, i.accounting->'output_tokens' AS output_tokens,
               i.accounting->'conservative_cost_micro_CNY' AS cost,
               i.reserve_tokens, i.reserve_micro_cny
          FROM m23_agent_invocation i JOIN m23_agent_run r ON r.id=i.run_id AND r.campaign=i.campaign
         WHERE r.id=%s AND r.research_id=%s AND r.view_name=%s AND r.campaign=%s ORDER BY i.ordinal
        """, (state["id"],state["research_id"],state["view"],policy.CAMPAIGN)).fetchall()
    value["invocations"] = []
    value.setdefault("decision_issue", None)
    for row in rows:
        pending = row["state"] in {"INTENT","DISPATCHED","UNKNOWN"}
        usage = None
        if row["state"] == "ACCOUNTED" and all(type(row[k]) is int for k in ("input_tokens","output_tokens","cost")):
            usage = {"input_tokens":row["input_tokens"], "output_tokens":row["output_tokens"],
                     "conservative_cost_micro_CNY":row["cost"]}
        value["invocations"].append({
            "id":row["id"], "ordinal":row["ordinal"], "state":row["state"], "response_sha256":row["response_sha256"],
            "usage":usage, "unsettled_reserved_tokens":row["reserve_tokens"] if pending else 0,
            "unsettled_reserved_micro_CNY":row["reserve_micro_cny"] if pending else 0})
    prefix=f"/api/v1/researches/{state['research_id']}/cpu/research-agent/runs/{state['id']}/sources"
    value["evidence"]=[{**e,"href":prefix+"/"+e["id"]} for e in state["evidence"]]
    if state["status"]=="PLANNING":
        old=c.execute("SELECT state,now()-started_at>interval '120 seconds' AS stale FROM m23_agent_invocation "
                      "WHERE id=%s",(state["pending"],)).fetchone()
        if old and (old["state"]=="UNKNOWN" or old["stale"]):
            value["status"]="RECONCILE";value["reason"]="AGENT_INCOMPLETE_INVOCATION_NO_RESEND"
    return value


def create(db,rid,objective,key):
    g,view,pin=policy.grant(db.settings,rid)
    obj=objective.strip()
    policy.reject(hashlib.sha256(obj.encode()).hexdigest() in g["objectives_sha256"],"AGENT_OBJECTIVE_NOT_APPROVED")
    with audit(db.settings) as c:
        existing=c.execute("SELECT state,grant_sha FROM m23_agent_run WHERE campaign=%s AND research_id=%s AND view_name=%s",
                           (policy.CAMPAIGN,rid,view)).fetchone()
        if existing:
            policy.reject(existing["grant_sha"]==pin and existing["state"]["objective"]==obj,"AGENT_CASE_ALREADY_CLAIMED",409)
            return public(c,existing["state"])
        n=c.execute("SELECT count(*) n FROM m23_agent_run WHERE campaign=%s",(policy.CAMPAIGN,)).fetchone()["n"]
        policy.reject(n<3,"AGENT_CAMPAIGN_RUN_LIMIT",409)
        target,inventory=evidence.read_tool(db,rid,"inventory")
        aid=str(uuid4());s={"id":aid,"research_id":str(rid),"objective":obj,"objective_version":1,"view":view,
            "target":target,"status":"READY","checkpoint":0,"updated_at":policy.timestamp(),"inventory":inventory,
            "plan":["核对研究内的已登记证据","按证据缺口选择读取工具","引用原件并说明预测局限"],
            "receipts":[{"tool":"inventory","evidence_ids":[],"summary":"已核对本研究的登记清单","coverage":"COMPLETE"}],
            "evidence":[],"claims":[],"decisions":[],"call_count":0,"pending":None,"reason":None}
        c.execute("INSERT INTO m23_agent_run(id,research_id,view_name,campaign,grant_sha,state) VALUES(%s,%s,%s,%s,%s,%s)",
                  (aid,rid,view,policy.CAMPAIGN,pin,json_value(s)))
        claim_command(c,aid,"create",key,{"objective":obj})
        save(c,s,"OBJECTIVE",{"objective":obj,"grant":pin,"inventory":inventory})
        return public(c,s)


def control(db,rid,aid,operation,key):
    _,view,pin=policy.grant(db.settings,rid,check_time=operation!="revoke")
    with audit(db.settings) as c:
        s=load(c,rid,aid,view,pin)
        if not claim_command(c,aid,operation,key,{}):return public(c,s)
        if operation=="revoke":s["status"]="REVOKED"
        elif operation=="pause":
            policy.reject(s["status"] in {"READY","PLANNING","PAUSED"},"AGENT_PAUSE_STATE",409)
            s["status"]="PAUSED"
        elif operation=="resume":
            policy.reject(s["status"]=="PAUSED" and not s["pending"],"AGENT_RECONCILE_BEFORE_RESUME",409)
            s["status"]="READY"
        save(c,s,operation.upper(),{"status":s["status"]})
        return public(c,s)


def resolver(vault,request,g):
    if g["credential_reference"]==official.CREDENTIAL_REFERENCE:return official.configured_credential
    sid=request.cookies.get(COOKIE)
    policy.reject(vault.status(sid)["configured"],"AGENT_SESSION_CREDENTIAL_REQUIRED",409)
    return lambda reference: vault.acquire(sid)


def reserve(c,s,body):
    cap=c.execute("SELECT count(*) AS calls, coalesce(sum(reserve_tokens),0) AS tokens, "
        "coalesce(sum(reserve_micro_cny),0) AS money, count(*) FILTER(WHERE state IN ('INTENT','DISPATCHED','UNKNOWN')) AS open "
        "FROM m23_agent_invocation WHERE campaign=%s",(policy.CAMPAIGN,)).fetchone()
    policy.reject(cap["open"]==0,"AGENT_INVOCATION_IN_FLIGHT_OR_UNRECONCILED",409)
    policy.reject(s["call_count"]<3 and cap["calls"]<9 and cap["tokens"]+policy.TOKEN_RESERVE<=63000
                  and cap["money"]+policy.MICRO_YUAN_RESERVE<=10_000_000,"AGENT_RESOURCE_LIMIT",409)
    invocation=str(uuid4());s["pending"]=invocation;s["status"]="PLANNING";s["call_count"]+=1
    c.execute("INSERT INTO m23_agent_invocation(id,campaign,run_id,ordinal,state,prompt_sha,reserve_tokens,reserve_micro_cny) "
              "VALUES(%s,%s,%s,%s,'INTENT',%s,%s,%s)",(invocation,policy.CAMPAIGN,s["id"],s["call_count"],digest(body),
                                                      policy.TOKEN_RESERVE,policy.MICRO_YUAN_RESERVE))
    save(c,s,"INTENT",{"id":invocation,"request_sha256":digest(body),"reserve_micro_CNY":policy.MICRO_YUAN_RESERVE})
    return invocation


def step(db,vault,request,rid,aid,key):
    g,view,pin=policy.grant(db.settings,rid)
    with audit(db.settings) as c:
        s=load(c,rid,aid,view,pin)
        if not claim_command(c,aid,"step",key,{}):return public(c,s)
        policy.reject(s["status"]=="READY" and not s["pending"],"AGENT_NOT_READY",409)
        body=policy.request_body(s)
        resolve=resolver(vault,request,g)
        # Verify currency and actual model before claiming a paid invocation.
        try:meta=policy.provider_probe(resolve)
        except HTTPException:raise
        except Exception:raise HTTPException(409,"AGENT_OFFICIAL_PREFLIGHT_UNAVAILABLE") from None
        invocation=reserve(c,s,body)
    with audit(db.settings) as c:
        s=load(c,rid,aid,view,pin)
        try:
            _,_,current=policy.grant(db.settings,rid)
            policy.reject(current==pin,"AGENT_GRANT_CHANGED")
        except HTTPException:
            s["status"]="REVOKED"
        if s["status"]!="PLANNING":
            c.execute("UPDATE m23_agent_invocation SET state='CANCELLED_BEFORE_SEND',reserve_micro_cny=0,reserve_tokens=0 "
                      "WHERE id=%s AND state='INTENT'",(invocation,))
            s["pending"]=None;save(c,s,"NO_DISPATCH",{"id":invocation})
            return public(c,s)
        c.execute("UPDATE m23_agent_invocation SET state='DISPATCHED' WHERE id=%s AND state='INTENT'",(invocation,))
    try:
        answer=policy.call_provider(resolve,body,invocation)
        usage=policy.response_usage(answer)
        response_sha=digest(answer)
    except Exception:
        with audit(db.settings) as c:
            s=load(c,rid,aid,view,pin)
            c.execute("UPDATE m23_agent_invocation SET state='UNKNOWN' WHERE id=%s",(invocation,))
            if s["status"]=="PLANNING":s["status"]="RECONCILE"
            s["reason"]="AGENT_PROVIDER_UNKNOWN_NO_RESEND"
            save(c,s,"UNKNOWN",{"id":invocation,"no_resend":True})
            return public(c,s)
    with audit(db.settings) as c:
        s=load(c,rid,aid,view,pin)
        c.execute("UPDATE m23_agent_invocation SET state='ACCOUNTED',accounting=%s,response_sha=%s WHERE id=%s",
            (json_value(usage),response_sha,invocation))
        s["pending"]=None
        try:
            _,_,active_pin=policy.grant(db.settings,rid)
            policy.reject(active_pin==pin,"AGENT_GRANT_CHANGED")
        except HTTPException:
            s["status"]="REVOKED"
        if s["status"]!="PLANNING":
            save(c,s,"LATE_RESPONSE_DISCARDED",{"id":invocation,"usage":usage})
            return public(c,s)
        try:
            choice=answer["choices"][0]
            policy.reject(choice["finish_reason"]=="stop","AGENT_DECISION_INCOMPLETE",409)
            try:
                content=json.loads(choice["message"]["content"])
            except (TypeError, json.JSONDecodeError) as invalid_content:
                category="INVALID_JSON" if isinstance(invalid_content,json.JSONDecodeError) else "CONTENT_TYPE"
                s["decision_issue"]={"shape":"unparsed","category":category}
                raise
            try:
                # The current invocation was counted at reservation; validate the same step the model saw.
                decision,ids=policy.decision(content,s,remaining=4-s["call_count"])
            except HTTPException as rejection:
                s["decision_issue"]=policy.decision_issue(content,rejection.detail)
                raise
            s["decisions"].append({"action":decision["action"],"tool":decision.get("tool"),"summary":decision["summary"],
                                   "invocation_id":invocation,"usage":usage})
            if decision["action"]=="TOOL":
                policy.reject(s["call_count"]<3,"AGENT_FINAL_DECISION_REQUIRED",409)
                tool=decision["tool"];facts,truncated=evidence.read_tool(db,rid,tool,g["bindings"].get(str(rid)))
                known={e["id"] for e in s["evidence"]}
                s["evidence"].extend(e for e in facts if e["id"] not in known)
                s["receipts"].append({"tool":tool,"evidence_ids":[e["id"] for e in facts],"summary":decision["summary"],
                                      "coverage":"PARTIAL" if truncated else "COMPLETE"})
                s["plan"]=[r["summary"] for r in s["receipts"]]+["依据本轮证据选择下一步"]
                s["status"]="READY"
            elif decision["action"]=="COMPLETE":
                observed={e["id"]:e for e in s["evidence"]}
                s["claims"]=[{"text":observed[i]["text"],"evidence_ids":[i]} for i in ids]
                s["status"]="COMPLETE";s["plan"]=[r["summary"] for r in s["receipts"]]+["已生成带来源的科研结论"]
            else:
                s["status"]="BLOCKED";s["reason"]="AGENT_HUMAN_REVIEW"
        except (KeyError,IndexError,ValueError,TypeError,HTTPException) as ex:
            s["status"]="BLOCKED";s["reason"]=ex.detail if isinstance(ex,HTTPException) else "AGENT_RESPONSE_OR_EVIDENCE_INVALID"
            if s["reason"]=="AGENT_DECISION_INCOMPLETE":
                s["decision_issue"]={"shape":"unparsed","category":"RESPONSE_INCOMPLETE"}
        save(c,s,"VERIFY",{"status":s["status"],"response_sha":response_sha,"usage":usage,
                           "decision_issue":s.get("decision_issue"),
                           "account_preflight":meta,"price_source":g["price_evidence_sha256"]})
        return public(c,s)


def router(db,vault):
    api=APIRouter(prefix=ROOT)
    @api.get("")
    def listing(rid:UUID,request:Request):
        try:g,view,pin=policy.grant(db.settings,rid)
        except HTTPException as error:
            return {"research_id":str(rid),"enabled":False,"provider_ready":False,"runs":[],"reason":error.detail}
        with audit(db.settings,False) as c:
            items=c.execute("SELECT state FROM m23_agent_run WHERE research_id=%s AND view_name=%s AND grant_sha=%s "
                            "ORDER BY updated_at DESC LIMIT 12",(rid,view,pin)).fetchall()
        present=(vault.status(request.cookies.get(COOKIE))["configured"] if g["credential_reference"]=="session-vault"
                 else "ASSIGN_DEEPSEEK_API_KEY" in os.environ)
        return {"research_id":str(rid),"enabled":True,"provider_ready":present,
                "credential_mode":"session-vault" if g["credential_reference"]=="session-vault" else "configured-reference",
                "runs":[
            {k:r["state"][k] for k in ("id","objective","status","updated_at")} for r in items]}
    @api.post("/runs")
    def new(rid:UUID,body:Objective,request:Request):
        return create(db,rid,body.objective,command_key(request))
    @api.get("/runs/{aid}")
    def get(rid:UUID,aid:UUID):
        _,view,pin=policy.grant(db.settings,rid)
        with audit(db.settings,False) as c:return public(c,load(c,rid,aid,view,pin))
    @api.get("/runs/{aid}/sources/{eid}")
    def reference(rid:UUID,aid:UUID,eid:str):
        g,view,pin=policy.grant(db.settings,rid)
        with audit(db.settings) as c:
            s=load(c,rid,aid,view,pin)
            policy.reject(s["status"]!="REVOKED","AGENT_RUN_REVOKED")
            item=next((e for e in s["evidence"] if e["id"]==eid),None)
            tool=next((r["tool"] for r in s["receipts"] if eid in r["evidence_ids"]),None)
            policy.reject(item and tool in evidence.TOOLS,"AGENT_SOURCE_NOT_FOUND",404)
            fresh,_=evidence.read_tool(db,rid,tool,g["bindings"].get(str(rid)))
            policy.reject(any(e==item for e in fresh),"AGENT_SOURCE_VERSION_CHANGED",409)
            return RedirectResponse(item["href"],status_code=303)
    @api.post("/runs/{aid}/step")
    def run(rid:UUID,aid:UUID,request:Request):
        return step(db,vault,request,rid,aid,command_key(request))
    @api.post("/runs/{aid}/{operation}")
    def change(rid:UUID,aid:UUID,operation:str,request:Request):
        policy.reject(operation in {"pause","resume","revoke"},"AGENT_ACTION_UNKNOWN",404)
        return control(db,rid,aid,operation,command_key(request))
    return api


if __name__=="__main__":
    import sys
    if sys.argv[1:]!=["install-audit-schema"]:raise SystemExit("Expected: install-audit-schema")
    install_schema(Settings.environment())
