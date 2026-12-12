"""Explicit, research-owned native pose selections. Experimental data is read from reviewed M1 records."""
import json
import subprocess
from uuid import UUID

from fastapi import HTTPException

from . import cpu_contact_analyses as legacy, m2_prediction_results as predictions
from . import m22_fresh_grant as fresh, m3_processed_plip as processed
from .cpu_research import owned, ticket
from .cpu_storage import get_blob
from ..scientific import m2_contact_methods as methods, geometry_contacts
from ..scientific.contracts import digest

KIND = "M22_NATIVE_ANALYSIS_JOB"
VERSION = "assign.native-method-task.v1"


def select(conn, rid, run_ids, pose_ids=None, reference_id=None, requested=None):
    ids = sorted(str(i) for i in run_ids)
    if len(ids) != len(set(ids)) or not 1 <= len(ids) <= 4:
        raise HTTPException(422, "SELECT_ONE_TO_FOUR_NATIVE_RUNS")
    runs = [owned(conn, rid, UUID(i), predictions.RUN) for i in ids]
    if any(r["adapter"] != "BOLTZ_NATIVE_V1" for r in runs):
        raise HTTPException(422, "STANDARD_NATIVE_RUN_REQUIRED")
    task_methods = sorted(set(requested or []))
    if not task_methods or not set(task_methods) <= {methods.DISTANCE, methods.PLIP}:
        raise HTTPException(422, "EXPLICIT_NATIVE_METHOD_SELECTION_REQUIRED")
    links = {p["pose_id"]: r["id"] for r in runs for p in r["poses"] if p.get("pose_id")}
    if pose_ids is None:
        if any(len(r["poses"]) != 1 for r in runs):
            return {"status": "AWAITING_SELECTION", "reason": "EXPLICIT_NATIVE_SAMPLE_REQUIRED"}
        selected = sorted(links)
    else:
        selected = sorted(str(p) for p in pose_ids)
    if not 1 <= len(selected) <= 4 or len(set(selected)) != len(selected) or not set(selected) <= links.keys():
        raise HTTPException(422, "REGISTERED_NATIVE_SAMPLE_REQUIRED")
    if {links[p] for p in selected} != set(ids):
        raise HTTPException(422, "NATIVE_RUN_SAMPLE_SELECTION_MISMATCH")
    poses = [predictions.pose(conn, rid, pid) for pid in selected]
    sources = {}
    source_errors = {}
    if methods.PLIP in task_methods:
        by_id = {r["id"]: r for r in runs}
        for pose in poses:
            if pose.get("geometry_qualification") == "QUALIFIED":
                try:
                    source = processed.admitted(conn, rid, by_id[links[pose["id"]]], pose)
                except (KeyError, TypeError, ValueError) as error:
                    source_errors[pose["id"]] = str(error) if isinstance(error, ValueError) else "M3_CUSTODY_INCOMPLETE"
                    continue
                if source:
                    sources[pose["id"]] = source
    permitted = [p for p in poses if p.get("geometry_qualification") == "QUALIFIED"
                 and (methods.DISTANCE in task_methods or p["id"] in sources or p.get("qualifications", {}).get("plip") == "REQUIRES_STRICT_REVIEW")]
    if len(permitted) != len(poses):
        restrictions = [{"pose_id": p["id"], "reason": p.get("geometry_qualification", "NATIVE_MAPPING_REVIEW_REQUIRED")
                         if p.get("geometry_qualification") != "QUALIFIED" else source_errors.get(p["id"], p.get("qualifications", {}).get("plip", "POSED_SDF_REQUIRED"))}
                        for p in poses if p not in permitted]
        return {"status": "NOT_APPLICABLE", "reason": restrictions[0]["reason"], "restrictions": restrictions}
    reference = str(reference_id) if reference_id else None
    if reference:
        other = owned(conn, rid, UUID(reference), legacy.POSE)
        if len(selected) > 3 or other["source_type"] != "EXPERIMENTAL_COMPLEX" or any(p["accession"] != other["accession"] for p in poses):
            raise HTTPException(422, "SAME_TARGET_EXPERIMENTAL_REFERENCE_REQUIRED")
        if not any(legacy.records(conn, rid, legacy.REVIEW, "pose_id", reference)):
            raise HTTPException(422, "REVIEWED_EXPERIMENTAL_REFERENCE_REQUIRED")
    fresh.select_job(conn, rid, ids, selected, reference, task_methods)
    doc = {"research_id": str(rid), "run_ids": ids, "pose_ids": selected, "reference_pose_id": reference,
           "methods": task_methods, "seed": None, "workflow_version": VERSION}
    if sources:
        doc["processed_plip_sources"] = sources
    return ticket(conn, rid, KIND, digest(doc), {**doc, "status": "QUEUED", "pose_labels": {
                      **{p["id"]: p["label"] for p in poses},
                      **({reference: other.get("label") or other.get("ligand_name") or reference} if reference else {})}})[0]


