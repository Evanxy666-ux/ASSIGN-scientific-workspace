"""On-demand study progress Agent. Agent checkpoints live in the candidate control database."""
from concurrent.futures import ThreadPoolExecutor
from threading import Lock
from uuid import UUID, uuid4
import json
import re
from fastapi import HTTPException
from .db import json_value
from contextlib import contextmanager
import os
from urllib.parse import urlsplit
from psycopg.rows import dict_row
from .db import bounded_connection
from .m23b_agent import now

@contextmanager
def control(settings, read=False):
    dsn=os.environ.get("ASSIGN_M23_PROJECT_CONTROL_DSN","")
    addr=urlsplit(dsn)
    if not (settings.origin=="http://127.0.0.1:43770" and settings.api_host=="127.0.0.1:43771"
            and os.environ.get("ASSIGN_M23_PROJECT_ENABLED")=="1" and addr.scheme in {"postgres","postgresql"}
            and addr.hostname=="127.0.0.1" and addr.port==43772 and addr.path=="/assign_project_agent_control"
            and not addr.query and not addr.fragment):
        raise HTTPException(403,"PROJECT_CONTROL_SCOPE")
    with bounded_connection(dsn,row_factory=dict_row) as c,c.transaction():
        if read:c.execute("SET TRANSACTION READ ONLY")
        yield c
from .m23_project_read_binding import review_admission
from . import m23_project_decision as policy
from . import m23_ab_budget as budget, m23_ab_scope as grants
from ..runtime_windows import RUNTIME, file_lease, LockBusy
from ..providers.openai_compatible import TransportUnknown
from ..scientific.contracts import digest

SCHEMA = """
CREATE TABLE IF NOT EXISTS m23_project_run (
    id uuid PRIMARY KEY, study_id uuid NOT NULL, grant_sha text NOT NULL, view_name text NOT NULL,
    state jsonb NOT NULL, UNIQUE (study_id,grant_sha,view_name)
);
CREATE TABLE IF NOT EXISTS m23_project_event (
    run_id uuid NOT NULL REFERENCES m23_project_run(id), rev integer NOT NULL,
    event text NOT NULL, recorded_at timestamptz NOT NULL DEFAULT now(), detail jsonb NOT NULL,
    PRIMARY KEY (run_id,rev)
);
"""
TERMINAL={"COMPLETE","AWAIT_HUMAN","BLOCKED","RECONCILE"}

def need(ok, code):
    if not ok:raise HTTPException(409,code)

def load(c,rid,aid,write=False):
    row=c.execute("SELECT state FROM m23_project_run WHERE id=%s AND study_id=%s"+(" FOR UPDATE" if write else ""),
                  (aid,rid)).fetchone()
    if not row:raise HTTPException(404,"PROJECT_RUN_NOT_FOUND")
    return row["state"]

def persist(c,s,event,detail):
    s["checkpoint"]+=1;s["updated_at"]=now()
    c.execute("UPDATE m23_project_run SET state=%s WHERE id=%s",(json_value(s),s["id"]))
    c.execute("INSERT INTO m23_project_event(run_id,rev,event,detail) VALUES (%s,%s,%s,%s)",
              (s["id"],s["checkpoint"],event,json_value(detail)))

def verify_project_decision(settings,*,rid,agent_run_id,decision_id,observation_id,operation_id,action="recover_registration"):
    with control(settings,True) as c:s=load(c,rid,agent_run_id)
    pending=s.get("apply")
    need(pending and pending["id"]==str(decision_id) and pending["action"]==action and
         pending["observation_id"]==observation_id and pending["operation_id"]==str(operation_id)
         and s["status"]=="RUNNING","PROJECT_RECOVERY_REQUIRES_MODEL_DECISION")
    _,pin=grants.authorized(settings,"P",rid,s["view"])
    need(pin==s["grant_sha"],"PROJECT_GRANT_CHANGED")
    a=budget.lookup(settings,agent_run_id,pending["step_key"])
    need(a and a["state"] in budget.SETTLED and str(a["invocation_id"])==pending["invocation_id"]
         and a["response_sha256"]==pending["response_sha256"],"PROJECT_DECISION_UNVERIFIED")
    return {"source":"REAL_PROVIDER","verified":True,"invocation_id":pending["invocation_id"],"grant_sha256":pin}

