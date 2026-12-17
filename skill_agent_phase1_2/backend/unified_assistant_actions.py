"""Bounded local actions. The caller owns a locked assistant_run row and commits its debit with the action."""
from uuid import UUID

from fastapi import HTTPException

from . import m2_analysis_jobs as jobs, m22_native_analysis as native
from . import m2_prediction_results as predictions, m22_native_preflight as preflight
from .cpu_references import records
from .cpu_research import ticket
from .cpu_storage import get_blob
from . import unified_assistant_tools as tools
from ..scientific.contracts import digest


def require(condition,code):
    if not condition:
        raise HTTPException(409,code)


def lock_jobs(c):
    acquired=c.execute("SELECT pg_try_advisory_xact_lock(hashtextextended('m2:local-science',0)) AS acquired").fetchone()["acquired"]
    require(acquired,"ASSISTANT_EXISTING_WORKER_ACTIVE")


def pair_rows(c,rid,left,right):
    return [x for x in records(c,rid,jobs.PAIR) if x.get("method")==jobs.science.DISTANCE and
            {x.get("left_pose"),x.get("right_pose")}=={left,right}]


def raw_distance(c,rid,pid,cat):
    if cat[pid]["role"]=="reference":
        result=native.experimental_result(c,rid,pid,jobs.science.DISTANCE)
        return {**result,"registration_status":"EXISTING_EXPERIMENTAL_RESULT"}
    pose=predictions.pose(c,rid,pid)
    require(pose.get("geometry_qualification")=="QUALIFIED","ASSISTANT_NATIVE_POSE_NOT_QUALIFIED")
    key=preflight.contact_key(jobs.METHOD_VERSION,rid,pose,jobs.science.DISTANCE)
    result=jobs.cached(c,rid,jobs.RESULT,key)
    if result:
        doc=tools.decode_artifact(result,rid)
        require(doc.get("pose_id")==pid and doc.get("input_hashes")==pose["artifacts"] and doc.get("method")==jobs.science.DISTANCE,"ASSISTANT_NATIVE_RESULT_CHANGED")
        return {**doc,"id":result["id"],"result_sha256":result["artifact_hash"],"registration_status":"VERIFIED_EXISTING"}
    require(not jobs.cached(c,rid,jobs.START,key),"ASSISTANT_EXISTING_JOB_RECONCILIATION_REQUIRED")
    return None


def validate_pair(row, rid, left, right, raw):
    require(None not in raw,"ASSISTANT_PAIR_SOURCE_UNAVAILABLE")
    doc=tools.decode_artifact(row,rid)
    require(doc.get("threshold")==row["threshold"] and doc.get("method")==jobs.science.DISTANCE and
            {doc.get("left",{}).get("pose_id"),doc.get("right",{}).get("pose_id")}=={left,right} and
            sorted(doc.get("input_hashes") or [])==sorted(r["result_sha256"] for r in raw),"ASSISTANT_PAIR_SOURCE_DRIFT")
    text=f"{row['threshold']:g} Å 下，重原子距离接触交集/并集 {doc['intersection_size']}/{doc['union_size']}、共同可判定 {len(doc['common_coverage'])}，Jaccard "+("未定义。" if doc["jaccard"] is None else f"{doc['jaccard']:.4f}。")
    return {**tools.fact(f"{row['threshold']:g} Å 距离比较",text,tools.compare_link(rid,row),[row["id"],row["artifact_hash"]]),
            "kind":"comparison","threshold":row["threshold"],"comparison_ticket":tools.pair_ticket(row)}


def job_material(c,rid,job):
    require(job.get("workflow_version")==native.VERSION and job.get("methods")==[jobs.science.DISTANCE],"ASSISTANT_JOB_NOT_NATIVE_DISTANCE")
    ids=list(job.get("pose_ids") or [])
    if job.get("reference_pose_id"):
        ids.append(job["reference_pose_id"])
    require(len(ids)==len(set(ids))==2,"ASSISTANT_JOB_PAIR_REQUIRED")
    cat=tools.pose_catalog(c,rid)
    require(all(pid in cat for pid in ids),"ASSISTANT_JOB_OBJECT_DRIFT")
    raw=[raw_distance(c,rid,p,cat) for p in ids]
    outputs=pair_rows(c,rid,*ids)
    outputs=[x for x in outputs if x["job_id"]==job["id"]]
    require({x["threshold"] for x in outputs}==set(jobs.geometry.THRESHOLDS) and len(outputs)==len(jobs.geometry.THRESHOLDS),"ASSISTANT_JOB_OUTPUT_INCOMPLETE")
    verified=[validate_pair(row,rid,*ids,raw) for row in outputs]
    return raw,outputs,verified


