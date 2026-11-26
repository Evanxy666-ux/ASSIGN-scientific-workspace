"""Execute one fully qualified selected pose after a durable, environment-budgeted claim."""
import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID

from fastapi import HTTPException

from . import m2_historical_assets as history, m2_prediction_results as predictions
from .config import PLATFORM_ROOT
from .cpu_research import owned, ticket
from .cpu_storage import get_blob, put_blob
from ..scientific import geometry_contacts as geometry, m1_plip, m2_plip_qualification as strict
from ..scientific.contracts import digest

METHOD = "NEW_PLIP"
VERSION = "assign.m2.strict-plip.v1"
FAILED = "M2_PLIP_ATTEMPT_FAILURE"


def reason(error):
    code = error.detail if isinstance(error, HTTPException) else str(error)
    return code if isinstance(code,str) and re.fullmatch(r"[A-Z][A-Z0-9_]{2,99}",code) else "M2_PLIP_INPUT_OR_RUNTIME_FAILED"


def verify_output(pose, local_map, preflight, directory, raw):
    ev = json.loads((directory/"plip-evidence.json").read_bytes())
    xml = (directory/"report.xml").read_bytes()
    strict.require(ev["status"]=="PASS" and ev["provenance"]=="REAL_COMPUTED" and ev["scope"]==m1_plip.SCOPE and
                   ev["method_version"]==m1_plip.METHOD and ev["request_sha256"]==preflight["request_sha256"]==strict.sha(raw)
                   and ev["input_sha256"]["structure"]==pose["artifacts"]["structure"]
                   and ev["input_sha256"]["ligand_sdf"]==pose["artifacts"]["ligand"]
                   and ev["tool_sha256"]["interpreter"]==preflight["interpreter"]
                   and ev["tool_sha256"]["entrypoint"]==preflight["worker"] and
                   ev["xml_sha256"]==strict.sha(xml),"M2_PLIP_EXECUTION_BINDING_FAILED")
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
    return {"status":"COMPUTED","provenance":"REAL_COMPUTED","method":METHOD,"method_version":m1_plip.METHOD,
            "research_id":pose["research_id"],"pose_id":pose["id"],"molecule_id":pose["molecule_id"],
            "pose_label":pose["label"],"ligand_instance":pose["ligand_instance"],"full_inchikey":pose["ligand_inchikey"],
            "input_hashes":pose["artifacts"],"seed":pose["seed"],"layer":pose["layer"],"thresholds":[],
            "contacts":contacts,"rows":rows,"xml_sha256":ev["xml_sha256"],"artifacts":artifacts,
            "tool_versions":ev["tool_versions"],"tool_sha256":ev["tool_sha256"],"preflight":preflight}


def run_one(db, rid, job, poses):
    from . import m2_analysis_jobs as jobs
    base = {"method":METHOD,"status":"RESTRICTED","execution_verified":False}
    with db.transaction() as c:
        registered_job = owned(c,rid,UUID(str(job["id"])),jobs.JOB)
        actual = [str(p["id"]) for p in poses]
        strict.require(sorted(actual)==sorted(registered_job["pose_ids"]),"PLIP_JOB_SCOPE_MISMATCH")
        inputs = [predictions.pose(c,rid,p) for p in actual]
        strict.require(all(p["research_id"]==str(rid) and p.get("seed")==registered_job["seed"] for p in inputs),
                       "PLIP_JOB_SCOPE_MISMATCH")
        identities = {m["id"]:m for m in history.project(c,rid)["molecules"]}
    assessments = []
    for pose in inputs:
        key=digest([VERSION,str(rid),pose["id"],pose["prediction_signature"],pose["artifacts"],
                    pose["identity_hash"],pose["sequence_sha256"],pose["mapping"],METHOD])
        with db.transaction() as c:
            hit=jobs.cached(c,rid,jobs.RESULT,key)
            if hit:
                doc=json.loads(get_blob(hit["artifact_hash"]))
                strict.require(doc["pose_id"]==pose["id"] and strict.sha(get_blob(doc["xml_sha256"]))==doc["xml_sha256"],
                               "PLIP_CACHE_BINDING_FAILED")
                return {**base,"status":"CACHE_HIT","execution_verified":True,"pose":pose["id"],"result":hit["id"],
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
            payload,positions=strict.prepare(pose,molecule,get_blob(pose["artifacts"]["structure"]),
                                             get_blob(pose["artifacts"]["ligand"]))
            strict.resource_preflight(PLATFORM_ROOT)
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
                directory=root/"execute"
                directory.mkdir()
                (directory/"input.json").write_bytes(raw)
                with db.transaction() as c:
                    if jobs.cancelled(c,rid,job):
                        return {**base,"status":"CANCELLED","reason":"CANCELLED","started":False}
                    strict.resource_preflight(PLATFORM_ROOT)
                    jobs.claim(c,rid,job,pose,METHOD,key)
                started=True
                strict.invoke(directory,"execute")
                doc=verify_output(pose,positions,preflight,directory,raw)
                with db.transaction() as c:
                    result=jobs.store_json(c,rid,jobs.RESULT,key,doc,method=METHOD,pose_id=pose["id"],job_id=job["id"],
                                           provenance="REAL_COMPUTED")
            return {"method":METHOD,"status":"REAL_COMPUTED","result":result["id"],"pose":pose["id"],
                    "started":True,"execution_verified":True,"xml_sha256":doc["xml_sha256"],"input_reviews":assessments}
        except (ValueError,KeyError,TypeError,OSError,RuntimeError,HTTPException) as exc:
            code=reason(exc)
            assessments.append({"pose":pose["id"],"reason":code,"started":started})
            if started:
                with db.transaction() as c:
                    ticket(c,rid,FAILED,key,{"job_id":job["id"],"pose_id":pose["id"],"reason":code,"started":True})
                return {**base,"pose":pose["id"],"reason":code,"started":True,"input_reviews":assessments}
            if code in {"M2_VALIDATION_BUDGET_EXHAUSTED","START_WITHOUT_QUALIFIED_RESULT"}:
                return {**base,"reason":code,"started":False,"input_reviews":assessments}
    return {**base,"reason":"NO_STRICTLY_QUALIFIED_SELECTED_COMPLEX","started":False,"input_reviews":assessments}

