"""Research-scoped, resumable scientific intake. The shared CPU server owns the transaction."""
import base64
import binascii
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request
from pydantic import Field

from . import m22_fresh_grant as fresh
from .config import PLATFORM_ROOT
from .cpu_research import owned, ticket
from .cpu_storage import put_blob
from .models import StrictModel
from .research_management import lookup
from ..scientific.contracts import digest
from ..scientific import m2_uploads as limits

ROOT = "/api/v1/researches/{rid}/cpu/binding-predictions"
SESSION = "M2_UPLOAD_SESSION"
PREVIEW = "M2_IMPORT_PREVIEW"
DONE = "M2_IMPORT_COMMIT"
CANCEL = "M2_UPLOAD_CANCEL"
Kind = Literal["historical_research_assets", "boltz_native", "historical_d2"]


class Member(StrictModel):
    name: str = Field(min_length=1, max_length=240)
    size: int = Field(gt=0, le=limits.TRANSFER_BYTES, strict=True)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class Upload(StrictModel):
    kind: Kind
    files: list[Member] = Field(min_length=1, max_length=limits.FILE_COUNT)


class Chunk(StrictModel):
    file_index: int = Field(ge=0, lt=limits.FILE_COUNT, strict=True)
    part: int = Field(ge=0, lt=limits.TRANSFER_BYTES // limits.PART_BYTES, strict=True)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    content: str = Field(min_length=4, max_length=((limits.PART_BYTES + 2) // 3) * 4)


class Confirm(StrictModel):
    native_methods: list[Literal["HEAVY_ATOM_DISTANCE","PLIP_CHEMICAL"]] = Field(default_factory=list,max_length=2)
    preview_id: UUID
    preview_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


def utcnow():
    return datetime.now(timezone.utc)


def by_session(conn, rid, kind, sid):
    row = conn.execute(
        "SELECT metadata FROM input_batches WHERE research_id=%s AND kind=%s AND metadata->>'session_id'=%s "
        "ORDER BY created_at DESC LIMIT 1", (rid, kind, str(sid))
    ).fetchone()
    return row["metadata"] if row else None


def staging(rid, sid):
    path = PLATFORM_ROOT / "m2-upload-staging" / str(UUID(str(rid))) / str(UUID(str(sid)))
    for item in (PLATFORM_ROOT, path.parent.parent, path.parent, path):
        if item.is_symlink() or (item.exists() and getattr(item.lstat(), "st_file_attributes", 0) & 0x400):
            raise HTTPException(409, "INDIRECT_STAGING_PATH")
    return path


def clean_stage(rid, sid):
    path = staging(rid, sid)
    if path.is_dir():
        for item in path.iterdir():
            if item.is_file() and re.fullmatch(r"\d+-\d+\.part|pending-[a-zA-Z0-9_-]+", item.name):
                item.unlink(missing_ok=True)
        if not any(path.iterdir()):
            path.rmdir()


def get_session(conn, rid, sid, *, active=True):
    lookup(conn, rid)
    data = owned(conn, rid, sid, SESSION)
    fresh.upload(c=conn, rid=rid, kind=data["kind"], files=data["files"])
    if active:
        if by_session(conn, rid, DONE, sid) or by_session(conn, rid, CANCEL, sid):
            raise HTTPException(409, "UPLOAD_CLOSED")
        if utcnow() >= datetime.fromisoformat(data["expires_at"]):
            clean_stage(rid, sid)
            raise HTTPException(410, "UPLOAD_EXPIRED")
    return data


def new_session(conn, rid, body, operation_key):
    lookup(conn, rid)
    files = [m.model_dump() for m in body.files]
    fresh.upload(c=conn, rid=rid, kind=body.kind, files=files)
    names = set()
    for member in files:
        name = limits.safe_name(member["name"]).casefold()
        if name in names:
            raise ValueError("DUPLICATE_MEMBER_PATH")
        names.add(name)
        if not name.endswith(".zip") and member["size"] > limits.FILE_BYTES:
            raise ValueError("FILE_TOO_LARGE")
    if sum(f["size"] for f in files) > limits.TRANSFER_BYTES:
        raise ValueError("UPLOAD_SIZE_LIMIT")
    # The CPU transaction already serializes writers within one study.
    rows = conn.execute("SELECT id,metadata FROM input_batches WHERE research_id=%s AND kind=%s",
                        (rid, SESSION)).fetchall()
    reserved = 0
    for row in rows:
        sid = row["id"]
        if (datetime.fromisoformat(row["metadata"]["expires_at"]) <= utcnow()
                or by_session(conn, rid, DONE, sid) or by_session(conn, rid, CANCEL, sid)):
            clean_stage(rid, sid)
        else:
            reserved += sum(f["size"] for f in row["metadata"]["files"])
    if reserved + sum(f["size"] for f in files) > limits.EXPANDED_BYTES:
        raise ValueError("STUDY_UPLOAD_STAGING_FULL")
    key = digest(["M2_UPLOAD_V1", str(rid), operation_key])
    return ticket(conn, rid, SESSION, key, {
        "research_id": str(rid), "kind": body.kind, "files": files,
        "part_bytes": limits.PART_BYTES, "expires_at": (utcnow() + timedelta(hours=24)).isoformat()
    })[0]


def write_chunk(conn, rid, sid, body):
    doc = get_session(conn, rid, sid)
    if body.file_index >= len(doc["files"]):
        raise ValueError("UPLOAD_MEMBER_MISMATCH")
    size = doc["files"][body.file_index]["size"]
    remaining = size - body.part * limits.PART_BYTES
    if remaining <= 0:
        raise ValueError("UPLOAD_OFFSET_INVALID")
    data = base64.b64decode(body.content, validate=True)
    if len(data) != min(remaining, limits.PART_BYTES) or hashlib.sha256(data).hexdigest() != body.sha256:
        raise ValueError("UPLOAD_PART_MISMATCH")
    directory = staging(rid, sid)
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"{body.file_index}-{body.part}.part"
    if target.exists():
        if target.read_bytes() != data:
            raise ValueError("UPLOAD_PART_CONFLICT")
    else:
        with tempfile.NamedTemporaryFile(dir=directory, prefix="pending-", delete=False) as stream:
            pending = Path(stream.name)
            try:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            except OSError:
                stream.close()
                pending.unlink(missing_ok=True)
                raise
        try:
            os.replace(pending, target)
        finally:
            pending.unlink(missing_ok=True)
    return {"session_id": str(sid), "file_index": body.file_index, "part": body.part, "sha256": body.sha256}


def parts_status(rid, sid, doc):
    path = staging(rid, sid)
    stored = []
    if path.exists():
        for item in path.iterdir():
            match = re.fullmatch(r"(\d+)-(\d+)\.part", item.name)
            if match and item.is_file():
                stored.append([int(match[1]), int(match[2])])
    return {"session_id": str(sid), "files": doc["files"], "received": sorted(stored),
            "kind": doc["kind"], "part_bytes": limits.PART_BYTES, "expires_at": doc["expires_at"]}


def originals(rid, sid, doc):
    path = staging(rid, sid)
    for index, member in enumerate(doc["files"]):
        chunks = (member["size"] + limits.PART_BYTES - 1) // limits.PART_BYTES
        try:
            data = b"".join((path / f"{index}-{p}.part").read_bytes() for p in range(chunks))
        except FileNotFoundError:
            raise ValueError("UPLOAD_INCOMPLETE") from None
        if len(data) != member["size"] or hashlib.sha256(data).hexdigest() != member["sha256"]:
            raise ValueError("UPLOAD_CONTENT_MISMATCH")
        yield member["name"], data


def members(rid, sid, doc):
    files = limits.validate_inputs(originals(rid, sid, doc))
    # A directory selection includes its containing folder. Resolve the exchange root
    # only for a single, unambiguous manifest. Preserve original member names in the receipt.
    manifest_names = {'prediction-import.json','manifest.json'}
    roots = {n.rsplit('/',1)[0] for n in files if '/' in n and n.rsplit('/',1)[-1] in manifest_names}
    if len(roots) == 1 and not manifest_names.intersection(files):
        prefix = roots.pop() + '/'
        if all(n.startswith(prefix) for n in files):
            return {n[len(prefix):]:v for n,v in files.items()}
    return files


def inspect(conn, rid, kind, files):
    if kind == "historical_research_assets":
        from . import m2_historical_assets
        return m2_historical_assets.validate(conn, rid, files)
    from . import m2_prediction_results
    return m2_prediction_results.validate(conn, rid, files, kind)


def confidence_view(summary, *, preview=False):
    from ..scientific.selected_pose import bound_iptm
    if "runs" not in summary:
        return summary
    return {**summary, "runs": [{**r, "display_iptm": bound_iptm(r, preview=preview)}
                                for r in summary["runs"]]}


def preview(conn, rid, sid):
    doc = get_session(conn, rid, sid)
    files = members(rid, sid, doc)
    grant = fresh.current(conn, rid)
    original = grant and fresh.original_zip(conn, rid, grant, doc["files"])
    if grant and not original:
        fresh.result_members(grant, files)
    summary = None
    if doc["kind"] == "boltz_native":
        from .m22_input_preflight import input_preview
        summary = input_preview(conn, rid, files)
    if summary is None:
        fresh.require(not original, "FRESH_INPUT_VALIDATION_ONLY_REQUIRED")
        fresh.current(conn, rid, result=True)
        summary = inspect(conn, rid, doc["kind"], files)
        fresh.reviewed_summary(conn, rid, grant, summary)
    elif grant:
        spec = summary.get("specification") or {}
        fresh.require(original and summary.get("input_validation_only") and summary.get("run_count") == 0
                      and summary.get("research_id") == str(rid) and spec.get("molecule_id") == grant["molecule_id"]
                      and spec.get("package_sha256") == doc["files"][0]["sha256"], "FRESH_ORIGINAL_ZIP_REQUIRED")
    key = digest([str(rid), str(sid), doc["kind"], doc["files"], summary])
    return ticket(conn, rid, PREVIEW, key, {"session_id": str(sid), "kind": doc["kind"],
                  "preview": summary, "preview_sha256": key})[0]


def confirm(conn, rid, sid, body):
    grant = fresh.current(conn, rid, result=True)
    old = by_session(conn, rid, DONE, sid)
    if old:
        if old["preview_id"] != str(body.preview_id) or old["preview_sha256"] != body.preview_sha256:
            raise HTTPException(409, "IMPORT_PREVIEW_CHANGED")
        if grant:
            reviewed = owned(conn, rid, body.preview_id, PREVIEW)
            fresh.reviewed_summary(conn, rid, grant, reviewed["preview"])
        return old
    doc = get_session(conn, rid, sid)
    checked = owned(conn, rid, body.preview_id, PREVIEW)
    if checked["session_id"] != str(sid) or checked["preview_sha256"] != body.preview_sha256:
        raise ValueError("IMPORT_PREVIEW_MISMATCH")
    if checked["preview"].get("input_validation_only"):
        raise HTTPException(409, "INPUT_ONLY_NO_PREDICTION_RESULT")
    files = members(rid, sid, doc)
    fresh.result_members(grant, files)
    current = inspect(conn, rid, doc["kind"], files)
    fresh.reviewed_summary(conn, rid, grant, current)
    if digest(current) != digest(checked["preview"]):
        raise HTTPException(409, "IMPORT_PREVIEW_CHANGED")
    # Re-read each bounded transfer one at a time and recheck its declared hash before persistence.
    for _, raw in originals(rid, sid, doc):
        put_blob(raw)
    if doc["kind"] == "historical_research_assets":
        from . import m2_historical_assets
        result = m2_historical_assets.commit(conn, rid, files, current)
    else:
        from . import m2_prediction_results
        result = m2_prediction_results.commit(conn, rid, files, doc["kind"], current)
    if doc["kind"] == "boltz_native" and body.native_methods:
        from . import m22_native_analysis
        eligibility = m22_native_analysis.select(conn, rid, result["run_ids"], requested=body.native_methods)
        if eligibility.get("id"):
            result["analysis_job"] = eligibility
        else:
            result["analysis_status"] = eligibility["status"]
            result["analysis_restriction"] = eligibility
    if doc["kind"] == "historical_d2":
        from . import m2_analysis_jobs
        result["analysis_job"] = m2_analysis_jobs.make_job(conn, rid, result["run_ids"], 17)
    return ticket(conn, rid, DONE, digest([str(sid), body.preview_sha256]), {
        "session_id": str(sid), "preview_id": str(body.preview_id), "preview_sha256": body.preview_sha256,
        "kind": doc["kind"], "original_files": doc["files"], "result": result
    })[0]


def guarded(function, *arguments):
    try:
        return function(*arguments)
    except (ValueError, binascii.Error) as exc:
        error = str(exc)
        raise HTTPException(422, error if re.fullmatch(r"[A-Z0-9_]{2,100}", error) else "INVALID_IMPORT_DATA") from None


def router(db, mutate):
    api = APIRouter(prefix=ROOT)

    @api.post("/uploads")
    async def start(rid: UUID, body: Upload, request: Request):
        return await mutate(request, lambda c: guarded(new_session, c, rid, body, request.headers["idempotency-key"]))

    @api.post("/uploads/{sid}/parts")
    async def store(rid: UUID, sid: UUID, body: Chunk, request: Request):
        return await mutate(request, lambda c: guarded(write_chunk, c, rid, sid, body))

    @api.get("/uploads/{sid}")
    def progress(rid: UUID, sid: UUID):
        with db.transaction() as c:
            doc = get_session(c, rid, sid)
            return parts_status(rid, sid, doc)

    @api.post("/uploads/{sid}/cancel")
    async def cancel(rid: UUID, sid: UUID, request: Request):
        def stop(c):
            get_session(c, rid, sid, active=False)
            if by_session(c, rid, DONE, sid):
                raise HTTPException(409, "IMPORT_ALREADY_COMMITTED")
            result, _ = ticket(c, rid, CANCEL, digest([str(sid), CANCEL]), {"session_id": str(sid)})
            return result
        result = await mutate(request, stop)
        clean_stage(rid, sid)
        return result

    @api.post("/imports/{sid}/validate")
    async def validate(rid: UUID, sid: UUID, request: Request):
        receipt = await mutate(request, lambda c: guarded(preview, c, rid, sid))
        return {**receipt, "preview": confidence_view(receipt["preview"], preview=True)}

    @api.post("/imports/{sid}/commit")
    async def save(rid: UUID, sid: UUID, body: Confirm, request: Request, background: BackgroundTasks):
        result = await mutate(request, lambda c: guarded(confirm, c, rid, sid, body))
        job = result["result"].get("analysis_job")
        if job:
            from . import m2_analysis_jobs
            background.add_task(m2_analysis_jobs.run, db, rid, UUID(job["id"]))
        clean_stage(rid, sid)
        return result

    @api.get("/workspace")
    def workspace(rid: UUID):
        from . import m2_historical_assets, m2_prediction_results
        with db.transaction() as c:
            lookup(c, rid)
            return {"research_id": str(rid), "assets": m2_historical_assets.project(c, rid),
                    "predictions": confidence_view(m2_prediction_results.results(c, rid))}
    return api
