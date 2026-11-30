"""Read-only study projections. All scientific values come from research-owned records."""
from collections import Counter
import json

from fastapi import HTTPException

from . import cpu_molecule_library as library, m2_historical_assets as history
from . import m2_prediction_results as predictions
from .cpu_references import records
from .cpu_research import owned
from .cpu_storage import get_blob
from .research_management import lookup
from ..scientific.selected_pose import bound_iptm, bound_structure_confidence


def fields(row, *names):
    return {name: row.get(name) for name in names}


def identities(entries, roles):
    """Combine exact chemical aliases while keeping unresolved identities separate."""
    historical = {r["id"]: r for r in roles}
    groups = {}
    for entry in entries:
        complete = entry["grade"] in {"A", "C"} and bool(entry.get("full_inchikey") and entry.get("smiles"))
        key = ("EXACT", entry["full_inchikey"], entry["smiles"]) if complete else (
            entry["grade"], entry.get("selection_key") or entry["id"])
        role = historical.get(entry["id"], {})
        name = role.get("label") or entry.get("name")
        meaningful = bool(name and name != entry.get("full_inchikey"))
        item = groups.setdefault(key, {"id": entry["id"], "aliases": [], "roles": [], "name": None,
                                      "full_inchikey": entry.get("full_inchikey"), "grade": entry["grade"],
                                      "eligible": False})
        if meaningful and (not item["name"] or role):
            item["name"] = name
            item["id"] = entry["id"]
        item["aliases"].append(entry["id"])
        item["eligible"] |= entry["grade"] in {"A", "C"} and bool(entry.get("full_inchikey"))
        label = role.get("role") or entry["role"]
        if label not in item["roles"]:
            item["roles"].append(label)
    return list(groups.values())


def run_card(row):
    row = predictions.qualified_read(row)
    raw = row["affinity"].get("raw") or {}
    confidence = bound_structure_confidence(row)
    execution = row.get("execution_evidence") or {}
    linked = row.get("registered_specification") or {}
    options = execution.get("command_scientific_options") or {}
    poses = [fields(p, "pose_id", "sample_index", "layer", "coordinates_sha256", "affinity_association")
             for p in row.get("poses", []) if p.get("pose_id")]
    return dict(fields(row, "id", "molecule_id", "construct_id", "full_inchikey", "ligand_name", "role",
                       "sequence_sha256", "comparison_protocol", "seed", "selected_index", "pose_id",
                       "adapter", "confidence_scope", "unit_qualification", "requested_seed", "executed_seed",
                       "verified_result_seed", "version_evidence", "model_version", "provenance"),
                poses=poses, structure_confidence=confidence.get("confidence_score"),
                ligand_iptm=confidence.get("ligand_iptm"), attempt_id=execution.get("attempt_id"),
                external_run_id=execution.get("run_id"), specification_sha256=linked.get("specification_sha256"),
                input_package_sha256=linked.get("package_sha256"), artifact_hashes=row.get("artifacts") or {},
                structure_potentials=("--use_potentials" in options
                                      if options and execution.get("status") == "INDEPENDENTLY_REVIEWED" else None),
                execution_source=(row.get("execution_evidence") or {}).get("status"),
                execution_receipt_sha256=(row.get("execution_evidence") or {}).get("receipt_sha256"),
                concentration=row["affinity"].get("ic50_like_nm"), raw_value=raw.get("affinity_pred_value"),
                probability=raw.get("affinity_probability_binary"), iptm=bound_iptm(row),
                comparison=(row.get("qualifications") or {}).get("comparison"))


def overview_summaries(runs):
    """Keep protocol-unreviewed results visible without pooling distinct seeds."""
    groups = {}
    for row in runs:
        qualified = (row.get("qualifications") or {}).get("comparison") in {
            "DIRECTLY_COMPARABLE", "COMPARABLE_WITH_LIMITATIONS"}
        partition = None if qualified else ("REVIEW_REQUIRED", row.get("seed"))
        key = (row.get("full_inchikey"), row.get("sequence_sha256"), row["comparison_protocol"], partition)
        groups.setdefault(key, []).append(row)
    return [dict(predictions.summarizes(rows)[0], run_ids=[r["id"] for r in rows]) for rows in groups.values()]


