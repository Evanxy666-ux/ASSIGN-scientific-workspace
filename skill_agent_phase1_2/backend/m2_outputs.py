"""Authorized M2 report snapshots and exports. Archived bytes remain immutable."""
import io
import json
import os
import re
import time
import zipfile

import psycopg
from psycopg.rows import dict_row
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response, Query
from pydantic import Field

from . import m2_alignment, m2_historical_assets, m2_prediction_results as predictions
from . import m2_output_figures as figures
from . import m22_fresh_grant as fresh, m2_mixed_report as mixed
from .comparison_graphics import render_png
from .cpu_references import records
from .cpu_research import owned, ticket
from .cpu_storage import get_blob, put_blob, sha
from .models import StrictModel
from .m2_visual_documents import TEMPLATE_VERSION, render_visual_documents
from .research_management import lookup
from ..scientific.m2_prediction_results import summarizes

BASE="/api/v1/researches/{rid}/cpu/binding-predictions/outputs"
KIND="M2_OUTPUT_SNAPSHOT"
RENDER_START="M22_REPORT_RENDER_RECOVERY_START"
RENDER_RESULT="M22_REPORT_RENDER_REVISION"
VERSION="assign.m2.outputs.v1"
MIME={"pdf":"application/pdf","html":"text/html; charset=utf-8","json":"application/json","csv":"text/csv; charset=utf-8",
      "svg":"image/svg+xml","png":"image/png","zip":"application/zip"}


class Select(StrictModel):
    run_ids:list[UUID]|None=Field(default=None,min_length=1,max_length=24)
    experimental_pose_id:UUID|None=None
    frame_id:UUID|None=None
    frame_ids:list[UUID]|None=Field(default=None,min_length=2,max_length=2)
    reviewed_snapshot_sha256:str|None=Field(default=None,pattern="^[a-f0-9]{64}$")


def encode(value):
    return json.dumps(value,sort_keys=True,ensure_ascii=False,allow_nan=False,separators=(",",":")).encode()


def render_metadata(revision):
    release = os.environ.get("ASSIGN_RELEASE_SHA", "")
    return {"template_version": TEMPLATE_VERSION, "render_revision": revision,
            "render_build": release if re.fullmatch(r"[0-9a-f]{40}", release) else None}


def stored_render_metadata(meta):
    return {k: meta[k] for k in ("template_version", "render_revision", "render_build", "parent_revision") if k in meta}


def public(meta):
    return {**{k:meta[k] for k in ("id","snapshot_sha256","run_count","figure_count","figures","reports","study","version")}, **stored_render_metadata(meta)}


