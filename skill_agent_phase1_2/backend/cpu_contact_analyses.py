"""Reviewed, study-owned contact evidence. Scientific inputs never come from a browser path."""
import asyncio
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from typing import Literal
from uuid import UUID

import psycopg
from pydantic import Field
from fastapi import APIRouter, HTTPException, Request

from .config import PLATFORM_ROOT
from .cpu_research import owned, ticket
from .research_management import lookup
from .cpu_storage import get_blob, put_blob
from .models import StrictModel
from ..scientific import contact_comparison, geometry_contacts, m1_plip
from ..scientific.contracts import digest

REVIEW = "CPU_POSE_METHOD_REVIEW"
CLAIM = "CPU_POSE_METHOD_CLAIM"
START = "CPU_POSE_METHOD_START"
ANALYSIS = "CPU_POSE_METHOD_RESULT"
PAIR = "CPU_METHOD_COMPARISON"
POSE = "CPU_POSE_EVIDENCE"
SCOPE = "assign.canonical-positive-decided-negative-unknown.v1"


class PoseCapture(StrictModel):
    view: Literal["whole","pocket","ligand"]
    coordinate_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    png_base64: str = Field(min_length=32,max_length=4*1024*1024-8192)
    png_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    camera: dict
    representation: Literal["cartoon","ball-and-stick","backbone"]
    receptor: bool
    ligand: bool
    surface: bool


class Method(StrictModel):
    method: Literal["HEAVY_ATOM_DISTANCE", "PLIP_CHEMICAL"]


class Compare(StrictModel):
    left_id: UUID
    right_id: UUID
    threshold: float | None = None


def records(conn, rid, kind, field, value):
    # Only the server supplies kind and field names; all values are bound parameters.
    return [r["metadata"] for r in conn.execute(
        "SELECT metadata FROM input_batches WHERE research_id=%s AND kind=%s AND metadata->>%s=%s ORDER BY created_at,id",
        (rid,kind,field,str(value))).fetchall()]


def public_method_spec(pose,method):
    from .cpu_public_structures import verified_instance
    if not verified_instance(pose) or pose.get("source_type")!="EXPERIMENTAL_COMPLEX" or method not in {"HEAVY_ATOM_DISTANCE","PLIP_CHEMICAL"}:
        raise ValueError("QUALIFIED_PUBLIC_LIGAND_IDENTITY_REQUIRED")
    a=pose["artifacts"]
    evidence=json.loads(get_blob(a["public_method_input"]))
    inst=pose["instance"]
    identity=pose["ligand_identity"]
    ligand={"chain":inst["auth_chain"],"resname":inst["ccd"],"auth_seq_id":inst["auth_seq_id"],"insertion_code":inst["insertion_code"],"heavy_atoms":identity["heavy_atoms"]}
    return {"qualification_basis":"DEPOSITED_INSTANCE_AND_CANONICAL_MAPPING_V1","research_id":pose["research_id"],"version_id":pose["version_id"],
        "pose_id":pose["id"],"pose_label":pose["label"],"accession":pose["accession"],"species":pose["species"],
        "sequence_sha256":pose["sequence_sha256"],"source_type":pose["source_type"],"source_sha256":a["coordinates"],
        "ligand_sha256":a["ligand"],"ligand_inchikey":pose["ligand_inchikey"],"freeze_sha256":pose["instance_evidence_hash"],
        "review_sha256":a["public_method_input"],"reviewers":{},"region":pose["construct"] or pose["receptor_chain"],"role":"REFERENCE",
        "method":method,"protocol":geometry_contacts.PROTOCOL if method=="HEAVY_ATOM_DISTANCE" else m1_plip.METHOD,
        "status":"QUALIFIED","reason":"DEPOSITED_INSTANCE_AND_CANONICAL_MAPPING_VERIFIED","model":inst["model"],
        "mapping":evidence["mapping"],"receptor_chain":pose["receptor_chain"],"ligand":ligand,"ligand_names":evidence["ligand_names"],
        "strict_input":{"ligand_smiles":identity["canonical_isomeric_smiles"],"protein_chain":pose["receptor_chain"],
                        "ligand_chain":ligand["chain"],"ligand_resname":ligand["resname"],"ligand_resseq":ligand["auth_seq_id"],
                        "canonical_sequence":evidence["canonical_sequence"],"canonical_start":1}}


