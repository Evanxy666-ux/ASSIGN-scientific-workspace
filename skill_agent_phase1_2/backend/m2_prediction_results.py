"""Research-owned prediction result ingestion. CPU_POSE_EVIDENCE is shared with the structure UI."""
import base64
import json
import os
import subprocess
from uuid import UUID
from zipfile import BadZipFile

from fastapi import HTTPException

from . import cpu_molecule_library, m2_historical_assets, research_management
from .cpu_pose_evidence import POSE
from .cpu_references import records
from .cpu_research import owned, ticket
from .config import PROJECT, rdkit_command
from .cpu_storage import put_blob
from ..scientific.contracts import digest
from ..scientific.m2_d2_results import parse_d2
from ..scientific.m2_prediction_results import affinity, json_doc, parse_native, require, sha, summarizes

RUN = "M2_PREDICTION_RUN"


def project(conn, rid):
    return results(conn, rid)


def qualified_read(row):
    if row.get('adapter') != 'BOLTZ_NATIVE_V1' or row.get('version_evidence') == 'SOURCE_RUNTIME_RECEIPT':
        return row
    # Candidate imports from before the unit qualification correction retain their original bytes.
    fields = row['affinity']['raw']
    return {**row,'requested_model_version':row.get('requested_model_version') or row.get('model_version'),
            'model_version':None,'affinity':affinity(fields,None),
            'qualifications':{**row.get('qualifications',{}),'affinity':'RAW_ONLY' if fields else 'ABSENT'},
            'unit_qualification':'LOADED_MODEL_VERSION_UNVERIFIED'}


def results(conn, rid):
    research_management.lookup(conn, rid)
    rows = [qualified_read(row) for row in records(conn, rid, RUN)]
    return {"runs":rows, "summaries":summarizes(rows)}


def pose(conn, rid, pose_id):
    return owned(conn, rid, UUID(str(pose_id)), POSE)


def _bind(run, study, project, chem):
    accession, species = study["target_accession"], study["species"]
    require(not run["accession"] or accession==run["accession"],"PREDICTION_RESEARCH_TARGET_MISMATCH")
    require(not run["species"] or species.casefold()==run["species"].casefold(),"PREDICTION_RESEARCH_SPECIES_MISMATCH")
    is_d2=run["adapter"]=="HISTORICAL_D2_V1"
    key=run.get("full_inchikey")
    if run.get("smiles"):
        candidate=chem[run["smiles"]]
        require(candidate["grade"]=="A", "PREDICTION_STEREO_IDENTITY_REQUIRED")
        observed=candidate["identity"]["full_inchikey"]
        require(not key or observed==key,"PREDICTION_LIGAND_IDENTITY_CONFLICT")
        key=observed
    matches=[m for m in project["molecules"] if m["full_inchikey"]==key]
    require(len({m["id"] for m in matches})<=1, "AMBIGUOUS_STUDY_MOLECULE")
    constructs=[c for c in project["constructs"] if c["sequence_sha256"]==run["sequence_sha256"] and c["accession"]==accession]
    if run.get("canonical_start"):
        positions=list(range(run["canonical_start"],run["canonical_start"]+len(run["sequence"])))
        constructs=[c for c in constructs if c.get("canonical_positions")==positions]
    require(len(constructs)<=1,"AMBIGUOUS_STUDY_CONSTRUCT")
    if is_d2:
        require(bool(matches and constructs),"REGISTER_HISTORICAL_IDENTITIES_AND_CONSTRUCT_FIRST")
        # Registry PDB-coordinate ligand and original authority SDF can have different representations.
        # Their complete, stereospecific chemistry must match the same registered molecule.
        require(matches[0]["canonical_isomeric_smiles"]==chem[run["smiles"]]["identity"]["canonical_isomeric_smiles"],"PREDICTION_REGISTERED_STEREOCHEMISTRY_CONFLICT")
    elif run.get("provenance")!="ORIGINAL_INPUT_VERIFIED":
        require(not run.get("sequence") or bool(constructs),"NATIVE_RECEPTOR_IDENTITY_UNBOUND")
    run.update(accession=accession,species=species,full_inchikey=key,
               molecule_id=matches[0]["id"] if matches else None, construct_id=constructs[0]["id"] if constructs else None,
               role=matches[0]["role"] if matches else "IMPORTED_PREDICTION",
               ligand_name=matches[0]["label"] if matches else (key or run["catalog_alias"]),
               identity_hash=chem[run["smiles"]]["identity"]["identity_hash"] if run.get("smiles") else None)
    if constructs:
        run["canonical_positions"]=list(constructs[0]["canonical_positions"])
    elif run.get("canonical_start") and run.get("sequence") and run["provenance"]=="ORIGINAL_INPUT_VERIFIED":
        run["canonical_positions"]=list(range(run["canonical_start"],run["canonical_start"]+len(run["sequence"])))
    else:
        run["canonical_positions"]=[]
    run["qualifications"]={
        "chemical_identity":"QUALIFIED" if key else "UNRESOLVED",
        "affinity":"QUALIFIED" if key and run["affinity"]["ic50_like_nm"] is not None else ("RAW_ONLY" if run["affinity"]["raw"] else "ABSENT"),
        "confidence":"AVAILABLE" if run["confidence"] else "ABSENT",
        "pose":"QUALIFIED_HISTORICAL" if is_d2 else ("STRUCTURE_STAGE_ONLY" if run["poses"] else "ABSENT"),
        "distance_contact":"REQUIRES_METHOD_REVIEW","plip":"REPLAY_REVIEW_AVAILABLE" if "contacts_xml" in run["artifacts"] else "REQUIRES_METHOD_REVIEW",
        "alignment":"REQUIRES_CORRESPONDENCE_CHECK","comparison":"COMPARABLE_WITH_LIMITATIONS" if is_d2 else "REQUIRES_PROTOCOL_REVIEW"}