def capture(c,rid,selection,experimental_pose_id=None,frame_id=None,frame_ids=None):
    study=lookup(c,rid)
    if selection:
        ids=[str(i) for i in selection]
        if len(set(ids))!=len(ids):raise HTTPException(422,"DUPLICATE_PREDICTION_RUN")
        runs=[owned(c,rid,i,predictions.RUN) for i in selection]
    else:runs=records(c,rid,predictions.RUN)
    if not runs or len(runs)>24:raise HTTPException(422,"SELECT_ONE_TO_24_REGISTERED_PREDICTION_RUNS")
    runs=sorted((predictions.qualified_read(r) for r in runs),key=lambda r:r["id"])
    poses={p["pose_id"] for r in runs for p in r["poses"]}
    reference = None
    if frame_id and frame_ids:
        raise HTTPException(422, "SELECT_ONE_FRAME_CONTRACT")
    if frame_ids and len(runs) != 1:
        raise HTTPException(422, "ONE_REGISTERED_NATIVE_RUN_REQUIRED")
    if bool(experimental_pose_id) != bool(frame_id or frame_ids):
        raise HTTPException(422, "EXPERIMENTAL_REFERENCE_AND_SAVED_FRAME_REQUIRED")
    if experimental_pose_id:
        if not selection or any(r["adapter"] != "BOLTZ_NATIVE_V1" for r in runs):
            raise HTTPException(422, "EXPLICIT_NATIVE_RUN_SELECTION_REQUIRED")
        pid = str(experimental_pose_id)
        pose = owned(c, rid, experimental_pose_id, m2_alignment.contact.POSE)
        if pose.get("source_type") != "EXPERIMENTAL_COMPLEX":
            raise HTTPException(422, "EXPERIMENTAL_REFERENCE_REQUIRED")
        member = m2_alignment.source(c, rid, pid, study)
        reference = {"pose_id": pid, "source_type": "EXPERIMENTAL_COMPLEX", **{k:member[k] for k in (
            "label", "accession", "species", "ligand_inchikey", "source_sha256", "ligand_sha256", "mapping_evidence")}}
        if frame_ids:
            reference["format"] = member["format"]
        poses.add(pid)
    molecules={r.get("molecule_id") for r in runs if r.get("molecule_id")}
    constructs={r.get("construct_id") for r in runs if r.get("construct_id")}
    a=m2_historical_assets.project(c,rid)
    frames=[v for v in m2_alignment.snapshots(c,rid) if v.get("coordinates") and set(v["coordinates"])<=poses]
    if reference:
        requested = [str(i) for i in frame_ids] if frame_ids else [str(frame_id)]
        frames = [f for f in frames if f["id"] in requested and reference["pose_id"] in f["coordinates"]
                  and len(f["coordinates"]) >= 2 and any(f["inputs"][p].get("source_type") == "M2_STANDARD_BOLTZ" for p in f["coordinates"])]
        if frame_ids:
            mixed.verify_frames(frames,requested,reference,runs[0])
        elif len(frames) != 1:
            raise HTTPException(422, "EXACT_NATIVE_EXPERIMENTAL_FRAME_REQUIRED")
        for h in [frames[0]["metrics_sha256"], *frames[0]["coordinates"].values()]:
            get_blob(h)
    frames=sorted(frames,key=lambda v:v["id"])
    by_frame={v["id"]:v for v in frames}
    captures=[]
    for f in records(c,rid,"M2_ALIGNMENT_FIGURE"):
        frame=by_frame.get(f.get("frame_id"))
        if frame and f.get("source")=="CHROME_MOLSTAR_CAPTURE" and f.get("coordinates")==frame["coordinates"] and f.get("view") in {"whole","pocket"}:
            captures.append(f)
    # At most one representative of each actual camera view goes in a publication pack.
    selected_images={}
    for f in captures:selected_images.setdefault(f["view"],f)
    if frame_ids:
        selected_images = mixed.select_figures(frames, captures)
    release=os.environ.get("ASSIGN_RELEASE_SHA") or ""
    snap={"runtime_commit":release if re.fullmatch(r"[0-9a-f]{40}",release) else None,"version":VERSION,"figure_version":figures.VERSION,"pdf_layout_version":TEMPLATE_VERSION,"research_id":str(rid),
          "study":{k:study[k] for k in ("display_name","target_accession","species","objective","revision")},
          "runs":runs,"summaries":summarizes(runs),"alignments":frames,"molstar":selected_images,
          "constructs":[v for v in a["constructs"] if v["id"] in constructs],
          "molecules":[v for v in a["molecules"] if v["id"] in molecules],
          "lineage":[v for v in a["lineage"] if v["parent_id"] in molecules and v["child_id"] in molecules],
          "evidence":[v for v in a["evidence"] if v.get("molecule_id") in molecules],
          "results":[v for v in records(c,rid,"M2_CONTACT_RESULT") if v["pose_id"] in poses or (v.get('method')=='NEW_PLIP'
                     and v.get('source_run_id') in {r['id'] for r in runs} and v.get('source_selected_pose_id') in poses)],
          "pairs":[v for v in records(c,rid,"M2_CONTACT_PAIR") if {v["left_pose"],v["right_pose"]}<=poses],
          "groups":[v for v in records(c,rid,"M2_CONTACT_GROUP") if v["pose_ids"] and set(v["pose_ids"])<=poses]}
    if reference:
        from . import m22_native_analysis as native
        pid = reference["pose_id"]
        pair_rows = [p for p in snap["pairs"] if pid in (p["left_pose"], p["right_pose"])
                     and {p["left_pose"],p["right_pose"]} <= set(frames[0]["coordinates"])]
        if not pair_rows:
            raise HTTPException(422, "SAVED_NATIVE_EXPERIMENTAL_COMPARISON_REQUIRED")
        evidence = {}
        for row in pair_rows:
            doc = json.loads(get_blob(row["artifact_hash"]))
            side = next((doc[k] for k in ("left","right") if doc[k]["pose_id"] == pid), None)
            method = row["method"]
            if method not in evidence:
                result = native.experimental_result(c, rid, pid, method)
                evidence[method] = {"id": result["id"], "method": method, "artifact_hash": result["result_sha256"],
                                    "source_review": result["source_review"]}
            if not side or side["analysis_id"] != evidence[method]["id"] or evidence[method]["artifact_hash"] not in doc["input_hashes"]:
                raise HTTPException(409, "EXPERIMENTAL_COMPARISON_BINDING_CHANGED")
        snap["pairs"] = [p for p in snap["pairs"] if pid not in (p["left_pose"],p["right_pose"]) or p in pair_rows]
        snap["experimental_references"] = [reference]
        snap["experimental_results"] = sorted(evidence.values(), key=lambda a:a["id"])
        snap["version"] = "assign.m2.2.mixed-outputs.v1"
        if frame_ids:
            mixed.verify_results(c, rid, snap, reference)
            snap["version"] = mixed.VERSION
    for k in ("evidence","lineage","results","pairs","groups","constructs","molecules"):snap[k].sort(key=lambda v:v["id"])
    return snap


