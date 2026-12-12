"""A saved browsing selection scoped to the research. Scientific decisions have separate records."""
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field, ValidationError

from . import research_management
from .cpu_research import ticket
from .models import StrictModel
from ..scientific.contracts import digest


Pointer = Annotated[str, Field(min_length=1, max_length=160)]


class BrowsingSelection(StrictModel):
    source: Pointer | None = None
    version: Pointer | None = None
    candidate: Pointer | None = None
    parent: Pointer | None = None
    derivative: Pointer | None = None
    reference: Pointer | None = None
    construct_id: Pointer | None = Field(default=None, alias="construct")
    pose: Pointer | None = None


def resolve(conn, rid, requested):
    study = research_management.lookup(conn, rid)
    data = requested.model_dump(by_alias=True)
    invalid = []

    def reject(field):
        if data[field] is not None:
            invalid.append(field)
            data[field] = None

    def batch(key, kind):
        value = data[key]
        if not value:
            return None
        try:
            record_id = UUID(value)
        except ValueError:
            reject(key)
            return None
        row = conn.execute(
            "SELECT metadata FROM input_batches WHERE research_id=%s AND id=%s AND kind=%s",
            (rid, record_id, kind),
        ).fetchone()
        if not row:
            reject(key)
            return None
        return row["metadata"]

    batch("source", "CPU_SOURCE")
    screen = batch("version", "CPU_SCREEN")
    if screen:
        if requested.source is not None and requested.source != screen["source_id"]:
            reject("version")
            screen = None
        else:
            data["source"] = screen["source_id"]
    candidates = {row["identity_hash"] for row in screen["candidates"]} if screen else set()
    if data["candidate"] not in candidates:
        reject("candidate")
    if data["parent"]:
        selected = conn.execute(
            "SELECT 1 FROM input_batches WHERE research_id=%s AND kind='CPU_SELECTION' "
            "AND metadata->>'version_id'=%s AND metadata->>'identity_hash'=%s LIMIT 1",
            (rid, data["version"], data["parent"]),
        ).fetchone()
        if not selected or data["parent"] not in candidates:
            reject("parent")
    if data["derivative"]:
        rows = conn.execute(
            "SELECT metadata->>'parent_identity_hash' AS parent FROM input_batches WHERE research_id=%s "
            "AND kind IN ('CPU_EDIT','CPU_AI_EDIT') AND metadata->>'version_id'=%s "
            "AND metadata->>'child_identity_hash'=%s", (rid, data["version"], data["derivative"]),
        ).fetchall()
        parents = {row["parent"] for row in rows} & candidates
        if not parents or (requested.parent is not None and data["parent"] not in parents):
            reject("derivative")
    reference_key = None
    if data["reference"]:
        from .cpu_references import latest
        library = latest(conn, rid, data["version"]).get("references", []) if screen else []
        ref = next((r for r in library if r["id"] == data["reference"]), None)
        if ref:
            reference_key = ref["identity"]["full_inchikey"]
        else:
            reject("reference")
    if data["pose"] or data["construct"]:
        from .cpu_pose_evidence import pose_context
        poses = pose_context(conn, rid, data["version"]) if screen else {}
        constructs = {p["construct"] for p in poses.values()}
        if data["construct"] not in constructs:
            reject("construct")
        pose = poses.get(data["pose"])
        molecule = data["derivative"] or data["candidate"]
        incompatible = (molecule and pose and pose["identity_hash"] != molecule) or (
            not molecule and reference_key and pose and pose["ligand_inchikey"] != reference_key)
        if not pose or incompatible or (requested.construct_id and requested.construct_id != pose["construct"]):
            reject("pose")
        elif data["pose"]:
            data["construct"] = pose["construct"]
    return {"research_id": str(rid), "target": study["target_accession"], "selection": data, "invalid": invalid}


def router(db, mutate):
    api = APIRouter(prefix="/api/v1/researches/{rid}/cpu")

    @api.get("/admet-endpoints")
    def admet_endpoints(rid: UUID):
        from .cpu_admet import EXPECTED
        from .cpu_admet_comparison import GROUP
        with db.transaction() as conn:
            research_management.lookup(conn, rid)
        return {"groups": {endpoint: GROUP.get(endpoint, "Physicochemical") for endpoint in EXPECTED}}

    @api.get("/context")
    def get_context(rid: UUID, request: Request):
        with db.transaction() as conn:
            params = dict(request.query_params)
            if not params:
                last = conn.execute(
                    "SELECT metadata FROM input_batches WHERE research_id=%s AND kind='CPU_BROWSE_CONTEXT' "
                    "ORDER BY created_at DESC,id DESC LIMIT 1", (rid,),
                ).fetchone()
                params = last["metadata"]["selection"] if last else {}
            try:
                selection = BrowsingSelection.model_validate(params)
            except ValidationError:
                raise HTTPException(422, "INVALID_CONTEXT_FIELDS") from None
            return resolve(conn, rid, selection)

    @api.post("/context")
    async def save_context(rid: UUID, body: BrowsingSelection, request: Request):
        def save(conn):
            result = resolve(conn, rid, body)
            if result["invalid"]:
                raise HTTPException(422, "CONTEXT_OUTSIDE_SCOPE")
            ticket(conn, rid, "CPU_BROWSE_CONTEXT", digest(request.headers["idempotency-key"]), result)
            return result
        return await mutate(request, save)

    return api