def verify_sdf_identities(runs,files):
    wanted={}
    for r in runs:
        for slot in ("authority","ligand"):
            h=r["artifacts"].get(slot)
            if h:
                require(h not in wanted or wanted[h]==r["full_inchikey"],"D2_SDF_BOUND_TO_MULTIPLE_IDENTITIES")
                wanted[h]=r["full_inchikey"]
    if not wanted:return
    payload={h:base64.b64encode(raw).decode("ascii") for raw in files.values() if (h:=sha(raw)) in wanted}
    if not cpu_molecule_library._CPU_SLOT.acquire(timeout=5):raise HTTPException(409,"LOCAL_CPU_WORKER_BUSY")
    try:
        command=rdkit_command("skill_agent_phase1_2.scientific.m2_sdf_binding")
        p=subprocess.run(command,cwd=PROJECT,input=json.dumps(payload).encode(),capture_output=True,timeout=45,
                         env={**os.environ,"OMP_NUM_THREADS":"1","OPENBLAS_NUM_THREADS":"1"},
                         creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    except (OSError,subprocess.TimeoutExpired):
        raise HTTPException(409,"PREDICTION_SDF_WORKER_UNAVAILABLE") from None
    finally:
        cpu_molecule_library._CPU_SLOT.release()
    require(p.returncode==0 and json.loads(p.stdout)==wanted,"D2_SDF_STEREOCHEMISTRY_CONFLICT")


def prepare(conn,rid,files,kind):
    study=research_management.lookup(conn,rid)
    p=m2_historical_assets.project(conn,rid)
    context=json_doc(files["prediction-import.json"]) if "prediction-import.json" in files else {}
    require(isinstance(context,dict) and context.get("kind",kind)==kind,"PREDICTION_IMPORT_KIND_MISMATCH")
    if kind not in ("historical_d2","boltz_native"):
        raise ValueError("UNSUPPORTED_PREDICTION_ADAPTER")
    try:
        runs=(parse_d2 if kind=="historical_d2" else parse_native)(files,context,[512*1024**2])
        if kind=="historical_d2":verify_sdf_identities(runs,files)
        structures=sorted({r["smiles"] for r in runs if r.get("smiles")})
        chem=cpu_molecule_library.worker({"op":"inspect","smiles":structures},45)["profiles"] if structures else {}
        for r in runs:
            _bind(r,study,p,chem)
            r["research_id"]=str(rid)
            r["import_signature"]=digest([str(rid),r["adapter"],r["external_job_id"],r["sequence_sha256"],r["full_inchikey"],r["artifacts"]])
        return runs,chem
    except (IndexError,KeyError,TypeError,UnicodeError,BadZipFile,OverflowError) as exc:
        raise ValueError("PREDICTION_SOURCE_FORMAT_INVALID") from exc


def validate(conn,rid,files,kind):
    runs,_=prepare(conn,rid,files,kind)
    return {"kind":kind,"research_id":str(rid),"run_count":len(runs),"runs":runs,
            "summaries":summarizes(runs),"source_hashes":{name:sha(raw) for name,raw in files.items()}}


def _register_native_identity(conn,rid,r,source):
    value=cpu_molecule_library.worker({"op":"inspect","smiles":[r["smiles"]]},30)["profiles"][r["smiles"]]
    require(value["grade"]=="A" and value["identity"]["full_inchikey"]==r["full_inchikey"],"NATIVE_IDENTITY_CHANGED")
    payload={**value,"original_name":r["ligand_name"],"source_role":"USER_PROVIDED","source_sha256":source,
             "authority":None,"scores":dict(cpu_molecule_library.EMPTY_SCORES),"screening_version":None,
             "provenance":"NATIVE_PREDICTION_INPUT","original_smiles":r["smiles"]}
    return cpu_molecule_library.save_report_data(conn,rid,cpu_molecule_library.LIBRARY,digest(["PREDICTION_INPUT",r["identity_hash"],source]),payload)["id"]


def _register_poses(conn,rid,r,signature):
    out=[]
    for item in r["poses"]:
        d2=r["adapter"]=="HISTORICAL_D2_V1"
        artifacts=dict(r["artifacts"]) if d2 else {"coordinates":item["coordinates_sha256"]}
        if not d2 and "input_yaml" in r["artifacts"]:
            artifacts["input_yaml"]=r["artifacts"]["input_yaml"]
        positions=r.get("canonical_start")
        coverage=item.get("coverage",[])
        observed=set(coverage)
        mapping=([{"canonical_position":p,"aa":aa,"chain":"A","auth_seq_id":p if p in observed else None,"insertion_code":""}
                  for p,aa in zip(r["canonical_positions"],r["sequence"])] if d2 else [])
        payload={**item,"research_id":str(rid),"version_id":None,"scope_type":"M2_PREDICTION",
                 "source_type":"M2_HISTORICAL_D2" if d2 else "M2_STANDARD_BOLTZ",
                 "accession":r["accession"],"species":r["species"],"role":r["role"],"ligand_name":r["ligand_name"],
                 "ligand_inchikey":r["full_inchikey"],"identity_hash":r["identity_hash"],"molecule_id":r["molecule_id"],
                 "construct_id":r["construct_id"],"construct":r["construct_id"],"sequence":r["sequence"],
                 "sequence_sha256":r["sequence_sha256"],"canonical_start":positions,"canonical_positions":r["canonical_positions"],"seed":r["seed"],
                 "selected_index":r["selected_index"],"label":r["ligand_name"],"artifacts":artifacts,
                 "mapping":mapping,"coverage":coverage,"format":"pdb" if d2 else "cif","protein_chain":item.get("receptor_chain"),
                 "external_job_id":r["external_job_id"],"prediction_signature":signature,"provenance":"HISTORICAL_IMPORT"}
        if d2:
            payload["ligand_instance"]={"chain":"B","resname":"LIG","resseq":1,"insertion_code":"","model":1}
        saved=ticket(conn,rid,POSE,digest([signature,item["layer"],item["sample_index"],item["coordinates_sha256"]]),payload)[0]
        out.append(dict(item,pose_id=saved["id"]))
    return out


def commit(conn,rid,files,kind,preview):
    """Called inside the locked, revalidated intake transaction. Preserve source files once."""
    study=research_management.lookup(conn,rid)
    require(str(rid)==preview["research_id"] and kind==preview["kind"] and
            preview["source_hashes"]=={k:sha(v) for k,v in files.items()}, "PREDICTION_PREVIEW_MISMATCH")
    for value in files.values():
        put_blob(value)
    stored=[]
    for source_run in preview["runs"]:
        r=dict(source_run)
        key=r["import_signature"]
        existing=conn.execute("SELECT metadata FROM input_batches WHERE research_id=%s AND kind=%s AND content_sha256=%s",(rid,RUN,key)).fetchone()
        if existing:
            stored.append(qualified_read(existing["metadata"]));continue
        if r["adapter"]=="BOLTZ_NATIVE_V1" and r.get("smiles") and not r["molecule_id"]:
            r["molecule_id"]=_register_native_identity(conn,rid,r,r["artifacts"]["input_yaml"])
        if r["adapter"]=="BOLTZ_NATIVE_V1" and r["sequence"] and not r["construct_id"] and r["canonical_start"]:
            start=r["canonical_start"]
            cs={"research_id":str(rid),"accession":study["target_accession"],"species":study["species"],"sequence":r["sequence"],
                "sequence_sha256":r["sequence_sha256"],"canonical_positions":list(range(start,start+len(r["sequence"]))),"type":"HISTORICAL_FRAGMENT",
                "source_sha256":r["artifacts"]["input_yaml"],"provenance":"NATIVE_INPUT_VERIFIED_AGAINST_SOURCE_SEQUENCE"}
            r["construct_id"]=ticket(conn,rid,m2_historical_assets.CONSTRUCT,digest([cs["accession"],cs["sequence_sha256"],cs["canonical_positions"]]),cs)[0]["id"]
        r["poses"]=_register_poses(conn,rid,r,key)
        r["pose_id"]=next((p["pose_id"] for p in r["poses"] if p["sample_index"]==r["selected_index"]),None)
        if r["pose_id"] is None and len(r["poses"])==1:r["pose_id"]=r["poses"][0]["pose_id"]
        stored.append(ticket(conn,rid,RUN,key,r)[0])
    return {"kind":kind,"research_id":str(rid),"run_count":len(stored),"run_ids":[r["id"] for r in stored],"runs":stored,"summaries":summarizes(stored)}