def report_scope(snap):
    return {"method":"report", "runs":[r["id"] for r in snap["runs"]],
            "references":[r["pose_id"] for r in snap.get("experimental_references",[])],
            "frames":[list(f["coordinates"]) for f in snap["alignments"]]}


def freeze(c,rid,selection,experimental_pose_id=None,frame_id=None,frame_ids=None,reviewed_digest=None):
    grant=os.environ.get("ASSIGN_M2_VALIDATION_PROFILE","product")
    if grant=="production":grant="formal"
    c.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",("m2:report/"+grant,))
    fresh_grant = fresh.current(c, rid, result=True)
    if fresh_grant and fresh_grant["phase"] == fresh.ANALYSIS_PHASE and not frame_ids:
        raise HTTPException(422, "FRESH_REPORT_REQUIRES_GLOBAL_AND_POCKET")
    snap=capture(c,rid,selection,experimental_pose_id,frame_id,frame_ids)
    scope = report_scope(snap)
    if fresh_grant:
        fresh.method_scope(c, fresh_grant, rid, "report", scope)
        grant = "fresh-"+grant
    data=encode(snap);key=sha(data)
    if frame_ids and reviewed_digest != key:
        raise HTTPException(409, "MIXED_REPORT_PREFLIGHT_MISSING_OR_STALE")
    hit=c.execute("SELECT metadata FROM input_batches WHERE research_id=%s AND kind=%s AND content_sha256=%s LIMIT 1",
                  (rid,KIND,key)).fetchone()
    if hit:return public(hit["metadata"])
    pairs=[(row,json.loads(get_blob(row["artifact_hash"]))) for row in snap["pairs"]]
    groups=[(row,json.loads(get_blob(row["artifact_hash"]))) for row in snap["groups"]]
    specs=figures.build(snap,pairs,groups)
    count=len(specs)+len(snap["molstar"])
    if grant in {"candidate","formal"}:
        prior=c.execute("SELECT COALESCE(sum((metadata->>'figure_count')::integer),0) AS figs,count(*) AS snaps "
                        "FROM input_batches WHERE kind=%s AND metadata->>'validation_grant'=%s",(KIND,grant)).fetchone()
        if prior["figs"]+count>10 or prior["snaps"]+1>1:
            raise HTTPException(409,"M2_VALIDATION_REPORT_BUDGET_EXHAUSTED")
    from .m22_validation import reserve
    new_count = count - fresh.prepaid_captures(c, fresh_grant, snap["molstar"]) if fresh_grant else count
    reserve(c, rid, "report", key, {"snapshot": 1, "report_files": 8, "figures": new_count}, durable=not bool(frame_ids), context=scope)
    stored, files = render_exports(snap, key, pairs, specs)
    put_blob(data)
    row=ticket(c,rid,KIND,key,{"version":snap["version"],"study":snap["study"],"snapshot_sha256":key,
                     "run_count":len(snap["runs"]),"figures":stored,"reports":files,"figure_count":count,
                     "validation_grant":grant, **render_metadata(1)})[0]
    return public(row)


