"""Persistent, study-scoped analysis of explicitly imported predicted poses."""
import json
import os
import re
import subprocess
from itertools import combinations
from typing import Literal
from uuid import UUID

import psycopg
from fastapi import APIRouter, BackgroundTasks, HTTPException, Request, Response
from pydantic import Field

from . import cpu_contact_analyses as engine, m2_historical_assets as assets
from . import m2_prediction_results as predictions, m22_native_analysis as native
from . import m22_fresh_grant as fresh, m22_plip_recovery as recovery
from .config import PLATFORM_ROOT
from .cpu_references import records
from .cpu_research import owned, ticket
from .cpu_storage import get_blob, put_blob
from .models import StrictModel
from .research_management import lookup
from ..scientific import m2_contact_methods as science, geometry_contacts as geometry
from ..scientific.contracts import digest

ROOT = "/api/v1/researches/{rid}/cpu/binding-predictions"
JOB = "M2_ANALYSIS_JOB"
STOP = "M2_ANALYSIS_CANCEL"
RESUME = "M2_ANALYSIS_RESUME"
START = "M2_CONTACT_START"
RESULT = "M2_CONTACT_RESULT"
PAIR = "M2_CONTACT_PAIR"
GROUP = "M2_CONTACT_GROUP"
END = "M2_ANALYSIS_RECEIPT"
METHOD_VERSION = "assign.m2.contact-workflow.v1"


class Select(StrictModel):
    run_ids: list[UUID] = Field(min_length=1, max_length=12)
    seed: int = Field(default=17, ge=0, le=2147483647, strict=True)
    pose_ids: list[UUID] | None = Field(default=None, min_length=1, max_length=4)
    reference_pose_id: UUID | None = None
    methods: list[Literal["HEAVY_ATOM_DISTANCE","PLIP_CHEMICAL"]] | None = Field(default=None, min_length=1, max_length=2)


def owned_job(c, rid, jid):
    row = c.execute("SELECT metadata FROM input_batches WHERE research_id=%s AND id=%s AND kind=ANY(%s)",
                    (rid, jid, [JOB, native.KIND])).fetchone()
    if not row:
        raise HTTPException(404, "RESEARCH_RECORD_NOT_FOUND")
    return row["metadata"]


def cached(c, rid, kind, key):
    row = c.execute("SELECT metadata FROM input_batches WHERE research_id=%s AND kind=%s AND content_sha256=%s "
                    "ORDER BY created_at,id LIMIT 1", (rid, kind, key)).fetchone()
    return row["metadata"] if row else None


def make_job(c, rid, run_ids, seed):
    fresh.require(not fresh.for_study(rid), "FRESH_EXPLICIT_NATIVE_JOB_REQUIRED")
    lookup(c, rid)
    ids = sorted({str(value) for value in run_ids})
    if len(ids) != len(run_ids) or len(ids) > 12:
        raise HTTPException(422, "UNIQUE_IMPORTED_RUNS_REQUIRED")
    runs = [owned(c, rid, UUID(value), predictions.RUN) for value in ids]
    chosen = [r for r in runs if r.get("seed") == seed and r["adapter"] == "HISTORICAL_D2_V1"]
    poses = [p["pose_id"] for r in chosen for p in r["poses"]
             if p.get("layer") == "SELECTED_AFFINITY_SAMPLE_RECONSTRUCTED_COMPLEX"]
    if not poses:
        return None
    if len(poses) > 4 or len(set(poses)) != len(poses):
        raise HTTPException(422, "SELECT_ONE_TO_FOUR_DISTINCT_POSES")
    key = digest([METHOD_VERSION, str(rid), sorted(poses), seed])
    return ticket(c, rid, JOB, key, {"research_id":str(rid), "pose_ids":sorted(poses), "run_ids":ids,
                  "seed":seed, "status":"QUEUED", "workflow_version":METHOD_VERSION})[0]


def store_json(c, rid, kind, key, doc, **metadata):
    raw = json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",",":"), allow_nan=False).encode()
    sha = put_blob(raw)
    tag = ("fresh-" if fresh.for_study(rid) else "") + profile_name()
    return ticket(c, rid, kind, key, {**metadata, "artifact_hash":sha, "validation_grant":tag})[0]


