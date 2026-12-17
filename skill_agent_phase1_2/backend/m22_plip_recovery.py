"""Allow one proven pre-science PLIP recovery on the original Fresh operation."""
from fastapi import HTTPException

from . import m22_fresh_grant as fresh, m2_plip as plip
from .config import PLATFORM_ROOT
from .cpu_research import ticket
from ..scientific.contracts import digest

SCHEMA = "assign.stage6.prestart-plip-recovery.v1"
DISPATCH = "M22_PRESTART_RECOVERY_DISPATCH"
REASON = "M2_PLIP_MEMORY_LOW"


def require(ok, code="FRESH_ENGINEERING_RECOVERY_EVIDENCE_REQUIRED"):
    if not ok:
        raise HTTPException(409, code)


def prestart_receipt(job, end, pose_id):
    stages = end.get("stages") or []
    require(end.get("job_id") == end.get("attempt_id") == job["id"]
            and end.get("status") == "PARTIAL" and len(stages) == 1)
    stage = stages[0]
    require(stage.get("method") == plip.METHOD and stage.get("status") == "RESTRICTED"
            and stage.get("reason") == REASON and stage.get("started") is False
            and stage.get("execution_verified") is False and not stage.get("result"))
    reviews = stage.get("input_reviews") or []
    require(len(reviews) == 1 and reviews[0].get("pose") == pose_id
            and reviews[0].get("source_selected_pose_id") == pose_id
            and reviews[0].get("layer") == "STRUCTURE_STAGE"
            and reviews[0].get("reason") == REASON and reviews[0].get("started") is False)


def evidence(c, rid, job, grant):
    from . import m2_analysis_jobs as jobs
    binding = grant.get("analysis_binding", {})
    require(grant.get("environment") == "candidate" and grant.get("phase") == fresh.ANALYSIS_PHASE
            and grant.get("research_id") == str(rid) and "plip" in grant.get("methods", ())
            and job.get("workflow_version") == jobs.native.VERSION and job.get("research_id") == str(rid)
            and job.get("methods") == [jobs.science.PLIP] and job.get("pose_ids") == [binding.get("pose_id")]
            and job.get("run_ids") == [binding.get("run_id")] and job.get("reference_pose_id") is None)
    current = fresh.current(c, rid, result=True)
    require(current and current["sha256"] == grant["sha256"])
    pose_id = binding["pose_id"]
    pose = jobs.predictions.pose(c, rid, pose_id)
    require(pose.get("source_type") == "M2_STANDARD_BOLTZ" and pose.get("layer") == "STRUCTURE_STAGE")
    fresh.method_scope(c, grant, rid, "contact-analysis", {
        "method":"plip", "pose_id":pose_id, "chemistry":pose.get("native_chemistry"),
        "ligand_sha256":pose.get("artifacts", {}).get("ligand")})
    end = jobs.latest_event(c, rid, job, (jobs.STOP, jobs.END))
    require(end.get("kind") == jobs.END)
    receipt = end["metadata"]
    prestart_receipt(job, receipt, pose_id)
    # Bind the original browser-created job to this same grant. Reusing a
    # similarly shaped pre-existing job from a different grant is not eligible.
    original = c.execute(
        "SELECT body_sha256 FROM idempotency_keys WHERE endpoint=%s AND status_code=200 "
        "AND response->>'id'=%s ORDER BY created_at,key LIMIT 1",
        (f"POST:/api/v1/researches/{rid}/cpu/binding-predictions/analysis-jobs@fresh/{grant['sha256']}",
         job["id"])).fetchone()
    require(original, "FRESH_ORIGINAL_JOB_GRANT_RECEIPT_REQUIRED")
    key = plip.operation_key(rid, pose)
    operation = digest([grant["environment"], str(rid), "contact-analysis", key])
    conflict = c.execute(
        "SELECT 1 FROM input_batches WHERE research_id=%s AND "
        "((kind=ANY(%s) AND (content_sha256=%s OR "
        "(metadata->>'pose_id'=%s AND (metadata->>'method'=%s OR kind=%s)))) OR "
        "(kind=ANY(%s) AND (metadata->>'operation_id'=%s OR (metadata->'units') ? 'plip'))) LIMIT 1",
        (rid, [jobs.START, jobs.RESULT, plip.FAILED], key, pose_id, plip.METHOD, plip.FAILED,
         [fresh.LEDGER, "M22_VALIDATION_RESERVATION"], operation)).fetchone()
    require(not conflict, "FRESH_PLIP_EXECUTION_RECONCILIATION_REQUIRED")
    return {"schema":SCHEMA, "campaign":grant["campaign"], "environment":grant["environment"],
            "job_id":job["id"], "pose_id":pose_id, "run_id":binding["run_id"], "method":"plip",
            "grant_sha256":grant["sha256"], "source_receipt_id":receipt["id"],
            "source_receipt_sha256":digest(receipt), "original_request_sha256":original["body_sha256"],
            "method_key":key, "operation_id":operation}


