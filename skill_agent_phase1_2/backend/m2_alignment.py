"""Research-scoped rigid alignment; each stored frame has one anchor and immutable coordinates."""
import asyncio
import base64
import struct
import zlib
import json
import os
import re
import shutil
import subprocess
from itertools import combinations
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal
from uuid import UUID

import psycopg
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import Field

from . import cpu_contact_analyses as contact, m2_historical_assets as history
from . import m22_fresh_grant as fresh
from .config import PROJECT, PLATFORM_ROOT, rdkit_command
from .cpu_references import records
from .cpu_research import owned, ticket
from .cpu_storage import get_blob, put_blob
from .m2_intake import ROOT
from .models import StrictModel
from .research_management import lookup
from ..scientific.contracts import digest

VERSION = "ASSIGN_CANONICAL_CA_KABSCH_V1"
FRAME, CLAIM, START, FAIL = ("M2_ALIGNMENT_" + x for x in ("FRAME","CLAIM","START","FAIL"))
LIMITS={"global_fits":5,"pocket_fits":3,"occupancy":24,"centroids":12,"mapped_rmsd":4}


class FrameRequest(StrictModel):
    anchor_id: UUID
    member_ids: list[UUID] = Field(min_length=2,max_length=4)
    mode: Literal["GLOBAL","DOMAIN","POCKET"]
    region_source: UUID | None = None
    spatial: bool = False


def cached(c,rid,kind,key):
    row=c.execute("SELECT metadata FROM input_batches WHERE research_id=%s AND kind=%s AND content_sha256=%s ORDER BY created_at,id LIMIT 1",
                  (rid,kind,key)).fetchone()
    return row["metadata"] if row else None


def snapshots(c,rid):
    lookup(c,rid)
    return records(c,rid,FRAME)


def display_frames(c, rid):
    """Attach previously registered domain use only to the exact, unchanged global frame."""
    frames = snapshots(c, rid)
    uses = records(c, rid, "M2_DOMAIN_FRAME_USE")
    for frame in frames:
        if frame.get("mode") != "GLOBAL" or not frame.get("mapping_evidence"):
            continue
        for use in uses:
            if (use.get("frame_id") == frame["id"]
                    and use.get("method_version") == frame.get("method_version")
                    and use.get("requested_region") == "DOMAIN"
                    and use.get("fitted_region") == "GLOBAL"
                    and use.get("new_fits") == 0
                    and use.get("mapping_hashes") == frame["mapping_evidence"]):
                frame["domain_equivalence"] = use
                break
    return frames


def checked(condition,code):
    if not condition:
        raise HTTPException(422,code)