def reuse_existing(state, text, intents):
    if state["objective"].strip() != text or state["intents"] != intents:
        raise HTTPException(409, {"code":"PROJECT_AUTHORIZED_RUN_ALREADY_EXISTS", "existing_run_id":state["id"]})
    return state, False


def create(settings, data, rid, text, *, provider_ready):
    scope=data.scope_for(settings,rid);view=scope["view"]
    admission=review_admission(settings,rid,view)
    pin=admission["grant_sha256"]
    text=text.strip()
    intents=policy.intentions(text)
    need(not re.search(r"(?i)sk-[\w-]+|bearer\s+\S+|-----BEGIN|(?:api[_ -]?key|password|cookie)\s*[:=]",text),
         "PROJECT_PRIVATE_VALUE_NOT_ACCEPTED")
    uid=str(uuid4())
    s={"id":uid,"study":str(rid),"view":view,"version":scope["dataset_version"],"grant_sha":pin,
       "objective":text,"intents":intents,"status":"READY","checkpoint":0,"updated_at":now(),
       "observations":[],"decisions":[],"calls":[],"pending":None,"received":None,"apply":None,"feedback":"","conclusion":None}
    with control(settings) as c:
        if not admission["may_create"] or not provider_ready:
            row=c.execute("SELECT id,state FROM m23_project_run WHERE study_id=%s AND grant_sha=%s AND view_name=%s",
                          (rid,pin,view)).fetchone()
            if row:
                old=row["state"]
                expected=admission.get("registered_run_id")
                need((expected is None or str(row["id"])==str(expected)) and old["id"]==str(row["id"])
                     and old["study"]==str(rid) and old["view"]==view and old["grant_sha"]==pin
                     and old["version"]==scope["dataset_version"],"PROJECT_ARCHIVED_RUN_BINDING_MISMATCH")
                return reuse_existing(old,text,intents)
            need(admission["may_create"],"PROJECT_ARCHIVED_RUN_BINDING_MISMATCH")
            raise HTTPException(409,"BYOK_KEY_REQUIRED")
        created=c.execute("INSERT INTO m23_project_run(id,study_id,grant_sha,view_name,state) VALUES(%s,%s,%s,%s,%s) "
                          "ON CONFLICT(study_id,grant_sha,view_name) DO NOTHING RETURNING id",
                          (uid,rid,pin,view,json_value(s))).fetchone()
        if not created:
            row=c.execute("SELECT id,state FROM m23_project_run WHERE study_id=%s AND grant_sha=%s AND view_name=%s",
                          (rid,pin,view)).fetchone()
            old=row["state"]
            need(old["id"]==str(row["id"]) and old["study"]==str(rid) and old["view"]==view
                 and old["grant_sha"]==pin and old["version"]==scope["dataset_version"],
                 "PROJECT_ARCHIVED_RUN_BINDING_MISMATCH")
            return reuse_existing(old,text,intents)
        persist(c,s,"OBJECTIVE",{"intents":intents,"dataset_version":scope["dataset_version"],"trigger":"USER_REQUEST"})
    return s,True

def safe_reply(answer):
    """Retain only the bounded, plain model function arguments before interpreting them."""
    choices=answer.get("choices") if isinstance(answer,dict) else None
    if not isinstance(choices,list) or len(choices)!=1:return {"choices":[]}
    c=choices[0];calls=c.get("message",{}).get("tool_calls") or []
    if len(calls)!=1:return {"choices":[{"finish_reason":c.get("finish_reason"),"message":{"tool_calls":[]}}]}
    f=calls[0].get("function",{});args=f.get("arguments","")
    if not isinstance(args,str) or len(args)>4800 or re.search(r"(?i)sk-[\w-]+|bearer\s+\S+|-----BEGIN|https?://",args):
        args="{}"
    return {"choices":[{"finish_reason":c.get("finish_reason"),"message":{"tool_calls":[
        {"function":{"name":"project_action" if f.get("name")=="project_action" else None,"arguments":args}}]}}]}

