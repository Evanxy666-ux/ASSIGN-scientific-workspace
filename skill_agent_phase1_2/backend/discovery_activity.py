"""Read-only reconciliation of append-only public discovery events."""
import errno
import json
import os
from uuid import UUID

from fastapi import HTTPException

from .config import PLATFORM_ROOT
from .cpu_storage import get_blob


def lock_held(path):
    """Probe the worker's existing exclusive lock without creating or editing a file."""
    try:
        handle = path.open("rb")
    except FileNotFoundError:
        return False
    except OSError:
        return None
    with handle:
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBRLCK, 1)
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except OSError as exc:
            if exc.errno in (errno.EACCES, errno.EAGAIN) or getattr(exc, "winerror", None) == 33:
                return True
            return None
    return False


def resolve_discovery_job_status(rid, job_id, receipt, evidence):
    job = str(UUID(str(job_id)))
    latest = receipt or {}
    status = latest.get("status")
    if status in ("CANCELLED", "FAILED"):
        return {"status":status}
    if status == "COMPLETED":
        try:
            document = json.loads(get_blob(evidence["artifact_hash"]))
            papers, refs = document["papers"], document["references"]
            detail = latest.get("detail") or {}
            if (latest.get("stage") == "registered" and document["job_id"] == job
                and document["research_id"] == str(rid) and isinstance(papers, list) and isinstance(refs, list)
                and len(papers) == detail.get("papers") and len(refs) == detail.get("references")):
                return {"status":"COMPLETED", "papers":len(papers), "references":len(refs),
                        "artifact_sha256":evidence["artifact_hash"]}
        except (HTTPException, ValueError, KeyError, TypeError, OSError):
            pass
    elif lock_held(PLATFORM_ROOT / "m18-public-cache" / (job+".lock")) is True:
        return {"status":"RUNNING"}
    return {"status":"LEASE_EXPIRED_NEEDS_REVIEW"}


def discovery_jobs(conn, rid):
    rows = conn.execute("""
        SELECT j.id::text, j.kind, j.created_at, latest.metadata AS receipt, evidence.metadata AS evidence
        FROM input_batches j
        LEFT JOIN LATERAL (
           SELECT metadata FROM input_batches WHERE research_id=j.research_id AND kind='CPU_DISCOVERY_STAGE'
           AND metadata->>'job_id'=j.id::text ORDER BY created_at DESC,id DESC LIMIT 1
        ) latest ON true
        LEFT JOIN LATERAL (
           SELECT metadata FROM input_batches WHERE research_id=j.research_id AND kind='CPU_DISCOVERY_EVIDENCE'
           AND metadata->>'job_id'=j.id::text ORDER BY created_at DESC,id DESC LIMIT 1
        ) evidence ON true
        WHERE j.research_id=%s AND j.kind='CPU_DISCOVERY_JOB' ORDER BY j.created_at DESC,j.id DESC
    """,(rid,)).fetchall()
    return [{"id":r["id"],"kind":r["kind"],"created_at":r["created_at"],"source_type":"LOCAL_RECORD",
             "label":(r["receipt"] or {}).get("stage",""),**resolve_discovery_job_status(
                 rid,r["id"],r["receipt"],r["evidence"])} for r in rows]
