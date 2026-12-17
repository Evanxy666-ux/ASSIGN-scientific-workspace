"""Research-owned, versioned pose evidence. Package import is an operator-only local action."""
from hashlib import sha256
import json
from pathlib import Path
import re
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response

from .cpu_contacts import Pair
from .cpu_research import owned, ticket
from .cpu_storage import get_blob, put_blob
from .research_management import lookup
from ..scientific.contracts import digest
from ..scientific.plip_adapter import contact_jaccard

POSE = "CPU_POSE_EVIDENCE"
AUDIT = "CPU_STRUCTURE_AUDIT"
COMPARISON = "CPU_POSE_COMPARISON"
MEDIA = {"structure": ("pdb", "chemical/x-pdb"), "coordinates": ("cif", "chemical/x-mmcif"),
         "contacts_xml": ("xml", "application/xml"), "ligand": ("sdf", "chemical/x-mdl-sdfile")}
PUBLIC_ROLES = {"HISTORICAL_PREDICTION", "EXPERIMENTAL_COMPLEX"}


def _records(conn, rid, kind, version_id):
    rows = conn.execute("SELECT metadata FROM input_batches WHERE research_id=%s AND kind=%s "
                        "AND metadata->>'version_id'=%s ORDER BY created_at,id",
                        (rid, kind, str(version_id))).fetchall()
    return [row["metadata"] for row in rows]


def pose_context(conn, rid, version_id):
    return {r["id"]: {"construct":r["construct"], "identity_hash":r.get("identity_hash"),
                      "ligand_inchikey":r.get("ligand_inchikey")}
            for r in _records(conn, rid, POSE, version_id)}


def report_evidence(conn, rid, version_id):
    poses = _records(conn, rid, POSE, version_id)
    limitations = _records(conn, rid, AUDIT, version_id)
    if not poses and not limitations:
        return {}
    result={"poses":poses, "comparisons":_records(conn,rid,COMPARISON,version_id),"limitations":limitations}
    for name,kind in (("method_analyses","CPU_POSE_METHOD_RESULT"),
                      ("method_qualifications","CPU_POSE_METHOD_REVIEW"),
                      ("method_comparisons","CPU_METHOD_COMPARISON")):
        rows=_records(conn,rid,kind,version_id)
        if rows:
            result[name]=rows
    return result


def import_reviewed(conn, manifest_file, expected_sha256):
    """Accept a pinned local review package. There is deliberately no HTTP file-path input."""
    path = Path(manifest_file).resolve(strict=True)
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != expected_sha256:
        raise ValueError("POSE_REVIEW_MANIFEST_DRIFT")
    package = json.loads(raw)
    if package["schema"] != "assign.pose-review.v1" or package["rights"] != "LOCAL_RESEARCH":
        raise ValueError("POSE_REVIEW_OR_RIGHTS_REQUIRED")
    rid, version = UUID(package["research_id"]), UUID(package["version_id"])
    study = lookup(conn,rid)
    screen = owned(conn,rid,version,"CPU_SCREEN")
    if study["target_accession"] != package["accession"]:
        raise ValueError("POSE_TARGET_SCOPE_MISMATCH")
    outputs = []
    for meta in package["records"]:
        record = dict(meta)
        if record["accession"] != study["target_accession"]:
            raise ValueError("POSE_TARGET_SCOPE_MISMATCH")
        if record.get("source_url") and not re.fullmatch(r"https://files\.rcsb\.org/download/[0-9A-Za-z]{4}\.cif",record["source_url"]):
            raise ValueError("POSE_SOURCE_URL_UNSUPPORTED")
        source_type = record["source_type"]
        record["version_id"] = str(version)
        record["research_id"] = str(rid)
        for key, h in record.get("artifacts",{}).items():
            if re.fullmatch(r"[0-9a-f]{64}", h) is None:
                raise ValueError("POSE_INVALID_HASH")
            p = path.parent / "blobs" / h
            if p.resolve().parent != (path.parent / "blobs").resolve() or p.is_symlink() or p.stat().st_size > 10_000_000:
                raise ValueError("POSE_ARTIFACT_INVALID")
            blob = p.read_bytes()
            if sha256(blob).hexdigest()!=h:
                raise ValueError("POSE_ARTIFACT_DRIFT")
            put_blob(blob)
        if source_type == "ENTRY_AUDIT":
            kind = AUDIT
        elif source_type in PUBLIC_ROLES:
            kind = POSE
            if not {"structure","ligand"} <= record["artifacts"].keys():
                raise ValueError("POSE_COORDINATES_REQUIRED")
            key = record["ligand_inchikey"]
            if not re.fullmatch(r"[A-Z]{14}-[A-Z]{10}-[A-Z]", key):
                raise ValueError("POSE_IDENTITY_REQUIRED")
            record["identity_hash"] = None
            if source_type == "HISTORICAL_PREDICTION":
                hits = [c for c in screen["candidates"] if c["identity"]["full_inchikey"]==key
                        and c["mol_id"]==record["ligand_name"]]
                if len(hits)!=1 or record["provenance"]!="REPLAYED":
                    raise ValueError("POSE_SCREEN_IDENTITY_MISMATCH")
                record["identity_hash"] = hits[0]["identity_hash"]
        else:
            raise ValueError("POSE_SOURCE_TYPE")
        outputs.append(ticket(conn,rid,kind,digest(record),record)[0]["id"])
    return outputs


