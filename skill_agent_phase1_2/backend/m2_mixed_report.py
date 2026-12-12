"""Verify the saved evidence for one native/experimental, two-frame report."""
import json

from fastapi import HTTPException

from . import cpu_contact_analyses as legacy
from . import m22_native_analysis as native, m2_prediction_results as predictions
from .cpu_references import records
from .cpu_storage import get_blob
from ..scientific.geometry_contacts import THRESHOLDS

VERSION = "assign.m2.2.mixed-outputs.v2"


def require(value, code):
    if not value:
        raise HTTPException(422, code)


def verify_frames(frames, requested, reference, run):
    native_ids = [p["pose_id"] for p in run["poses"] if p.get("pose_id")]
    require(len(native_ids) == 1, "ONE_REGISTERED_NATIVE_POSE_REQUIRED")
    moving = native_ids[0]
    anchor = reference["pose_id"]
    pair = {moving, anchor}
    require(len(requested) == len(set(requested)) == 2 and
            {f["id"] for f in frames} == set(requested) and
            {f["mode"] for f in frames} == {"GLOBAL", "POCKET"}, "GLOBAL_AND_POCKET_FRAMES_REQUIRED")
    pose = next(p for p in run["poses"] if p.get("pose_id") == moving)
    for frame in frames:
        pocket = frame["mode"] == "POCKET"
        require(frame["status"] == "COMPLETED" and frame["anchor_id"] == anchor and
                set(frame["coordinates"]) == set(frame["inputs"]) == pair and
                frame["common_framespace_status"] == "GEOMETRICALLY_SUPPORTED_REVIEW_COVERAGE" and
                frame["inputs"][moving]["source_sha256"] == pose["coordinates_sha256"] and
                frame["inputs"][anchor]["source_sha256"] == reference["source_sha256"] and
                frame["region_source"] == (anchor if pocket else None) and
                frame["pocket_region_angstrom"] == (6.0 if pocket else None), "MIXED_REPORT_FRAME_SCOPE_MISMATCH")
        doc = json.loads(get_blob(frame["metrics_sha256"]))
        require(all(doc.get(key) == frame[key] for key in ("mode", "anchor_id", "inputs", "coordinates",
                    "region_source", "pocket_region_angstrom", "mapping_evidence", "research_id")) and
                set(doc["members"]) == pair, "MIXED_REPORT_FRAME_ARTIFACT_MISMATCH")
        for pid in pair:
            fit = doc["members"][pid]
            require(fit["fit_count"] == len(fit["fitted_sites"]) >= 3 and
                    all(fit.get(k) == v for k, v in frame["fit_summary"][pid].items()) and
                    len(fit["rotation"]) == len(fit["translation"]) == 3, "MIXED_REPORT_FRAME_FIT_MISMATCH")
            get_blob(frame["coordinates"][pid])


def select_figures(frames, captures):
    selected = {}
    for frame in frames:
        view = "whole" if frame["mode"] == "GLOBAL" else "pocket"
        matches = [f for f in captures if f["frame_id"] == frame["id"] and f["view"] == view and
                   f.get("metrics_sha256") == frame["metrics_sha256"]]
        require(matches, "FRAME_BOUND_MOLSTAR_FIGURES_REQUIRED")
        selected[view] = matches[0]
        get_blob(matches[0]["png_sha256"])
    return selected


def verify_distance(doc, row, result, ref, rid):
    sources = {result["pose_id"]:(result["id"],result["artifact_hash"]), ref["pose_id"]:(ref["id"],ref["result_sha256"])}
    sides = [doc["left"], doc["right"]]
    require(doc["scope_kind"] == "PAIRWISE" and doc["research_id"] == str(rid) and
            doc["method"] == row["method"] == "HEAVY_ATOM_DISTANCE" and doc["threshold"] == row["threshold"] and
            [s["pose_id"] for s in sides] == [row["left_pose"],row["right_pose"]] and
            set(s["pose_id"] for s in sides) == set(sources) and len(doc["input_hashes"]) == 2 and
            all(sources[s["pose_id"]] == (s["analysis_id"], h) for s,h in zip(sides,doc["input_hashes"])),
            "MIXED_REPORT_DISTANCE_SOURCES_CHANGED")