def profile_name():
    name = os.environ.get("ASSIGN_M2_VALIDATION_PROFILE", "product")
    return "formal" if name == "production" else name


def claim(c, rid, job, pose, method, key):
    profile = profile_name()
    if profile not in ("candidate","formal","production","product"):
        raise ValueError("M2_BUDGET_PROFILE_INVALID")
    c.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("m2:quota/"+method,))
    if cached(c, rid, START, key):
        raise ValueError("START_WITHOUT_QUALIFIED_RESULT")
    grant = fresh.for_study(rid)
    if not grant and fresh.multi_study():
        count=c.execute("SELECT count(*) AS n FROM input_batches WHERE research_id=%s AND kind=%s AND metadata->>'method'=%s",
                        (rid,START,method)).fetchone()["n"]
        if count >= 256:
            raise ValueError("M2_VALIDATION_BUDGET_EXHAUSTED")
    elif not grant and profile != "product" and method in (science.DISTANCE, "NEW_PLIP"):
        count = c.execute("SELECT count(*) AS n FROM input_batches WHERE kind=%s AND metadata->>'method'=%s "
                          "AND metadata->>'profile'=%s", (START, method, profile)).fetchone()["n"]
        if count >= (4 if method == science.DISTANCE else 1):
            raise ValueError("M2_VALIDATION_BUDGET_EXHAUSTED")
    from .m22_validation import reserve
    if method in (science.DISTANCE, "NEW_PLIP"):
        unit = "distance" if method == science.DISTANCE else "plip"
        reserve(c, rid, "contact-analysis", key, {unit: 1}, durable=True,
                context={"method":unit, "pose_id":str(pose["id"]), "chemistry":pose.get("native_chemistry"),
                         "ligand_sha256":pose.get("artifacts",{}).get("ligand")})
    ticket(c, rid, START, key, {"method":method, "profile":("fresh-"+profile if grant else profile), "job_id":job["id"], "pose_id":pose["id"]})


def latest_event(c, rid, job, kinds):
    row = c.execute("SELECT kind,metadata FROM input_batches WHERE research_id=%s AND kind=ANY(%s) "
                    "AND metadata->>'job_id'=%s ORDER BY created_at DESC,id DESC LIMIT 1",
                    (rid, list(kinds), str(job["id"]))).fetchone()
    return row or {}


def cancelled(c,rid,job):
    return latest_event(c,rid,job,(STOP,RESUME)).get("kind") == STOP


def check_resume(grant, event_kind):
    # A durable reservation can precede the START record. A partial job or a missing
    # result cannot establish whether the worker crossed the scientific boundary.
    if event_kind == RESUME and grant and grant["phase"] == fresh.ANALYSIS_PHASE:
        raise HTTPException(409, "FRESH_ENGINEERING_RECOVERY_EVIDENCE_REQUIRED")


def control(c,rid,jid,kind):
    job = owned_job(c, rid, jid)
    grant = fresh.for_study(rid)
    if grant:
        fresh.select_job(c, rid, job["run_ids"], job["pose_ids"], job.get("reference_pose_id"), job.get("methods"))
    if kind == RESUME and grant and grant["phase"] == fresh.ANALYSIS_PHASE and job.get("workflow_version") == native.VERSION:
        c.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("m2:control/"+str(jid),))
        return recovery.request(c, rid, job, grant)
    check_resume(grant, kind)
    c.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("m2:control/"+str(jid),))
    latest = latest_event(c,rid,job,(STOP,RESUME,END))
    metadata = latest.get("metadata", {})
    if metadata.get("status") == "COMPLETED":
        raise HTTPException(409,"ANALYSIS_ALREADY_FINISHED")
    if latest.get("kind") == kind:
        return metadata
    return ticket(c,rid,kind,digest([str(jid),kind,metadata.get("id")]),{
        "job_id":str(jid),"status":"QUEUED" if kind == RESUME else "CANCELLED"})[0]