def qualify(conn, raw, expected_sha, *, check_only=False):
    """Operator-only. The supplied SHA pins an independently reviewed, private local manifest."""
    if len(raw)>2_000_000 or sha256(raw).hexdigest()!=expected_sha:
        raise ValueError("REVIEW_DIGEST_MISMATCH")
    q=json.loads(raw)
    rid,pid=UUID(q["research_id"]),UUID(q["pose_id"])
    pose=owned(conn,rid,pid,POSE)
    if pose.get("import_method") == "ASSIGN_PUBLIC_COMPLEX_V1" and pose.get("version_id") is None:
        if "version_id" not in q or q["version_id"] is not None or pose["source_type"] != "EXPERIMENTAL_COMPLEX":
            raise ValueError("REVIEW_POSE_IDENTITY_MISMATCH")
        if pose.get("qualifications", {}).get("ligand_identity") != "QUALIFIED":
            raise ValueError("QUALIFIED_PUBLIC_LIGAND_IDENTITY_REQUIRED")
    else:
        if not q.get("version_id") or str(q["version_id"]) != str(pose.get("version_id")):
            raise ValueError("REVIEW_POSE_IDENTITY_MISMATCH")
        owned(conn,rid,UUID(q["version_id"]),"CPU_SCREEN")
    fmt = "mmcif" if pose["artifacts"].get("coordinates") else "pdb"
    source = pose["artifacts"]["coordinates" if fmt=="mmcif" else "structure"]
    for field in ("accession","sequence_sha256","ligand_inchikey","source_type"):
        if not pose.get(field) or pose[field]!=q.get(field):
            raise ValueError("REVIEW_POSE_IDENTITY_MISMATCH")
    if q["source_sha256"]!=source or q["ligand_sha256"]!=pose["artifacts"]["ligand"]:
        raise ValueError("REVIEW_POSE_HASH_MISMATCH")
    for h in (q["freeze_sha256"],q["review_sha256"]):
        if not re.fullmatch("[0-9a-f]{64}",h):
            raise ValueError("REVIEW_PROVENANCE_MISSING")
    if q.get("qualification_basis")=="DEPOSITED_INSTANCE_AND_CANONICAL_MAPPING_V1":
        if q!=public_method_spec(pose,q["method"]):
            raise ValueError("PUBLIC_METHOD_INPUT_DRIFT")
    elif len({q["reviewers"].get(role) for role in ("structure","chemistry","methods")})!=3 or not all(
            q["reviewers"].get(role) for role in ("structure","chemistry","methods")):
        raise ValueError("INDEPENDENT_REVIEWERS_REQUIRED")
    if q["method"] not in {"HEAVY_ATOM_DISTANCE","PLIP_CHEMICAL"} or q["status"] not in {"QUALIFIED","BLOCKED","REPLAY_ONLY"}:
        raise ValueError("INVALID_REVIEW_METHOD_OR_VERDICT")
    role={"HISTORICAL_PREDICTION":"CANDIDATE","EXPERIMENTAL_COMPLEX":"REFERENCE"}.get(pose["source_type"])
    if q["role"]!=role or not q.get("region") or not q.get("reason"):
        raise ValueError("REVIEW_SCOPE_REQUIRED")
    if q["status"]=="QUALIFIED":
        if q["method"]=="HEAVY_ATOM_DISTANCE" and q["protocol"]!=geometry_contacts.PROTOCOL:
            raise ValueError("DISTANCE_PROTOCOL_MISMATCH")
        positions=[s["canonical_position"] for s in q["mapping"]]
        identifiers=[(s["chain"],s["auth_seq_id"],s["insertion_code"]) for s in q["mapping"] if s["auth_seq_id"] is not None]
        if (not 0<len(positions)<=5000 or any(type(p) is not int or p<1 for p in positions)
                or len(positions)!=len(set(positions)) or len(identifiers)!=len(set(identifiers))
                or not set(pose["coverage"])<=set(positions)):
            raise ValueError("REVIEW_CANONICAL_SCOPE_INVALID")
        if any(s["aa"] not in m1_plip.AA.values() or s["chain"]!=q["receptor_chain"]
               for s in q["mapping"]):
            raise ValueError("REVIEW_RECEPTOR_MAPPING_INVALID")
        get_blob(source)
        get_blob(q["ligand_sha256"])
    ref = expected_sha if check_only else put_blob(raw)
    summary={k:q[k] for k in ("research_id","version_id","pose_id","method","status","reason","reviewers",
                              "freeze_sha256","review_sha256","source_sha256","ligand_sha256","region","role")}
    summary.update(manifest_sha256=ref,format=fmt)
    if check_only:
        return summary
    return ticket(conn,rid,REVIEW,ref,summary)[0]