def render_exports(snap, key, pairs, specs):
    rid = snap["research_id"]
    started=time.monotonic();stored={}
    for name,spec in specs.items():
        if time.monotonic()-started>270:raise HTTPException(409,"FIGURE_PACKAGE_TIME_BUDGET")
        provenance={"research_id":str(rid),"snapshot_sha256":key,"method":figures.VERSION,
                    "run_ids":[r["id"] for r in snap["runs"]],"frame_ids":[] if snap["version"] == mixed.VERSION else [f["id"] for f in snap["alignments"]]}
        spec={**spec,**provenance}
        svg=figures.render(spec,key);png=render_png(svg)
        stored[name]={"title":spec["title"],"caption":spec["caption"],"hashes":{"json":put_blob(encode(spec)),
                    "csv":put_blob(figures.csv_data(spec)),"svg":put_blob(svg),"png":put_blob(png)}}
    for view,raw in snap["molstar"].items():
        title="Aligned complex overview" if view=="whole" else "Aligned binding pocket"
        if snap["version"] == mixed.VERSION:
            frame = next(f for f in snap["alignments"] if f["id"] == raw["frame_id"])
            title = frame["mode"] + " · " + title
        caption=title+" · "+str(raw["renderer"])+" · shared receptor frame"
        stored["molstar-"+view]={"title":title,"caption":caption,"hashes":{"png":raw["png_sha256"],"json":put_blob(encode(raw))}}
    if time.monotonic()-started>300:raise HTTPException(409,"FIGURE_PACKAGE_TIME_BUDGET")
    return stored, store_documents(snap, key, pairs, stored)


def store_documents(snap, key, pairs, stored):
    documents = render_visual_documents(snap, key, pairs, stored, get_blob)
    return {lang: {kind: {fmt: put_blob(documents[lang][kind][fmt]) for fmt in ("html", "pdf")}
                   for kind in ("summary", "archive")} for lang in ("zh", "en")}



class RenderRecovery(StrictModel):
    reason:Literal["FONT", "CROPPING", "IMAGE", "LAYOUT", "DOWNLOAD", "TRANSLATION", "DISPLAY"]


def render_revision(c, rid, meta, revision):
    if revision == 1:
        return meta
    row = c.execute("SELECT metadata FROM input_batches WHERE research_id=%s AND kind=%s AND content_sha256=%s",
                    (rid, RENDER_RESULT, meta["snapshot_sha256"])).fetchone()
    if not row:
        raise HTTPException(404, "REPORT_RENDER_REVISION_NOT_FOUND")
    return {**meta, "reports":row["metadata"]["reports"], "figures":row["metadata"]["figures"],
            **stored_render_metadata(row["metadata"])}