def compare_evidence(left,right):
    if left.get("id")==right.get("id") or left.get("version_id")!=right.get("version_id"):
        raise ValueError("POSE_COMPARISON_SCOPE")
    for field in ("accession","sequence_sha256","contact_protocol","comparable_region"):
        if not left.get(field) or left[field]!=right.get(field):
            raise ValueError("POSE_COMPARISON_PROTOCOL_OR_MAPPING")
    if any(r.get("contact_status")!="QUALIFIED" for r in (left,right)):
        raise ValueError("POSE_CONTACTS_NOT_QUALIFIED")
    if any(not r.get("construct") or not r.get("source_type") for r in (left,right)):
        raise ValueError("POSE_SOURCE_OR_CONSTRUCT_MISSING")
    a,b=[set(r["coverage"]) for r in (left,right)]
    common=a&b
    if not common:
        raise ValueError("POSE_NO_COMMON_OBSERVABLE_RESIDUES")
    contacts_a,contacts_b=left["contacts"],right["contacts"]
    result=contact_jaccard(contacts_a,contacts_b,common_coverage=common)
    ca,cb=[{c["canonical_position"] for c in rows} & common for rows in (contacts_a,contacts_b)]
    return {**result, "input_ids":[left["id"],right["id"]],"version_id":left["version_id"],
            "common_coverage":sorted(common),"reference_coverage":sorted(a),"candidate_coverage":sorted(b),
            "reference_only":sorted(ca-cb),"candidate_only":sorted(cb-ca),
            "intersection_size":len(ca&cb),"union_size":len(ca|cb),
            "excluded":{"not_observed_in_candidate":sorted(a-b),"not_observed_in_reference":sorted(b-a)},
            "contact_types":[sorted({c["interaction_type"] for c in rows if c["canonical_position"] in common}) for rows in (contacts_a,contacts_b)],
            "source_context":[{"label":r["label"],"source_type":r["source_type"],"construct":r["construct"],
                               "receptor_context":r.get("receptor_context")} for r in (left,right)]}


def router(db, mutate):
    api = APIRouter(prefix="/api/v1/researches/{rid}/cpu/poses")

    @api.get("")
    def poses(rid: UUID, version: UUID | None = None):
        with db.transaction() as conn:
            lookup(conn,rid)
            if not version:
                return {"poses":[], "limitations":[],"comparisons":[]}
            owned(conn,rid,version,"CPU_SCREEN")
            return {"poses":[],"comparisons":[],"limitations":[],**report_evidence(conn,rid,version)}

    @api.post("/compare")
    async def compare(rid:UUID, body:Pair, request:Request):
        def save(conn):
            rows=[owned(conn,rid,i,POSE) for i in (body.left_id,body.right_id)]
            # mutate holds the research lock. Reserve a distinct pair only when its analysis qualifies.
            requested = [str(body.left_id), str(body.right_id)]
            key = digest(sorted(requested))
            previous = conn.execute(
                "SELECT id,metadata FROM input_batches WHERE research_id=%s AND kind=%s AND content_sha256=%s LIMIT 1",
                (rid, COMPARISON, key),
            ).fetchone()
            if previous:
                saved = dict(previous["metadata"])
                if saved["input_ids"] != requested:
                    saved["input_ids"] = requested
                    for ref, candidate in (("reference_only","candidate_only"), ("reference_coverage","candidate_coverage")):
                        saved[ref], saved[candidate] = saved[candidate], saved[ref]
                    for side in ("contact_types","source_context"):
                        saved[side] = list(reversed(saved[side]))
                    excluded = saved["excluded"]
                    saved["excluded"] = {"not_observed_in_candidate": excluded["not_observed_in_reference"],
                                         "not_observed_in_reference": excluded["not_observed_in_candidate"]}
                return saved
            used = conn.execute(
                "SELECT count(*) AS n FROM input_batches WHERE research_id=%s AND kind=%s", (rid, COMPARISON),
            ).fetchone()["n"]
            if used >= 3:
                raise HTTPException(409, "RESEARCH_CONTACT_PAIR_LIMIT")
            try:
                value = compare_evidence(*rows)
            except ValueError as exc:
                raise HTTPException(422,str(exc)) from None
            return ticket(conn,rid,COMPARISON,key,value)[0]
        return await mutate(request,save)

    @api.get("/{pid}")
    def pose(rid:UUID,pid:UUID):
        with db.transaction() as conn:
            return owned(conn,rid,pid,POSE)

    @api.get("/{pid}/{asset}")
    def file(rid:UUID,pid:UUID,asset:Literal["structure","coordinates","contacts_xml","ligand"]):
        with db.transaction() as conn:
            row=owned(conn,rid,pid,POSE)
        hash_=row["artifacts"].get(asset)
        if not hash_:
            raise HTTPException(404,"POSE_ASSET_NOT_RETAINED")
        suffix,media=MEDIA[asset]
        return Response(get_blob(hash_),media_type=media,headers={"X-Content-SHA256":hash_,
                        "Content-Disposition":f'attachment; filename="pose-{asset}.{suffix}"'})
    return api
