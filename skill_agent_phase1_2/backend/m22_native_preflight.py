"""Read-only preflight for an exact native pose in the existing structural workflow."""
from uuid import UUID

from fastapi import APIRouter, HTTPException

from .cpu_research import owned
from .cpu_storage import get_blob
from .m2_intake import ROOT
from ..scientific.contracts import digest


def contact_key(version, rid, pose, method):
    return digest([version, str(rid), pose["id"], pose["prediction_signature"], pose["artifacts"], method])


def router(db):
    from . import m2_analysis_jobs as jobs, m2_prediction_results as predictions
    from ..scientific.m2_contact_methods import DISTANCE
    api = APIRouter(prefix=ROOT)

    @api.get("/poses/{pid}/native-analysis-preflight")
    def preflight(rid: UUID, pid: UUID):
        with db.transaction() as c:
            pose = owned(c, rid, pid, predictions.POSE)
            if pose.get("source_type") != "M2_STANDARD_BOLTZ":
                raise HTTPException(422, "STANDARD_NATIVE_POSE_REQUIRED")
            key = contact_key(jobs.METHOD_VERSION, rid, pose, DISTANCE)
            result = jobs.cached(c, rid, jobs.RESULT, key)
            start = jobs.cached(c, rid, jobs.START, key)
            refs = pose.get("artifacts", {})
            coordinates = refs.get("coordinates") or refs.get("structure")
            if coordinates:
                get_blob(coordinates)
            if result:
                get_blob(result["artifact_hash"])
            state = "CACHED" if result else "START_WITHOUT_RESULT" if start else "NOT_STARTED"
            return {"schema": "assign.native-analysis-preflight.v1", "research_id": str(rid), "pose_id": str(pid),
                    "method": DISTANCE, "method_version": jobs.METHOD_VERSION, "resource": "LOCAL_CPU",
                    "preflight_side_effects": [], "execution_requires_authorization": True,
                    "execution_side_effects": ["SCIENTIFIC_TASK", "METHOD_RESULT", "IMMUTABLE_ARTIFACT"],
                    "qualification": pose.get("geometry_qualification", "NATIVE_MAPPING_REVIEW_REQUIRED"),
                    "idempotency_key_sha256": key, "execution_status": state,
                    "task_id": start.get("job_id") if start else None,
                    "evidence_id": result.get("id") if result else None,
                    "input_artifact_sha256": coordinates,
                    "result_artifact_sha256": result.get("artifact_hash") if result else None}
    return api
