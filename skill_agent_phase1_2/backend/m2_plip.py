"""Execute one fully qualified selected pose after a durable, environment-budgeted claim."""
import json
import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID

from fastapi import HTTPException

from . import m2_historical_assets as history, m2_prediction_results as predictions
from . import m3_processed_plip as processed
from .config import PLATFORM_ROOT
from .cpu_research import owned, ticket
from .cpu_storage import get_blob, put_blob
from ..scientific import geometry_contacts as geometry, m1_plip, m2_plip_qualification as strict
from ..scientific.contracts import digest
from ..scientific import m2_plip_structure_stage as stage

METHOD = "NEW_PLIP"
VERSION = "assign.m2.strict-plip.v1"
FAILED = "M2_PLIP_ATTEMPT_FAILURE"


def reason(error):
    code = error.detail if isinstance(error, HTTPException) else str(error)
    return code if isinstance(code,str) and re.fullmatch(r"[A-Z][A-Z0-9_]{2,99}",code) else "M2_PLIP_INPUT_OR_RUNTIME_FAILED"


def operation_key(rid, pose, structure_level=None):
    return digest([VERSION, str(rid), pose["id"], pose["prediction_signature"], pose["artifacts"],
                   pose["identity_hash"], pose["sequence_sha256"], pose["mapping"], METHOD,
                   *([stage.VERSION, structure_level] if structure_level else [])])


def verify_output(pose, local_map, preflight, directory, raw):
    ev = json.loads((directory/"plip-evidence.json").read_bytes())
    xml = (directory/"report.xml").read_bytes()
    strict.require(ev["status"]=="PASS" and ev["provenance"]=="REAL_COMPUTED" and ev["scope"]==m1_plip.SCOPE and
                   ev["method_version"]==m1_plip.METHOD and ev["request_sha256"]==preflight["request_sha256"]==strict.sha(raw)
                   and ev["input_sha256"]["structure"]==pose["artifacts"]["coordinates" if pose.get("source_type") == "M2_STANDARD_BOLTZ" else "structure"]
                   and ev["input_sha256"]["ligand_sdf"]==pose["artifacts"]["ligand"]
                   and ev["tool_sha256"]["interpreter"]==preflight["interpreter"]
                   and ev["tool_sha256"]["entrypoint"]==preflight["worker"] and
                   ev["xml_sha256"]==strict.sha(xml),"M2_PLIP_EXECUTION_BINDING_FAILED")
    if pose.get("source_type") == "M2_STANDARD_BOLTZ":
        graph = preflight["graph_read"]
        strict.require(graph["graph_binding_worker_sha256"] == ev["tool_sha256"]["graph_binding_worker"]
                       and graph["analyzed_pdb_sha256"] == ev["input_sha256"]["analyzed_pdb"]
                       and graph["sdf_sha256"] == ev["input_sha256"]["ligand_sdf"]
                       and graph["heavy_atom_count"] == len(ev["atom_mapping"])
                       and all(ev["graph_read"].get(k) == graph[k] for k in ("graph_sha256", "mapping_sha256")),
                       "M2_PLIP_GRAPH_READ_EXECUTION_MISMATCH")
    mapping = []
    for src in ev["residue_mapping"]:
        registered = local_map.get(src["canonical_position"])
        strict.require(registered and all(src[k]==registered[k] for k in ("chain","auth_seq_id","insertion_code","aa")),
                       "PLIP_CANONICAL_MAPPING_DRIFT")
        mapping.append({**src,"canonical_position":registered["canonical_position"]})
    cov = {m["canonical_position"] for m in mapping}
    strict.require(sorted(cov)==pose["coverage"] and len(mapping)==len(cov),"PLIP_CANONICAL_MAPPING_DRIFT")
    contacts=m1_plip.parse_xml(xml,mapping)["contacts"]
    pos = {c["canonical_position"] for c in contacts}
    rows = [{**m,"observed":m["canonical_position"] in cov,
             "states":{"plip":geometry.POS if m["canonical_position"] in pos else
                       geometry.NEG if m["canonical_position"] in cov else geometry.UNKNOWN}}
            for m in pose["mapping"]]
    artifacts={name:put_blob((directory/name).read_bytes()) for name in
               ("input.json","bound.pdb","report.xml","plip-evidence.json")}
    linkage={k:pose.get(k) for k in ("source_run_id","parent_run_id","source_selected_pose_id","affinity_association","technical_validation")}
    if pose.get("processed_pose_proof_sha256"):
        linkage["processed_pose_proof_sha256"] = pose["processed_pose_proof_sha256"]
    return {**linkage,"status":"COMPUTED","provenance":"REAL_COMPUTED","method":METHOD,"method_version":m1_plip.METHOD,
            "research_id":pose["research_id"],"pose_id":pose["id"],"molecule_id":pose["molecule_id"],
            "pose_label":pose["label"],"ligand_instance":pose["ligand_instance"],"full_inchikey":pose["ligand_inchikey"],
            "input_hashes":pose["artifacts"],"seed":pose["seed"],"layer":pose["layer"],"thresholds":[],
            "contacts":contacts,"rows":rows,"xml_sha256":ev["xml_sha256"],"artifacts":artifacts,
            "tool_versions":ev["tool_versions"],"tool_sha256":ev["tool_sha256"],"preflight":preflight}


