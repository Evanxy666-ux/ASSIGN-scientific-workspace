"""Project-scoped evidence and registration-only recovery. Scientific executors are never imported."""
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import HTTPException
import psycopg
from psycopg.rows import dict_row

from .research_management import lookup

def check(ok, msg, code=409):
    if not ok: raise HTTPException(code, msg)

def digest(data):
    return hashlib.sha256(json.dumps(data,sort_keys=True,separators=(",",":"),ensure_ascii=False,allow_nan=False).encode()).hexdigest()

def scope(settings, rid):
    rid=str(UUID(str(rid))); raw=Path(os.environ["ASSIGN_M23_PROJECT_SCOPE_FILE"]).read_bytes()
    pin=hashlib.sha256(raw).hexdigest()
    check(pin==os.environ["ASSIGN_M23_PROJECT_SCOPE_SHA256"],"PROJECT_SCOPE_CHANGED",403)
    doc=json.loads(raw); view=doc.get("studies",{}).get(rid)
    check(doc["schema"]=="assign.project-progress.sources.v1" and view and settings.origin=="http://127.0.0.1:43770" and
          settings.api_host=="127.0.0.1:43771" and doc["pg_port"]==43772,"PROJECT_STUDY_NOT_AUTHORIZED",403)
    names={"project_progress":("assign_b1_after",43778),"project_recovery":("assign_project_recovery",43777)}
    check(view["view"] in names and (view["database"],view["port"])==names[view["view"]],"PROJECT_SOURCE_SCOPE",403)
    return doc,view,pin

def scope_for(settings, rid):
    _, view, _ = scope(settings, rid)
    return {"view":view["view"],"dataset_version":view["dataset_version"]}


def connect(view, write=False):
    if write:check(view["view"]=="project_recovery","PROJECT_SCOPE_READ_ONLY",403)
    key="ASSIGN_M23_PROJECT_RECOVERY_WRITE_DSN" if write else ("ASSIGN_M23_PROJECT_RECOVERY_READ_DSN" if view["view"]=="project_recovery" else "ASSIGN_M23_PROJECT_ROR1_READ_DSN")
    dsn=os.environ.get(key,""); addr=urlsplit(dsn)
    role="assign_project_registrar" if write else "assign_reviewed_reader"
    check(addr.hostname=="127.0.0.1" and addr.port==43772 and addr.path=="/"+view["database"] and addr.username==role and not addr.query and not addr.fragment,"PROJECT_DATABASE_SCOPE",403)
    return psycopg.connect(dsn,row_factory=dict_row,connect_timeout=5,options="-c statement_timeout=20000 -c lock_timeout=5000")

def artifact_bytes(root, sha):
    check(isinstance(sha,str) and len(sha)==64 and all(x in "0123456789abcdef" for x in sha),"PROJECT_RESULT_DIGEST_INVALID")
    root=Path(root)
    path=root/"cpu-artifacts"/sha[:2]/sha
    check(path.resolve()==path.absolute() and path.is_file(),"PROJECT_RESULT_UNAVAILABLE")
    raw=path.read_bytes();check(hashlib.sha256(raw).hexdigest()==sha,"PROJECT_RESULT_HASH_MISMATCH")
    return raw

def source_link(view,rid,path):
    return f"http://127.0.0.1:{view['port']}/api/v1/researches/{rid}/cpu/binding-predictions"+path

