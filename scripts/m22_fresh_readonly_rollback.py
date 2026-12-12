"""Park the candidate on an expired, read-only v1 input grant or restore its original v2 pin."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import socket
import sys
from urllib.parse import urlparse
from uuid import UUID

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from skill_agent_phase1_2.backend import app_drain, cpu_discoveries, m2_analysis_jobs, m22_fresh_grant as fresh
from skill_agent_phase1_2.backend.config import Settings
from skill_agent_phase1_2.backend.db import Database
from skill_agent_phase1_2.scientific.contracts import digest


def require(ok, message):
    if not ok:
        raise ValueError(message)


def bounded(path):
    with path.open("rb") as stream:
        raw = stream.read(16385)
    require(len(raw) <= 16384, "OPERATOR_DOCUMENT_TOO_LARGE")
    return raw


@contextmanager
def fence_listener(port):
    with socket.socket() as probe:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            probe.bind(("127.0.0.1", port))
        except OSError as exc:
            raise ValueError("CANDIDATE_LISTENER_NOT_STOPPED") from exc
        yield


def rollback_view(grant):
    # The v1 application accepts this record on startup only after the operator's
    # matching pin has been written. Its grant is expired even if quiescence is lost.
    view = {k: v for k, v in grant.items() if k not in {"input_revision", "sha256"}}
    view.update(schema="assign.m22.fresh-grant.v1", previous_grant_sha256=grant["sha256"],
                expires_at="2000-01-01T00:00:00+00:00")
    fresh.validate(view, "candidate")
    return (json.dumps(view, sort_keys=True, indent=2) + "\n").encode()


def transition(db, grant, receipt, receipt_sha, view_sha):
    require(grant["schema"] == "assign.m22.fresh-grant.v2" and grant["phase"] == "INPUT_ONLY"
            and grant["environment"] == "candidate", "CANDIDATE_INPUT_REVISION_ONLY")
    require(os.environ.get("ASSIGN_RELEASE_QUIESCENT") == "1"
            and os.environ.get("ASSIGN_DISCOVERY_RECOVER_ON_START") == "0", "QUIESCENCE_REQUIRED")
    web, api, port = fresh.PORTS["candidate"]
    require(urlparse(db.settings.dsn).port == port and urlparse(db.settings.origin).port == web
            and db.settings.api_host == f"127.0.0.1:{api}", "CANDIDATE_PORT_MISMATCH")
    op = receipt.get("operation")
    require(receipt.get("schema") == "assign.m22.input-only-rollback.v1" and op in ("park", "resume")
            and receipt.get("research_id") == grant["research_id"]
            and receipt.get("revised_grant_sha256") == grant["sha256"]
            and receipt.get("original_grant_sha256") == grant["input_revision"]["original_grant_sha256"]
            and all(receipt.get(k) == [] for k in ("active_local", "claimed", "unknown_external", "unsettled_cost"))
            and all(fresh.SHA.fullmatch(receipt.get(k, "")) for k in
                    ("protection_point_sha256", "outbound_watermark_sha256", "task_watermark_sha256"))
            and isinstance(receipt.get("reviewer"), str) and 0 < len(receipt["reviewer"].strip()) <= 96,
            "INCOMPLETE_RECONCILIATION")
    prior = str(UUID(receipt["expected_pin_id"]))
    when = datetime.fromisoformat(receipt["created_at"])
    require(when.tzinfo and 0 <= (datetime.now(timezone.utc) - when).total_seconds() <= 900,
            "RECENT_QUIESCENCE_EVIDENCE_REQUIRED")
    rid = grant["research_id"]
    target = view_sha if op == "park" else grant["sha256"]
    with fence_listener(api), fence_listener(web), db.transaction() as conn:
        require(conn.execute("SELECT inet_server_port() AS p").fetchone()["p"] == port, "CANDIDATE_PORT_MISMATCH")
        app_drain.begin_drain(conn)
        active = app_drain.active_work(conn)
        discoveries = conn.execute("SELECT id,research_id FROM input_batches WHERE kind=%s", (cpu_discoveries.JOB,)).fetchall()
        active["discoveries"] = sum(cpu_discoveries.state(conn, j["research_id"], j["id"])["status"]
                                    in {"QUEUED", "RUNNING", "INTERRUPTED"} for j in discoveries)
        jobs = conn.execute("SELECT id,research_id FROM input_batches WHERE kind=ANY(%s)",
                            ([m2_analysis_jobs.JOB, m2_analysis_jobs.native.KIND],)).fetchall()
        events = (m2_analysis_jobs.STOP, m2_analysis_jobs.RESUME, m2_analysis_jobs.END, "M22_LOCAL_BUSY")
        active["structural_jobs"] = sum(m2_analysis_jobs.latest_event(conn, j["research_id"], j, events)
                                        .get("metadata", {}).get("status") not in
                                        {"COMPLETED", "PARTIAL", "CANCELLED", "FAILED"} for j in jobs)
        require(not any(active[k] for k in ("tasks", "decisions", "unresolved_calls", "discoveries", "structural_jobs")),
                "PENDING_WORK")
        for resource in ("fresh-deployment", "m2:local-science"):
            require(conn.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0)) AS ok",
                                 (resource,)).fetchone()["ok"], "ACTIVE_OPERATION")
        rows = conn.execute("SELECT id,metadata FROM input_batches WHERE kind=%s ORDER BY created_at,id",
                            (fresh.PIN,)).fetchall()
        require(rows and rows[-1]["metadata"]["environment"] == "candidate", "CANDIDATE_PIN_REQUIRED")
        head, state = rows[-1], rows[-1]["metadata"]
        if state.get("rollback_receipt_sha256") == receipt_sha and state["grant_sha256"] == target:
            return str(head["id"])
        require(str(head["id"]) == prior and state["phase"] == "INPUT_ONLY", "HEAD_CHANGED")
        source = next((row["metadata"] for row in rows if row["metadata"]["grant_sha256"] == grant["sha256"]
                       and "rollback_operation" not in row["metadata"]), None)
        require(source and source["phase"] == "INPUT_ONLY" and source["input_revision"] == grant["input_revision"]
                and source["scope"] == digest({k: grant[k] for k in fresh.IDENTITY}), "ORIGINAL_REVISION_PIN_REQUIRED")
        fresh.original_package(conn, grant)
        if op == "park":
            require(state["grant_sha256"] == grant["sha256"], "REVISION_IS_NOT_ACTIVE")
        else:
            require(state["grant_sha256"] == view_sha and state.get("rollback_operation") == "park"
                    and state.get("parked_revision_sha256") == grant["sha256"], "PARKED_REVISION_REQUIRED")
        item = {**source, "grant_sha256": target, "previous_grant_sha256": state["grant_sha256"],
                "rollback_operation": op, "rollback_receipt_sha256": receipt_sha,
                "rollback_predecessor_id": prior, "parked_revision_sha256": grant["sha256"],
                "reviewer": receipt["reviewer"], "active_work": active}
        item.pop("id", None)
        if op == "park":
            item.update(input_revision=None, expires_at="2000-01-01T00:00:00+00:00")
        key = digest({"operation": op, "predecessor": prior, "receipt": receipt_sha})
        row, created = fresh.ticket(conn, rid, fresh.PIN, key, item)
        latest = conn.execute("SELECT id FROM input_batches WHERE kind=%s ORDER BY created_at DESC,id DESC LIMIT 1",
                              (fresh.PIN,)).fetchone()
        require(created and str(latest["id"]) == row["id"], "HEAD_CHANGED")
        return row["id"]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--review", type=Path, required=True)
    p.add_argument("--review-sha256", required=True)
    p.add_argument("--view-file", type=Path, required=True)
    a = p.parse_args()
    raw = bounded(a.review)
    require(sha256(raw).hexdigest() == a.review_sha256, "REVIEW_HASH_MISMATCH")
    grant = fresh.active()
    require(grant and grant["schema"] == "assign.m22.fresh-grant.v2", "LIVE_REVISION_REQUIRED")
    view = rollback_view(grant)
    if a.view_file.exists():
        require(bounded(a.view_file) == view, "READ_ONLY_VIEW_CONFLICT")
    else:
        with a.view_file.open("xb") as out:
            out.write(view)
    pin = sha256(view).hexdigest()
    row = transition(Database(Settings.environment()), grant, json.loads(raw), a.review_sha256, pin)
    print(json.dumps({"pin_id": row, "legacy_read_only_grant_sha256": pin, "grant_scope": "INPUT_ONLY"}))


if __name__ == "__main__":
    main()
