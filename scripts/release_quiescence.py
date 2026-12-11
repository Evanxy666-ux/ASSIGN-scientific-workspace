"""Recognize stationary DrugCLIP workflow-fixture returns during formal release protection."""
import hashlib
import json
import re
from types import SimpleNamespace

import psycopg
from psycopg.rows import dict_row


def digest(value):
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def fixture_proof(row):
    handoff, event, batch = row["handoff"], row["event"], row["batch"]
    if not event or not batch or row["has_result"] or row["has_continuation"]:
        return None
    manifest, metadata, payload = handoff["manifest"], batch["metadata"], event["payload"]
    raw = metadata.get("source_sha256", "")
    receipt = metadata.get("receipt_sha256")
    kind = "WORKFLOW_FIXTURE"
    if not (
        handoff["state"] == event["state"] == "HOLD" and handoff["version"] == event["version"]
        and handoff["id"] == event["handoff_id"] == manifest.get("handoff_id") == metadata.get("handoff_id")
        and handoff["research_id"] == manifest.get("research_id") == batch["research_id"]
        and not handoff["hold_reasons"] and handoff["qualification"] is None and handoff["continuation"] is None
        and manifest.get("contract") == "LOCAL_CPU_FISHING_HANDOFF_V1" and manifest.get("external_submission") == "NOT_VERIFIED"
        and manifest.get("version_id") == metadata.get("version_id") and digest(manifest) == handoff["manifest_sha256"]
        and event["kind"] == "CPU_FISHING_FILE_IMPORTED" and batch["kind"] == "CPU_FISHING_RETURN"
        and batch["status"] == "REGISTERED" and batch["id"] == payload.get("return_id") == metadata.get("id")
        and payload.get("source_kind") == metadata.get("source_kind") == metadata.get("provenance") == kind
        and payload.get("binding_status") == metadata.get("binding_status") == "WORKFLOW_FIXTURE_BOUND"
        and metadata.get("scientific_status") == "TARGET_HYPOTHESES_ONLY_FIXTURE" and metadata.get("provider_attestation") == "NOT_VERIFIED"
        and metadata.get("issues") == [] and isinstance(raw, str) and re.fullmatch(r"[a-f0-9]{64}", raw)
        and (receipt is None or isinstance(receipt, str) and re.fullmatch(r"[a-f0-9]{64}", receipt))
        and isinstance(metadata.get("records"), list) and 0 < len(metadata["records"]) == metadata.get("row_count")
        and batch["content_sha256"] == digest([handoff["id"], raw, receipt, kind])
    ):
        return None
    return {"handoff_id": handoff["id"], "research_id": handoff["research_id"], "version": handoff["version"],
            "return_id": batch["id"], "source_sha256": raw, "record_sha256": digest([handoff, event, batch])}


def fixture_watermark(conn):
    rows = conn.execute("""
        SELECT to_jsonb(h) AS handoff, to_jsonb(e) AS event, to_jsonb(b) AS batch,
               EXISTS(SELECT 1 FROM external_handoff_results r WHERE r.handoff_id=h.id) AS has_result,
               EXISTS(SELECT 1 FROM external_handoff_continuations c WHERE c.handoff_id=h.id) AS has_continuation
        FROM external_handoffs h
        LEFT JOIN external_handoff_events e ON e.handoff_id=h.id AND e.version=h.version
        LEFT JOIN input_batches b ON b.research_id=h.research_id AND b.id::text=e.payload->>'return_id'
        WHERE h.state='HOLD' ORDER BY h.id
    """)
    proofs = []
    for row in rows:
        proof = fixture_proof(row)
        if proof is None:
            return None
        proofs.append(proof)
    return proofs


def formal_connection():
    return psycopg.connect(host="127.0.0.1", port=20872, dbname="assign_unified", user="assign_unified_owner",
                           options="-c default_transaction_read_only=on", connect_timeout=5, row_factory=dict_row)


def snapshot(observer, connection_factory=formal_connection):
    def witness():
        with connection_factory() as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            return fixture_watermark(conn)

    before = witness()
    original = observer.snapshot()
    after = witness()
    if before is None or after is None or before != after:
        return {**original, "status": "HOLD", "blocking": [*original["blocking"], ["external_handoffs", "UNVERIFIED_OR_CHANGED_HOLD"]]}
    if not before:
        return original
    blockers = [["external_handoffs", "HOLD", len(before)]] * 2
    if (original["status"] != "HOLD" or original["stable"] is not True or original["first_digest"] != original["second_digest"]
            or original["blocking"] != blockers):
        return {**original, "status": "HOLD"}
    watermark = digest([original["second_digest"], before])
    return {**original, "status": "PASS", "blocking": [], "legacy_blocking": original["blocking"],
            "legacy_digest": original["second_digest"], "first_digest": watermark, "second_digest": watermark,
            "stationary_workflow_fixtures": before}


def for_release(observer):
    return SimpleNamespace(snapshot=lambda: snapshot(observer))