def analysis(db,rid,job,pose,method):
    source=pose["artifacts"]
    from .m22_native_preflight import contact_key
    key = contact_key(METHOD_VERSION, rid, pose, method)
    with db.transaction() as c:
        hit=cached(c, rid, RESULT, key)
        if hit:
            doc=json.loads(get_blob(hit["artifact_hash"]))
            return {**doc,"id":hit["id"],"result_sha256":hit["artifact_hash"]}, True
        if cancelled(c,rid,job):
            raise ValueError("CANCELLED")
    if method==science.DISTANCE:
        from .m2_alignment import preflight
        preflight()
        is_native = pose.get("source_type") == "M2_STANDARD_BOLTZ"
        q=science.review_geometry(pose,get_blob(source["coordinates" if is_native else "structure"]))
        with db.transaction() as c:
            if cancelled(c,rid,job):
                raise ValueError("CANCELLED")
            claim(c,rid,job,pose,method,key)
        output=engine.calculate(q,"mmcif" if is_native else "pdb",PLATFORM_ROOT)
        if is_native:
            output["source_review"] = digest([pose["prediction_signature"], pose["mapping"], pose["ligand_instance"], source])
        output["method_version"]=geometry.PROTOCOL
    else:
        if not source.get("contacts_xml") or not source.get("plip_receipt"):
            raise ValueError("HISTORICAL_PLIP_SOURCE_UNAVAILABLE")
        receipt=json.loads(get_blob(source["plip_receipt"]))
        output=science.replay(pose,get_blob(source["contacts_xml"]),receipt,get_blob(source["structure"]))
    doc={**output,"pose_id":pose["id"],"molecule_id":pose["molecule_id"],"role":pose["role"],
         "pose_label":pose["label"],"source_type":pose["source_type"],"research_id":str(rid),
         "version_id":None,"accession":pose["accession"],"species":pose["species"],"seed":pose["seed"],
         "sequence_sha256":pose["sequence_sha256"],"mapping_basis":digest(pose["canonical_positions"]),
         "scope_contract":science.SCOPE,"protocol":output["method_version"],"input_hashes":source}
    with db.transaction() as c:
        row=store_json(c,rid,RESULT,key,doc,method=method,pose_id=pose["id"],job_id=job["id"],
                       provenance=doc["provenance"])
    return {**doc,"id":row["id"],"result_sha256":row["artifact_hash"]},False


def compare_outputs(db,rid,job,analyses,method,lineage):
    saved=[]
    thresholds=geometry.THRESHOLDS if method==science.DISTANCE else (None,)
    for l,r in combinations(sorted(analyses,key=lambda x:x["pose_id"]),2):
        for threshold in thresholds:
            key=digest([METHOD_VERSION,method,l["result_sha256"],r["result_sha256"],threshold,"PAIRWISE"])
            with db.transaction() as c:
                if cancelled(c,rid,job):
                    raise ValueError("CANCELLED")
                row=cached(c,rid,PAIR,key)
                if not row:
                    check_scope_budget(c,PAIR,method,24 if method==science.DISTANCE else 6,rid)
                    science.qualify([l, r], threshold)
                    from .m22_validation import reserve
                    reserve(c, rid, "contact-comparison", key, {"threshold" if threshold is not None else "plip_pair": 1},
                            pair=[l["pose_id"], r["pose_id"]], durable=True, context={"method":"comparison",
                            "threshold":threshold,"poses":[l["pose_id"],r["pose_id"]]})
                    doc=science.compare_pair(l,r,threshold,lineage)
                    row=store_json(c,rid,PAIR,key,doc,job_id=job["id"],method=method,
                                   threshold=threshold,left_pose=l["pose_id"],right_pose=r["pose_id"])
                saved.append(row["id"])
    group=None
    if len(analyses)==4:
        key=digest([METHOD_VERSION,method,sorted(a["result_sha256"] for a in analyses),"GROUP_COMMON"])
        with db.transaction() as c:
            if cancelled(c,rid,job):
                raise ValueError("CANCELLED")
            row=cached(c,rid,GROUP,key)
            if not row:
                check_scope_budget(c,GROUP,method,1,rid)
                if os.environ.get("ASSIGN_M22_ACCEPTANCE") and (not fresh.multi_study() or fresh.for_study(rid)):
                    raise ValueError("M22_NEW_GROUP_NOT_AUTHORIZED")
                doc=science.group(analyses,lineage)
                row=store_json(c,rid,GROUP,key,doc,job_id=job["id"],method=method,
                               pose_ids=doc["members"],layer_count=len(doc["layers"]))
            group=row["id"]
    return saved,group