def verified_terminal(c,rid,job):
    end=jobs.latest_event(c,rid,job,(jobs.END,jobs.STOP,jobs.RESUME,"M22_LOCAL_BUSY"))
    receipt=end.get("metadata",{})
    if end.get("kind")!=jobs.END or receipt.get("status")!="COMPLETED" or receipt.get("job_id")!=str(job["id"]):
        return False
    stages=receipt.get("stages") or []
    if not stages or any(s.get("status")=="RESTRICTED" for s in stages):
        return False
    from .cpu_research import owned
    references=0
    for stage in stages:
        if stage.get("result"):
            if stage.get("status")=="EXISTING_EXPERIMENTAL_RESULT":
                result=native.experimental_result(c,rid,stage["pose"],stage["method"])
                if result["id"]!=stage["result"] or result["result_sha256"]!=stage.get("result_sha256"):
                    return False
            else:
                row=owned(c,rid,UUID(stage["result"]),jobs.RESULT)
                doc=tools.decode_artifact(row,rid)
                if doc.get("pose_id")!=stage.get("pose") or doc.get("method")!=stage.get("method"):
                    return False
                if stage.get("result_sha256") and row["artifact_hash"]!=stage["result_sha256"]:
                    return False
            references+=1
        for kind,ids in ((jobs.PAIR,stage.get("pairs") or []),(jobs.GROUP,[stage["group"]] if stage.get("group") else [])):
            for identifier in ids:
                row=owned(c,rid,UUID(identifier),kind)
                doc=tools.decode_artifact(row,rid)
                if doc.get("method")!=stage.get("method"):
                    return False
                references+=1
    return references>0


def registration_health(c,rid,jobs_in_scope,recoverable):
    if recoverable:
        return "RECOVERABLE_REGISTRATION"
    if not jobs_in_scope:
        return "NO_ANALYSIS_JOB"
    try:
        for item in jobs_in_scope:
            if not verified_terminal(c,rid,jobs.owned_job(c,rid,item["job_id"])):
                return "REVIEW_REQUIRED"
    except (HTTPException,ValueError,KeyError,RuntimeError,OSError):
        return "REVIEW_REQUIRED"
    return "VERIFIED_HEALTHY"


def recoverable_jobs(c,rid):
    found=[]
    for job in records(c,rid,native.KIND):
        if jobs.latest_event(c,rid,job,(jobs.STOP,jobs.RESUME,jobs.END,"M22_LOCAL_BUSY")):
            continue
        try:
            job_material(c,rid,job)
        except (HTTPException,ValueError,KeyError,RuntimeError,OSError):
            continue
        found.append(job["id"])
    return found


def recover(c,rid,job_id):
    lock_jobs(c)
    job=jobs.owned_job(c,rid,job_id)
    require(not jobs.latest_event(c,rid,job,(jobs.END,jobs.STOP,jobs.RESUME,"M22_LOCAL_BUSY")),"ASSISTANT_REGISTRATION_NOT_RECOVERABLE")
    raw,rows,_=job_material(c,rid,job)
    receipt={"job_id":job["id"],"attempt_id":job["id"],"status":"COMPLETED","alignment":"AWAITING_ANCHOR_SELECTION",
             "registration_source":"VERIFIED_IMMUTABLE_OUTPUTS","stages":[
                 {"method":jobs.science.DISTANCE,"pose":p["pose_id"],"result":p["id"],"result_sha256":p["result_sha256"],"status":p["registration_status"]} for p in raw]+[
                 {"method":jobs.science.DISTANCE,"pairs":[r["id"] for r in rows]}]}
    ticket(c,rid,jobs.END,digest([job["id"],jobs.END,job["id"]]),receipt)
    return {"job_id":str(job_id),"effect":"RECOVERED_REGISTRATION","needs_worker":False}