def result_view(c, rid, config, view, check_files):
    expected=config["registration"];job=expected["job_id"]
    records=c.execute("SELECT id::text,kind,content_sha256,metadata FROM input_batches WHERE research_id=%s AND (id=%s OR metadata->>'job_id'=%s) ORDER BY id",(rid,job,job)).fetchall()
    byid={r["id"]:r for r in records}; pre=expected["prefix"]
    incomplete=False; evidence=[]; kinds=set()
    for entry in pre:
        row=byid.get(entry["id"])
        if not row or digest(row)!=entry["row_sha256"]:incomplete=True;continue
        kinds.add(row["kind"]);sha=row["metadata"].get("artifact_hash")
        if not sha:continue
        if check_files:
            try:artifact_bytes(view["artifact_root"],sha)
            except (HTTPException,OSError):incomplete=True;continue
        result_kind="analysis" if row["kind"]=="M2_CONTACT_RESULT" else "pair"
        evidence.append({"kind":result_kind,"label":"Native 重原子距离原件" if result_kind=="analysis" else str(row["metadata"]["threshold"])+" Å 距离比较",
                         "id":entry["id"],"sha256":sha,"href":source_link(view,rid,"/analysis-jobs/results/"+result_kind+"/"+entry["id"])})
    terminal=byid.get(expected["receipt_id"]);terminal_ok=bool(terminal and digest(terminal)==expected["terminal_hash"])
    proof=c.execute("SELECT job_id::text,operation_id,interrupt_sha256,authority_sha256,decision_id::text,agent_run_id::text,invocation_id::text,registered_at FROM assign_project_registration WHERE job_id=%s",(job,)).fetchone()
    receipt_count=sum(row["kind"]=="M2_ANALYSIS_RECEIPT" for row in records)
    strict=(not incomplete and len(kinds)==4 and len(evidence)==5 and len(records)==len(pre)+receipt_count and receipt_count<=1
            and proof and proof["operation_id"]==expected["operation_id"] and proof["authority_sha256"]==expected["authority_sha256"]
            and proof["interrupt_sha256"]==expected["interrupt_sha256"])
    if not strict or (terminal and not terminal_ok) or bool(proof and proof["registered_at"])!=terminal_ok:
        state="UNKNOWN"
    else:state="RECOVERED" if terminal_ok else "INTERRUPTED"
    return state,evidence,proof,terminal_ok

def grant_available(settings, rid, view, pin):
    if view["view"]!="project_recovery":return False
    try:
        from .m23_ab_scope import authorized
        grant,_=authorized(settings,"P",rid,view["view"])
        return grant["inputs"]["scope_p_sha256"]==pin and datetime.now(timezone.utc)<datetime.fromisoformat(grant["expires_at"])
    except (HTTPException,KeyError,ValueError,FileNotFoundError):return False

