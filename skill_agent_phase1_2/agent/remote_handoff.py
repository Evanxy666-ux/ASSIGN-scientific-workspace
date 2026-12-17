"""Read-only interpretation of a durable remote intent. No transport is created."""
from collections.abc import Mapping


def handoff_disposition(job: Mapping | None) -> str:
    """Interpret an authoritative ledger lookup for the proposed M3 handoff."""
    if job is None:
        return "SEPARATE_EXECUTOR_AUTHORIZATION_REQUIRED"
    if not job.get("job_id") or not job.get("attempt_id"):
        return "RECONCILE"
    state = job.get("state")
    if state in {"SUBMITTED", "RUNNING"}:
        return "QUERY_EXISTING"
    if state == "CANCEL_REQUESTED":
        return "VERIFY_REMOTE_STOP"
    if state == "COMPLETED":
        return "VERIFY_RETURNED_ARTIFACTS"
    if state in {"FAILED", "CANCELLED"}:
        return "PRESERVE_TERMINAL_RECEIPT"
    return "RECONCILE"
