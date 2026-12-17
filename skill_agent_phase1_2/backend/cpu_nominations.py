"""Study-scoped evidence for nominating compounds for experimental follow-up."""
import json
from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field
from . import cpu_admet, cpu_molecule_library as library, m2_prediction_results as predictions
from .cpu_references import records
from .cpu_research import ticket
from .cpu_storage import get_blob, put_blob
from .models import StrictModel

KIND = "CPU_EXPERIMENTAL_NOMINATION"
STATUS = "NOMINATED_FOR_EXPERIMENTAL_VALIDATION_ONLY"
ENDPOINTS = {"Solubility_AqSolDB","HIA_Hou","hERG","DILI","CYP3A4_Veith"}


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",",":")).encode()


class Nomination(StrictModel):
    nominated_molecule_ids: list[str] = Field(min_length=1,max_length=12)
    primary_lead_id: str | None = None
    rationale: str = Field(min_length=1,max_length=4000)


def workspace(c,rid):
    catalogue=library.catalog(c,rid)
    rows={}
    for key,m in catalogue.items():
        if m["role"] not in {"CANDIDATE","PARENT","DERIVATIVE","REFERENCE"} or m.get("historical_alias") or not m["full_inchikey"]:
            continue
        rows[key]={**{f:m.get(f) for f in ("id","name","role","identity_hash","full_inchikey","smiles","version_id","parent_id","edit_origin","edit_summary")},
                   "readonly":m["role"]=="REFERENCE", "evidence_sha256":{"identity":m["source"]},
                   "vina":None,"drugclip":None,"properties":{},"svg":None,"admet":{}, "prediction":None,
                   "contacts":{}, "fishing":None}
    screens=records(c,rid,"CPU_SCREEN")
    for screen in screens:
        for item in screen["candidates"]:
            key=f"screen:{screen['id']}:{item['identity_hash']}"
            if key not in rows:
                continue
            r=rows[key]
            r.update(properties=item.get("descriptors") or {},svg=item.get("svg"))
            hit=next((v for v in screen["rows"] if v.get("identity_hash")==item["identity_hash"] and v.get("vina") is not None),{})
            r.update(vina=hit.get("vina"),drugclip=hit.get("drugclip"))
            r["evidence_sha256"]["screen_source"]=screen["input_hash"]
    for record in records(c,rid,"CPU_EDIT")+records(c,rid,"CPU_AI_EDIT"):
        r=rows.get(record.get("registered_child_id"))
        if r and record.get("artifact_hash")==r["evidence_sha256"]["identity"]:
            child=record.get("child") or {}
            r.update(properties=child.get("descriptors") or {},svg=child.get("svg"))
            r["edit_svg"] = child.get("highlighted_svg")
            r["parent_edit_svg"] = (record.get("parent") or {}).get("highlighted_svg")
    admet={}
    for v in records(c,rid,cpu_admet.KIND):
        if v.get("provenance")=="REAL_COMPUTED" and v.get("execution_origin")=="LOCAL_CPU_INFERENCE":
            admet.setdefault((v["identity_hash"],v["full_inchikey"],v.get("version_id")),v)
    fishing={}
    manifests={str(v["id"]):v["manifest"] for v in c.execute("SELECT id,manifest FROM external_handoffs WHERE research_id=%s",(rid,))}
    for ret in records(c,rid,"CPU_FISHING_RETURN"):
        if ret.get("binding_status") not in {"MATCHED_USER_SUPPLIED","USER_DECLARED_QUERY","WORKFLOW_FIXTURE_BOUND"}:continue
        manifest=manifests.get(ret["handoff_id"],{})
        fishing.setdefault((manifest.get("identity_hash"),manifest.get("full_inchikey"),manifest.get("version_id")),ret)
    for r in rows.values():
        identity=(r["identity_hash"],r["full_inchikey"],r["version_id"])
        a=admet.get(identity)
        if a:
            r["admet"]={e["endpoint_id"]:{k:e.get(k) for k in ("value","units","status")} for e in a["endpoints"] if e["endpoint_id"] in ENDPOINTS}
            r["evidence_sha256"]["admet"]=a["source_sha256"]
        ret=fishing.get(identity)
        if ret:
            r["fishing"]={k:ret.get(k) for k in ("id","source_kind","binding_status","scientific_status","row_count")}
            r["evidence_sha256"]["fishing"]=ret["source_sha256"]
    current_poses={}
    for raw in records(c,rid,predictions.RUN):
        run=predictions.qualified_read(raw)
        r=rows.get(str(run.get("molecule_id")))
        if not r or run.get("construct_role")=="OFF_TARGET" or run.get("adapter")!="BOLTZ_NATIVE_V1" or run.get("full_inchikey")!=r["full_inchikey"]:
            continue
        aff=run.get("affinity") or {}
        if r["prediction"] and (r["prediction"]["predicted_ic50_like_nm"] is not None or aff.get("ic50_like_nm") is None):continue
        current_poses={p:m for p,m in current_poses.items() if m["id"]!=r["id"]}
        r["prediction"]={"run_id":run["id"],"seed":run.get("executed_seed"),"predicted_ic50_like_nm":aff.get("ic50_like_nm"),
            "binder_probability":(aff.get("raw") or {}).get("affinity_probability_binary"),
            "unit_qualification":run.get("unit_qualification"),"result_binding":run.get("result_binding")}
        r["evidence_sha256"]["prediction"]=run.get("import_signature")
        for pose in run.get("poses",[]):
            if pose.get("pose_id"):
                current_poses[pose["pose_id"]]=r
    refs={p["id"] for p in records(c,rid,"CPU_POSE_EVIDENCE") if p.get("source_type")=="EXPERIMENTAL_COMPLEX"}
    for meta in records(c,rid,"M2_CONTACT_PAIR"):
        method=meta["method"]
        if method=="HEAVY_ATOM_DISTANCE" and meta.get("threshold")!=4.0:
            continue
        l,rid_other=meta["left_pose"],meta["right_pose"]
        if l not in current_poses and rid_other not in current_poses:
            continue
        doc=json.loads(get_blob(meta["artifact_hash"]))
        for pose,other in ((l,rid_other),(rid_other,l)):
            r=current_poses.get(pose)
            if not r:
                continue
            metrics=r["contacts"].setdefault(method,{})
            if other in refs and "reference_jaccard" not in metrics:
                metrics.update(reference_jaccard=doc.get("jaccard"),shared_count=doc.get("intersection_size"),reference_pose_id=other,
                               shared=doc.get("shared",[]),reference_pair_sha256=meta["artifact_hash"])
            change=doc.get("parent_change") or {}
            if change.get("derivative")==pose and "parent_retention" not in metrics:
                metrics.update(parent_retention=change.get("ratio"),parent_pose_id=change["parent"],parent_pair_sha256=meta["artifact_hash"])
    from .seed_consensus import load_groups
    groups = load_groups(c,rid,catalogue)
    for group in groups:
        r = rows.get(group["molecule_id"])
        if not r or group["role"] != "PRIMARY_TARGET" or r["full_inchikey"] != group["full_inchikey"]:
            continue
        r.setdefault("seed_groups", []).append(group)
        if r["prediction"] and any(v.get("run_id")==r["prediction"]["run_id"] for v in group["seeds"]):
            r["prediction"].update(execution_protocol=group["protocol"],seed_count=group["total"],
                                   construct_id=group["construct_id"],frozen_msa_sha256=group["frozen_msa_sha256"])
            if group["total"]>1 and group["protocol"]=="D2":
                scores = [ref["jaccard"] for ref in group["references"] if ref["jaccard"] is not None]
                r["contacts"]["HEAVY_ATOM_DISTANCE"] = {
                    "parent_retention": None if group["retention_pct"] is None else group["retention_pct"]/100,
                    "reference_jaccard": sum(scores)/len(scores) if scores else None,
                    "basis":"SEED_MAJORITY_4A_MEAN_AVAILABLE_REFERENCES"}
            if group["total"]>1:
                r["prediction"].update(seed=None,predicted_ic50_like_nm=group["median_nm"],
                                       binder_probability=group["binder_median"])
    return {"seed_groups":groups,"research_id":str(rid),"molecules":list(rows.values()),"history":records(c,rid,KIND),"scientific_status":STATUS}