def overview(c, rid):
    lookup(c, rid)
    roles = records(c, rid, history.ROLE)
    aliases = [dict(r, id=r["molecule_id"]) for r in roles]
    molecules = identities(library.catalog(c, rid).values(), aliases)
    predictions_view = predictions.project(c, rid)
    runs = predictions_view["runs"]
    counts_by_kind = {r["kind"]: r["n"] for r in c.execute(
        "SELECT kind, count(*) AS n FROM input_batches WHERE research_id=%s GROUP BY kind", (rid,))}
    snapshots = records(c, rid, "M2_OUTPUT_SNAPSHOT")
    reports = {}
    for kind in ("CPU_REPORT", "CPU_DISCOVERY_REPORT", "M2_OUTPUT_SNAPSHOT"):
        docs = snapshots if kind == "M2_OUTPUT_SNAPSHOT" else records(c, rid, kind)
        reports[kind] = len({r.get("snapshot_sha256") or r.get("snapshot_id") or r["id"] for r in docs})
    analyses = Counter(r["method"] for r in records(c, rid, "M2_CONTACT_RESULT"))
    constructs = records(c, rid, history.CONSTRUCT)
    seeds = sorted({s for row in predictions_view["summaries"] for s in row.get("seeds", [])})
    counts = {"molecules": len(molecules), "eligible": sum(m["eligible"] for m in molecules),
              "historical_roles": len(roles), "historical_imports": counts_by_kind.get(history.IMPORT, 0),
              "properties": counts_by_kind.get(history.PROPERTY, 0), "lineage": counts_by_kind.get(history.EDGE, 0),
              "constructs": len(constructs), "runs": len(runs),
              "poses": len({p["pose_id"] for r in runs for p in r.get("poses", []) if p.get("pose_id")}),
              "selected_poses": len({r["pose_id"] for r in runs if r.get("pose_id")}),
              "frames": counts_by_kind.get("M2_ALIGNMENT_FRAME", 0), "analyses": sum(analyses.values()),
              "distances": analyses["HEAVY_ATOM_DISTANCE"], "historical_plip": analyses["PLIP_CHEMICAL"],
              "new_plip": analyses["NEW_PLIP"], "pairs": counts_by_kind.get("M2_CONTACT_PAIR", 0),
              "groups": counts_by_kind.get("M2_CONTACT_GROUP", 0), "reports": sum(reports.values()),
              "legacy_analyses": counts_by_kind.get("CPU_POSE_METHOD_RESULT", 0) + counts_by_kind.get("CPU_CONTACTS", 0),
              "legacy_pairs": counts_by_kind.get("CPU_METHOD_COMPARISON", 0) + counts_by_kind.get("CPU_CONTACT_COMPARE", 0),
              "sources": counts_by_kind.get("CPU_SOURCE", 0), "screenings": counts_by_kind.get("CPU_SCREEN", 0),
              "selections": counts_by_kind.get("CPU_SELECTION", 0), "report_sources": reports,
              "m2_report_files": sum(len(formats) for s in snapshots for langs in s["reports"].values()
                                     for formats in langs.values()),
              "m2_figures": sum(s["figure_count"] for s in snapshots)}
    return {"research_id": str(rid), "counts": counts, "seeds": seeds, "molecules": molecules,
            "constructs": [dict(fields(v, "id", "accession", "type", "sequence_sha256"),
                                length=len(v.get("sequence") or "")) for v in constructs],
            "summaries": overview_summaries(runs), "runs": [run_card(r) for r in runs]}


def optimization(c, rid, snapshot_id=None):
    lookup(c, rid)
    snapshots = records(c, rid, "M2_OUTPUT_SNAPSHOT")
    selected = owned(c, rid, snapshot_id, "M2_OUTPUT_SNAPSHOT") if snapshot_id else next(iter(snapshots), None)
    if selected:
        data = json.loads(get_blob(selected["snapshot_sha256"]))
        if str(data.get("research_id")) != str(rid):
            raise HTTPException(409, "SNAPSHOT_RESEARCH_MISMATCH")
    else:
        assets = history.project(c, rid)
        runs = predictions.project(c, rid)
        data = dict(assets, **runs, alignments=records(c, rid, "M2_ALIGNMENT_FRAME"),
                    pairs=records(c, rid, "M2_CONTACT_PAIR"))
    edges = data["lineage"]
    ids = {x[k] for x in edges for k in ("parent_id", "child_id")}
    roles = {r["id"]: r for r in data["molecules"] if r["id"] in ids}
    frozen_chemistry = {r["id"]: r for r in records(c, rid, library.LIBRARY) if r["id"] in ids}
    profiles = []
    for mid, role in roles.items():
        registered = frozen_chemistry.get(mid)
        value = library.unpack(registered) if registered else {}
        verified = (value.get("identity") or {}).get("full_inchikey") == role["full_inchikey"]
        profiles.append(dict(fields(role, "id", "label", "role", "full_inchikey"),
                             svg=value.get("svg") if verified else None,
                             descriptors=value.get("descriptors") if verified else None,
                             artifact_hash=registered["artifact_hash"] if registered and verified else None))
    runs = [run_card(r) for r in data["runs"] if r.get("molecule_id") in ids]
    poses = {r["pose_id"]: r["molecule_id"] for r in runs if r.get("pose_id")}
    edge_ids = {(e["parent_id"], e["child_id"]) for e in edges}
    pairs = []
    for row in data["pairs"]:
        two = (poses.get(row["left_pose"]), poses.get(row["right_pose"]))
        if two not in edge_ids and two[::-1] not in edge_ids:
            continue
        result = json.loads(get_blob(row["artifact_hash"]))
        if result.get("scope_kind") != "PAIRWISE":
            continue
        pairs.append(dict(fields(row, "id", "method", "threshold", "left_pose", "right_pose", "artifact_hash"),
                          jaccard=result.get("jaccard"), parent_change=result.get("parent_change")))
    return {"research_id": str(rid), "snapshot_id": selected["id"] if selected else None,
            "snapshots": [fields(s, "id", "snapshot_sha256") for s in snapshots],
            "molecules": profiles, "edges": edges, "runs": runs, "summaries": data["summaries"],
            "evidence": [r for r in data["evidence"] if r.get("molecule_id") in ids
                         and r.get("status") == "HISTORICAL_SOURCE_VERIFIED"],
            "frames": [fields(f, "id", "mode", "spatial_metrics", "metrics_sha256", "coordinates")
                       for f in data["alignments"]], "pairs": pairs}
