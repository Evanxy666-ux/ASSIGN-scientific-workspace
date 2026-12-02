"""One-process, one-dataset adapter around the existing scientific distance workflow."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
import time
import ctypes
from ctypes import wintypes
from urllib.parse import urlencode
from uuid import UUID

from fastapi import HTTPException

from . import m2_analysis_jobs as jobs, m2_prediction_results as predictions, m22_native_analysis as native
from . import m22_native_preflight as preflight, m2_alignment
from .config import PLATFORM_ROOT, Settings
from .cpu_research import owned
from .cpu_storage import get_blob
from .db import Database
from .m23b_science import CASES, METHOD, NATIVE, REFERENCE, RID, RUN, VERSION, registry, require
from ..scientific.contracts import digest


def links(case, view, task, result, pair_id):
    origin = view["reader_origin"]
    root = f"{origin}/api/v1/researches/{RID}/cpu/binding-predictions"
    def page(**fields):
        return origin + "/binding-predictions?" + urlencode({"study":RID,**fields})
    items=[{"label":"89380218 原始构象","href":page(bpTab="structure",bpMode="separate",bpPose=NATIVE,bpLeftPose=NATIVE,bpRightPose=REFERENCE,bpSeed=17)},
           {"label":"本案任务与导入","href":page(bpTab="tasks",bpSeed=17)},
           {"label":"9J0B 方法审查与已有距离","href":f"{origin}/api/v1/researches/{RID}/cpu/poses/{REFERENCE}/analyses"}]
    if task:
        fields={"bpContactJob":task,"bpMethod":METHOD,"bpThreshold":4,"bpPair":NATIVE+"|"+REFERENCE,"bpSeed":17}
        items.append({"label":"网页残基比较 · 4.0 Å","href":page(bpTab="residues", **fields)})
    if result:
        items.append({"label":"Native 距离原件","href":root+"/analysis-jobs/results/analysis/"+result})
    if pair_id:
        items.append({"label":"4.0 Å 配对原件","href":root+"/analysis-jobs/results/pair/"+pair_id})
    return items


def memory_admission():
    m2_alignment.preflight()
    class Memory(ctypes.Structure):
        _fields_ = [("length",wintypes.DWORD),("load",wintypes.DWORD)] + [
            (name,ctypes.c_ulonglong) for name in ("total","available","page","available_page",
                                                   "virtual","available_virtual","extended")]
    measurement=Memory()
    measurement.length=ctypes.sizeof(measurement)
    require(os.name=="nt" and ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(measurement))
            and measurement.available>=3072*2**20,"AVAILABLE_MEMORY_BELOW_3_GIB")
    return int(measurement.available)

def qrows(c, kind, condition, args):
    rows=c.execute("SELECT id::text AS id,metadata FROM input_batches WHERE research_id=%s AND kind=%s AND "
                   +condition+" ORDER BY created_at,id", (RID,kind,*args)).fetchall()
    return [{**r["metadata"],"id":r["id"]} for r in rows]


def observe(c, case, spec, view, authority, want_detail=False):
    ident=c.execute("SELECT current_database() AS db,inet_server_port() AS port").fetchone()
    require(ident=={"db":CASES[case][0],"port":43772} and Path(view["artifact_root"]).resolve()==PLATFORM_ROOT.resolve(),
            "B_PHYSICAL_SCIENCE_SCOPE")
    b=spec["binding"]; rid=UUID(RID)
    run=owned(c,rid,UUID(RUN),predictions.RUN)
    pose=predictions.pose(c,rid,NATIVE)
    require(run.get("seed")==17 and run.get("adapter")=="BOLTZ_NATIVE_V1" and run.get("accession")=="Q15391"
            and run.get("full_inchikey")=="RALPIIOMWWZNPR-NDEPHWFRSA-N" and run.get("ligand_name")=="89380218"
            and any(p.get("pose_id")==NATIVE for p in run.get("poses",[])) and pose.get("seed")==17
            and pose.get("source_type")=="M2_STANDARD_BOLTZ" and pose.get("geometry_qualification")=="QUALIFIED"
            and pose.get("layer")=="STRUCTURE_STAGE" and pose.get("accession")=="Q15391"
            and pose["artifacts"]["coordinates"]==b["native_cif_sha256"],"B_NATIVE_BINDING")
    get_blob(b["native_cif_sha256"])
    reference=native.experimental_result(c,rid,REFERENCE,METHOD)
    require(reference["result_sha256"]==b["reference_result_sha256"] and reference["pose_id"]==REFERENCE,
            "B_EXPERIMENTAL_REFERENCE_BINDING")
    reference_pose=predictions.pose(c,rid,REFERENCE)
    manifest=json.loads(get_blob(reference["manifest_sha256"]))
    ligand=manifest["ligand"]
    source=re.fullmatch(r"https://files\.rcsb\.org/download/([A-Za-z0-9]{4})\.cif",reference_pose["source_url"])
    require(source and reference_pose["source_type"]=="EXPERIMENTAL_COMPLEX"
            and reference_pose["artifacts"]["coordinates"]==manifest["source_sha256"]
            and ligand["resname"]==reference_pose["ligand_name"] and manifest["pose_id"]==REFERENCE,
            "B_EXPERIMENTAL_INSTANCE_DRIFT")
    reference_code=source.group(1).upper()
    cif_head=get_blob(manifest["source_sha256"]).split(None,1)[0]
    require(cif_head.upper()==("DATA_"+reference_code).encode("ascii"),"B_EXPERIMENTAL_STRUCTURE_DRIFT")
    objects={"native_parent_label":run["ligand_name"],"native_seed":run["seed"],
             "reference_structure":reference_code,"reference_ligand":ligand["resname"],
             "reference_instance":{"chain":ligand["chain"],"auth_seq_id":ligand["auth_seq_id"],
                                   "insertion_code":ligand["insertion_code"]},
             "reference_manifest_sha256":reference["manifest_sha256"]}
    key=preflight.contact_key(jobs.METHOD_VERSION,RID,pose,METHOD)
    native_result=jobs.cached(c,rid,jobs.RESULT,key)
    start=jobs.cached(c,rid,jobs.START,key)
    both=qrows(c,jobs.PAIR,"metadata->>'method'=%s AND ((metadata->>'left_pose'=%s AND metadata->>'right_pose'=%s)"
               " OR (metadata->>'left_pose'=%s AND metadata->>'right_pose'=%s))",(METHOD,NATIVE,REFERENCE,REFERENCE,NATIVE))
    docs={}
    if native_result:
        raw=json.loads(get_blob(native_result["artifact_hash"]))
        require(raw["research_id"]==RID and raw["pose_id"]==NATIVE and raw["seed"]==17 and raw["method"]==METHOD
                and raw["input_hashes"]==pose["artifacts"],"B_DISTANCE_RESULT_SCOPE")
    for row in both:
        t=row["threshold"]; doc=json.loads(get_blob(row["artifact_hash"]))
        require(t in b["thresholds"] and t not in docs and native_result and doc["threshold"]==t
                and doc["research_id"]==RID and doc["method"]==METHOD and {doc["left"]["pose_id"],doc["right"]["pose_id"]}=={NATIVE,REFERENCE}
                and sorted(doc["input_hashes"])==sorted((native_result["artifact_hash"],reference["result_sha256"])),
                "B_PAIR_SOURCE_DRIFT")
        docs[t]=(row,doc)
    matches=qrows(c,native.KIND,"metadata->'run_ids'=%s::jsonb AND metadata->'pose_ids'=%s::jsonb "
                  "AND metadata->>'reference_pose_id'=%s AND metadata->'methods'=%s::jsonb",
                  (json.dumps([RUN]),json.dumps([NATIVE]),REFERENCE,json.dumps([METHOD])))
    require(len(matches)<=1,"B_MULTIPLE_NATIVE_DISTANCE_JOBS")
    task=matches[0]["id"] if matches else None
    end=None
    if task:
        end=jobs.latest_event(c,rid,matches[0],(jobs.END,jobs.STOP,jobs.RESUME,native.KIND,"M22_LOCAL_BUSY")).get("metadata")
    claim=None
    if case=="B2":
        claim=c.execute("SELECT agent_run::text,decision::text,job_id::text,state,operation_id,observation_id,admission_available_bytes,work_wall_ms,created,completed "
                        "FROM m23b_science_claim WHERE scope_id='B2'").fetchone()
        require(not claim or claim["job_id"]==task,"B_CLAIM_TASK_SCOPE")
    if native_result or start:
        require(task and all(not r or r["job_id"]==task for r in (start,native_result))
                and all(row["job_id"]==task for row,doc in docs.values()),"B_EXECUTOR_PROVENANCE_CONFLICT")
    if set(docs)==set(b["thresholds"]) and end and end.get("status")=="COMPLETED":
        state="COMPLETED" if case=="B2" else "CACHE_HIT"
    elif end:
        state="FAILED" if end.get("status") in {"PARTIAL","CANCELLED","FAILED"} else "RECONCILE"
    elif claim or task or native_result or start or docs:
        state="RECONCILE"
    elif case=="B2":
        state="QUALIFIED_MISSING"
    else:
        state="AUTHORIZATION_REQUIRED"
    operation=(claim or {}).get("operation_id")
    if case=="B1" and native_result:
        historical=digest(["formal",RID,"contact-analysis",key])
        records=qrows(c,"M22_FRESH_RESERVATION","metadata->>'operation_id'=%s",(historical,))
        require(len(records)==1 and records[0]["units"]=={"distance":1},"B_ORIGINAL_OPERATION_UNVERIFIED")
        operation=historical
    allowed=["READ_SCOPED_EVIDENCE","ASK_RESEARCHER","STOP"]
    if state in {"CACHE_HIT","COMPLETED"}: allowed.append("READ_EXISTING_COMPARISON")
    elif state=="QUALIFIED_MISSING" and authority.get("grant_sha256"): allowed.append("REQUEST_ONE_NATIVE_DISTANCE")
    elif state=="RECONCILE" and task: allowed.append("RECONCILE_EXISTING_OPERATION")
    provenance={"native_input_sha256":b["native_cif_sha256"],"native_method_key":key,
                "native_result_id":(native_result or {}).get("id"),"native_result_sha256":(native_result or {}).get("artifact_hash"),
                "experimental_result_id":reference["id"],"experimental_result_sha256":reference["result_sha256"],
                "start_event_id":(start or {}).get("id"),"terminal_id":(end or {}).get("id"),"terminal_status":(end or {}).get("status"),
                "threshold_records":[{"threshold":t,"id":row["id"],"sha256":row["artifact_hash"]} for t,(row,doc) in sorted(docs.items())]}
    if claim:
        provenance["b_claim"]={k:claim[k] for k in ("agent_run","decision","observation_id","state")}
    four=docs.get(4)
    out={"case_id":case,"research_id":RID,"run_id":RUN,"native_pose_id":NATIVE,"reference_pose_id":REFERENCE,
         "dataset_version":view["dataset_version"],"grant_sha256":authority.get("grant_sha256"),
         "objects":objects,"scientific_state":state,"task_id":task,"operation_id":operation,"allowed_actions":allowed,
         "resources":{"new_cpu_start":int(bool(case=="B2" and start)),"new_pairs":int(bool(case=="B2" and docs)),
                      "new_threshold_records":len(docs) if case=="B2" else 0},"evidence":provenance,"links":links(
                            case,view,task,(native_result or {}).get("id"),four[0]["id"] if four else None)}
    if claim:
        out["resources"].update(admission_available_bytes=claim["admission_available_bytes"],
           claim_at=claim["created"].isoformat(),
           completed_at=claim["completed"].isoformat() if claim["completed"] else None,
           scientific_work_wall_ms=claim["work_wall_ms"])
    if want_detail and four:
        row,doc=four
        side={doc[k]["pose_id"]:doc[k] for k in ("left","right")}
        out["threshold_4"]={"intersection_size":doc["intersection_size"],"union_size":doc["union_size"],
             "common_decidable":len(doc["common_coverage"]),"jaccard":doc["jaccard"],"status":doc["status"],
             "reason":doc["reason"],"shared":doc["shared"],"left_only":side[NATIVE]["only"],"right_only":side[REFERENCE]["only"],
             "excluded":[r["canonical_position"] for r in doc["excluded"]],"artifact_sha256":row["artifact_hash"],"result_id":row["id"]}
    out["observation_id"]=digest(out)
    return out


def run(case, cmd, body):
    spec, view, pin=registry(case)
    db=Database(Settings.environment())
    rid=UUID(RID)
    if cmd!="submit":
        require(cmd in {"inspect","status","read"},"B_OPERATION_NOT_ALLOWED",403)
        with db.transaction() as c:
            c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            reply=observe(c,case,spec,view,body,want_detail=cmd=="read")
            if cmd in {"status","read"}: require(reply["task_id"]==body["task_id"],"B_TASK_SCOPE")
            if cmd=="read":require(reply["scientific_state"] in {"CACHE_HIT","COMPLETED"} and reply.get("threshold_4"),"B_RESULT_UNAVAILABLE")
        return reply
    require(case=="B2" and bool(body.get("grant_sha256")) and body.get("expires_at"),"B_SCIENCE_GRANT_REQUIRED",403)
    with db.transaction() as c:
        c.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",("assign.m23b/B2/unique-science",))
        latest=observe(c,case,spec,view,body)
        existing=c.execute("SELECT agent_run::text,decision::text,observation_id FROM m23b_science_claim "
                           "WHERE scope_id='B2'").fetchone()
        if existing:
            require(existing=={"agent_run":body["agent_run_id"],"decision":body["decision_id"],
                                "observation_id":body["observation_id"]},"B_CPU_LIMIT_USED")
            return latest
        require(latest["observation_id"]==body["observation_id"] and latest["scientific_state"]=="QUALIFIED_MISSING"
                and "REQUEST_ONE_NATIVE_DISTANCE" in latest["allowed_actions"],"B_STALE_MODEL_OBSERVATION")
        require(datetime.now(timezone.utc)<datetime.fromisoformat(body["expires_at"]),"B_SCIENTIFIC_AUTHORIZATION_EXPIRED",403)
        available=memory_admission()
        # The transaction creates one existing platform job and consumes its only engineering allowance atomically.
        job=native.select(c,rid,[UUID(RUN)],[UUID(NATIVE)],UUID(REFERENCE),[METHOD])
        require(job.get("status")=="QUEUED" and job.get("id"),"B_SCIENCE_TASK_NOT_ACCEPTED")
        op=digest(["assign.m23b.distance.v1",pin,case,RID,latest["evidence"]["native_method_key"],
                   latest["evidence"]["experimental_result_sha256"]])
        c.execute("INSERT INTO m23b_science_claim(scope_id,agent_run,decision,operation_id,observation_id,job_id,state,admission_available_bytes)"
                  " VALUES('B2',%s,%s,%s,%s,%s,'CLAIMED',%s)",(body["agent_run_id"],body["decision_id"],op,body["observation_id"],job["id"],available))
    # Persist the dispatch boundary before entering the existing engine. A lost
    # return here is reconciled by the original job; no automatic redispatch.
    with db.transaction() as c:
        updated=c.execute("UPDATE m23b_science_claim SET state='DISPATCHED' WHERE scope_id='B2' AND "
                          "job_id=%s AND state='CLAIMED' RETURNING job_id",(job["id"],)).fetchone()
        require(updated,"B_DISPATCH_ALREADY_CLAIMED")
    started_ns=time.monotonic_ns()
    jobs.run(db,rid,UUID(job["id"]))
    work_ms=(time.monotonic_ns()-started_ns)//1_000_000
    with db.transaction() as c:
        result=observe(c,case,spec,view,body)
        c.execute("UPDATE m23b_science_claim SET state=%s,completed=now(),work_wall_ms=%s WHERE scope_id='B2' AND job_id=%s",
                  (result["scientific_state"],work_ms,job["id"]))
        return observe(c,case,spec,view,body)


if __name__=="__main__":
    try:
        case,cmd=sys.argv[1:]
        reply=run(case,cmd,json.loads(sys.stdin.buffer.read(16384)))
        print(json.dumps(reply,ensure_ascii=False,allow_nan=False))
    except Exception as exc:
        detail=str(exc.detail if isinstance(exc,HTTPException) else exc)[:160]
        if not re.fullmatch(r"[A-Za-z0-9_.-]+",detail):detail="B_SCIENCE_EXECUTION_REQUIRES_RECONCILIATION"
        print(json.dumps({"error":detail,"kind":type(exc).__name__}))
        sys.exit(1)
