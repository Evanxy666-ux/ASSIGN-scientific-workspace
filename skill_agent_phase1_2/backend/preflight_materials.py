"""Assemble unsigned prospective review material from study-owned registered bytes."""
import base64
import hashlib
import json
from pathlib import Path

from fastapi import HTTPException

from .artifacts import verified_bytes
from .prospective_inputs import SourceUpload, import_source, LiteratureSourcePin, import_literature_uniprot
from .prospective_protocols import ReviewDraft, current_scientific_review, draft_review
from ..scientific.cloud_deployment import DEPLOYMENT
from ..scientific.contracts import canonical_json, digest, file_hash
from ..scientific.d2_binding import frozen_protocol
from ..scientific.msa_provider import validated_cache
from ..scientific.preflight_target import target_options


def _store(conn, rid, role, raw, provenance):
    row = import_source(conn, rid, SourceUpload(role=role, provenance=provenance,
                        content_base64=base64.b64encode(raw).decode("ascii")))
    return {k: row[k] for k in ("artifact_id", "sha256")}


def _deployment_protocol():
    from ..scientific.msa_reference import PROJECT
    path = PROJECT / DEPLOYMENT.source_assets_manifest
    if file_hash(path) != DEPLOYMENT.source_assets_manifest_sha256:
        raise ValueError("D2_DEPLOYMENT_ASSET_PIN_MISMATCH")
    assets = json.loads(path.read_bytes())["assets"]
    weights = {Path(a["path"]).name: a["sha256"] for a in assets
               if Path(a["path"]).name in {"boltz2_conf.ckpt", "boltz2_aff.ckpt"}}
    if len(weights) != 2:
        raise ValueError("D2_MODEL_WEIGHTS_REQUIRED")
    return frozen_protocol(weights).to_dict()


def captured_target(conn, rid, target):
    from .scientific_preflight import _literature_capture
    capture = _literature_capture(conn,rid,target)
    if not capture:
        return None
    return import_literature_uniprot(conn,rid,LiteratureSourcePin(artifact_id=capture["id"],sha256=capture["sha256"]))


def _decision_msa_sources(conn, rid, target, mapping, originals):
    """Only reuse alignments whose recorded preparation belongs to this exact construct mapping."""
    rows=conn.execute("""SELECT a.* FROM artifacts a JOIN runs r ON r.id=a.run_id
        WHERE r.research_id=%s AND a.kind IN ('MSA_CACHE_RECEIPT','MSA_SERVICE_RECEIPT')""",(rid,)).fetchall()
    accepted={role:{} for role in ("msa_raw","msa_processed")}
    artifacts={(r["role"],str(r["id"]),r["sha256"]):r for r in originals if r["role"] in accepted}
    for row in rows:
        receipt=json.loads(verified_bytes(row))
        scope=receipt.get("scope") or receipt.get("entry",{}).get("scope",{})
        if (scope.get("mapping_sha256") != mapping["sha256"] or scope.get("research_id")!=str(rid)
                or scope.get("accession") != target):
            continue
        for role,pin in receipt.get("pins",{}).items():
            if role not in accepted:
                continue
            original=artifacts.get((role,str(pin["artifact_id"]),pin["sha256"]))
            if original:
                accepted[role][pin["sha256"]]=original
    return accepted