def check_scope_budget(c,kind,method,maximum,rid=None):
    if fresh.multi_study() and rid is not None and not fresh.for_study(rid):
        used=c.execute("SELECT count(*) AS n FROM input_batches WHERE research_id=%s AND kind=%s AND metadata->>'method'=%s",
                       (rid,kind,method)).fetchone()["n"]
        if used >= 512:
            raise ValueError("M2_VALIDATION_BUDGET_EXHAUSTED")
        return
    profile=os.environ.get("ASSIGN_M2_VALIDATION_PROFILE","product")
    if not fresh.active() and profile in {"candidate","formal","production"}:
        # Product work uses a separately certified database and bounded jobs.
        grant=profile if profile!="production" else "formal"
        count=c.execute("SELECT count(*) AS n FROM input_batches WHERE kind=%s AND metadata->>'method'=%s "
                        "AND metadata->>'validation_grant'=%s",(kind,method,grant)).fetchone()["n"]
        if count>=maximum:
            raise ValueError("M2_VALIDATION_BUDGET_EXHAUSTED")


def failure(exc):
    reason=exc.detail if isinstance(exc,HTTPException) else str(exc)
    return reason if isinstance(reason,str) and re.fullmatch("[A-Z0-9_]{1,100}",reason) else "ANALYSIS_FAILED"


def run(db,rid,jid,recovery_id=None):
    with psycopg.connect(db.settings.dsn,autocommit=True,connect_timeout=5) as lock:
        if not lock.execute("SELECT pg_try_advisory_lock(hashtextextended(%s,0))",("m2:local-science",)).fetchone()[0]:
            with db.transaction() as c:
                job = owned_job(c, rid, jid)
                previous = latest_event(c, rid, job, (STOP, RESUME, END, recovery.DISPATCH))
                if job.get("workflow_version") == native.VERSION and previous.get("kind") not in (STOP, END, recovery.DISPATCH):
                    # A second request for the same active job must not publish an interruption.
                    ticket(c, rid, "M22_LOCAL_BUSY", digest([job["id"], previous.get("metadata", {}).get("id")]),
                           {"job_id": job["id"], "status": "WAITING_CPU", "reason": "LOCAL_CPU_IN_USE"})
            return
        with db.transaction() as c:
            job=owned_job(c,rid,jid)
            grant = fresh.for_study(rid)
            if grant:
                fresh.select_job(c, rid, job["run_ids"], job["pose_ids"], job.get("reference_pose_id"), job.get("methods"))
            if recovery_id is not None:
                c.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("m2:control/"+str(jid),))
            last = latest_event(c,rid,job,(STOP,RESUME,END,recovery.DISPATCH))
            if last.get("kind") in (END,STOP,recovery.DISPATCH):
                return
            if recovery_id is not None:
                recovery.require(grant and last.get("kind") == RESUME)
                if not recovery.dispatch(c, rid, job, grant, last["metadata"], recovery_id):
                    return
            else:
                check_resume(grant, last.get("kind"))
            attempt = last.get("metadata",{}).get("id",job["id"])
            poses=[predictions.pose(c,rid,pid) for pid in job["pose_ids"]]
            lineage={(e["parent_id"],e["child_id"]) for e in assets.project(c,rid)["lineage"]}
            from .cpu_molecule_library import catalog
            lineage.update((m["parent_id"],m["id"]) for m in catalog(c,rid).values() if m.get("parent_id"))
        if job.get("workflow_version") == native.VERSION:
            stages = native.execute(db, rid, job, poses, lineage)
            with db.transaction() as c:
                status = ("CANCELLED" if cancelled(c, rid, job) else "PARTIAL" if any(
                    s.get("status") == "RESTRICTED" for s in stages) else "COMPLETED")
                ticket(c, rid, END, digest([job["id"], END, attempt]), {"job_id": job["id"], "attempt_id": attempt,
                       "status": status, "stages": stages, "alignment": "AWAITING_ANCHOR_SELECTION"})
            return
        stages=[]
        for method in (science.DISTANCE,science.PLIP):
            successes=[]
            for pose in poses:
                try:
                    data,hit=analysis(db,rid,job,pose,method)
                    successes.append(data)
                    stages.append({"method":method,"pose":pose["id"],"result":data["id"],
                                   "status":"CACHE_HIT" if hit else data["provenance"]})
                except (ValueError,KeyError,HTTPException,RuntimeError,OSError,subprocess.TimeoutExpired) as exc:
                    stages.append({"method":method,"pose":pose["id"],"status":"RESTRICTED","reason":failure(exc)})
            try:
                pairs,group=compare_outputs(db,rid,job,successes,method,lineage)
                stages.append({"method":method,"pairs":pairs,"group":group})
            except (KeyError,ValueError,HTTPException) as exc:
                stages.append({"method":method,"status":"RESTRICTED","reason":failure(exc)})
        from . import m2_plip
        plip_status=m2_plip.run_one(db,rid,job,poses)
        stages.append(plip_status)
        with db.transaction() as c:
            status=("CANCELLED" if cancelled(c,rid,job) else "PARTIAL" if any(
                i.get("status")=="RESTRICTED" for i in stages) else "COMPLETED")
            ticket(c,rid,END,digest([job["id"],END,attempt]),{"job_id":job["id"],"attempt_id":attempt,"status":status,"stages":stages,
                   "new_plip_status":plip_status["status"],"alignment":"AWAITING_ANCHOR_SELECTION"})