def run_one(db, rid, job, poses):
    from . import m2_analysis_jobs as jobs
    base = {"method":METHOD,"status":"RESTRICTED","execution_verified":False}
    with db.transaction() as c:
        job_kind = jobs.native.KIND if job.get("workflow_version") == jobs.native.VERSION else jobs.JOB
        registered_job = owned(c, rid, UUID(str(job["id"])), job_kind)
        native = registered_job.get("workflow_version") == jobs.native.VERSION
        actual = [str(p["id"]) for p in poses]
        if native:
            strict.require(len(actual) == 1 and set(actual) <= set(registered_job["pose_ids"])
                           and jobs.science.PLIP in registered_job["methods"], "PLIP_JOB_SCOPE_MISMATCH")
        else:
            strict.require(sorted(actual)==sorted(registered_job["pose_ids"]),"PLIP_JOB_SCOPE_MISMATCH")
        inputs = [predictions.pose(c,rid,p) for p in actual]
        strict.require(all(p["research_id"]==str(rid) and (native or p.get("seed")==registered_job["seed"]) for p in inputs),
                       "PLIP_JOB_SCOPE_MISMATCH")
        identities = {m["id"]:m for m in history.project(c,rid)["molecules"]}
        registered_runs = [owned(c,rid,UUID(str(i)),predictions.RUN) for i in registered_job.get("run_ids",[])]
        runs = {p["pose_id"]: r for r in registered_runs for p in r["poses"] if p.get("pose_id")}
        ordered=sorted(inputs,key=lambda p:(p.get("role")!="PREDICTED_REFERENCE",len(p.get("mapping",[])),str(p.get("molecule_id")),p["id"]))

    assessments = []
    candidates=[(p,False) for p in ordered]
    candidates.extend((p, True) for p in ordered if p["id"] in runs and
                      any(k in p["artifacts"] for k in ("stage_transfer_receipt", "stage_recovery_receipt")))
    for original,structure_stage in candidates:
        pose=original
        parent_run=runs.get(original["id"],{}).get("id")
        pose={**pose,"source_run_id":parent_run,"parent_run_id":parent_run}
        level=stage.LAYER if structure_stage else pose["layer"]
        key=operation_key(rid, pose, level if structure_stage else None)
        source = registered_job.get("processed_plip_sources", {}).get(pose["id"]) if native else None
        with db.transaction() as c:
            if source:
                strict.require(processed.admitted(c, rid, runs[pose["id"]], pose) == source, "M3_PLIP_JOB_SOURCE_CHANGED")
                key = digest([key, source])
            hit=jobs.cached(c,rid,jobs.RESULT,key)
            if hit:
                doc=json.loads(get_blob(hit["artifact_hash"]))
                if source:
                    processed.verify_result(original, source, doc)
                strict.require((doc.get("layer")==level and doc.get("source_selected_pose_id")==pose["id"] if structure_stage else doc["pose_id"]==pose["id"]) and strict.sha(get_blob(doc["xml_sha256"]))==doc["xml_sha256"],
                               "PLIP_CACHE_BINDING_FAILED")
                return {**base,"status":"CACHE_HIT","execution_verified":True,"pose":doc["pose_id"],"pose_id":doc["pose_id"],"source_run_id":parent_run,"parent_run_id":parent_run,
                        "source_selected_pose_id":pose["id"] if structure_stage else None,"layer":level,"affinity_association":doc.get("affinity_association"),"result":hit["id"],
                        "xml_sha256":doc["xml_sha256"],"input_reviews":assessments}
            prior=jobs.cached(c,rid,jobs.START,key)
            if prior:
                end=jobs.cached(c,rid,FAILED,key)
                return {**base,"reason":end["reason"] if end else "START_WITHOUT_QUALIFIED_RESULT",
                        "pose":pose["id"],"started":True,"input_reviews":assessments}
            if jobs.cancelled(c,rid,job):
                return {**base,"status":"CANCELLED","reason":"CANCELLED","started":False}
        started=False
        try:
            molecule=identities.get(pose["molecule_id"],{})
            strict.resource_preflight(PLATFORM_ROOT)
            derived_sdf=None
            if structure_stage:
                pose,payload,positions,derived_sdf=stage.from_selected(pose,molecule,get_blob)
                pose.update(source_run_id=parent_run,parent_run_id=parent_run)
            else:
                if native:
                    from .cpu_molecule_library import catalog
                    with db.transaction() as conn:
                        item = catalog(conn, rid).get(pose["molecule_id"], {})
                    molecule = {**item, "canonical_isomeric_smiles": item.get("smiles")}
                    if source:
                        pose = processed.effective_pose(runs[pose["id"]], pose, molecule, source)
                    strict.require(pose.get("qualifications", {}).get("plip") == "REQUIRES_STRICT_REVIEW",
                                   "POSED_SDF_REQUIRED")
                coords = pose["artifacts"]["coordinates" if native else "structure"]
                payload,positions=strict.prepare(pose,molecule,get_blob(coords),get_blob(pose["artifacts"]["ligand"]))
            raw=json.dumps(payload,ensure_ascii=False).encode()
            strict.require(len(raw)<=5_000_000,"PLIP_INPUT_TOO_LARGE")
            with TemporaryDirectory(dir=PLATFORM_ROOT,prefix="m2-plip-") as work:
                root=Path(work)
                check_dir=root/"qualify"
                check_dir.mkdir()
                (check_dir/"input.json").write_bytes(raw)
                preflight=strict.invoke(check_dir,"qualify")
                strict.require(preflight["phase"]=="STRICT_INPUT_ONLY" and preflight["request_sha256"]==strict.sha(raw),
                               "PLIP_QUALIFICATION_BINDING_FAILED")
                if native:
                    graph = preflight.get("graph_read") or {}
                    strict.require(graph.get("interactions_evaluated") is False
                                   and graph.get("graph_capture_count") == 1 and graph.get("selected_ligand") == "LIG:B:1"
                                   and graph.get("heavy_atom_count") == preflight.get("ligand_atoms")
                                   and isinstance(graph.get("heavy_atom_count"), int) and graph["heavy_atom_count"] > 0
                                   and graph.get("sdf_sha256") == pose["artifacts"]["ligand"]
                                   and graph.get("analyzed_pdb_sha256") == strict.sha((check_dir/"bound.pdb").read_bytes())
                                   and re.fullmatch(r"[0-9a-f]{64}", graph.get("graph_binding_worker_sha256", "")),
                                   "M2_PLIP_OPENBABEL_PREFLIGHT_REQUIRED")
                directory=root/"execute"
                directory.mkdir()
                (directory/"input.json").write_bytes(raw)
                with db.transaction() as c:
                    if jobs.cancelled(c,rid,job):
                        return {**base,"status":"CANCELLED","reason":"CANCELLED","started":False}
                    strict.resource_preflight(PLATFORM_ROOT)
                    if structure_stage:
                        strict.require(put_blob(derived_sdf)==pose["artifacts"]["ligand"],"PLIP_STAGE_SDF_DRIFT")
                        pose=ticket(c,rid,"M2_PLIP_STRUCTURE_STAGE",digest([str(rid),parent_run,stage.VERSION,pose["coordinate_source"]]),pose)[0]
                    jobs.claim(c,rid,job,pose,METHOD,key)
                started=True
                strict.invoke(directory,"execute")
                doc=verify_output(pose,positions,preflight,directory,raw)
                with db.transaction() as c:
                    result=jobs.store_json(c,rid,jobs.RESULT,key,doc,method=METHOD,pose_id=pose["id"],job_id=job["id"],
                                           provenance="REAL_COMPUTED",source_run_id=parent_run,parent_run_id=parent_run,
                                           source_selected_pose_id=original["id"] if structure_stage else None,
                                           layer=level,affinity_association=pose.get("affinity_association"),
                                           **({"processed_pose_proof_sha256": pose["processed_pose_proof_sha256"],
                                               "posed_sdf_sha256": pose["artifacts"]["ligand"],
                                               "result_bundle_sha256": source["result_bundle_sha256"]} if source else {}))
            return {"method":METHOD,"status":"REAL_COMPUTED","result":result["id"],"pose":pose["id"],
                    "pose_id":pose["id"],"source_run_id":parent_run,"parent_run_id":parent_run,"layer":level,
                    "source_selected_pose_id":original["id"] if structure_stage else None,"affinity_association":pose.get("affinity_association"),
                    "started":True,"execution_verified":True,"xml_sha256":doc["xml_sha256"],"input_reviews":assessments}
        except (ValueError,KeyError,TypeError,OSError,RuntimeError,HTTPException,subprocess.TimeoutExpired) as exc:
            code=reason(exc)
            assessments.append({"pose":pose.get("id",original["id"]),"source_selected_pose_id":original["id"],"layer":level,"reason":code,"started":started})
            if started:
                with db.transaction() as c:
                    ticket(c,rid,FAILED,key,{"job_id":job["id"],"pose_id":pose["id"],"reason":code,"started":True})
                return {**base,"pose":pose["id"],"reason":code,"started":True,"input_reviews":assessments}
            if code in {"M2_VALIDATION_BUDGET_EXHAUSTED","START_WITHOUT_QUALIFIED_RESULT","M2_PLIP_MEMORY_LOW"}:
                return {**base,"reason":code,"started":False,"input_reviews":assessments}
    return {**base,"reason":"NO_STRICTLY_QUALIFIED_COMPLEX","started":False,"input_reviews":assessments}