def source(c,rid,pid,study):
    pose=owned(c,rid,UUID(str(pid)),contact.POSE)
    art=pose["artifacts"]
    checked(pose.get("accession")==study["target_accession"] and pose.get("ligand_inchikey"),"ALIGNMENT_TARGET_OR_IDENTITY_MISMATCH")
    fmt="mmcif" if art.get("coordinates") else "pdb"
    structure_sha=art.get("coordinates") or art["structure"]
    native = pose.get("source_type") == "M2_STANDARD_BOLTZ"
    if pose.get("scope_type")=="M2_PREDICTION":
        if native:
            checked(pose.get("geometry_qualification") == "QUALIFIED" and pose.get("layer") == "STRUCTURE_STAGE"
                    and pose.get("native_review_version") == "assign.native-input-instance.v1",
                    "NATIVE_ALIGNMENT_MAPPING_UNVERIFIED")
        else:
            checked(pose.get("source_type")=="M2_HISTORICAL_D2" and pose.get("layer")=="SELECTED_AFFINITY_SAMPLE_RECONSTRUCTED_COMPLEX",
                    "ALIGNMENT_POSE_NOT_QUALIFIED")
        checked(pose.get("mapping") and pose.get("species","").casefold()==study["species"].casefold(),"ALIGNMENT_POSE_NOT_QUALIFIED")
        li=pose["ligand_instance"]
        spec={"model":li["model"],"ligand":{"chain":li["chain"],"auth_seq_id":li["resseq"],"insertion_code":li.get("insertion_code",""),"resname":li["resname"]},
              "mapping":pose["mapping"],"receptor_chain":pose["protein_chain"]}
        role=pose["role"]
        mapping_evidence=pose["prediction_signature"]
    else:
        reviews=[r for r in contact.records(c,rid,contact.REVIEW,"pose_id",pid) if r["method"]=="HEAVY_ATOM_DISTANCE"]
        checked(reviews and reviews[-1]["status"]=="QUALIFIED","QUALIFIED_CANONICAL_MAPPING_REQUIRED")
        review=reviews[-1]
        spec=json.loads(get_blob(review["manifest_sha256"]))
        checked(review["source_sha256"]==structure_sha and spec["ligand_sha256"]==art["ligand"] and
                spec["ligand_inchikey"]==pose["ligand_inchikey"] and spec["accession"]==pose["accession"] and
                str(spec["pose_id"])==str(pid),"ALIGNMENT_REVIEW_INPUT_MISMATCH")
        role=spec["role"]
        mapping_evidence=review["manifest_sha256"]
    label=pose.get("label") or pose.get("ligand_name") or str(pid)
    return {"id":str(pid),"label":label,"role":role,"format":fmt,"source_sha256":structure_sha,
            "scope_sha256":structure_sha if native else art["structure"],"ligand_sha256":art.get("ligand"),"ligand_inchikey":pose["ligand_inchikey"],
            **({"source_type":pose["source_type"], "layer":pose["layer"]} if native else {}),
            "molecule_id":pose.get("molecule_id"),"construct_id":pose.get("construct_id"),"accession":pose["accession"],
            "species":study["species"],"seed":pose.get("seed"),"mapping_evidence":mapping_evidence,
            "receptor_chain":spec["receptor_chain"],"mapping":spec["mapping"],"model":spec["model"],"ligand":spec["ligand"]}


def display_input(item):
    return {k:v for k,v in item.items() if k!="mapping"}


def alignment_execution(c, rid):
    """Read the Fresh scope for the draft. The write handler still enforces it at submission."""
    try:
        grant = fresh.active(check_time=False)
        if grant is None:
            return {"state": "STANDARD"}
        if str(rid) != grant["research_id"]:
            return {"state": "STANDARD" if fresh.multi_study() else "OUT_OF_SCOPE"}
        modes = [mode for mode in ("GLOBAL", "POCKET") if mode.lower() in grant["methods"]]
        if grant["phase"] == "REVIEWED_RESULT" and not modes:
            # Expiry closes registration. The registered pose can still await the next analysis grant.
            fresh.verify_deployment_pin(c, grant)
            fresh.bound_pose(c, grant)
            return {"state": "STAGE6_REQUIRED"}
        current = fresh.current(c, rid, result=True)
        fresh.require(current and current["sha256"] == grant["sha256"], "FRESH_DEPLOYMENT_PIN_CHANGED")
        _, pose_id = fresh.bound_pose(c, current)
        return {"state": "SCOPED", "modes": modes, "pose_id": pose_id,
                "anchor_id": grant["anchor_id"], "expires_at": grant["expires_at"]}
    except HTTPException as exc:
        if exc.status_code != 403:
            raise
        # A closed, expired, or out-of-scope grant must not hide the registered structures.
        return {"state": {
            "FRESH_AUTHORIZATION_EXPIRED": "EXPIRED",
            "FRESH_DEPLOYMENT_PIN_CHANGED": "PIN_MISMATCH",
            "FRESH_VERIFIED_REGISTERED_RUN_REQUIRED": "MISSING_POSE_BINDING",
        }.get(exc.detail, "RESTRICTED")}


def inputs(c,rid):
    study=lookup(c,rid)
    items=[]
    for row in records(c,rid,contact.POSE):
        try:
            member = source(c, rid, row["id"], study)
            view = {**display_input(member), "source_type": row.get("source_type")}
            if view["source_type"] == "M2_STANDARD_BOLTZ":
                # This read projection is outside the scientific frame identity and cache key.
                sites = [[r["chain"], r["auth_seq_id"], r["insertion_code"]]
                         for r in member["mapping"] if r["auth_seq_id"] is not None]
                view["native_view_scope"] = {"model": member["model"], "ligand": member["ligand"],
                                             "receptor_sites": sites}
            items.append(view)
        except HTTPException as exc:
            if exc.status_code!=422:
                raise
    return {"inputs":items,"frames":display_frames(c,rid),"alignment_execution":alignment_execution(c,rid)}