def reserve(conn,rid,pid,method):
    pose=owned(conn,rid,pid,POSE)
    reviews=[q for q in records(conn,rid,REVIEW,"pose_id",pid) if q["method"]==method]
    if not reviews or reviews[-1]["status"]!="QUALIFIED":
        raise HTTPException(422,"METHOD_QUALIFICATION_REQUIRED")
    review=reviews[-1]
    key=digest([contact_comparison.CONTRACT,review["manifest_sha256"],SCOPE])
    claims=records(conn,rid,CLAIM,"method",method)
    for c in claims:
        if c["key"]==key:
            return c
    from . import m22_fresh_grant as fresh
    standard = fresh.multi_study() and not fresh.for_study(rid)
    if pose.get("import_method") == "ASSIGN_PUBLIC_COMPLEX_V1" and not standard:
        profile = os.environ.get("ASSIGN_M18_CONTACT_PROFILE")
        limit = int(profile in {"candidate", "production"} and
                    (method == "HEAVY_ATOM_DISTANCE" or profile == "candidate"))
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("m18:contact-budget/" + method,))
        # Recheck after waiting for another worker's reservation.
        for claim in records(conn,rid,CLAIM,"method",method):
            if claim["key"] == key:
                return claim
        count = conn.execute(
            "SELECT count(*) AS n FROM input_batches c JOIN input_batches p "
            "ON c.research_id=p.research_id AND p.id::text=c.metadata->>'pose_id' "
            "WHERE c.kind=%s AND p.kind=%s AND p.metadata->>'import_method'=%s AND c.metadata->>'method'=%s",
            (CLAIM, POSE, "ASSIGN_PUBLIC_COMPLEX_V1", method)).fetchone()["n"]
        if count >= limit:
            raise HTTPException(409, "M18_ENVIRONMENT_METHOD_BUDGET")
    if len(claims)>=(256 if standard else 3) or any(c["pose_id"]==str(pid) for c in claims):
        raise HTTPException(409,"FORMAL_METHOD_JOB_LIMIT")
    return ticket(conn,rid,CLAIM,key,{"pose_id":str(pid),"review_id":review["id"],"method":method,
                        "version_id":pose["version_id"],"key":key,"status":"RESERVED"})[0]


