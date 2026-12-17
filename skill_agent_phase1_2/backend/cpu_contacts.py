"""Register local pose analysis and immutable, research-owned contact evidence."""
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import ConfigDict, Field

from . import historical_panel
from .config import PLATFORM_ROOT
from .cpu_research import owned, ticket
from .cpu_storage import get_blob, put_blob
from .models import StrictModel
from .research_management import lookup
from ..scientific import m1_plip
from ..scientific.contracts import digest


class Pose(StrictModel):
    # Structure and SDF are file contents. Leading blank headers and terminal lines are significant.
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)
    structure_format: Literal["pdb", "mmcif"]
    structure_text: str = Field(min_length=1, max_length=3000000)
    ligand_sdf: str = Field(min_length=1, max_length=500000)
    ligand_smiles: str = Field(min_length=1, max_length=4000)
    protein_chain: str = Field(min_length=1, max_length=16)
    ligand_chain: str = Field(min_length=1, max_length=16)
    ligand_resname: str = Field(min_length=1, max_length=16)
    ligand_resseq: int
    canonical_sequence: str = Field(pattern="^[ACDEFGHIKLMNPQRSTVWY]+$", max_length=30000)
    canonical_start: int = Field(ge=1, le=30000)


class Pair(StrictModel):
    left_id: UUID
    right_id: UUID


def register(conn, rid, body):
    lookup(conn, rid)
    payload = body.model_dump()
    with TemporaryDirectory(prefix="plip-", dir=PLATFORM_ROOT, ignore_cleanup_errors=True) as scratch:
        directory = Path(scratch).resolve()
        try:
            evidence = m1_plip.analyze(payload, directory)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        for filename in ("input.json", "bound.pdb", "report.xml", "plip-evidence.json"):
            ref = put_blob((directory / filename).read_bytes())
            evidence.setdefault("artifacts", {})[filename] = ref
        evidence["artifacts"]["original_structure"] = put_blob(body.structure_text.encode())
        evidence["artifacts"]["ligand.sdf"] = put_blob(body.ligand_sdf.encode())
    key = digest({"request":evidence["request_sha256"], "method":evidence["method_version"],
                  "tools":evidence["tool_sha256"]})
    return ticket(conn, rid, "CPU_CONTACTS", key, evidence)[0]


def router(db, mutate):
    api = APIRouter(prefix="/api/v1/researches/{rid}/cpu")

    def historical(rid):
        if not historical_panel.configured_for(rid):
            raise HTTPException(404, "HISTORICAL_REPLAY_UNAVAILABLE")
        with db.transaction() as conn:
            lookup(conn, rid)
        return historical_panel.verified_bundle()

    @api.get("/historical/panel-c")
    def panel_c(rid: UUID):
        evidence, _ = historical(rid)
        return evidence

    @api.get("/historical/panel-c/availability")
    def panel_c_availability(rid: UUID):
        if not historical_panel.configured_for(rid):
            return {"available": False}
        historical(rid)
        return {"available": True}

    @api.get("/historical/panel-c/{asset}")
    def panel_c_asset(rid: UUID, asset: Literal["structure", "xml", "mapping"]):
        evidence, assets = historical(rid)
        name, media = historical_panel.FILES[asset]
        return Response(assets[name], media_type=media, headers={
            "X-Content-SHA256": evidence["files"][name],
            "Content-Disposition": f'attachment; filename="{name}"',
        })

    @api.post("/contacts")
    async def contacts(rid: UUID, body: Pose, request: Request):
        return await mutate(request, lambda conn: register(conn, rid, body))

    @api.get("/contacts/{record_id}/xml")
    def xml(rid: UUID, record_id: UUID):
        with db.transaction() as conn:
            result = owned(conn, rid, record_id, "CPU_CONTACTS")
        checksum = result["xml_sha256"]
        return Response(get_blob(checksum), media_type="application/xml", headers={
            "X-Content-SHA256": checksum, "Content-Disposition": 'attachment; filename="plip-contacts.xml"'})

    @api.get("/contacts/{record_id}/structure")
    def structure(rid:UUID, record_id:UUID):
        with db.transaction() as conn:
            result=owned(conn,rid,record_id,"CPU_CONTACTS")
        key=result["artifacts"]["bound.pdb"]
        if key!=result["input_sha256"]["analyzed_pdb"]:
            raise HTTPException(409,"PLIP_EVIDENCE_BINDING_FAILED")
        return Response(get_blob(key),media_type="text/plain",headers={"X-Content-SHA256":key})

    @api.post("/contacts/compare")
    async def compare(rid: UUID, body: Pair, request: Request):
        if body.left_id == body.right_id:
            raise HTTPException(422, "PLIP_DISTINCT_ANALYSES_REQUIRED")

        def run(conn):
            left, right = [owned(conn, rid, k, "CPU_CONTACTS") for k in (body.left_id, body.right_id)]
            for item in (left, right):
                get_blob(item["xml_sha256"])
                get_blob(item["artifacts"]["plip-evidence.json"])
            try:
                score = m1_plip.compare(left, right)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from None
            ids = sorted([left["id"],right["id"]])
            data = {**score, "jaccard":score["j_res"], "input_ids":ids, "provenance":"REAL_COMPUTED"}
            return ticket(conn, rid, "CPU_CONTACT_COMPARE", digest(ids), data)[0]
        return await mutate(request, run)
    return api