def nominate(c,rid,body):
    ids=body.nominated_molecule_ids
    if len(set(ids))!=len(ids) or body.primary_lead_id and body.primary_lead_id not in ids or not body.rationale.strip():
        raise HTTPException(422,"INVALID_NOMINATION_SELECTION")
    matrix=workspace(c,rid)
    by_id={m["id"]:m for m in matrix["molecules"]}
    if any(i not in by_id or by_id[i]["readonly"] for i in ids):
        raise HTTPException(422,"NOMINATION_OUTSIDE_STUDY_OR_REFERENCE")
    doc={"research_id":str(rid),"scientific_status":STATUS,"rationale":body.rationale.strip(),
         "primary_lead_id":body.primary_lead_id,"nominated_molecule_ids":sorted(ids),"rows":[by_id[i] for i in sorted(ids)]}
    key=put_blob(canonical(doc))
    return ticket(c,rid,KIND,key,{"nomination_sha256":key,"scientific_status":STATUS,"rationale":doc["rationale"],
        "primary_lead_id":body.primary_lead_id,"nominated_molecule_ids":sorted(ids),"created_at":datetime.now(timezone.utc).isoformat()})[0]


def router(db,mutate):
    api=APIRouter(prefix="/api/v1/researches/{rid}/cpu/nominations")
    @api.get("")
    def matrix(rid:UUID):
        with db.transaction() as c:
            return workspace(c,rid)
    @api.post("")
    async def save(rid:UUID,body:Nomination,request:Request):
        return await mutate(request,lambda c:nominate(c,rid,body))
    return api