def recover_render(c, rid, oid, reason):
    meta = owned(c, rid, oid, KIND)
    key = meta["snapshot_sha256"]
    snap = json.loads(get_blob(key))
    grant = fresh.current(c, rid, result=True)
    fresh.require(grant and grant["phase"] == fresh.ANALYSIS_PHASE and snap["version"] == mixed.VERSION
                  and snap["research_id"] == str(rid), "FRESH_DUAL_FRAME_SNAPSHOT_REQUIRED")
    fresh.method_scope(c, grant, rid, "report", report_scope(snap))
    # This engineering allocation survives a failed render. Its scientific snapshot is already immutable.
    with psycopg.connect(c.info.dsn, row_factory=dict_row, connect_timeout=5) as ledger:
        _, created = ticket(ledger, rid, RENDER_START, key, {"snapshot_id":str(oid), "snapshot_sha256":key,
                            "grant_sha256":grant["sha256"], "reason":reason, "revision":2})
    if not created:
        try:
            return public(render_revision(c, rid, meta, 2))
        except HTTPException as exc:
            if exc.status_code == 404:
                raise HTTPException(409, "RENDER_RECOVERY_STARTED_RECONCILE_EXISTING_ATTEMPT") from None
            raise
    pairs = [(r, json.loads(get_blob(r["artifact_hash"]))) for r in snap["pairs"]]
    # A presentation revision uses the original figure and scientific artifact bytes.
    reports_new = store_documents(snap, key, pairs, meta["figures"])
    revision_meta = {**render_metadata(2), "parent_revision":1}
    ticket(c, rid, RENDER_RESULT, key, {"snapshot_id":str(oid), "snapshot_sha256":key, "revision":2,
            **revision_meta, "reason":reason, "figures":meta["figures"], "reports":reports_new,
            "original_reports":meta["reports"], "original_figures":meta["figures"]})
    return public({**meta, **revision_meta, "reports":reports_new})


def download(data,fmt,filename,inline=False):
    return Response(data,media_type=MIME.get(fmt,"application/octet-stream"),headers={
            "Content-Disposition":("inline" if inline else "attachment")+'; filename="'+filename+'"',
            "Content-Security-Policy":"sandbox; default-src 'none'; img-src data:; style-src 'unsafe-inline'",
            "Cache-Control":"private, no-store","X-Content-Type-Options":"nosniff","X-Content-SHA256":sha(data)})


def package(meta):
    snap=json.loads(get_blob(meta["snapshot_sha256"]));out=io.BytesIO()
    with zipfile.ZipFile(out,"w",zipfile.ZIP_DEFLATED) as archive:
        def write_member(name, data):
            # Versioned exports have stable ZIP metadata across downloads of a frozen revision.
            if meta.get("template_version"):
                entry = zipfile.ZipInfo(name)
                entry.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(entry, data)
            else:
                archive.writestr(name, data)
        write_member("evidence/snapshot.json",encode(snap))
        for name,f in meta["figures"].items():
            for fmt,h in f["hashes"].items():write_member("figures/"+name+"."+fmt,get_blob(h))
        for lang,types in meta["reports"].items():
            for kind,formats in types.items():
                for fmt,h in formats.items():write_member("reports/"+lang+"/"+kind+"."+fmt,get_blob(h))
        for row in snap.get("experimental_results", []):
            write_member("evidence/experimental-results/"+row["id"]+".json", get_blob(row["artifact_hash"]))
        for kind in ("results","pairs","groups","alignments"):
            for obj in snap[kind]:
                h=obj.get("artifact_hash") or obj["metrics_sha256"]
                write_member("evidence/"+kind+"/"+obj["id"]+".json",get_blob(h))
        extra_sources = {}
        if snap.get("native_pose_sources"):
            for row in snap["native_pose_sources"]:
                for slot, h in row["artifacts"].items():
                    if h and re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", slot):
                        write_member("evidence/native-pose/"+row["pose_id"]+"/"+slot, get_blob(h))
            extra_sources = {"native_pose_sources":snap["native_pose_sources"],
                             "experimental_references":snap.get("experimental_references", [])}
        write_member("FIGURE_MANIFEST.json",encode({**extra_sources, **stored_render_metadata(meta),"version":VERSION,"snapshot_sha256":meta["snapshot_sha256"],
            "research_id":snap["research_id"],"figures":meta["figures"],"code_sha":snap["runtime_commit"] or "UNKNOWN",
            "inputs":[{"run_id":r["id"],"ligand_inchikey":r["full_inchikey"],"construct_id":r["construct_id"],"seed":r["seed"],
                       "hashes":r["artifacts"]} for r in snap["runs"]],"frames":snap["alignments"],"reports":meta["reports"]}))
    return out.getvalue()