def native_sources(c, rid, run):
    pid = run["pose_id"]
    pose = predictions.pose(c,rid,pid)
    sample = run["poses"][0]
    proof = pose.get("native_chemistry") or {}
    art = pose["artifacts"]
    require(pose["id"] == sample["pose_id"] == pid and pose["research_id"] == str(rid) and
            pose["source_type"] == "M2_STANDARD_BOLTZ" and pose["molecule_id"] == run["molecule_id"] and
            pose["construct_id"] == run["construct_id"] and pose["seed"] == run["seed"] and
            proof.get("status") == "REVIEWED_INPUT_GRAPH_AND_POSE_BINDING" and
            proof == sample.get("native_chemistry") and proof["full_inchikey"] == run["full_inchikey"] and
            sample["coordinates_sha256"] == art["coordinates"] == proof["coordinates_sha256"] and
            proof["sample_index"] == sample["sample_index"] and
            run["artifacts"]["runtime_receipt"] == art["runtime_receipt"] == proof["runtime_receipt_sha256"] and
            run["artifacts"]["input_yaml"] == art["input_yaml"] == proof["input_yaml_sha256"] and
            all(art.get(slot) and art[slot] == proof.get(field) for slot,field in (
                ("ligand","posed_sdf_sha256"),("ligand_graph","graph_sha256"),("ligand_capture","capture_sha256"),
                ("ligand_atom_map","map_sha256"))), "NATIVE_POSE_REPORT_PROVENANCE_CHANGED")
    for h in set(art.values()):
        get_blob(h)
    return {"pose_id":pid, "run_id":run["id"], "label":pose["label"], "artifacts":dict(art),
            "layer":pose["layer"], "chemistry":proof, "ligand_instance":pose["ligand_instance"]}


# Only completed, method-specific scientific input checks can establish ineligibility.
INPUT_QUALIFICATION_LIMITS = frozenset({
    "POSED_SDF_REQUIRED", "PLIP_AMBIGUOUS_CANONICAL_MAPPING", "PLIP_COORDINATE_MAPPING_AMBIGUOUS",
    "PLIP_DISCONTIGUOUS_RECEPTOR", "PLIP_INCOMPLETE_BACKBONE", "PLIP_INCOMPLETE_OR_NONSTANDARD_RESIDUE",
    "PLIP_RECEPTOR_CHAIN_AMBIGUOUS", "PLIP_RESIDUE_ID_AMBIGUOUS", "PLIP_LIGAND_INSTANCE_UNSUPPORTED",
    "PLIP_LIGAND_STEREO_OR_IDENTITY", "PLIP_POSE_STEREOCHEMISTRY_MISMATCH", "PLIP_MODIFIED_POLYMER_UNSUPPORTED",
    "PLIP_BOUND_COFACTOR_OR_COVALENT_LIGAND_UNSUPPORTED", "PLIP_INTERRESIDUE_LIGAND_BOND_UNSUPPORTED",
})


