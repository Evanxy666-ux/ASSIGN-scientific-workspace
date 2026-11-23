"""Evidence-led construct qualification. Length never creates a new window."""
import csv
import json
from pathlib import Path
from .contracts import ConstructPlan, ScientificError, digest, file_hash, sequence_hash


def load_policy(path=None):
    if path is None:
        raise ValueError("Operator-supplied policy required")
    path = Path(path)
    return json.loads(path.read_text(encoding="utf-8"))


def plan_construct(annotation, segments=None, classification="A", purpose="MAIN_COMPARISON", evidence=(), approved=False, rationale="", policy=None):
    policy = policy or load_policy()
    segments = tuple(tuple(s) for s in (segments if segments is not None else policy["formal_construct"]["segments"]))
    if classification not in {"A", "B", "C"} or not segments:
        raise ScientificError("INPUT_SCHEMA_ERROR", "Construct classification and segments are required")
    occupied = []
    for segment in segments:
        if len(segment) != 2 or any(type(i) is not int for i in segment):
            raise ScientificError("INPUT_SCHEMA_ERROR", "Segments must be 1-based inclusive integer pairs")
        start, end = segment
        if not 1 <= start <= end <= len(annotation.sequence):
            raise ScientificError("RESIDUE_MAPPING_FAILURE", "Construct segment outside canonical sequence", segment=segment)
        occupied.extend(range(start, end + 1))
    if len(set(occupied)) != len(occupied) or occupied != sorted(occupied):
        raise ScientificError("RESIDUE_MAPPING_FAILURE", "Overlapping or reordered construct segments")
    issues = []
    def issue(code, message):
        issues.append({"failure_class": code, "message": message})
    if annotation.accession != policy["accession"] or annotation.isoform != policy["isoform"]:
        issue("CONSTRUCT_UNSUPPORTED", "No matching target/isoform policy")
    if len(annotation.sequence) != policy["canonical_length"] or annotation.sequence_version != policy["sequence_version"] or sequence_hash(annotation.sequence) != policy["canonical_sequence_sha256"] or annotation.sequence_sha256 != sequence_hash(annotation.sequence):
        issue("PROTOCOL_MISMATCH", "Canonical sequence authority differs from policy")
    if annotation.conflicts:
        issue("CONSTRUCT_UNSUPPORTED", "Unresolved domain annotation conflicts")
    if len(segments) != 1:
        issue("CONSTRUCT_UNSUPPORTED", "Noncontiguous construct represented but not qualified for this pipeline")
    seq = "".join(annotation.sequence[s-1:e] for s, e in segments)
    is_registered = segments == tuple(tuple(s) for s in policy["formal_construct"]["segments"])
    source_evidence = tuple(evidence)
    if classification == "A":
        feature_match = any(segments == ((d["start"], d["end"]),) for d in annotation.domains)
        if not feature_match or not is_registered:
            issue("CONSTRUCT_UNSUPPORTED", "Class A requires the policy-approved complete target domain")
        if is_registered and sequence_hash(seq) != policy["formal_construct"]["sequence_sha256"]:
            issue("RESIDUE_MAPPING_FAILURE", "Registered construct sequence hash mismatch")
        if feature_match and is_registered:
            source_evidence += ({"source": annotation.source_path, "sha256": annotation.source_sha256, "kind": "UNIPROT_DOMAIN"},)
        rationale = rationale or "Registered complete pseudokinase domain preserving seven project comparison anchors"
    if classification == "B" and (not rationale or not any(e.get("sha256") and e.get("justification") for e in source_evidence)):
        issue("CONSTRUCT_UNSUPPORTED", "Extended domain needs cited boundary/context justification")
    if classification == "C":
        if purpose == "MAIN_COMPARISON":
            issue("CONSTRUCT_UNSUPPORTED", "Short-window exploration cannot enter a formal main comparison")
        if not rationale:
            issue("CONSTRUCT_UNSUPPORTED", "Exploratory construct requires an explicit research question")
    covered, missing = [], []
    for anchor in policy["anchors"]:
        pos = anchor["canonical"]
        if annotation.sequence[pos-1] != anchor["aa"]:
            issue("RESIDUE_MAPPING_FAILURE", f"Wrong canonical amino acid at {pos}")
        (covered if pos in occupied else missing).append(pos)
    if missing and purpose == "MAIN_COMPARISON":
        issue("POCKET_NOT_COVERED", "Required project comparison anchors are outside construct")
    if not approved:
        issue("CONSTRUCT_UNSUPPORTED", "Construct plan approval not recorded")
    status = "HOLD" if issues else ("EXPLORATORY_ONLY" if classification == "C" else "ELIGIBLE")
    return ConstructPlan(annotation.accession, annotation.isoform, annotation.sequence_sha256, segments, seq, sequence_hash(seq), classification,
                         purpose, rationale, source_evidence, approved, status, tuple(issues),
                         {"covered": covered, "missing": missing, "count": len(covered), "total": len(policy["anchors"]), "scope": policy["anchor_scope"], "pocket_status": "UNKNOWN"}, digest(policy))


def audit_construct_registry(annotation, csv_path):
    rows = []
    with Path(csv_path).open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            start, end, length = (int(row[k]) for k in ("canonical_start", "canonical_end", "length_aa"))
            seq = annotation.sequence[start-1:end]
            valid = 1 <= start <= end <= len(annotation.sequence) and row["sequence"] == seq and length == len(seq) and row["sequence_sha256"] == sequence_hash(seq)
            rows.append({"construct_id": row["construct_id"], "segments": [[start, end]], "length": length, "sequence_sha256": sequence_hash(seq), "status": "PASS" if valid else "FAIL", "role": "HISTORICAL_REGRESSION_ONLY", "original_class": row["construct_class"]})
    return {"status": "PASS" if rows and all(r["status"] == "PASS" for r in rows) else "FAIL", "count": len(rows), "source_sha256": file_hash(csv_path), "rows": rows, "new_qualification": False}