class Runner:
    def __init__(self,settings,vault,data=None,meter=budget):
        if data is None:from . import m23_project_progress_data as data
        self.settings,self.vault,self.data,self.meter=settings,vault,data,meter
        self.pool=ThreadPoolExecutor(max_workers=1,thread_name_prefix="assign-project-progress")
        self.lock=Lock();self.active=set()
    def schedule(self,rid,aid,sid):
        with self.lock:
            if aid in self.active:return
            self.active.add(aid);self.pool.submit(self.drive,rid,aid,sid)
    def read(self,rid,aid):
        with control(self.settings,True) as c:return load(c,rid,aid)
    def save(self,rid,aid,event,detail,**fields):
        with control(self.settings) as c:
            s=load(c,rid,aid,True);s.update(fields);persist(c,s,event,detail)
        return s
    def model_step(self,s,sid,limits):
        aid,rid=s["id"],s["study"]
        if not self.vault.status(sid)["configured"]:
            return self.save(rid,aid,"SESSION_REQUIRED",{},status="WAITING_SESSION")
        wire=policy.build_wire(s,limits);policy.validate_wire(wire)
        key="project-"+str(len(s["calls"])+1)
        if s["pending"]:
            old=self.meter.lookup(self.settings,aid,key)
            if old:return self.save(rid,aid,"RECONCILE",{},status="RECONCILE",reason="PROJECT_PRIOR_DISPATCH_EXISTS")
            need(s["pending"]=={"key":key,"wire_sha":digest(wire)},"PROJECT_INTENT_CHANGED")
        else:self.save(rid,aid,"MODEL_INTENT",{"offered":policy.actions(s)},pending={"key":key,"wire_sha":digest(wire)},status="RUNNING")
        packet=self.meter.dispatch(self.settings,"P",aid,key,wire,lambda _:self.vault.acquire(sid),rid=rid,view=s["view"])
        a=packet["accounting"];need(a["state"] in self.meter.SETTLED,"PROJECT_PROVIDER_UNRESOLVED")
        rec={"step_key":key,"invocation_id":str(packet["invocation_id"]),"accounting":a,"offered":policy.actions(s)}
        return self.save(rid,aid,"MODEL_RECEIVED",rec,pending=None,received=safe_reply(packet["answer"]),
                         calls=[*s["calls"],rec],status="RUNNING")
    def decide(self,s):
        try:d=policy.decode(s["received"],s)
        except HTTPException as e:
            feedback=e.detail if e.detail in policy.FEEDBACK else "PROJECT_MODEL_FORMAT"
            return self.save(s["study"],s["id"],"DECISION_REJECTED",{"reason":feedback,"submission":s["received"]},
                             feedback=feedback,received=None)
        call=s["calls"][-1];raw=next((x["raw"] for x in reversed(s["observations"]) if "raw" in x),{})
        d.update(id=str(uuid4()),step_key=call["step_key"],invocation_id=call["invocation_id"],
                 response_sha256=call["accounting"]["response_sha256"],observation_id=raw.get("observation_id"),
                 operation_id=raw.get("operation_id"))
        return self.save(s["study"],s["id"],"MODEL_DECISION",d,decisions=[*s["decisions"],d],apply=d,received=None,feedback="")
    def apply_decision(self,s):
        rid,aid,d=s["study"],s["id"],s["apply"];a=d["action"]
        if a in {"report_progress","request_review"}:
            return self.save(rid,aid,"MODEL_CONCLUSION",d,apply=None,conclusion=d,
                             status="COMPLETE" if a=="report_progress" else "AWAIT_HUMAN")
        current=next((v["raw"] for v in reversed(s["observations"]) if "raw" in v),{})
        target=current.get("job_id")
        if a=="recover_registration":
            result=self.data.recover_registration(self.settings,rid,agent_run_id=aid,decision_id=d["id"],
                observation_id=d["observation_id"],operation_id=d["operation_id"])
            need(result.get("job_id")==target and str(result.get("operation_id"))==str(d["operation_id"]),
                 "PROJECT_RECOVERY_WRONG_JOB")
            need(result.get("status")=="RECOVERED" and result.get("registration_receipt_id") and
                 result.get("result_sha256")==current.get("result_sha256") and current.get("result_sha256")
                 and result["facts"].get("registration_complete"),"PROJECT_RECOVERY_RECEIPT_MISSING")
            observation={"result_sha256":result["result_sha256"],"action":a,"operation_ack":True,"job_id":target,"operation_id":d["operation_id"],
                         "receipt_id":result.get("registration_receipt_id"),"decision_id":d["id"]}
        else:
            if a=="inspect_progress":raw=self.data.inspect(self.settings,rid)
            else:
                method={"track_job":self.data.track,"reconcile_job":self.data.reconcile,"readback":self.data.readback}[a]
                raw=method(self.settings,rid,task_id=target)
            need(str(raw["study_id"])==rid and raw["view"]==s["view"] and raw["dataset_version"]==s["version"],
                 "PROJECT_DATASET_CHANGED")
            policy.safe_observation(raw)
            if target:need(raw.get("job_id")==target,"PROJECT_OBSERVATION_WRONG_JOB")
            if s["observations"] and s["observations"][-1].get("operation_ack"):
                ack=s["observations"][-1]
                need(a=="readback" and ack["job_id"]==raw.get("job_id") and
                     ack["receipt_id"]==raw.get("registration_receipt_id") and
                     ack["result_sha256"]==raw.get("result_sha256") and ack["operation_id"]==raw.get("operation_id")
                     and raw["facts"].get("registration_complete"),"PROJECT_READBACK_UNVERIFIED")
            observation={"action":a,"raw":raw,"decision_id":d["id"]}
        return self.save(rid,aid,"TOOL_OBSERVATION",observation,observations=[*s["observations"],observation],apply=None)
    def drive(self,rid,aid,sid):
        try:
            with file_lease(RUNTIME/"locks"/("project-progress-"+aid+".lock"),timeout=0):
                while True:
                    s=self.read(rid,aid)
                    if s["status"] in TERMINAL:return
                    g,pin=grants.authorized(self.settings,"P",rid,s["view"]);need(pin==s["grant_sha"],"PROJECT_GRANT_CHANGED")
                    limits=g["limits"]["P"]
                    if s.get("apply"):s=self.apply_decision(s)
                    elif s.get("received"):s=self.decide(s)
                    elif len(s["calls"])>=limits["max_calls"]:
                        s=self.save(rid,aid,"LIMIT",{},status="BLOCKED",reason="PROJECT_CALL_LIMIT")
                    else:s=self.model_step(s,sid,limits)
                    if s["status"]=="WAITING_SESSION":return
                    if s["status"] in TERMINAL:
                        if s["status"]!="RECONCILE":self.meter.mark_terminal(self.settings,"P",aid,
                            "COMPLETE" if s["status"]=="COMPLETE" else "BLOCKED",rid=rid,view=s["view"])
                        return
        except LockBusy:return
        except Exception as err:
            state=self.read(rid,aid);pending=state.get("pending")
            existing=self.meter.lookup(self.settings,aid,pending["key"]) if pending else None
            code=err.detail if isinstance(err,HTTPException) and isinstance(err.detail,str) else "PROJECT_WORKER_INTERRUPTED"
            detail=err.diagnostic if isinstance(err,TransportUnknown) else {}
            self.save(rid,aid,"SAFE_STOP",{"reason":code,**detail},status="RECONCILE" if existing or state.get("apply") else "BLOCKED",reason=code)
        finally:
            with self.lock:self.active.discard(aid)
    def shutdown(self):self.pool.shutdown(wait=True,cancel_futures=False)