def plip_status(c, rid, run, reference, results):
    pid = run["pose_id"]
    experimental = [r for r in legacy.records(c, rid, legacy.REVIEW, "pose_id", reference["pose_id"])
                    if r["method"] == "PLIP_CHEMICAL"]
    require(experimental, "EXPERIMENTAL_PLIP_REVIEW_REQUIRED")
    review = experimental[-1]
    checked = legacy.qualify(c, get_blob(review["manifest_sha256"]), review["manifest_sha256"], check_only=True)
    require(all(review.get(k) == v for k, v in checked.items()), "EXPERIMENTAL_PLIP_REVIEW_CHANGED")
    native_rows = [r for r in results if r.get("method") == "NEW_PLIP" and r.get("pose_id") == pid]
    if native_rows:
        require(len(native_rows) == 1, "AMBIGUOUS_NATIVE_PLIP_RESULT")
        row = native_rows[0]
        result = json.loads(get_blob(row["artifact_hash"]))
        require(result.get("status") == "COMPUTED" and result.get("pose_id") == pid and
                result.get("research_id") == str(rid) and isinstance(result.get("contacts"), list),
                "NATIVE_PLIP_RESULT_SCOPE_CHANGED")
        get_blob(result["xml_sha256"])
        status = {"state":"COMPUTED_POSITIVE" if result["contacts"] else "COMPUTED_ZERO",
                  "contacts":len(result["contacts"]), "result_sha256":row["artifact_hash"], "xml_sha256":result["xml_sha256"]}
    else:
        jobs = {j["id"] for j in records(c, rid, native.KIND) if j["run_ids"] == [run["id"]] and
                j["pose_ids"] == [pid] and "PLIP_CHEMICAL" in j["methods"]}
        receipts = [(r, stage) for r in records(c, rid, "M2_ANALYSIS_RECEIPT") if r.get("job_id") in jobs
                    for stage in r.get("stages", []) if stage.get("method") in {"PLIP_CHEMICAL","NEW_PLIP"}
                    and (stage.get("pose") == pid or any(p.get("pose") == pid for p in stage.get("input_reviews", [])))]
        require(receipts, "NATIVE_PLIP_TERMINAL_EVIDENCE_REQUIRED")
        receipt, stage = receipts[0]
        require(stage.get("status") == "RESTRICTED" and stage.get("reason"), "NATIVE_PLIP_STATUS_UNRESOLVED")
        assessments = [v for v in stage.get("input_reviews", []) if v.get("pose") == pid]
        if stage.get("started") is False:
            require(assessments and all(v.get("started") is False and v.get("reason") in INPUT_QUALIFICATION_LIMITS
                    for v in assessments), "NATIVE_PLIP_ENGINEERING_RECONCILIATION_REQUIRED")
            status = {"state":"QUALIFICATION_UNMET", "reason":", ".join(sorted({v["reason"] for v in assessments}))}
        else:
            reason = stage["reason"]
            require(stage.get("started") is True and not any(v in reason for v in
                    ("WITHOUT", "UNAVAILABLE", "TIMEOUT", "TIMED_OUT", "UNKNOWN", "RECONCIL")),
                    "NATIVE_PLIP_ENGINEERING_RECONCILIATION_REQUIRED")
            failures = [r for r in records(c, rid, "M2_PLIP_ATTEMPT_FAILURE")
                        if r.get("pose_id") == pid and r.get("job_id") == receipt["job_id"]
                        and r.get("started") is True and r.get("reason") == reason]
            require(len(failures) == 1, "NATIVE_PLIP_TERMINAL_FAILURE_EVIDENCE_REQUIRED")
            status = {"state":"FAILED", "reason":reason, "failure_id":failures[0]["id"]}
        status.update(receipt_id=receipt["id"], reviews=assessments)
    return {"native":status, "experimental":{k:review[k] for k in ("status","reason","manifest_sha256")},
            "paired_jaccard":None}


def verify_results(c, rid, snap, reference):
    run, = snap["runs"]
    pid, anchor = run["pose_id"], reference["pose_id"]
    require(pid and len(run["poses"]) == 1, "ONE_REGISTERED_NATIVE_POSE_REQUIRED")
    distance = [r for r in snap["results"] if r["pose_id"] == pid and r["method"] == "HEAVY_ATOM_DISTANCE"]
    require(len(distance) == 1, "UNIQUE_NATIVE_DISTANCE_REQUIRED")
    result = distance[0]
    get_blob(result["artifact_hash"])
    pair_rows = snap["pairs"]
    require(len(pair_rows) == len(THRESHOLDS) and {p["threshold"] for p in pair_rows} == set(THRESHOLDS) and
            all(p["method"] == "HEAVY_ATOM_DISTANCE" and {p["left_pose"], p["right_pose"]} == {pid, anchor}
                for p in pair_rows), "FOUR_SAVED_DISTANCE_THRESHOLDS_REQUIRED")
    ref = native.experimental_result(c, rid, anchor, "HEAVY_ATOM_DISTANCE")
    for p in pair_rows:
        verify_distance(json.loads(get_blob(p["artifact_hash"])), p, result, ref, rid)
    for h in set(run["artifacts"].values()) | {reference["source_sha256"], reference["ligand_sha256"]}:
        if h:
            get_blob(h)
    snap["native_pose_sources"] = [native_sources(c, rid, run)]
    snap["plip_status"] = plip_status(c, rid, run, reference, snap["results"])