def ensure(c,rid,binding,threshold,allow):
    left,right=str(UUID(binding["left_pose_id"])),str(UUID(binding["right_pose_id"]))
    require(left!=right and type(threshold) in (int,float) and threshold in jobs.geometry.THRESHOLDS,"ASSISTANT_PAIR_THRESHOLD_INVALID")
    lock_jobs(c)
    cat=tools.pose_catalog(c,rid)
    require(left in cat and right in cat and cat[left]["accession"] and cat[left]["accession"]==cat[right]["accession"],"ASSISTANT_PAIR_NOT_IN_STUDY")
    raw=[raw_distance(c,rid,pid,cat) for pid in (left,right)]
    selected=[x for x in pair_rows(c,rid,left,right) if x["threshold"]==threshold]
    if selected:
        require(len(selected)==1,"ASSISTANT_COMPARISON_AMBIGUOUS")
        ev=validate_pair(selected[0],rid,left,right,raw)
        return {"effect":"REUSED","job_id":selected[0]["job_id"],"needs_worker":False,"evidence":[ev]}
    require(allow,"ASSISTANT_LOCAL_ACTION_NOT_AUTHORIZED")
    native_ids=sorted(p for p in (left,right) if cat[p]["role"]=="native")
    ref=next((p for p in (left,right) if cat[p]["role"]=="reference"),None)
    ids=sorted({cat[p]["run"] for p in native_ids})
    require(native_ids and sum(x is None for x in raw)<=1,"ASSISTANT_AT_MOST_ONE_NATIVE_COMPUTATION")
    known=[j for j in records(c,rid,native.KIND) if sorted(j.get("pose_ids",[]))==native_ids and
           j.get("reference_pose_id")==ref and j.get("methods")==[jobs.science.DISTANCE]]
    if not all(raw) and known:
        raise HTTPException(409,"ASSISTANT_EXISTING_JOB_RECONCILIATION_REQUIRED")
    job=native.select(c,rid,ids,native_ids,ref,[jobs.science.DISTANCE])
    require(job and job.get("id"),"ASSISTANT_NATIVE_JOB_NOT_QUALIFIED")
    if all(raw):
        l,r=sorted(raw,key=lambda x:x["pose_id"])
        jobs.science.qualify([l,r],threshold)
        from . import m22_validation
        key=digest([jobs.METHOD_VERSION,jobs.science.DISTANCE,l["result_sha256"],r["result_sha256"],threshold,"PAIRWISE"])
        jobs.check_scope_budget(c,jobs.PAIR,jobs.science.DISTANCE,24,rid)
        m22_validation.reserve(c,rid,"contact-comparison",key,{"threshold":1},pair=[l["pose_id"],r["pose_id"]],
                               context={"method":"comparison","threshold":threshold,"poses":[l["pose_id"],r["pose_id"]]})
        lineage={(e["parent_id"],e["child_id"]) for e in jobs.assets.project(c,rid)["lineage"]}
        doc=jobs.science.compare_pair(l,r,threshold,lineage)
        row=jobs.store_json(c,rid,jobs.PAIR,key,doc,job_id=job["id"],method=jobs.science.DISTANCE,
                            threshold=threshold,left_pose=l["pose_id"],right_pose=r["pose_id"])
        if not known:
            ticket(c,rid,jobs.END,digest([job["id"],jobs.END,job["id"]]),{"job_id":job["id"],"attempt_id":job["id"],
                   "status":"COMPLETED","registration_source":"DERIVED_SINGLE_THRESHOLD","stages":[{"method":jobs.science.DISTANCE,"pairs":[row["id"]],"threshold":threshold}]})
        return {"effect":"DERIVED_FROM_RAW","job_id":job["id"],"pair_id":row["id"],"needs_worker":False}
    require(not jobs.latest_event(c,rid,job,(jobs.END,jobs.STOP,jobs.RESUME,"M22_LOCAL_BUSY",jobs.recovery.DISPATCH)),
            "ASSISTANT_EXISTING_JOB_RECONCILIATION_REQUIRED")
    from .m2_alignment import preflight as check_memory
    check_memory()
    return {"effect":"NATIVE_DISTANCE_JOB","job_id":job["id"],"needs_worker":True}


def readback(c,rid,receipt):
    job=jobs.owned_job(c,rid,receipt["job_id"])
    if receipt["effect"]=="DERIVED_FROM_RAW":
        from .cpu_research import owned
        row=owned(c,rid,UUID(receipt["pair_id"]),jobs.PAIR)
        require(row["job_id"]==job["id"],"ASSISTANT_READBACK_JOB_MISMATCH")
        l,r=row["left_pose"],row["right_pose"];cat=tools.pose_catalog(c,rid)
        checked=validate_pair(row,rid,l,r,[raw_distance(c,rid,p,cat) for p in (l,r)])
        return [checked]
    terminal=jobs.latest_event(c,rid,job,(jobs.STOP,jobs.RESUME,jobs.END))
    require(terminal.get("kind")==jobs.END and terminal["metadata"].get("status")=="COMPLETED","ASSISTANT_JOB_TERMINAL_NOT_VERIFIED")
    if receipt["effect"]=="RECOVERED_REGISTRATION":
        require(verified_terminal(c,rid,job),"ASSISTANT_RECOVERED_TERMINAL_SOURCE_UNVERIFIED")
    return job_material(c,rid,job)[2]