def prepare_review_materials(conn, rid, target, selection, *, revision=None):
    """Never issues a signature or reserves compute. Missing sources remain visible."""
    roles = ("uniprot", "structure", "mapping", "msa_raw", "msa_processed", "d2_protocol")
    target_pin = captured_target(conn,rid,target)
    rows = conn.execute("""SELECT a.*, r.parameters->>'role' AS role FROM artifacts a
            JOIN runs r ON r.id=a.run_id WHERE r.research_id=%s AND r.recipe='PROSPECTIVE_INPUT'
            AND a.kind='PROSPECTIVE_SCIENTIFIC_INPUT' ORDER BY a.id""", (rid,)).fetchall()
    by_role = {r: {} for r in roles}
    for row in rows:
        if row["role"] in by_role:
            if row["role"]=="uniprot" and (not target_pin or str(row["id"]) != str(target_pin["artifact_id"])):
                continue
            by_role[row["role"]][row["sha256"]] = row
    from .preflight_structure import current_decision
    decision = current_decision(conn, rid, revision) if revision else None
    if decision:
        if not target_pin or decision["source_bindings"]["uniprot"]["sha256"] != target_pin["sha256"]:
            return {"status":"ACTION_REQUIRED","next_action":"REVIEW_CHANGED_TARGET_SOURCE","missing_roles":["uniprot"],
                    "draft_id":None,"evidence":{"sources":{}},"execution_authorized":False}
        for role, pin in decision["source_bindings"].items():
            if role in by_role:
                matching = [r for r in rows if r["role"] == role and str(r["id"]) == pin["artifact_id"] and r["sha256"] == pin["sha256"]]
                if len(matching) != 1:
                    raise ValueError("STRUCTURAL_DECISION_SOURCE_DRIFT")
                by_role[role] = {pin["sha256"]: matching[0]}
        by_role.update(_decision_msa_sources(conn,rid,target,decision["source_bindings"]["mapping"],rows))
    evidence = {"selected_molecules": sorted(map(str, selection)), "sources": {}}

    def result(action, missing=(), *, status="ACTION_REQUIRED", draft=None):
        return {"status": status, "next_action": action, "missing_roles": list(missing),
                "draft_id": draft, "evidence": evidence, "execution_authorized": False}

    originals = {r: next(iter(group.values())) for r, group in by_role.items() if group}
    pins = {r: {"artifact_id": str(row["id"]), "sha256": row["sha256"]} for r, row in originals.items()}
    evidence["sources"] = pins
    if "uniprot" not in originals:
        return result("AWAIT_PUBLIC_TARGET_CAPTURE", ["uniprot"])
    if len(by_role["uniprot"]) > 1:
        return result("SELECT_CONSISTENT_SOURCE_SET", ["uniprot"])
    uniprot = json.loads(verified_bytes(originals["uniprot"]))
    options = target_options(uniprot, target)
    evidence["target"] = options
    if revision and not decision and not by_role["mapping"]:
        from .preflight_structure import assess_registered_structures
        compared, proposed = assess_registered_structures(conn,rid,revision,options)
        options["coordinate_assessments"] = compared
        if proposed:
            return result("ASSEMBLE_REGISTERED_CONSTRUCT",status="PREPARING")
        if any(r.get("structure") for r in compared):
            return result("REVIEW_STRUCTURE_AND_CONSTRUCT",["mapping"])
    ambiguous = [r for r in roles if len(by_role[r]) > 1]
    if ambiguous:
        for role in ambiguous:
            pins.pop(role, None)
        if set(ambiguous) <= {"structure", "mapping"} and not decision:
            return result("REVIEW_STRUCTURE_AND_CONSTRUCT", ambiguous)
        return result("SELECT_CONSISTENT_SOURCE_SET", ambiguous)
    if "d2_protocol" not in pins:
        try:
            protocol = _deployment_protocol()
        except (OSError,ValueError,KeyError):
            evidence["runtime_configuration"]="FROZEN_D2_DEPLOYMENT_COMPONENTS_REQUIRED"
        else:
            pins["d2_protocol"] = _store(conn, rid, "d2_protocol", canonical_json(protocol).encode(),
                                         "Frozen D2 model protocol; deployment " + DEPLOYMENT.sha256)
    if "mapping" in originals:
        from ..scientific.contracts import ResidueMappingManifest
        from ..scientific.residue_mapping import validate_mapping
        mapping = ResidueMappingManifest(**json.loads(verified_bytes(originals["mapping"])))
        validate_mapping(mapping)
        if (mapping.target != target or mapping.isoform != "canonical" or mapping.unsupported
                or mapping.stage != "PRE_SUBMISSION" or mapping.canonical_sequence_sha256 != options["sequence_sha256"]
                or mapping.evidence_sha256 != pins["uniprot"]["sha256"]):
            return result("REVIEW_CONSTRUCT_MAPPING", ["mapping"])
        seq = "".join(r["aa"] for r in sorted(mapping.rows, key=lambda r: r["construct_position"]))
        if "msa_raw" not in pins and "msa_processed" not in pins:
            cached = validated_cache(rid, target, seq, mapping.construct_sha256, pins["mapping"]["sha256"])
            if cached:
                from .artifacts import register
                from .config import PLATFORM_ROOT
                from .prospective_inputs import source_run, store_bytes
                from ..run_paths import guarded
                entry=cached["entry"]
                source = "Explicit MSA cache entry " + digest(entry)
                data={key:path.read_bytes() for key,path in cached["files"].items()}
                if any(hashlib.sha256(raw).hexdigest()!=entry["files"][key]["sha256"] for key,raw in data.items()):
                    raise ValueError("MSA_CACHE_CHANGED_DURING_ADMISSION")
                for role, fmt in (("msa_raw", "csv"), ("msa_processed", "npz")):
                    pins[role] = _store(conn, rid, role, data[fmt], source)
                run,ex,_=source_run(conn,rid,"msa_cache",digest(entry),source,"UNREVIEWED_INPUT")
                dest=guarded(PLATFORM_ROOT/"prospective_inputs"/str(rid)/str(run))
                dest.mkdir(parents=True,exist_ok=True)
                for name,raw,kind in (("source.a3m",data["a3m"],"MSA_CACHE_ALIGNMENT"),
                                      ("receipt.json",canonical_json({"entry":entry,"binding":cached["binding"],
                                          "pins":{role:pins[role] for role in ("msa_raw","msa_processed")}}).encode(),"MSA_CACHE_RECEIPT")):
                    store_bytes(dest/name,raw)
                    register(conn,run,ex,dest/name,kind)
                evidence["msa_binding"] = cached["binding"]
            elif revision and decision:
                from .preflight_msa import transfer_scope, schedule
                scope = transfer_scope(rid, target, revision, pins["mapping"]["sha256"], seq)
                evidence["msa_transfer_scope"] = scope
                return result(schedule(conn, scope, pins["mapping"]), ["msa_raw", "msa_processed"])
    missing = [r for r in roles if r not in pins]
    if missing:
        action = "REVIEW_STRUCTURE_AND_CONSTRUCT" if "structure" in missing or "mapping" in missing else "PREPARE_EXPLICIT_MSA"
        if missing == ["d2_protocol"]:
            action = "CONFIGURE_VERIFIED_D2_RUNTIME"
        return result(action, missing)
    # Exact pin match prevents a previously signed study or another construct from supplying this review.
    candidates = conn.execute("""SELECT id,policy FROM target_policies WHERE target_accession=%s
            AND policy->>'research_id'=%s AND status='APPROVED'""", (target, str(rid))).fetchall()
    for row in candidates:
        policy = row["policy"]
        if (policy.get("schema_version") != "ProspectiveReviewedPolicy.v1" or policy.get("source_bindings") != pins
                or policy.get("returned_target")):
            continue
        rules = policy.get("candidate_selection_rules")
        if isinstance(rules, dict) and not set(evidence["selected_molecules"]) <= set(rules.get("candidate_ids", [])):
            continue
        current_scientific_review(conn, rid, policy)
        evidence["reviewed_policy_id"] = row["id"]
        return result("PREVIEW_FROZEN_EXECUTION", status="SCIENTIFICALLY_REVIEWED",
                      draft=policy["independent_review"]["draft_id"])
    sites = [f for f in options["features"] if f["type"] == "Binding site" and f["start"] == f["end"]]
    ligands = {f["ligand"] for f in sites if f.get("ligand")}
    if not decision and (len(ligands) != 1 or not all(f.get("ligand") for f in sites) or options["transmembrane"]):
        return result("REVIEW_BINDING_REGION_AND_RECEPTOR_STATE")
    proposal = decision["request"] if decision else {}
    body = ReviewDraft(source_bindings=pins, binding_region=proposal.get("binding_region") or sorted({f["start"] for f in sites}),
                       construct_rationale=proposal.get("rationale") or "Validate the registered canonical construct against the supplied coordinates and UniProt binding annotations.",
                       reference_ligand=proposal.get("reference_ligand") or next(iter(ligands)), candidate_selection_rules="Report qualified predictions separately; no formal comparative ranking.",
                       jaccard_policy="No reference comparison authorized.", comparison_scope="Selected ligands within this target and protocol only.",
                       stop_conditions="Stop on scientific QC failure, unresolved external execution, or insufficient resource authorization.")
    try:
        draft = draft_review(conn, rid, body)
    except HTTPException as exc:
        if exc.status_code not in (409, 422):
            raise
        evidence["validation_result"] = exc.detail
        return result("RESOLVE_SCIENTIFIC_INPUT_QUALIFICATION")
    return result("INDEPENDENT_SCIENTIFIC_REVIEW", status="DRAFT_PREPARED", draft=draft["draft_id"])
