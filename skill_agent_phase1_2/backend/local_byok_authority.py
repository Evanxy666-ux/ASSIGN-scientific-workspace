"""Server-owned admission for the local-byok study assistant."""
from fastapi import HTTPException

from . import cny_ledger


def admit(c,rid,objective,allow_local_action,provider_ready):
    # The caller takes the study advisory lock before checking admission.
    previous=c.execute("SELECT id FROM assistant_run WHERE study_id=%s AND objective=%s AND status='RECONCILE' LIMIT 1",
                       (rid,objective)).fetchone()
    if previous:
        raise HTTPException(409,"UNKNOWN_CALL_FENCED_NO_RESEND",headers={"X-Assign-Existing-Run":str(previous["id"])})
    if not provider_ready:
        raise HTTPException(409,"BYOK_KEY_REQUIRED")
    active=c.execute("SELECT id FROM assistant_run WHERE study_id=%s AND status IN ('READY','RUNNING')",(rid,)).fetchone()
    if active:
        raise HTTPException(409,"ASSISTANT_RUN_ACTIVE",headers={"X-Assign-Existing-Run":str(active["id"])})
    if cny_ledger.summary(c)["remaining_micro_cny"]<=0:
        raise HTTPException(409,"DEEPSEEK_CNY_CAP_EXCEEDED")


def verify_action(run,study):
    if run["study_id"]!=str(study) or run["is_archived_m23"] or run["status"]!="RUNNING":
        raise HTTPException(409,"ASSISTANT_RUN_NOT_ACTIONABLE")
    if not run["allow_local_action"] or run["side_effects_used"]:
        raise HTTPException(403,"ASSISTANT_LOCAL_ACTION_NOT_AUTHORIZED")