def router(db,mutate):
    api=APIRouter(prefix=ROOT)

    @api.post("/analysis-jobs")
    async def start(rid:UUID,body:Select,request:Request,background:BackgroundTasks):
        job=await mutate(request,lambda c:(native.select(c, rid, body.run_ids, body.pose_ids, body.reference_pose_id, body.methods)
                         if body.methods is not None or body.pose_ids is not None or body.reference_pose_id is not None
                         else make_job(c,rid,body.run_ids,body.seed)) or
                         {"status":"NOT_APPLICABLE","reason":"NO_QUALIFIED_SELECTED_POSES"})
        if job.get("id"):
            background.add_task(run,db,rid,UUID(job["id"]))
        return job

    @api.post("/analysis-jobs/{jid}/resume")
    async def resume(rid:UUID,jid:UUID,request:Request,background:BackgroundTasks):
        event=await mutate(request,lambda c:control(c,rid,jid,RESUME))
        background.add_task(run,db,rid,jid, event["id"] if event.get("schema") == recovery.SCHEMA else None)
        return event

    @api.post("/analysis-jobs/{jid}/cancel")
    async def cancel(rid:UUID,jid:UUID,request:Request):
        return await mutate(request,lambda c:control(c,rid,jid,STOP))

    @api.get("/analysis-jobs")
    def list_jobs(rid:UUID):
        with db.transaction() as c:
            lookup(c,rid)
            jobs = records(c,rid,JOB) + records(c,rid,native.KIND)
            for job in jobs:
                latest = latest_event(c,rid,job,(STOP,RESUME,END,recovery.DISPATCH,"M22_LOCAL_BUSY"))
                job["status"] = latest.get("metadata",{}).get("status","QUEUED")
            return {"jobs":jobs,"receipts":records(c,rid,END),"cancellations":records(c,rid,STOP),
                "analyses":records(c,rid,RESULT),"pairs":records(c,rid,PAIR),"groups":records(c,rid,GROUP)}

    @api.get('/analysis-jobs/analyses/{result_id}/interaction-xml')
    def xml_result(rid: UUID, result_id: UUID):
        with db.transaction() as c:
            lookup(c, rid)
            row = owned(c, rid, result_id, RESULT)
            if row['method'] not in (science.PLIP, 'NEW_PLIP'):
                raise HTTPException(404, 'PLIP_XML_NOT_AVAILABLE')
            result = json.loads(get_blob(row['artifact_hash']))
            sha = result.get('xml_sha256')
            if not sha:
                raise HTTPException(404, 'PLIP_XML_NOT_AVAILABLE')
            return Response(get_blob(sha), media_type='application/xml', headers={
                'X-Content-SHA256': sha, 'Content-Disposition': 'attachment; filename="plip-interactions.xml"'})

    @api.get("/analysis-jobs/results/{kind}/{result_id}")
    def detail(rid:UUID,kind:Literal["analysis","pair","group"],result_id:UUID):
        with db.transaction() as c:
            lookup(c,rid)
            row=owned(c,rid,result_id,{"analysis":RESULT,"pair":PAIR,"group":GROUP}[kind])
            return json.loads(get_blob(row["artifact_hash"]))
    return api