def source_manifest(snap):
    sources = []
    for run in snap["runs"]:
        for slot, h in sorted(run["artifacts"].items()):
            if h and re.fullmatch(r"[A-Za-z0-9_.-]{1,100}",slot):
                sources.append({"label":run["ligand_name"]+" · "+slot, "sha256":h,
                                "resource":"source/"+run["id"]+"/"+slot})
    for row in snap.get("native_pose_sources", []):
        for slot, h in sorted(row["artifacts"].items()):
            if h:
                sources.append({"label":row["label"]+" · Pose · "+slot,"sha256":h,
                                "resource":"bound-source/native/"+row["pose_id"]+"/"+slot})
    for row in snap.get("experimental_references", []):
        for slot, code in (("coordinates","source_sha256"),("ligand","ligand_sha256")):
            if row.get(code):
                sources.append({"label":row["label"]+" · "+slot, "sha256":row[code],
                                "resource":"bound-source/experimental/"+row["pose_id"]+"/"+slot})
    for frame in snap["alignments"]:
        base = "bound-source/frame/"+frame["id"]+"/"
        sources.append({"label":frame["mode"]+" · metrics", "sha256":frame["metrics_sha256"], "resource":base+"metrics"})
        for pid,h in frame["coordinates"].items():
            sources.append({"label":frame["mode"]+" · "+frame["inputs"][pid]["label"], "sha256":h, "resource":base+pid})
    return sources