def reserve(c,rid,request):
    study=lookup(c,rid)
    ids=sorted(map(str,request.member_ids))
    anchor=str(request.anchor_id)
    region=str(request.region_source) if request.region_source else None
    checked(len(set(ids))==len(ids) and anchor in ids,"DISTINCT_FRAME_MEMBERS_REQUIRED")
    checked((request.mode=="POCKET" and region in ids) or (request.mode!="POCKET" and region is None),"FROZEN_POCKET_SOURCE_REQUIRED")
    grant = fresh.current(c, rid, result=True)
    if grant:
        fresh.method_scope(c, grant, rid, "alignment", {"method":request.mode.lower(), "poses":ids, "anchor":anchor,
                           "region":region, "spatial":request.spatial})
    members={k:source(c,rid,k,study) for k in ids}
    d2=all(m["construct_id"] for m in members.values())
    native = any(m.get("source_type") == "M2_STANDARD_BOLTZ" for m in members.values())
    if native:
        checked(not request.spatial, "NATIVE_SPATIAL_METRICS_NOT_AUTHORIZED")
    elif d2:
        checked(len({m["seed"] for m in members.values()})==1 and len({m["construct_id"] for m in members.values()})==1,"MATCHED_SEED_AND_CONSTRUCT_REQUIRED")
    proj=history.project(c,rid)
    mode=request.mode
    if mode=="DOMAIN":
        allowed={co["id"] for co in proj["constructs"] if "DOMAIN" in co["type"].upper()}
        checked(d2 and all(m["construct_id"] in allowed for m in members.values()),"REGISTERED_DOMAIN_REQUIRED")
        mode="GLOBAL"  # registered construct spans the entire domain; no extra fit is run.
    mids={m["molecule_id"]:k for k,m in members.items() if m["molecule_id"]}
    edges=[]
    for e in proj["lineage"]:
        if e["parent_id"] in mids and e["child_id"] in mids and e.get("atom_map"):
            edges.append({"parent_pose":mids[e["parent_id"]],"child_pose":mids[e["child_id"]],**e["atom_map"]})
    key=digest([VERSION,str(rid),members,anchor,mode,region,request.spatial,edges])
    return ticket(c,rid,CLAIM,key,{"research_id":str(rid),"key":key,"anchor_id":anchor,"mode":mode,"member_ids":ids,
               "spatial":request.spatial,"region_source":region,"inputs":{k:display_input(v) for k,v in members.items()},
               "mapping_hashes":{k:digest(v["mapping"]) for k,v in members.items()},"edges":edges})[0]


def quota(c,claim):
    profile=os.environ.get("ASSIGN_M2_VALIDATION_PROFILE","product")
    if profile=="production": profile="formal"
    checked(profile in ("formal","candidate","product"),"INVALID_VALIDATION_PROFILE")
    n=len(claim["member_ids"])
    pairs=n*(n-1)//2 if claim["spatial"] else 0
    counts={"global_fits":n-1 if claim["mode"]=="GLOBAL" else 0,"pocket_fits":n-1 if claim["mode"]=="POCKET" else 0,
            "occupancy":pairs*2,"centroids":pairs,"mapped_rmsd":len(claim["edges"]) if pairs else 0}
    grant = fresh.for_study(claim.get("research_id"))
    if not grant and fresh.multi_study():
        for field, amount in counts.items():
            if amount:
                used = c.execute("SELECT coalesce(sum((metadata->'counts'->>%s)::integer),0) AS n "
                                 "FROM input_batches WHERE kind=%s AND research_id=%s",
                                 (field, START, claim["research_id"])).fetchone()["n"]
                checked(used + amount <= 256, "M2_FRAME_BUDGET_EXHAUSTED")
    elif not grant and profile!="product":
        for field,limit in LIMITS.items():
            used=c.execute("SELECT coalesce(sum((metadata->'counts'->>%s)::integer),0) AS n FROM input_batches WHERE kind=%s AND metadata->>'profile'=%s",
                           (field,START,profile)).fetchone()["n"]
            checked(used+counts[field]<=limit,"M2_FRAME_BUDGET_EXHAUSTED")
    return {"counts":counts,"profile":"fresh-"+profile if grant else profile}