def experimental_result(conn, rid, pid, method):
    pose = owned(conn, rid, UUID(pid), legacy.POSE)
    if pose["source_type"] != "EXPERIMENTAL_COMPLEX":
        raise ValueError("EXPERIMENTAL_REFERENCE_REQUIRED")
    reviews = [r for r in legacy.records(conn, rid, legacy.REVIEW, "pose_id", pid) if r["method"] == method]
    if not reviews or reviews[-1]["status"] != "QUALIFIED":
        raise ValueError("EXPERIMENTAL_METHOD_REVIEW_REQUIRED")
    review = reviews[-1]
    manifest = get_blob(review["manifest_sha256"])
    checked = legacy.qualify(conn, manifest, review["manifest_sha256"], check_only=True)
    if any(review.get(k) != v for k, v in checked.items()):
        raise ValueError("EXPERIMENTAL_METHOD_REVIEW_CHANGED")
    spec = json.loads(manifest)
    rows = [r for r in legacy.records(conn, rid, legacy.ANALYSIS, "pose_id", pid)
            if r["status"] == "COMPUTED" and r["review_id"] == review["id"] and r["method"] == method]
    if len(rows) != 1:
        raise ValueError("UNIQUE_REGISTERED_EXPERIMENTAL_RESULT_REQUIRED")
    row = rows[0]
    legacy.verify_result(row)
    if row["scope_contract"] != legacy.SCOPE or row["manifest_sha256"] != review["manifest_sha256"] or any(row.get(k) != spec.get(k) for k in ("research_id", "version_id", "source_type", "freeze_sha256", "pose_id", "source_sha256", "ligand_sha256",
                                                "sequence_sha256", "accession", "role", "region", "protocol")):
        raise ValueError("EXPERIMENTAL_METHOD_RESULT_DRIFT")
    from .research_management import lookup
    study = lookup(conn, rid)
    if study["target_accession"] != row["accession"] or spec.get("species") and spec["species"].casefold() != study["species"].casefold():
        raise ValueError("EXPERIMENTAL_TARGET_SPECIES_MISMATCH")
    protocol = geometry_contacts.PROTOCOL if method == methods.DISTANCE else row["method_version"]
    if method == methods.DISTANCE and row["protocol"] != protocol:
        raise ValueError("DISTANCE_PROTOCOL_MISMATCH")
    return {**row, "source_review": review["manifest_sha256"], "method_version": protocol, "protocol": protocol,
            "species": study["species"], "molecule_id": pose.get("molecule_id"), "scope_contract": methods.SCOPE,
            "mapping_basis": digest(spec["mapping"]), "seed": None}


def plip_result(conn, rid, job, pose, stored):
    from . import m2_analysis_jobs as jobs
    row = owned(conn, rid, UUID(stored), jobs.RESULT)
    raw = json.loads(get_blob(row["artifact_hash"]))
    if raw["pose_id"] != pose["id"] or raw["research_id"] != str(rid):
        raise ValueError("PLIP_RESULT_SCOPE_MISMATCH")
    source = job.get("processed_plip_sources", {}).get(pose["id"])
    if source:
        processed.verify_result(pose, source, raw)
    elif raw.get("processed_pose_proof_sha256") or raw["input_hashes"] != pose["artifacts"]:
        raise ValueError("PLIP_RESULT_SCOPE_MISMATCH")
    return {**raw, "id": stored, "result_sha256": row["artifact_hash"], "method": methods.PLIP,
            "source_type": pose["source_type"], "role": pose["role"], "accession": pose["accession"],
            "species": pose["species"], "source_review": raw["preflight"]["request_sha256"],
            "method_version": raw["method_version"], "protocol": raw["method_version"], "scope_contract": methods.SCOPE,
            "mapping_basis": digest(pose["mapping"]), "sequence_sha256": pose["sequence_sha256"], "version_id": None}


def execute(db, rid, job, poses, lineage):
    from . import m2_analysis_jobs as jobs, m2_plip
    stages = []
    issues = (ValueError, KeyError, HTTPException, RuntimeError, OSError, subprocess.TimeoutExpired)
    for method in job["methods"]:
        results = []
        for pose in poses:
            try:
                if method == methods.DISTANCE:
                    data, hit = jobs.analysis(db, rid, job, pose, method)
                    stages.append({"pose": pose["id"], "method": method, "result": data["id"],
                                   "status": "CACHE_HIT" if hit else data["provenance"]})
                else:
                    out = m2_plip.run_one(db, rid, job, [pose])
                    stages.append(out)
                    if not out.get("result"):
                        continue
                    with db.transaction() as c:
                        data = plip_result(c, rid, job, pose, out["result"])
                results.append(data)
            except issues as exc:
                stages.append({"method": method, "pose": pose["id"], "status": "RESTRICTED", "reason": jobs.failure(exc)})
        # Stage 6 authorizes native PLIP alone. The experimental side has reviewed
        # limitations and contributes distance data only, even if the UI chose it as reference.
        g = fresh.for_study(rid)
        reference_allowed = not (g and g["phase"] == fresh.ANALYSIS_PHASE and method == methods.PLIP)
        if job.get("reference_pose_id") and reference_allowed:
            try:
                with db.transaction() as c:
                    result = experimental_result(c, rid, job["reference_pose_id"], method)
                results.append(result)
                stages.append({"method": method, "pose": result["pose_id"], "status": "EXISTING_EXPERIMENTAL_RESULT",
                               "result": result["id"], "result_sha256": result["result_sha256"]})
            except issues as exc:
                stages.append({"method": method, "pose": job["reference_pose_id"], "status": "RESTRICTED", "reason": jobs.failure(exc)})
        if len(results) >= 2:
            try:
                pairs, _ = jobs.compare_outputs(db, rid, job, results, method, lineage)
                stages.append({"method": method, "pairs": pairs})
            except issues as exc:
                stages.append({"method": method, "status": "RESTRICTED", "reason": jobs.failure(exc)})
    return stages
