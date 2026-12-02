"""Candidate contact Agent with a durable control log separate from the scientific databases."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from threading import Event, Lock
import os
import time
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from fastapi import HTTPException
from psycopg.rows import dict_row

from .db import bounded_connection, json_value
from .m23b_agent_decision import QUESTION, STUDY, CASES, scoped, wire, decode, check
from ..scientific.contracts import digest
from ..providers.openai_compatible import TransportUnknown
from ..runtime_windows import RUNTIME, LockBusy, file_lease

TERMINAL = {"COMPLETE","STOPPED","AWAIT_HUMAN","BLOCKED","RECONCILE"}
SCHEMA = """
CREATE TABLE IF NOT EXISTS m23b_agent_run(
    id uuid PRIMARY KEY,study_id uuid NOT NULL,case_id text NOT NULL,version text NOT NULL,
    objective text NOT NULL,creation_key text NOT NULL,state jsonb NOT NULL,grant_sha text NOT NULL
);
ALTER TABLE m23b_agent_run ADD COLUMN IF NOT EXISTS grant_sha text;
ALTER TABLE m23b_agent_run DROP CONSTRAINT IF EXISTS m23b_agent_run_study_id_case_id_version_objective_key;
CREATE UNIQUE INDEX IF NOT EXISTS m23b_agent_scope_key ON m23b_agent_run(study_id,case_id,version,objective,grant_sha);
CREATE TABLE IF NOT EXISTS m23b_agent_event(
    run_id uuid REFERENCES m23b_agent_run(id),rev integer,event text NOT NULL,
    data jsonb NOT NULL,at timestamptz NOT NULL DEFAULT now(),PRIMARY KEY(run_id,rev)
);
CREATE TABLE IF NOT EXISTS m23b_decision(
    decision_id uuid PRIMARY KEY,agent_run_id uuid NOT NULL REFERENCES m23b_agent_run(id),
    ordinal integer NOT NULL,case_id text NOT NULL,observation_id text NOT NULL,action text NOT NULL,
    source text NOT NULL,invocation_id uuid NOT NULL,verified boolean NOT NULL,body jsonb NOT NULL,
    UNIQUE(agent_run_id,ordinal),UNIQUE(invocation_id)
);
"""


def now():
    return datetime.now(timezone.utc).isoformat()


def control_dsn(settings):
    origins={"http://127.0.0.1:43770"}
    if os.environ.get("ASSIGN_M23B_ENGINEERING")=="1":
        origins.add("http://127.0.0.1:44770")
    check(settings.origin in origins and os.environ.get("ASSIGN_M23B_ENABLED")=="1","CONTACT_CANDIDATE_REQUIRED")
    dsn=os.environ.get("ASSIGN_M23B_CONTROL_DSN","")
    u=urlsplit(dsn)
    port=43772 if settings.origin.endswith(":43770") else 44772
    check(u.scheme in ("postgres","postgresql") and u.hostname=="127.0.0.1" and u.port==port
          and u.path=="/assign_m23b_control" and not u.query and not u.fragment,"CONTACT_CONTROL_DATABASE_REQUIRED")
    return dsn


@contextmanager
def control(settings,read=False):
    with bounded_connection(control_dsn(settings),row_factory=dict_row) as c, c.transaction():
        if read:c.execute("SET TRANSACTION READ ONLY")
        yield c


def install_control(settings):
    with control(settings) as c:c.execute(SCHEMA)


def load(c,rid,aid,write=False):
    row=c.execute("SELECT state FROM m23b_agent_run WHERE study_id=%s AND id=%s"+(" FOR UPDATE" if write else ""),
                  (rid,aid)).fetchone()
    if not row:raise HTTPException(404,"CONTACT_AGENT_NOT_FOUND")
    return row["state"]


def commit(c,state,event,detail):
    state["checkpoint"]+=1;state["updated_at"]=now()
    c.execute("UPDATE m23b_agent_run SET state=%s WHERE id=%s",(json_value(state),state["id"]))
    c.execute("INSERT INTO m23b_agent_event(run_id,rev,event,data) VALUES(%s,%s,%s,%s)",
              (state["id"],state["checkpoint"],event,json_value(detail)))


def create(settings,science,rid,case,question,key,*,grant_pin):
    check(len(grant_pin)==64 and all(c in "0123456789abcdef" for c in grant_pin),"CONTACT_GRANT_PIN_REQUIRED")
    check(str(rid)==STUDY and case in CASES and question==QUESTION,"CONTACT_BOUND_OBJECTIVE_REQUIRED")
    observation=scoped(science.inspect(settings,case))
    check(observation["case_id"]==case,"CONTACT_CASE_MISMATCH")
    aid=str(uuid4());state={"id":aid,"study":str(rid),"case_id":case,"objective":question,
          "dataset_version":observation["dataset_version"],"grant_sha":grant_pin,"status":"READY","phase":"SELECT","checkpoint":0,
          "updated_at":now(),"observation":observation,"decisions":[],"requests":[],"reason":None,"feedback":""}
    with control(settings) as c:
        row=c.execute("INSERT INTO m23b_agent_run(id,study_id,case_id,version,objective,creation_key,state,grant_sha)"
            " VALUES(%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(study_id,case_id,version,objective,grant_sha) DO NOTHING RETURNING id",
            (aid,rid,case,state["dataset_version"],question,key,json_value(state),grant_pin)).fetchone()
        if row:
            commit(c,state,"CREATED",{"observation_id":observation["observation_id"],"version":state["dataset_version"]})
            return state,True
        old=c.execute("SELECT state FROM m23b_agent_run WHERE study_id=%s AND case_id=%s AND version=%s AND objective=%s AND grant_sha=%s",
                      (rid,case,state["dataset_version"],question,grant_pin)).fetchone()
        return old["state"],False


def verify_decision(settings,*,case_id,agent_run_id,decision_id,observation_id,action):
    with control(settings,True) as c:
        row=c.execute("SELECT d.*,r.study_id::text,r.version,r.state->>'phase' AS phase,r.state->>'status' AS run_status,"
                      "r.state->'decision'->>'id' AS active_decision FROM m23b_decision d JOIN m23b_agent_run r ON r.id=d.agent_run_id "
                      "WHERE d.decision_id=%s AND d.agent_run_id=%s AND d.case_id=%s AND d.observation_id=%s AND d.action=%s "
                      "AND d.verified AND d.source='REAL_PROVIDER'",(decision_id,agent_run_id,case_id,observation_id,action)).fetchone()
    check(row and row["study_id"]==STUDY and row["phase"]=="APPLY" and row["run_status"]=="RUNNING"
          and row["active_decision"]==str(decision_id),"CONTACT_MODEL_DECISION_REQUIRED")
    from . import m23_ab_budget as meter
    with control(settings,True) as c:
        state=load(c,STUDY,agent_run_id)
    from . import m23_ab_scope as authority
    _,pin=authority.authorized(settings,"B",STUDY,case_id)
    check(state.get("grant_sha")==pin,"CONTACT_RUN_GRANT_CHANGED")
    attempt=next((r for r in state["requests"] if r["invocation_id"]==str(row["invocation_id"])),None)
    check(attempt,"CONTACT_INVOCATION_NOT_BOUND")
    metered=meter.lookup(settings,agent_run_id,attempt["step_key"])
    check(metered and metered["state"] in meter.SETTLED and str(metered["invocation_id"])==str(row["invocation_id"])
          and metered["response_sha256"]==attempt["accounting"]["response_sha256"],"CONTACT_INVOCATION_NOT_VERIFIED")
    return {**row,"provider_invocation_id":str(row["invocation_id"])}


class Runner:
    def __init__(self,settings,vault,science=None,meter=None):
        if science is None:
            from . import m23b_science as science
        if meter is None:
            from . import m23_ab_budget as meter
        self.settings,self.vault,self.science,self.meter=settings,vault,science,meter
        self.pool=ThreadPoolExecutor(max_workers=1,thread_name_prefix="assign-contact-agent")
        self.lock=Lock();self.active=set();self.closing=Event()

    def schedule(self,aid,sid):
        with self.lock:
            if aid in self.active:return
            self.active.add(aid);self.pool.submit(self.drive,aid,sid)

    def read(self,aid):
        with control(self.settings,True) as c:return load(c,STUDY,aid)

    def edit(self,aid,fn):
        with control(self.settings) as c:
            s=load(c,STUDY,aid,True)
            event,data=fn(c,s);commit(c,s,event,data)
            return s

    def resume(self,aid,sid):
        s=self.read(aid)
        if s["status"] in TERMINAL:return s
        self.schedule(aid,sid)
        return s

    def set(self,aid,event,**fields):
        def update(c,s):
            s.update(fields)
            return event,{k:v for k,v in fields.items() if k not in ("observation","pending","decision","conclusion")}
        return self.edit(aid,update)

    def predict(self,s,sid):
        aid=s["id"];obs=s["observation"];seen=[d["action"] for d in s["decisions"]]
        if not self.vault.status(sid)["configured"]:
            return self.set(aid,"WAITING_SESSION",status="WAITING_SESSION",reason="BYOK_KEY_REQUIRED")
        if self.settings.origin=="http://127.0.0.1:43770":
            from . import m23_ab_scope
            _,current_pin=m23_ab_scope.authorized(self.settings,"B",STUDY,s["case_id"])
            check(current_pin==s["grant_sha"],"CONTACT_RUN_GRANT_CHANGED")
        body=wire(obs,s["phase"],seen,s.get("feedback",""))
        ordinal=len(s["requests"])+1
        key="contact-"+str(ordinal)+"-"+digest({"run":aid,"observation":obs["observation_id"],"phase":s["phase"]})[:16]
        pending=s.get("pending")
        if pending:
            key=pending["key"];ordinal=pending["ordinal"]
            previous=self.meter.lookup(self.settings,aid,key)
            if previous:
                return self.set(aid,"DISPATCH_RECONCILE",status="RECONCILE",reason="PREVIOUS_CALL_EXISTS",accounting=previous)
            check(pending["wire_sha256"]==digest(body),"CONTACT_PENDING_WIRE_CHANGED")
        else:
            self.set(aid,"MODEL_INTENT",status="RUNNING",reason=None,pending={"key":key,"ordinal":ordinal,"wire_sha256":digest(body)})
        packet=self.meter.dispatch(self.settings,"B",aid,key,body,lambda _:self.vault.acquire(sid),rid=STUDY,view=s["case_id"])
        accounting=packet["accounting"]
        inv=str(UUID(str(packet["invocation_id"])))
        check(accounting.get("state") in {"ACCOUNTED","ACCOUNTED_UPPER"},"CONTACT_PROVIDER_RECONCILE")
        rejected=None
        try: proposal=decode(body,packet["answer"],obs);error=None
        except HTTPException as failure:
            proposal=None;error=str(failure.detail);rejected=getattr(failure,"submitted",None)
        def record(c,state):
            check(state["pending"]["key"]==key,"CONTACT_PENDING_CHANGED")
            state["pending"]=None
            state["requests"].append({"ordinal":ordinal,"step_key":key,"invocation_id":inv,"accounting":accounting,
                                      "offered":body["tools"][0]["function"]["parameters"]["properties"]["action"]["enum"],
                                      "observation_id":obs["observation_id"],"error":error,"rejected_action":rejected})
            if error:
                # A second identical format error needs an engineering correction before another paid turn.
                repeat=any(r.get("error")==error for r in state["requests"][:-1])
                state.update(feedback=error,status="BLOCKED" if repeat else "RUNNING",reason=error)
                return "MODEL_REJECTED",{"invocation_id":inv,"reason":error}
            did=str(uuid4());source="ENGINEERING_FIXTURE" if packet.get("engineering_fixture") is True or self.settings.origin.endswith(":44770") else "REAL_PROVIDER"
            dec={**proposal,"id":did,"invocation_id":inv,"source":source,"observation_id":obs["observation_id"]}
            c.execute("INSERT INTO m23b_decision VALUES(%s,%s,%s,%s,%s,%s,%s,%s,true,%s)",
                      (did,aid,ordinal,s["case_id"],obs["observation_id"],proposal["action"],source,inv,json_value(proposal)))
            state["decisions"].append(dec);state.update(decision=dec,phase="APPLY",feedback="",reason=None)
            return "MODEL_DECIDED",{"decision_id":did,"action":proposal["action"],"invocation_id":inv}
        return self.edit(aid,record)

    def observe_again(self,s,event,obs,phase):
        scoped(obs);check(obs["dataset_version"]==s["dataset_version"] and obs["case_id"]==s["case_id"],"CONTACT_VERSION_CHANGED")
        return self.set(s["id"],event,observation=obs,phase=phase,status="RUNNING",reason=None)

    def apply(self,s):
        d=s["decision"];act=d["action"];aid=s["id"];case=s["case_id"];obs=s["observation"]
        if act in ("REPORT","STOP","ASK_RESEARCHER"):
            status={"REPORT":"COMPLETE","STOP":"STOPPED","ASK_RESEARCHER":"AWAIT_HUMAN"}[act]
            return self.set(aid,"CONCLUSION",status=status,phase="DONE",conclusion=d,reason=None)
        if act=="REQUEST_ONE_NATIVE_DISTANCE":
            check(case=="B2","CONTACT_SCIENTIFIC_SCOPE")
            new=self.science.submit(self.settings,case,agent_run_id=aid,decision_id=d["id"],observation_id=d["observation_id"])
            check(new.get("task_id"),"CONTACT_TASK_ID_MISSING")
            return self.observe_again(s,"TASK_IDENTIFIED",new,"POLL")
        if act in ("READ_EXISTING_COMPARISON","RECONCILE_EXISTING_OPERATION"):
            check(obs.get("task_id"),"CONTACT_TASK_ID_MISSING")
            if act=="RECONCILE_EXISTING_OPERATION":return self.observe_again(s,"RECONCILING",obs,"POLL")
            new=self.science.read(self.settings,case,task_id=obs["task_id"])
            return self.observe_again(s,"RESULT_READ",new,"SYNTHESIZE")
        if act=="READ_SCOPED_EVIDENCE":
            new=self.science.inspect(self.settings,case)
            return self.observe_again(s,"SCOPE_READ",new,"SELECT")
        raise HTTPException(409,"CONTACT_IMPLEMENTED_ACTION_REQUIRED")

    def poll(self,s):
        case=s["case_id"];job=s["observation"]["task_id"]
        new=self.science.status(self.settings,case,task_id=job)
        status=new["scientific_state"]
        if status in ("COMPLETED","CACHE_HIT"):
            check(new.get("task_id")==job and "threshold_4" not in new,"CONTACT_STATUS_CONTAINS_RESULT_OR_WRONG_TASK")
            return self.observe_again(s,"RESULT_AVAILABLE",new,"SELECT")
        if status in ("RUNNING","QUEUED"):
            time.sleep(1)
            return s
        return self.set(s["id"],"JOB_STOPPED",status="RECONCILE" if status=="RECONCILE" else "BLOCKED",reason=status)

    def drive(self,aid,sid):
        try:
            # All workers for this loopback instance share the OS-owned run lock. Scientific and
            # payment claims have separate PostgreSQL uniqueness constraints across instances.
            lock_path=RUNTIME/"locks"/("contact-agent-"+str(UUID(aid))+".lock")
            with file_lease(lock_path,timeout=0):
                while not self.closing.is_set():
                    state=self.read(aid)
                    if state["status"] in TERMINAL:
                        if state["status"]!="RECONCILE":
                            terminal="COMPLETE" if state["status"]=="COMPLETE" else "BLOCKED"
                            self.meter.mark_terminal(self.settings,"B",aid,terminal,rid=STUDY,view=state["case_id"])
                        return
                    if state["phase"]=="POLL":self.poll(state)
                    elif state["phase"]=="APPLY":self.apply(state)
                    else:
                        result=self.predict(state,sid)
                        if result["status"]=="WAITING_SESSION":return
        except LockBusy:
            return
        except Exception as error:
            code=str(error.detail) if isinstance(error,HTTPException) and isinstance(error.detail,str) else "CONTACT_WORKER_INTERRUPTED"
            if not code.replace("_","").isalnum() or len(code)>110:code="CONTACT_WORKER_INTERRUPTED"
            state=self.read(aid)
            pending=state.get("pending")
            existing=self.meter.lookup(self.settings,aid,pending["key"]) if pending else None
            status="RECONCILE" if existing or "RECONCIL" in code or code=="CONTACT_WORKER_INTERRUPTED" else "BLOCKED"
            details = {"transport": error.diagnostic} if isinstance(error, TransportUnknown) else {}
            self.set(aid,"SAFE_STOP",status=status,reason=code,accounting=existing,**details)
            if status=="BLOCKED":
                self.meter.mark_terminal(self.settings,"B",aid,"BLOCKED",rid=STUDY,view=state["case_id"])
        finally:
            with self.lock:self.active.discard(aid)

    def shutdown(self):
        self.closing.set()
        self.pool.shutdown(wait=True,cancel_futures=True)