def preflight():
    if shutil.disk_usage(PLATFORM_ROOT).free < 22*1024**3:
        raise ValueError("ALIGNMENT_WORKING_SPACE_INSUFFICIENT")
    if os.name=="nt":
        import ctypes
        from ctypes import wintypes
        class Memory(ctypes.Structure):
            _fields_=[("length",wintypes.DWORD),("load",wintypes.DWORD)]+[(k,ctypes.c_ulonglong) for k in
                        ("total","available","total_page","available_page","total_virtual","available_virtual","extra")]
        state=Memory()
        state.length=ctypes.sizeof(state)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(state)) or state.available < 3*1024**3:
            raise ValueError("AVAILABLE_MEMORY_BELOW_3_GIB")


def calculate(claim,members):
    with TemporaryDirectory(dir=PLATFORM_ROOT,prefix="m2-fit-") as tmp:
        folder=Path(tmp)
        job={k:claim[k] for k in ("anchor_id","mode","region_source","spatial","edges")}
        job["members"]=members
        (folder/"job.json").write_text(json.dumps(job),encoding="utf-8")
        for key,m in members.items():
            raw=get_blob(m["source_sha256"])
            if len(raw)>16*1024**2:raise ValueError("ALIGNMENT_SOURCE_LIMIT")
            (folder/(key+".src")).write_bytes(raw)
            if m["ligand_sha256"]:
                (folder/(key+".sdf")).write_bytes(get_blob(m["ligand_sha256"]))
        proc=subprocess.run(rdkit_command("skill_agent_phase1_2.scientific.m2_alignment_worker",tmp),cwd=PROJECT,
                            capture_output=True,timeout=300,env={**os.environ,"OPENBLAS_NUM_THREADS":"1","OMP_NUM_THREADS":"1","MKL_NUM_THREADS":"1"},
                            creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        if proc.returncode:
            reason=proc.stderr.decode(errors="replace").strip().splitlines()
            raise ValueError(reason[-1] if reason and re.fullmatch("[A-Z0-9_]{1,80}",reason[-1]) else "ALIGNMENT_WORKER_FAILED")
        raw=(folder/"result.json").read_bytes()
        if len(raw)>16*1024**2:raise ValueError("ALIGNMENT_RESULT_LIMIT")
        result=json.loads(raw)
        checked(result["method_version"]==VERSION and result["anchor_id"]==claim["anchor_id"],"ALIGNMENT_RESULT_SCOPE_INVALID")
        coords={k:put_blob((folder/(k+".cif")).read_bytes()) for k in members}
        result.update(inputs=claim["inputs"],coordinates=coords,research_id=claim["research_id"],mapping_evidence=claim["mapping_hashes"],
                      key=claim["key"],scope="ANCHOR_BASED_SHARED_FRAME",pairwise_optimal_fits=0)
        raw=json.dumps(result,sort_keys=True,separators=(",",":"),allow_nan=False).encode()
        summary={k:v for k,v in result.items() if k not in ("members","region_positions","common_ca_positions")}
        summary["fit_summary"]={k:{f:v[f] for f in ("fit_count","scope_count","coverage","rmsd_angstrom")} for k,v in result["members"].items()}
        return {**summary,"metrics_sha256":put_blob(raw),"status":"COMPLETED"}


def dispatch(db,rid,claim):
    key=claim["key"]
    with psycopg.connect(db.settings.dsn,autocommit=True,connect_timeout=5) as lock:
        if not lock.execute("SELECT pg_try_advisory_lock(hashtextextended(%s,0))",("m2:local-science",)).fetchone()[0]:
            return {"status":"BUSY","reason":"LOCAL_CPU_IN_USE"}
        with db.transaction() as c:
            study=lookup(c,rid)
            current={pid:source(c,rid,pid,study) for pid in claim["member_ids"]}
            for pid,m in current.items():
                checked(display_input(m)==claim["inputs"][pid] and digest(m["mapping"])==claim["mapping_hashes"][pid],"ALIGNMENT_SOURCE_SUPERSEDED")
            prev=cached(c,rid,FRAME,key)
            if prev:
                get_blob(prev["metrics_sha256"])
                for h in prev["coordinates"].values():get_blob(h)
                return dict(prev,cache_hit=True)
            failed=cached(c,rid,FAIL,key)
            if failed:return failed
            if cached(c,rid,START,key):return {"status":"UNKNOWN","reason":"START_WITHOUT_TERMINAL_RECEIPT"}
            try:preflight()
            except ValueError as exc:raise HTTPException(409,str(exc)) from None
            quota_info = quota(c, claim)
            if os.environ.get("ASSIGN_M22_ACCEPTANCE") and claim["spatial"]:
                raise HTTPException(409, "M22_NEW_SPATIAL_METRICS_NOT_AUTHORIZED")
            from .m22_validation import reserve as reserve_budget
            reserve_budget(c, rid, "alignment", key, {claim["mode"].lower(): len(current)-1}, durable=True,
                           context={"method":claim["mode"].lower(), "poses":claim["member_ids"],
                                    "anchor":claim["anchor_id"], "region":claim["region_source"], "spatial":claim["spatial"]})
            ticket(c,rid,START,key,dict(quota_info,key=key,claim_id=claim["id"]))
        try:
            doc=calculate(claim,current)
        except Exception as exc:
            reason=exc.detail if isinstance(exc,HTTPException) else str(exc)
            if isinstance(exc,subprocess.TimeoutExpired):reason="ALIGNMENT_TIMEOUT"
            with db.transaction() as c:
                return ticket(c,rid,FAIL,key,{"status":"FAILED","reason":reason if isinstance(reason,str) and re.fullmatch("[A-Z0-9_]{1,80}",reason) else "ALIGNMENT_FAILED","claim_id":claim["id"]})[0]
        with db.transaction() as c:
            return ticket(c,rid,FRAME,key,doc)[0]


class Capture(StrictModel):
    view: Literal["whole","pocket"]
    png_base64: str = Field(min_length=32,max_length=4*1024*1024-8192)
    png_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    coordinates: dict[str,str]
    renderer: str = Field(pattern=r"^Mol\* [0-9.]+$")
    camera: dict
    visibility: dict
    selected_position: int | None = None


def verified_capture(data,expected):
    from .cpu_storage import sha
    try: raw=base64.b64decode(data,validate=True)
    except ValueError:raise HTTPException(422,"INVALID_PNG_CAPTURE") from None
    checked(sha(raw)==expected and raw.startswith(bytes.fromhex("89504e470d0a1a0a")),"INVALID_PNG_CAPTURE")
    offset=8; chunks=[]
    while offset+12<=len(raw):
        size,tag=struct.unpack(">I4s",raw[offset:offset+8]); end=offset+12+size
        checked(end<=len(raw) and len(chunks)<8192 and zlib.crc32(raw[offset+4:end-4])==int.from_bytes(raw[end-4:end],"big"),"INVALID_PNG_CAPTURE")
        if not chunks:
            checked(tag==b"IHDR" and size==13 and struct.unpack(">II",raw[offset+8:offset+16])==(3200,2500),"PNG_CAPTURE_SIZE_MISMATCH")
        chunks.append(tag)
        offset=end
    checked(offset==len(raw) and chunks[-1:]==[b"IEND"] and b"IDAT" in chunks,"INVALID_PNG_CAPTURE")
    return raw


def save_capture(c,rid,aid,body):
    frame=owned(c,rid,aid,FRAME)
    grant = fresh.current(c, rid, result=True)
    scope = {"method":"capture", "frame":frame, "frame_id":str(aid), "coordinates":body.coordinates, "view":body.view}
    if grant:
        fresh.method_scope(c, grant, rid, "capture", scope)
    checked(body.coordinates==frame["coordinates"] and set(body.visibility)==set(frame["coordinates"]),"CAPTURE_SCOPE_MISMATCH")
    for item in body.visibility.values():
        checked(isinstance(item,dict) and set(item)=={"protein","ligand","surface"} and all(type(v) is bool for v in item.values()),"CAPTURE_VISIBILITY_REQUIRED")
    checked(0<len(json.dumps(body.camera,allow_nan=False))<=4000 and all(k in body.camera for k in ("position","target","up")),"CAPTURE_CAMERA_REQUIRED")
    raw=verified_capture(body.png_base64,body.png_sha256)
    doc=body.model_dump(exclude={"png_base64"})
    key=digest([str(rid),str(aid),doc])
    hit=cached(c,rid,"M2_ALIGNMENT_FIGURE",key)
    if hit:return hit
    profile=os.environ.get("ASSIGN_M2_VALIDATION_PROFILE","product")
    if profile=="production":profile="formal"
    if grant:
        profile = "fresh-"+profile
    if not grant and fresh.multi_study():
        c.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("m2:figure-budget/" + str(rid),))
        used=c.execute("SELECT count(*) AS n FROM input_batches WHERE kind='M2_ALIGNMENT_FIGURE' AND research_id=%s",(rid,)).fetchone()["n"]
        checked(used<256,"M2_FRAME_FIGURE_BUDGET_EXHAUSTED")
    elif grant or profile in ("candidate","formal"):
        c.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",("m2:figure-budget",))
        n=c.execute("SELECT count(*) AS n FROM input_batches WHERE kind='M2_ALIGNMENT_FIGURE' AND metadata->>'profile'=%s",(profile,)).fetchone()["n"]
        checked(n<2,"M2_FRAME_FIGURE_BUDGET_EXHAUSTED")
    if grant:
        from .m22_validation import reserve as reserve_budget
        reserve_budget(c, rid, "capture", key, {"figures":1}, context=scope)
        doc = {**doc, "fresh_capture_key":key}
    put_blob(raw)
    return ticket(c,rid,"M2_ALIGNMENT_FIGURE",key,dict(doc,frame_id=str(aid),research_id=str(rid),pose_ids=sorted(body.coordinates),width=3200,height=2500,
                 source="CHROME_MOLSTAR_CAPTURE",metrics_sha256=frame["metrics_sha256"],profile=profile))[0]