def observe(settings, rid, op, task_id=None):
    rid=str(UUID(str(rid)));doc,view,pin=scope(settings,rid); recover=view["view"]=="project_recovery"
    with connect(view) as c:
        c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        research=lookup(c,rid);goal=research.get("objective") or ""
        types={x["kind"]:x["n"] for x in c.execute("SELECT kind, count(*) n FROM input_batches WHERE research_id=%s GROUP BY kind",(rid,))}
        joblist=c.execute("SELECT id::text,metadata FROM input_batches WHERE research_id=%s AND kind=ANY(%s) ORDER BY created_at,id",
                         (rid,["M22_NATIVE_ANALYSIS_JOB","M2_ANALYSIS_JOB"])).fetchall()
        ends={r["job_id"]:r["status"] for r in c.execute("SELECT metadata->>'job_id' job_id,metadata->>'status' status FROM input_batches WHERE research_id=%s AND kind='M2_ANALYSIS_RECEIPT' ORDER BY created_at,id",(rid,))}
        tasks=Counter(ends.get(j["id"],"UNRESOLVED") for j in joblist)
        workflow=c.execute("""SELECT t.status,count(*) n,
            count(*) FILTER (WHERE t.status='RUNNING' AND t.worker_id IS NOT NULL AND t.lease_until>transaction_timestamp()) live_count,
            max(greatest(t.created_at,t.heartbeat_at,r.updated_at)) last_event
            FROM tasks t JOIN runs r ON t.run_id=r.id WHERE r.research_id=%s GROUP BY t.status""",(rid,)).fetchall()
        last_science=c.execute("""SELECT max(created_at) at FROM input_batches WHERE research_id=%s
            AND kind=ANY(%s)""",(rid,["M2_ANALYSIS_JOB","M22_NATIVE_ANALYSIS_JOB","M2_ANALYSIS_START",
            "M2_ANALYSIS_RECEIPT","M2_CONTACT_RESULT","M2_CONTACT_PAIR_RESULT"])).fetchone()["at"]
        last_workflow=max((r["last_event"] for r in workflow if r["last_event"]),default=None)
        control_state,evidence,proof,end=("NOT_APPLICABLE",[],None,False)
        if recover:
            control_state,evidence,proof,end=result_view(c,rid,doc,view,True)
            if control_state=="INTERRUPTED":
                tasks["UNRESOLVED"]-=1
                if tasks["UNRESOLVED"]==0:del tasks["UNRESOLVED"]
                tasks["RESULT_COMPUTED_REGISTRATION_PENDING"]+=1
        else:
            result=c.execute("SELECT id::text,metadata FROM input_batches WHERE research_id=%s AND kind='M2_CONTACT_RESULT' ORDER BY created_at DESC,id LIMIT 1",(rid,)).fetchone()
            if result:
                sha=result["metadata"]["artifact_hash"]
                raw=json.loads(artifact_bytes(view["artifact_root"],sha))
                check(str(raw["research_id"])==rid,"PROJECT_RESULT_SCOPE_CHANGED")
                evidence.append({"kind":"analysis","label":"已登记的结构分析原件","id":result["id"],"sha256":sha,
                                 "href":source_link(view,rid,"/analysis-jobs/results/analysis/"+result["id"])})
        if task_id is not None:check(str(task_id) in {j["id"] for j in joblist},"PROJECT_TASK_SCOPE",404)
        # These are registered platform assets, not counts of model decisions or experiments.
        native_count=types.get("M2_PREDICTION_RUN",0)
        poses=types.get("CPU_POSE_EVIDENCE",0)
        snapshot=c.execute("SELECT id::text,metadata FROM input_batches WHERE research_id=%s AND kind='M2_OUTPUT_SNAPSHOT' ORDER BY created_at DESC,id LIMIT 1",(rid,)).fetchone()
        if not goal:
            purpose=c.execute("SELECT metadata FROM input_batches WHERE research_id=%s AND kind='CPU_STUDY_PURPOSE' ORDER BY created_at DESC,id LIMIT 1",(rid,)).fetchone()
            if purpose:
                meta=purpose["metadata"]; goal=meta.get("objective") or meta.get("purpose") or ""
        if not isinstance(goal,str):goal=""
    routes=[{"kind":"tasks","label":"本研究科研任务与执行回执","href":source_link(view,rid,"/analysis-jobs")}]
    if snapshot:
        url=f"http://127.0.0.1:{view['port']}/binding-predictions?study={rid}&bpTab=outputs&bpSnapshot={snapshot['id']}"
        routes.append({"kind":"report","label":"已保存科研报告","id":snapshot["id"],"href":url})
    routes.append({"kind":"predictions","label":"本研究预测总览","href":f"http://127.0.0.1:{view['port']}/binding-predictions?study={rid}&bpTab=overview"})
    allowed=control_state=="INTERRUPTED" and grant_available(settings,rid,view,pin)
    status={"NOT_APPLICABLE":"NORMAL_PROGRESS","INTERRUPTED":"INTERRUPTED_REGISTRATION","RECOVERED":"RECOVERED","UNKNOWN":"RECONCILE"}[control_state]
    state_counts=[{"type":"scientific_analysis","status":key,"count":value} for key,value in sorted(tasks.items())]
    state_counts.extend({"type":"research_workflow","status":row["status"],"count":row["n"]} for row in sorted(workflow,key=lambda r:r["status"]))
    pending=({"code":"registration_interrupted","count":1} if control_state=="INTERRUPTED" else
             {"code":"status_unknown","count":1} if control_state=="UNKNOWN" else
             {"code":"status_unknown","count":tasks["UNRESOLVED"]} if tasks["UNRESOLVED"] else {"code":"none","count":0})
    out={"study_id":rid,"view":view["view"],"dataset_version":view["dataset_version"],"stage":op,"status":status,
         "goal":{"present":bool(goal.strip()),"local_text":goal,"archived":bool(research["archived"])},
         "tasks":state_counts,"pending":[pending],"links":routes+evidence,"evidence":evidence,
         "permissions":{"read_progress":True,"track_tasks":True,"reconcile_state":True,"read_result":bool(evidence),"recover_registration":allowed,"scientific_compute":False},
         "facts":{"target_accession":research["target_accession"],"goal_present":bool(goal.strip()),"registered_prediction_runs":native_count,
             "registered_poses":poses,"completed_science_jobs":tasks["COMPLETED"]+tasks["RESULT_COMPUTED_REGISTRATION_PENDING"],"registered_completed_jobs":tasks["COMPLETED"],"inflight_science_jobs":None if tasks["UNRESOLVED"] else 0,"unresolved_science_jobs":tasks["UNRESOLVED"],"running_workflow_tasks":sum(r["live_count"] for r in workflow),
             "interrupted_registration":control_state=="INTERRUPTED","result_present":bool(evidence),"registration_complete":end if recover else None,"recoverable":allowed,
             "verified_artifact_count":len(evidence),"registered_report_snapshots":types.get("M2_OUTPUT_SNAPSHOT",0),"workflow_task_count":sum(r["n"] for r in workflow)},
         "registration_state":control_state,"resources":{"scientific_computations":0,"new_scientific_jobs":0,"registration_writes":int(end) if recover else 0}}
    if recover:
        x=doc["registration"];out.update(job_id=x["job_id"],operation_id=x["operation_id"],result_id=x["result_id"],result_sha256=x["result_sha256"],
                    registration_receipt_id=x["receipt_id"] if end else None,interruption_receipt_sha256=x["interrupt_sha256"])
    registered_at=proof.get("registered_at") if proof else None
    dates=[t for t in (last_science,last_workflow,registered_at) if t]
    out["latest_event_at"]=max(dates).astimezone(timezone.utc).isoformat() if dates else None
    out["observation_id"]=digest({k:v for k,v in out.items() if k not in ("stage","links")})
    out["observed_at"]=datetime.now(timezone.utc).isoformat()
    return out