def admit_resources():
    try:
        return plip.strict.resource_preflight(PLATFORM_ROOT)
    except (ValueError, OSError) as exc:
        code = plip.reason(exc)
        raise HTTPException(409, code) from exc


def request(c, rid, job, grant):
    from . import m2_analysis_jobs as jobs
    # Exclude both an in-flight scientific worker and another concurrent admission.
    require(c.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0)) AS ok",
                      ("m2:local-science",)).fetchone()["ok"], "FRESH_SCIENCE_WORKER_BUSY")
    latest = jobs.latest_event(c, rid, job, (jobs.STOP, jobs.END, jobs.RESUME, DISPATCH, "M22_LOCAL_BUSY"))
    require(latest.get("kind") == jobs.END)
    proof = evidence(c, rid, job, grant)
    used = c.execute("SELECT metadata->>'method' AS method FROM input_batches WHERE kind=%s "
                     "AND metadata->>'schema'=%s AND metadata->>'environment'=%s "
                     "AND metadata->>'campaign'=%s", (jobs.RESUME, SCHEMA, grant["environment"], grant["campaign"])).fetchall()
    require(len(used) < 4 and not any(row["method"] == "plip" for row in used),
            "FRESH_ENGINEERING_RECOVERY_EXHAUSTED")
    available = admit_resources()
    event, inserted = ticket(c, rid, jobs.RESUME, digest([SCHEMA, proof["operation_id"]]),
                             {**proof, "status":"QUEUED", "preflight_available_bytes":available})
    require(inserted, "FRESH_ENGINEERING_RECOVERY_EXHAUSTED")
    return event


def dispatch(c, rid, job, grant, event, request_id):
    from . import m2_analysis_jobs as jobs
    require(request_id and event.get("id") == request_id and event.get("schema") == SCHEMA)
    proof = evidence(c, rid, job, grant)
    require(all(event.get(k) == v for k, v in proof.items()))
    # run() holds the session-wide local-science lock. A crash after this durable
    # record leaves the recovery spent; another callback cannot enter the method.
    _, inserted = ticket(c, rid, DISPATCH, digest([SCHEMA, proof["operation_id"], "dispatch"]),
                         {**proof, "request_id":request_id, "status":"RUNNING"})
    require(inserted, "FRESH_ENGINEERING_RECOVERY_EXHAUSTED")
    try:
        admit_resources()
    except HTTPException as exc:
        ticket(c, rid, jobs.END, digest([job["id"], jobs.END, request_id]), {
            "job_id":job["id"], "attempt_id":request_id, "source_receipt_id":proof["source_receipt_id"],
            "status":"PARTIAL", "stages":[{"method":plip.METHOD,"status":"RESTRICTED",
            "pose":proof["pose_id"],"started":False,"execution_verified":False,"reason":exc.detail}]})
        return False
    return True