def router(db,mutate):
    api=APIRouter(prefix=BASE)

    @api.post("")
    async def create(rid:UUID,body:Select,request:Request):
        return await mutate(request,lambda c:freeze(c,rid,body.run_ids,body.experimental_pose_id,body.frame_id,body.frame_ids,body.reviewed_snapshot_sha256))

    @api.get("")
    def index(rid:UUID):
        with db.transaction() as c:
            lookup(c,rid)
            recovered = {r["snapshot_id"]:r for r in records(c, rid, RENDER_RESULT)}
            pin = c.execute("SELECT research_id,metadata FROM input_batches WHERE kind=%s ORDER BY created_at DESC,id DESC LIMIT 1",
                            (fresh.PIN,)).fetchone()
            pinned = pin["metadata"] if pin else {}
            dual_required = pinned.get("phase") == fresh.ANALYSIS_PHASE and str(pin["research_id"]) == str(rid)
            return {"dual_required":dual_required, "snapshots":[{**public(v), **({"recovered_figures":recovered[v["id"]]["figures"],
                                        "recovered_template_version":recovered[v["id"]].get("template_version")}
                                 if v["id"] in recovered else {})} for v in records(c,rid,KIND)]}

    @api.post("/{oid}/render-recovery")
    async def recovery(rid:UUID,oid:UUID,body:RenderRecovery,request:Request):
        return await mutate(request, lambda c:recover_render(c,rid,oid,body.reason))

    @api.get("/mixed-preflight")
    def mixed_preflight(rid:UUID,run_id:UUID,experimental_pose_id:UUID,global_id:UUID,pocket_id:UUID):
        with db.transaction() as c:
            snap = capture(c,rid,[run_id],experimental_pose_id,frame_ids=[global_id,pocket_id])
            return {"status":"READY", "snapshot_digest":sha(encode(snap)), "plip":snap["plip_status"],
                    "frames":{f["mode"]:f["id"] for f in snap["alignments"]},
                    "thresholds":sorted(p["threshold"] for p in snap["pairs"])}

    @api.get("/{oid}/snapshot")
    def snapshot(rid:UUID,oid:UUID):
        with db.transaction() as c:
            m=owned(c,rid,oid,KIND)
            return download(get_blob(m["snapshot_sha256"]),"json","scientific-snapshot.json")

    @api.get("/{oid}/package")
    def export(rid:UUID,oid:UUID,revision:int=Query(1,ge=1,le=2)):
        with db.transaction() as c:
            m=owned(c,rid,oid,KIND)
            return download(package(render_revision(c,rid,m,revision)),"zip","ASSIGN-M2-Research-Outputs.zip")

    @api.get("/{oid}/sources")
    def sources(rid:UUID,oid:UUID):
        with db.transaction() as c:
            m=owned(c,rid,oid,KIND)
            return {"sources":source_manifest(json.loads(get_blob(m["snapshot_sha256"])))}

    @api.get("/{oid}/bound-source/{scope}/{item}/{slot}")
    def bound_source(rid:UUID,oid:UUID,scope:Literal["frame","experimental","native"],item:UUID,slot:str):
        with db.transaction() as c:
            m=owned(c,rid,oid,KIND)
            entries=source_manifest(json.loads(get_blob(m["snapshot_sha256"])))
            entry=next((v for v in entries if v["resource"]==f"bound-source/{scope}/{item}/{slot}"),None)
            if not entry:raise HTTPException(404,"SNAPSHOT_SOURCE_NOT_FOUND")
            data = get_blob(entry["sha256"])
            structure_format = "cif" if data.lstrip().startswith(b"data_") else "pdb" if data[:6].strip() in {
                b"HEADER",b"ATOM",b"HETATM",b"MODEL",b"REMARK",b"CRYST1"} else "bin"
            ext="json" if slot=="metrics" else "sdf" if slot=="ligand" else "cif" if scope=="frame" else structure_format
            if scope=="native":
                ext={"ligand":"sdf","ligand_graph":"sdf","coordinates":"cif","input_yaml":"yaml",
                     "ligand_capture":"json","ligand_atom_map":"json","runtime_receipt":"json"}.get(slot,"bin")
            return download(data,ext,str(item)+"-"+slot+"."+ext)

    @api.get("/{oid}/source/{run_id}/{slot}")
    def source(rid:UUID,oid:UUID,run_id:UUID,slot:str):
        with db.transaction() as c:
            m=owned(c,rid,oid,KIND);snap=json.loads(get_blob(m["snapshot_sha256"]))
            run=next((r for r in snap["runs"] if r["id"]==str(run_id)),None)
            if not run or slot not in run["artifacts"] or not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}",slot):
                raise HTTPException(404,"SNAPSHOT_SOURCE_NOT_FOUND")
            ext={"structure":"pdb","ligand":"sdf","authority":"sdf","contacts_xml":"xml","selected":"npz","structure_stage":"cif",
                  "trace":"json","configuration":"json","input_yaml":"yaml","affinity":"json","runtime_receipt":"json"}.get(
                     slot,"cif" if slot.startswith("coordinates_") else "json" if slot.startswith("confidence_") else "bin")
            return download(get_blob(run["artifacts"][slot]),ext,str(run_id)+"-"+slot+"."+ext)

    @api.get("/{oid}/figures/{figure}/{fmt}")
    def figure(rid:UUID,oid:UUID,figure:str,fmt:Literal["svg","png","json","csv"],revision:int=Query(1,ge=1,le=2)):
        with db.transaction() as c:
            m=render_revision(c,rid,owned(c,rid,oid,KIND),revision);h=m["figures"].get(figure,{}).get("hashes",{}).get(fmt)
            if not h:raise HTTPException(404,"SNAPSHOT_FIGURE_NOT_AVAILABLE")
            return download(get_blob(h),fmt,figure+"."+fmt)

    @api.get("/{oid}/{lang}/{kind}/{fmt}")
    def document(rid:UUID,oid:UUID,lang:Literal["zh","en"],kind:Literal["summary","archive"],fmt:Literal["html","pdf"],revision:int=Query(1,ge=1,le=2)):
        with db.transaction() as c:
            m=owned(c,rid,oid,KIND)
            return download(get_blob(render_revision(c,rid,m,revision)["reports"][lang][kind][fmt]),fmt,"M2-"+kind+"-"+lang+"."+fmt,True)
    return api