def inspect(settings,rid):return observe(settings,rid,"inspect")
def track(settings,rid,task_id=None):return observe(settings,rid,"track",task_id)
def reconcile(settings,rid,task_id=None):return observe(settings,rid,"reconcile",task_id)
def readback(settings,rid,task_id=None):return observe(settings,rid,"readback",task_id)

def recover_registration(settings,rid,*,agent_run_id,decision_id,observation_id,operation_id):
    """Register the pre-existing terminal receipt once. The role can execute only that registration."""
    rid=str(UUID(str(rid)));doc,view,pin=scope(settings,rid); target=doc["registration"]
    check(view["view"]=="project_recovery" and operation_id==target["operation_id"],"PROJECT_RECOVERY_OUT_OF_SCOPE",403)
    from .m23_project_agent import verify_project_decision
    from .m23_ab_scope import authorized
    funding,grant=authorized(settings,"P",rid,view["view"]);check(funding["inputs"]["scope_p_sha256"]==pin,"PROJECT_GRANT_SCOPE",403)
    auth=verify_project_decision(settings,rid=rid,agent_run_id=agent_run_id,decision_id=decision_id,observation_id=observation_id,operation_id=operation_id,action="recover_registration")
    check(auth["verified"] and auth["source"]=="REAL_PROVIDER" and auth["grant_sha256"]==grant and auth.get("invocation_id"),"PROJECT_MODEL_APPROVAL_REQUIRED",403)
    observed=reconcile(settings,rid,target["job_id"])
    with connect(view,write=True) as c:
        row=c.execute("SELECT decision_id::text,agent_run_id::text FROM assign_project_registration WHERE job_id=%s",(target["job_id"],)).fetchone()
        if row and row["decision_id"]:
            check((row["decision_id"],row["agent_run_id"])==(str(decision_id),str(agent_run_id)),"PROJECT_REGISTRATION_ALREADY_USED")
        else:
            check(observed["permissions"]["recover_registration"] and observed["observation_id"]==observation_id,"PROJECT_RECOVERY_OBSERVATION_STALE")
        c.execute("SELECT assign_recover_project_receipt(%s,%s,%s,%s,%s,%s,%s)",(rid,target["job_id"],operation_id,UUID(str(agent_run_id)),UUID(str(decision_id)),UUID(str(auth["invocation_id"])),grant)).fetchone()
    return readback(settings,rid,target["job_id"])