def router(db,mutate):
    api=APIRouter(prefix=ROOT)

    @api.get("/alignment-inputs")
    def choices(rid:UUID):
        with db.transaction() as c:return inputs(c,rid)

    @api.get("/alignments")
    def frames(rid:UUID):
        with db.transaction() as c:return {"frames":display_frames(c,rid)}

    @api.post("/alignments")
    async def align(rid:UUID,body:FrameRequest,request:Request):
        claim=await mutate(request,lambda c:reserve(c,rid,body))
        frame=await asyncio.to_thread(dispatch,db,rid,claim)
        if body.mode=="DOMAIN" and frame.get("status")=="COMPLETED":
            with db.transaction() as c:
                bound=owned(c,rid,UUID(frame["id"]),FRAME)
                key=digest([VERSION,str(rid),bound["id"],"DOMAIN",claim["mapping_hashes"]])
                receipt=ticket(c,rid,"M2_DOMAIN_FRAME_USE",key,{
                    "frame_id":bound["id"],"requested_region":"DOMAIN","fitted_region":"GLOBAL",
                    "method_version":VERSION,"reason":"ENTIRE_REGISTERED_CONSTRUCT_IS_DOMAIN",
                    "mapping_hashes":claim["mapping_hashes"],"new_fits":0})[0]
                return {**frame,"domain_equivalence":receipt}
        return frame

    @api.get("/alignments/{aid}/coordinates/{pid}")
    def coordinates(rid:UUID,aid:UUID,pid:UUID):
        with db.transaction() as c:
            frame=owned(c,rid,aid,FRAME)
            h=frame["coordinates"].get(str(pid))
            if not h:raise HTTPException(404,"FRAME_MEMBER_NOT_FOUND")
            return Response(get_blob(h),media_type="chemical/x-mmcif",headers={"X-Content-SHA256":h,"Content-Disposition":f'attachment; filename="aligned-{pid}.cif"'})

    @api.post("/alignments/{aid}/figures")
    async def figures(rid:UUID,aid:UUID,body:Capture,request:Request):
        return await mutate(request,lambda c:save_capture(c,rid,aid,body))

    @api.get("/alignments/{aid}/metrics")
    def metrics(rid:UUID,aid:UUID):
        with db.transaction() as c:
            h=owned(c,rid,aid,FRAME)["metrics_sha256"]
            return Response(get_blob(h),media_type="application/json",headers={"X-Content-SHA256":h,"Content-Disposition":f'attachment; filename="alignment-{aid}.json"'})

    return api

