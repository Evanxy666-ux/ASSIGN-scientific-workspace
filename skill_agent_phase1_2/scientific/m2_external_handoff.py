"""Transfer metadata for a prepared prediction. This contract does not submit jobs."""
from .contracts import digest

CONTRACT = "assign.external-prediction-handoff.v1"


def pending(research_id, package_id, package_hash, manifest):
    specification = {k: manifest[k] for k in ("protocol","research_id","molecule","construct","guidance","seed")}
    if specification["research_id"] != str(research_id):
        raise ValueError("PREDICTION_HANDOFF_RESEARCH_MISMATCH")
    return {
        "contract": CONTRACT, "state": "AWAITING_EXTERNAL_RESULT", "research_id": str(research_id),
        "package_id": str(package_id), "input_sha256": package_hash,
        "specification_sha256": digest(specification), "specification": specification,
        "input_members": manifest["member_hashes"], "input_qualification": manifest["qualification"],
        "authorization": None, "external_job_id": None, "attempt_id": None, "checkpoint": None,
        "execution_environment": None, "output_sha256": None, "transfer_manifest": None,
        "gpu_executions": 0, "protocol_limits": manifest["limits"],
    }