def calculate(q, fmt, workdir):
    raw=get_blob(q["source_sha256"])
    if q["method"]=="HEAVY_ATOM_DISTANCE":
        import subprocess
        import sys
        with TemporaryDirectory(prefix="geometry-",dir=workdir,ignore_cleanup_errors=True) as scratch:
            scratch=Path(scratch)
            (scratch/"structure").write_bytes(raw)
            (scratch/"review.json").write_text(json.dumps(q),encoding="utf-8")
            from .config import PROJECT
            process=subprocess.run([sys.executable,"-B","-m","skill_agent_phase1_2.scientific.geometry_worker",
                                    str(scratch),fmt],cwd=PROJECT,timeout=300,capture_output=True,
                                   creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
            if process.returncode:
                error=process.stderr.decode("ascii","ignore").strip()
                raise ValueError(error if re.fullmatch("[A-Z0-9_]{1,100}",error) else "DISTANCE_EXECUTION_FAILED")
            f=scratch/"result.json"
            if f.stat().st_size>16*1024**2:
                raise ValueError("DISTANCE_RESULT_LIMIT")
            result=json.loads(f.read_bytes())
    else:
        payload={k:q["strict_input"][k] for k in ("ligand_smiles","protein_chain","ligand_chain",
                "ligand_resname","ligand_resseq","canonical_sequence","canonical_start")}
        if (payload["protein_chain"]!=q["receptor_chain"] or payload["ligand_chain"]!=q["ligand"]["chain"]
           or payload["ligand_resseq"]!=q["ligand"]["auth_seq_id"] or payload["ligand_resname"]!=q["ligand"]["resname"]):
            raise ValueError("PLIP_POSE_BINDING_MISMATCH")
        if q.get("qualification_basis")=="DEPOSITED_INSTANCE_AND_CANONICAL_MAPPING_V1":
            payload["reviewed_mapping"]=q["mapping"]
        payload.update(structure_format=fmt,structure_text=raw.decode(),ligand_sdf=get_blob(q["ligand_sha256"]).decode())
        with TemporaryDirectory(prefix="contacts-",dir=workdir,ignore_cleanup_errors=True) as scratch:
            directory=Path(scratch)
            ev=m1_plip.analyze(payload,directory)
            artifacts={name:put_blob((directory/name).read_bytes()) for name in
                       ("input.json","bound.pdb","report.xml","plip-evidence.json")}
        contacts=ev["contacts"]
        positive={r["canonical_position"] for r in contacts}
        coverage=set(ev["canonical_coverage"])
        binding={s["canonical_position"]:(s["chain"],s["auth_seq_id"],s["insertion_code"]) for s in q["mapping"]}
        for s in ev["residue_mapping"]:
            if binding.get(s["canonical_position"])!=(s["chain"],s["auth_seq_id"],s["insertion_code"]):
                raise ValueError("PLIP_CANONICAL_MAPPING_DRIFT")
        rows=[{**s,"observed":s["canonical_position"] in coverage,"states":{"plip":
              geometry_contacts.POS if s["canonical_position"] in positive else
              geometry_contacts.NEG if s["canonical_position"] in coverage else geometry_contacts.UNKNOWN}}
              for s in q["mapping"]]
        result={"method":q["method"],"status":"COMPUTED","provenance":"REAL_COMPUTED","thresholds":[],
                "rows":rows,"contacts":contacts,"artifacts":artifacts,"tool_sha256":ev["tool_sha256"],
                "tool_versions":ev["tool_versions"],"method_version":ev["method_version"]}
    return result


def dispatch(db, rid, claim):
    """Session lock across CPU work; no long-lived write transaction. Never reissue a prior start."""
    method=claim["method"]
    with psycopg.connect(db.settings.dsn,autocommit=True,connect_timeout=5) as lock:
        # All instances sharing this database serialize formal CPU contact jobs.
        locked=lock.execute("SELECT pg_try_advisory_lock(hashtextextended(%s,0))",("assign:formal-contact-cpu",)).fetchone()[0]
        if not locked:
            return {**claim,"status":"BUSY","reason":"CPU_JOB_ACTIVE"}
        with db.transaction() as conn:
            old=records(conn,rid,ANALYSIS,"claim_id",claim["id"])
            if old:
                return old[-1]
            review=owned(conn,rid,claim["review_id"],REVIEW)
            latest=[r for r in records(conn,rid,REVIEW,"pose_id",claim["pose_id"]) if r["method"]==method]
            if not latest or latest[-1]["id"]!=review["id"] or review["status"]!="QUALIFIED":
                raise HTTPException(409,"METHOD_QUALIFICATION_SUPERSEDED")
            q=json.loads(get_blob(review["manifest_sha256"]))
            _,fresh=ticket(conn,rid,START,claim["key"],{"claim_id":claim["id"],"pose_id":claim["pose_id"]})
            if not fresh:
                return {**claim,"status":"UNKNOWN","reason":"START_WITHOUT_TERMINAL_RECEIPT"}
        try:
            result=calculate(q,review["format"],PLATFORM_ROOT)
        except Exception as exc:
            reason=str(exc)
            result={"method":method,"status":"FAILED","reason":reason if re.fullmatch("[A-Z0-9_]{1,100}",reason)
                    else type(exc).__name__,"rows":[],"thresholds":[],"provenance":"NOT_AVAILABLE"}
        result.update({key:q[key] for key in ("research_id","version_id","pose_id","accession","sequence_sha256",
                      "source_sha256","ligand_sha256","protocol","role","region","pose_label","source_type")})
        result.update(claim_id=claim["id"],scope_contract=SCOPE,review_id=review["id"],
                      manifest_sha256=review["manifest_sha256"],freeze_sha256=review["freeze_sha256"])
        result["result_sha256"]=put_blob(json.dumps(result,sort_keys=True,allow_nan=False).encode())
        with db.transaction() as conn:
            return ticket(conn,rid,ANALYSIS,claim["key"],result)[0]


def check_comparison_budget(existing, method, pair, threshold):
    if len(existing) >= (12 if method=="HEAVY_ATOM_DISTANCE" else 3):
        raise HTTPException(409,"CONTACT_COMPARISON_ROW_LIMIT")
    if any(r["pose_pair"]==pair and r["threshold"]==threshold for r in existing):
        raise HTTPException(409,"CONTACT_PAIR_THRESHOLD_BUDGET_ALREADY_USED")
    if len({tuple(r["pose_pair"]) for r in existing}|{tuple(pair)})>3:
        raise HTTPException(409,"CONTACT_COMPARISON_PAIR_LIMIT")


def verify_result(record):
    payload = json.loads(get_blob(record["result_sha256"]))
    if payload != {k: v for k, v in record.items() if k not in {"id", "result_sha256"}}:
        raise HTTPException(409, "METHOD_RESULT_ARTIFACT_DRIFT")


def comparison_inputs(conn, rid, body):
    study = lookup(conn, rid)
    inputs = [owned(conn, rid, ident, ANALYSIS) for ident in sorted((body.left_id, body.right_id))]
    for analysis in inputs:
        verify_result(analysis)
        review = owned(conn, rid, analysis["review_id"], REVIEW)
        manifest = get_blob(review["manifest_sha256"])
        q = json.loads(manifest)
        if (q.get("research_id") != str(rid) or q.get("pose_id") != analysis["pose_id"]
                or q.get("accession") != study["target_accession"]
                or (q.get("species") and q["species"].casefold() != (study.get("species") or "").casefold())):
            raise HTTPException(409, "METHOD_REVIEW_SCOPE_MISMATCH")
        # Recheck the original signed mapping, pose, coordinate and ligand artifacts.
        try:
            checked = qualify(conn, manifest, review["manifest_sha256"], check_only=True)
        except (ValueError, KeyError) as exc:
            raise HTTPException(409, "METHOD_REVIEW_SOURCE_DRIFT") from exc
        if (review.get("status") != "QUALIFIED" or analysis["scope_contract"] != SCOPE
                or any(review.get(k) != v for k, v in checked.items())
                or review["manifest_sha256"] != analysis["manifest_sha256"]
                or any(q.get(k) != analysis.get(k) for k in
                       ("research_id", "version_id", "pose_id", "method", "protocol", "source_sha256",
                        "ligand_sha256", "freeze_sha256", "accession", "sequence_sha256", "region", "role", "source_type"))):
            raise HTTPException(409, "METHOD_REVIEW_SOURCE_DRIFT")
    try:
        contact_comparison.qualify_pair(*inputs, body.threshold)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    return inputs


def comparison_key(inputs, threshold):
    return digest([contact_comparison.CONTRACT, [(a["id"], a["result_sha256"]) for a in inputs], threshold])


def verified_view(result, inputs, threshold, first_id):
    verify_result(result)
    sides = [result["left"], result["right"]]
    if (result["key"] != comparison_key(inputs, threshold) or result["threshold"] != threshold
            or result["contract"] != contact_comparison.CONTRACT
            or result["input_sha256"] != [a["result_sha256"] for a in inputs]
            or result["method"] != inputs[0]["method"]
            or result["version_id"] != inputs[0]["version_id"] or result["research_id"] != inputs[0]["research_id"]
            or any(s["analysis_id"] != a["id"] or s["pose_id"] != a["pose_id"] for s, a in zip(sides, inputs))):
        raise HTTPException(409, "METHOD_COMPARISON_SCOPE_DRIFT")
    if str(first_id) not in {side["analysis_id"] for side in sides}:
        raise HTTPException(422, "INVALID_COMPARISON_DIRECTION")
    return contact_comparison.orient(result, first_id)


def compare_registered(conn, rid, body):
    inputs = comparison_inputs(conn, rid, body)
    key = comparison_key(inputs, body.threshold)
    existing=records(conn,rid,PAIR,"method",inputs[0]["method"])
    for result in existing:
        if result["key"]==key:
            return {**verified_view(result, inputs, body.threshold, body.left_id), "cache_hit": True}
    pair=sorted(a["pose_id"] for a in inputs)
    check_comparison_budget(existing,inputs[0]["method"],pair,body.threshold)
    try:
        result=contact_comparison.compare(*inputs,body.threshold)
    except ValueError as exc:
        raise HTTPException(422,str(exc)) from None
    result.update(key=key,pose_pair=pair,input_sha256=[a["result_sha256"] for a in inputs])
    result["result_sha256"]=put_blob(json.dumps(result,sort_keys=True,allow_nan=False).encode())
    stored, created = ticket(conn,rid,PAIR,key,result)
    return {**verified_view(stored, inputs, body.threshold, body.left_id), "cache_hit": not created}


def replay_comparison(conn, rid, body, receipt):
    inputs = comparison_inputs(conn, rid, body)
    record = owned(conn, rid, receipt["id"], PAIR)
    view = verified_view(record, inputs, body.threshold, body.left_id)
    return {**view, "cache_hit": True}


def find_comparisons(conn, rid, body):
    inputs = comparison_inputs(conn, rid, body)
    method = inputs[0]["method"]
    thresholds = geometry_contacts.THRESHOLDS if method == "HEAVY_ATOM_DISTANCE" else (None,)
    keys = {comparison_key(inputs, t): t for t in thresholds}
    current = None
    sensitivity = []
    for record in records(conn, rid, PAIR, "method", method):
        if record["key"] not in keys:
            continue
        threshold = keys[record["key"]]
        view = verified_view(record, inputs, threshold, body.left_id)
        if threshold == body.threshold:
            current = {**view, "cache_hit": True}
        if threshold is not None:
            sensitivity.append({k: view[k] for k in ("id", "result_sha256", "threshold", "jaccard",
                                                       "intersection_size", "union_size")} |
                               {"common_count": len(view["common_coverage"]),
                                "left": [view["left"]["retained_count"], view["left"]["positive_count"]],
                                "right": [view["right"]["retained_count"], view["right"]["positive_count"]]})
    return {"comparison": current, "sensitivity": sensitivity}


def capture_router(db,mutate):
    api=APIRouter(prefix="/api/v1/researches/{rid}/cpu")
    @api.post("/poses/{pid}/report-figure")
    async def pose_figure(rid:UUID,pid:UUID,body:PoseCapture,request:Request):
        def save(conn):
            from .m2_alignment import verified_capture
            pose=owned(conn,rid,pid,POSE)
            if pose.get("source_type")!="M2_STANDARD_BOLTZ" or pose["artifacts"].get("coordinates")!=body.coordinate_sha256:
                raise HTTPException(422,"CAPTURE_SCOPE_MISMATCH")
            get_blob(body.coordinate_sha256)
            if len(json.dumps(body.camera,allow_nan=False))>4000 or not all(isinstance(body.camera.get(k),list) and len(body.camera[k])==3 for k in ("position","target","up")):
                raise HTTPException(422,"CAPTURE_CAMERA_REQUIRED")
            png=verified_capture(body.png_base64,body.png_sha256)
            doc={**body.model_dump(exclude={"png_base64"}),"research_id":str(rid),"pose_id":str(pid),"source":"CHROME_MOLSTAR_CAPTURE","alignment":"NONE",
                 "pose_label":pose["label"],"width":3200,"height":2500}
            put_blob(png)
            return ticket(conn,rid,"CPU_NATIVE_POSE_FIGURE",digest(doc),doc)[0]
        return await mutate(request,save)

    return api


def router(db, mutate):
    api=APIRouter(prefix="/api/v1/researches/{rid}/cpu")

    @api.get("/poses/{pid}/analyses")
    def list_analyses(rid:UUID,pid:UUID):
        with db.transaction() as conn:
            owned(conn,rid,pid,POSE)
            return {"qualifications":records(conn,rid,REVIEW,"pose_id",pid),
                    "analyses":records(conn,rid,ANALYSIS,"pose_id",pid)}

    @api.post("/poses/{pid}/analyses")
    async def analyze(rid:UUID,pid:UUID,body:Method,request:Request):
        claim=await mutate(request,lambda conn:reserve(conn,rid,pid,body.method))
        return await asyncio.to_thread(dispatch,db,rid,claim)

    @api.post("/contact-comparisons")
    async def comparison(rid:UUID,body:Compare,request:Request):
        return await mutate(request, lambda conn: compare_registered(conn, rid, body),
                            replay=lambda conn, receipt: replay_comparison(conn, rid, body, receipt))

    @api.get("/contact-comparisons")
    def matching_comparisons(rid:UUID,left_id:UUID,right_id:UUID,threshold:float|None=None):
        with db.transaction() as conn:
            return find_comparisons(conn, rid, Compare(left_id=left_id, right_id=right_id, threshold=threshold))

    @api.get("/contact-comparisons/{comparison_id}")
    def comparison_snapshot(rid:UUID,comparison_id:UUID,left_id:UUID|None=None):
        with db.transaction() as conn:
            result = owned(conn,rid,comparison_id,PAIR)
            body = Compare(left_id=result["left"]["analysis_id"], right_id=result["right"]["analysis_id"],
                           threshold=result["threshold"])
            inputs = comparison_inputs(conn, rid, body)
            return verified_view(result, inputs, body.threshold, left_id or body.left_id)
    return api
