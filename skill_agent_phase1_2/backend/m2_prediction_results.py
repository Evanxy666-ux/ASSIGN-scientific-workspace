"""Research-owned prediction result ingestion. CPU_POSE_EVIDENCE is shared with the structure UI."""
import base64
import json
import os
import subprocess
from uuid import UUID
from zipfile import BadZipFile

from fastapi import HTTPException

from . import cpu_molecule_library, m2_historical_assets, m2_packages, research_management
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
    if (row.get("version_evidence") == "M3_PINNED_RUNNER_CUSTODY"
            and row.get("result_binding") == "M3_CLOUD_TRANSPORT_BOUND_OUTPUT"
            and isinstance(row.get("m3_output_custody"), dict)):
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


def _bind(run, study, project, chem, *, specification=None):
    accession, species = study["target_accession"], study["species"]
    if specification and specification["accession"] != accession:
        require(any(c.get("construct_role") == "OFF_TARGET" and c["accession"] == specification["accession"]
                    and str(c["id"]) == str(specification["construct_id"]) for c in project["constructs"]),
                "PREDICTION_RESEARCH_TARGET_MISMATCH")
        accession = specification["accession"]
        run["construct_role"] = "OFF_TARGET"
    require(not run["accession"] or accession==run["accession"],"PREDICTION_RESEARCH_TARGET_MISMATCH")
    require(not run["species"] or species.casefold()==run["species"].casefold(),"PREDICTION_RESEARCH_SPECIES_MISMATCH")
    is_d2=run["adapter"]=="HISTORICAL_D2_V1"
    key=run.get("full_inchikey")
    identity = None
    if run.get("smiles"):
        candidate = chem[run["smiles"]]
        require(candidate["grade"] == "A", "PREDICTION_STEREO_IDENTITY_REQUIRED")
        identity = candidate["identity"]
        require(not key or key == identity["full_inchikey"], "PREDICTION_LIGAND_IDENTITY_CONFLICT")
        key = identity["full_inchikey"]
    matches = [m for m in project["molecules"] if key and m["full_inchikey"] == key]
    if specification:
        require(specification["accession"] == accession and specification["species"].casefold() == species.casefold()
                and specification["sequence_sha256"] == run["sequence_sha256"] and identity
                and specification["full_inchikey"] == key and specification["identity_hash"] == identity["identity_hash"],
                "NATIVE_PACKAGE_IDENTITY_MISMATCH")
        matches = [m for m in matches if m["id"] == specification["molecule_id"]]
        promoted=(len(matches)==1 and specification["role"]=="CANDIDATE" and matches[0]["role"]=="PARENT"
                  and str(matches[0]["id"]).startswith("screen:") and matches[0].get("identity_hash")==identity["identity_hash"])
        require(len(matches)==1 and (matches[0]["role"]==specification["role"] or promoted),"NATIVE_PACKAGE_ORIGINAL_ROLE_UNAVAILABLE")
        if promoted:matches=[{**matches[0],"role":specification["role"]}]
    if matches and identity:
        compatible = [m for m in matches if m["canonical_isomeric_smiles"] == identity["canonical_isomeric_smiles"]
                      and m.get("identity_hash") == identity["identity_hash"]]
        require(compatible, "PREDICTION_REGISTERED_STEREOCHEMISTRY_CONFLICT")
        matches = compatible
    require(len({m["id"] for m in matches}) <= 1, "AMBIGUOUS_STUDY_MOLECULE")
    constructs = [c for c in project["constructs"]
                  if c["sequence_sha256"] == run["sequence_sha256"] and c["accession"] == accession]
    if specification:
        constructs = [c for c in constructs if str(c["id"]) == str(specification["construct_id"])]
        require(len(constructs) == 1, "NATIVE_PACKAGE_CONSTRUCT_UNAVAILABLE")
    if run.get("canonical_start"):
        positions = list(range(run["canonical_start"],run["canonical_start"]+len(run["sequence"])))
        constructs = [c for c in constructs if c.get("canonical_positions") == positions]
        if specification:
            require(constructs, "NATIVE_PACKAGE_MAPPING_CONFLICT")
    require(len(constructs)<=1,"AMBIGUOUS_STUDY_CONSTRUCT")
    if is_d2:
        require(bool(matches and constructs),"REGISTER_HISTORICAL_IDENTITIES_AND_CONSTRUCT_FIRST")
    elif run.get("provenance")!="ORIGINAL_INPUT_VERIFIED":
        require(not run.get("sequence") or bool(constructs),"NATIVE_RECEPTOR_IDENTITY_UNBOUND")
    run.update(accession=accession,species=species,full_inchikey=key,
               molecule_id=matches[0]["id"] if matches else None, construct_id=constructs[0]["id"] if constructs else None,
               role=matches[0]["role"] if matches else ("USER_PROVIDED" if key else "IMPORTED_PREDICTION"),
               ligand_name=matches[0]["label"] if matches else (key or run["catalog_alias"]),
               identity_hash=identity["identity_hash"] if identity else None,
               ligand_formula=chem[run["smiles"]].get("descriptors",{}).get("Formula") if identity else None)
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



def verify_native_pose_chemistry(run, files, context):
    """Use only receipt-endorsed evidence and the candidate's existing isolated RDKit worker."""
    from ..scientific.m22_native_pose_chemistry import MAP
    evidence = run["execution_evidence"]
    parsed = {p["sample_index"]:p for p in run["poses"]}
    bindings = context.get("native_pose_ligands", [])
    enhanced = [b for b in bindings if any(k in b for k in ("map_member","map_sha256","graph_member","capture_member"))]
    if not enhanced and not evidence.get("pose_chemistry_sha256"):
        return
    require(evidence.get("status") == "INDEPENDENTLY_REVIEWED" and evidence.get("verified_model_version") == "2.2.1"
            and evidence.get("pose_chemistry_sha256") == {str(b["sample_index"]): b.get("map_sha256") for b in enhanced}
            and enhanced, "NATIVE_CHEM_REVIEWED_MAP_REQUIRED")
    from time import monotonic
    deadline = monotonic() + 45
    by_hash = {sha(value): value for value in files.values()}
    for binding in enhanced:
        rank = binding["sample_index"]
        item = parsed[rank]
        refs = {k:binding.get(k + "_member") for k in ("graph","map","capture")}
        require(all(isinstance(path,str) and path in files for path in refs.values())
                and len(set([*refs.values(),binding["member"]])) == 4, "NATIVE_CHEM_SOURCE_MISSING")
        material = {k:files[path] for k,path in refs.items()}
        material.update(posed=files[binding["member"]],cif=by_hash[item["coordinates_sha256"]])
        require(all(0 < len(material[k]) <= limit for k,limit in (
                ("capture",128000),("map",256000),("graph",1000000),("posed",1000000),("cif",3000000)))
                and sha(material["map"]) == binding["map_sha256"], "NATIVE_CHEM_SOURCE_HASH_OR_SIZE")
        observed = item.get("coordinate_binding", {})
        require(observed.get("label_ligand_chain") and run.get("full_inchikey"), "NATIVE_CHEM_REQUIRES_BOUND_INSTANCE")
        request = {"scope":{"job": run["external_job_id"], "rank":rank, "input_sha256":run["artifacts"]["input_yaml"],
                   "smiles":run["smiles"],"ligand_chain": observed["label_ligand_chain"]},
                   "expected_key":run["full_inchikey"],"run_id":evidence["run_id"],"attempt_id":evidence["attempt_id"],
                   "raw":{k:base64.b64encode(raw).decode("ascii") for k,raw in material.items()}}
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise HTTPException(409,"NATIVE_CHEM_VERIFICATION_TIMEOUT")
        if not cpu_molecule_library._CPU_SLOT.acquire(timeout=min(5, remaining)):
            raise HTTPException(409,"LOCAL_CPU_WORKER_BUSY")
        try:
            command = rdkit_command("skill_agent_phase1_2.scientific.m22_native_pose_chemistry","verify")
            check = subprocess.run(command, cwd=PROJECT, input=json.dumps(request).encode(), capture_output=True,
                                   timeout=max(0, deadline - monotonic()), env={**os.environ,"OMP_NUM_THREADS":"1","OPENBLAS_NUM_THREADS":"1"},
                                   creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        except (OSError,subprocess.TimeoutExpired):
            raise HTTPException(409,"NATIVE_CHEM_WORKER_UNAVAILABLE") from None
        finally:
            cpu_molecule_library._CPU_SLOT.release()
        reply = json_doc(check.stdout) if check.stdout else {}
        require(check.returncode == 0 and reply.get("schema") == MAP, reply.get("error","NATIVE_CHEM_WORKER_FAILED"))
        require(reply.get("map_sha256") == binding["map_sha256"]
                and reply.get("posed_sdf_sha256") == item["ligand_sdf_sha256"], "NATIVE_CHEM_WORKER_RECEIPT_MISMATCH")
        item["native_chemistry"] = {**reply, "runtime_receipt_sha256":evidence["receipt_sha256"]}


def _registered_manifest(conn, rid, files):
    if "manifest.json" not in files:
        return None
    manifest = json_doc(files["manifest.json"])
    if not isinstance(manifest, dict) or manifest.get("schema") != m2_packages.builder.VERSION:
        return None
    require("input.yaml" in files, "ORIGINAL_PACKAGE_YAML_REQUIRED")
    return m2_packages.registered_standard_input(
        conn, rid, sha(files["input.yaml"]), manifest_sha256=sha(files["manifest.json"]))


def _native_specification(conn, rid, run, files, context, selected):
    evidence = run["execution_evidence"]
    requested_hash = context.get("registered_package_sha256")
    receipt_hash = evidence.get("package_sha256")
    require(not requested_hash or not receipt_hash or requested_hash == receipt_hash, "NATIVE_PACKAGE_CLAIM_CONFLICT")
    package_hash = requested_hash or receipt_hash
    if selected:
        require(not package_hash or package_hash == selected["package_sha256"], "NATIVE_PACKAGE_CLAIM_CONFLICT")
        specification = selected
    else:
        specification = m2_packages.registered_standard_input(
            conn, rid, run["artifacts"].get("input_yaml"), package_sha256=package_hash)
    if not specification:
        require(not package_hash, "REGISTERED_PACKAGE_SCOPE_OR_INPUT_MISMATCH")
        return None
    for name, expected in specification["member_hashes"].items():
        if name in files:
            require(sha(files[name]) == expected,"NATIVE_PACKAGE_MEMBER_MISMATCH")
    if evidence.get("requested_seed") is not None:
        require(evidence["requested_seed"] == specification["requested_seed"],"NATIVE_REQUESTED_SEED_CONFLICT")
    if evidence["status"] == "INDEPENDENTLY_REVIEWED":
        from ..scientific.m22_native_provenance import scientific_command
        require(all(evidence.get(k) == specification[k] for k in ("package_sha256","specification_sha256","config_sha256"))
                and specification.get("expected_model_version") == evidence.get("verified_model_version")
                and evidence["command_scientific_options"] == scientific_command(specification["native_cli"]),
                "NATIVE_EXECUTED_SPECIFICATION_MISMATCH")
    if evidence["status"] == "INDEPENDENTLY_REVIEWED":
        run["provenance"] = "ORIGINAL_INPUT_VERIFIED"
        run["input_provenance"] = "REGISTERED_PACKAGE_AND_REVIEWED_EXECUTION"
    run["requested_seed"] = specification["requested_seed"]
    run["registered_specification"] = {k:specification[k] for k in (
        "package_id","package_sha256","specification_sha256","config_sha256","requested_seed",
        "molecule_id","construct_id","role","manifest_sha256")}
    # The registered input proves the requested molecule; the runtime evidence proves execution.
    # Historical input CSVs establish the input, construct and chemistry, but contain no output hashes.
    run["result_binding"] = ("VERIFIED_EXECUTION" if evidence["status"] == "INDEPENDENTLY_REVIEWED"
                             else "INPUT_ONLY_OUTPUT_PROVENANCE_REQUIRED")
    return specification


def prepare(conn,rid,files,kind,*,managed_pre_affinity=False):
    study=research_management.lookup(conn,rid)
    context=json_doc(files["prediction-import.json"]) if "prediction-import.json" in files else {}
    require(isinstance(context,dict) and context.get("kind",kind)==kind,"PREDICTION_IMPORT_KIND_MISMATCH")
    if kind not in ("historical_d2","boltz_native"):
        raise ValueError("UNSUPPORTED_PREDICTION_ADAPTER")
    try:
        if kind == "historical_d2":
            p=m2_historical_assets.project(conn,rid)
            runs=parse_d2(files,context,[512*1024**2])
            verify_sdf_identities(runs,files)
        else:
            from ..scientific.m22_native_provenance import trusted_receipt_hashes
            _, options, constructs=m2_packages.available(conn,rid)
            p={"constructs":constructs,"molecules":[{**m,"label":m["name"],"canonical_isomeric_smiles":m["smiles"]}
                                                    for m in options.values()]}
            selected = _registered_manifest(conn,rid,files)
            native_files = files
            if selected and "template.cif" in files:
                require(selected["member_hashes"].get("template.cif") == sha(files["template.cif"]),
                        "NATIVE_PACKAGE_MEMBER_MISMATCH")
                native_files = {name:raw for name,raw in files.items() if name != "template.cif"}
            runs=parse_native(native_files, context, [512*1024**2], research_id=rid,
                              reviewed_receipts=trusted_receipt_hashes(), managed_pre_affinity=managed_pre_affinity)
        structures=sorted({r["smiles"] for r in runs if r.get("smiles")})
        chem=cpu_molecule_library.worker({"op":"inspect","smiles":structures},45)["profiles"] if structures else {}
        for r in runs:
            specification = _native_specification(conn,rid,r,files,context,selected) if kind == "boltz_native" else None
            _bind(r,study,p,chem,specification=specification)
            if kind == "boltz_native":
                verify_native_pose_chemistry(r, files, context)
            r["research_id"]=str(rid)
            r["import_signature"]=digest([str(rid),r["adapter"],r["external_job_id"],r["sequence_sha256"],r["full_inchikey"],r["artifacts"]])
        return runs,chem
    except (IndexError,KeyError,TypeError,UnicodeError,BadZipFile,OverflowError) as exc:
        raise ValueError("PREDICTION_SOURCE_FORMAT_INVALID") from exc


def validate(conn,rid,files,kind,*,managed_pre_affinity=False):
    runs,_=prepare(conn,rid,files,kind,managed_pre_affinity=managed_pre_affinity)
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
                 "execution_protocol":r.get("execution_protocol","D2" if d2 else "STANDARD"),
                 "construct_role":r.get("construct_role","PRIMARY_TARGET"),
                 "frozen_msa_sha256":r.get("frozen_msa_sha256"),
                 "source_type":"M2_HISTORICAL_D2" if d2 else "M2_STANDARD_BOLTZ",
                 "accession":r["accession"],"species":r["species"],"role":r["role"],"ligand_name":r["ligand_name"],
                 "ligand_inchikey":r["full_inchikey"],"identity_hash":r["identity_hash"],"molecule_id":r["molecule_id"],
                 "construct_id":r["construct_id"],"construct":r["construct_id"],"sequence":r["sequence"],
                 "sequence_sha256":r["sequence_sha256"],"canonical_start":positions,"canonical_positions":r["canonical_positions"],"seed":r["seed"],
                 "selected_index":r["selected_index"],"label":r["ligand_name"],"artifacts":artifacts,
                 "mapping":mapping,"coverage":coverage,"format":"pdb" if d2 else "cif","protein_chain":item.get("receptor_chain"),
                 "external_job_id":r["external_job_id"],"prediction_signature":signature,"provenance":"HISTORICAL_IMPORT"}
        if not d2:
            from ..scientific.m22_native_geometry import fields
            payload.update(fields(r, item))
            payload["canonical_isomeric_smiles"] = r.get("smiles")
            if item.get("ligand_sdf_sha256"):
                artifacts["ligand"] = item["ligand_sdf_sha256"]
            if item.get("native_chemistry"):
                proof = item["native_chemistry"]
                artifacts.update(ligand_atom_map=proof["map_sha256"], ligand_capture=proof["capture_sha256"],
                                 ligand_graph=proof["graph_sha256"], runtime_receipt=proof["runtime_receipt_sha256"])
        if d2:
            payload["ligand_instance"]={"chain":"B","resname":"LIG","resseq":1,"insertion_code":"","model":1}
        saved=ticket(conn,rid,POSE,digest([signature,item["layer"],item["sample_index"],item["coordinates_sha256"]]),payload)[0]
        out.append(dict(item,pose_id=saved["id"]))
    return out


def _existing_native(conn, rid, run):
    """Serialize same result imports, even if one uploader adds new evidence to it."""
    core = {name: value for name,value in run["artifacts"].items() if name != "runtime_receipt"}
    identity = [str(rid), run["adapter"], run["external_job_id"], run["full_inchikey"], run["sequence_sha256"], core]
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("native-result/"+digest(identity),))
    rows = conn.execute("SELECT metadata FROM input_batches WHERE research_id=%s AND kind=%s "
                        "AND metadata->>'external_job_id'=%s", (rid,RUN,run["external_job_id"]))
    for row in rows:
        saved = row["metadata"]
        if (saved.get("adapter") != run["adapter"] or saved.get("sequence_sha256") != run["sequence_sha256"]
                or saved.get("full_inchikey") != run["full_inchikey"]):
            continue
        other = {name:value for name,value in saved["artifacts"].items() if name != "runtime_receipt"}
        if core != other:
            continue
        old_evidence = {p["sample_index"]:p.get("ligand_sdf_sha256") for p in saved.get("poses",[])}
        old_maps = {p["sample_index"]:(p.get("native_chemistry") or {}).get("map_sha256") for p in saved.get("poses",[])}
        for pose in run.get("poses",[]):
            new_map = (pose.get("native_chemistry") or {}).get("map_sha256")
            require(not new_map or new_map == old_maps.get(pose["sample_index"]),
                    "NATIVE_POSE_EVIDENCE_CHANGE_REQUIRES_REVIEW")
            sdf = pose.get("ligand_sdf_sha256")
            require(not sdf or sdf == old_evidence.get(pose["sample_index"]),
                    "NATIVE_POSE_EVIDENCE_CHANGE_REQUIRES_REVIEW")
        receipt = run["artifacts"].get("runtime_receipt")
        require(not receipt or receipt == saved["artifacts"].get("runtime_receipt"),
                "NATIVE_RUNTIME_EVIDENCE_CHANGE_REQUIRES_REVIEW")
        require(not run.get("molecule_id") or run["molecule_id"] == saved.get("molecule_id"),
                "NATIVE_REGISTERED_MOLECULE_CONFLICT")
        return saved
    return None


def _m3_output_custody(conn, rid, job_id, run):
    # Internal entry from the pinned-SSH worker after integrity checking its
    # archived result. Upload APIs never supply a cloud job ID.
    job = conn.execute(
        """SELECT j.*,p.approved_at,p.plan_sha256,p.approved_scope_json,p.frozen_msa_sha256
           FROM m3_cloud_boltz_job j JOIN m3_cloud_boltz_plan p ON p.id=j.plan_id
           WHERE j.id=%s AND j.study_id=%s AND j.job_kind='PREDICTION' AND j.status='COMMITTING'
           FOR UPDATE OF j""", (job_id,rid),
    ).fetchone()
    spec = run.get("registered_specification") or {}
    require(job and job["approved_at"] and job["result_bundle_sha256"]
            and digest(job["approved_scope_json"]) == job["plan_sha256"]
            and run.get("adapter") == "BOLTZ_NATIVE_V1"
            and job["package_sha256"] == spec.get("package_sha256")
            and job["molecule_id"] == str(run.get("molecule_id"))
            and str(job["approved_scope_json"]["construct_id"]) == str(run.get("construct_id"))
            and job["seed"] == spec.get("requested_seed")
            and run.get("poses"), "M3_CLOUD_OUTPUT_CUSTODY_REQUIRED")
    scope = job["approved_scope_json"]
    require((scope["protocol"] == "D2") == bool(run.get("d2_audit")), "M3_PROTOCOL_AUDIT_MISMATCH")
    run.update(execution_protocol=scope["protocol"],construct_role=scope.get("construct_role","PRIMARY_TARGET"),
               frozen_msa_sha256=job["frozen_msa_sha256"])
    return {"job_id": str(job["id"]), "attempt_id": str(job["attempt_id"]),
            "result_bundle_sha256":job["result_bundle_sha256"], "approved_plan_sha256":job["plan_sha256"]}


def commit(conn,rid,files,kind,preview,*,cloud_job_id=None):
    """Called inside the locked, revalidated intake transaction. Preserve source files once."""
    study=research_management.lookup(conn,rid)
    require(str(rid)==preview["research_id"] and kind==preview["kind"] and
            preview["source_hashes"]=={k:sha(v) for k,v in files.items()}, "PREDICTION_PREVIEW_MISMATCH")
    from . import m22_fresh_grant as fresh
    grant = fresh.current(conn, rid, result=True)
    if grant:
        require(kind == "boltz_native" and len(preview["runs"]) == 1, "FRESH_SINGLE_NATIVE_RESULT_REQUIRED")
        fresh.method_scope(conn, grant, rid, "native_registration", preview["runs"][0])
    for value in files.values():
        put_blob(value)
    stored=[]
    for source_run in preview["runs"]:
        r=dict(source_run)
        key=r["import_signature"]
        if r["adapter"] == "BOLTZ_NATIVE_V1":
            existing = _existing_native(conn,rid,r)
        else:
            row=conn.execute("SELECT metadata FROM input_batches WHERE research_id=%s AND kind=%s AND content_sha256=%s",(rid,RUN,key)).fetchone()
            existing = row["metadata"] if row else None
        if existing:
            stored.append(qualified_read(existing));continue
        if cloud_job_id is not None:
            require(kind == "boltz_native" and len(preview["runs"]) == 1, "M3_SINGLE_NATIVE_OUTPUT_REQUIRED")
            r["m3_output_custody"] = _m3_output_custody(conn, rid, cloud_job_id, r)
            r["result_binding"] = "M3_CLOUD_TRANSPORT_BOUND_OUTPUT"
            if r.get("model_version") is None:
                r.update(model_version="2.2.1", requested_model_version="2.2.1",
                         version_evidence="M3_PINNED_RUNNER_CUSTODY",
                         seed=r["requested_seed"], executed_seed=r["requested_seed"])
                r["affinity"] = affinity(r["affinity"]["raw"], r["model_version"])
                grade = "RAW_ONLY" if r["affinity"]["raw"] else "ABSENT"
                if r.get("full_inchikey") and r["affinity"]["ic50_like_nm"] is not None:
                    grade = "QUALIFIED"
                r["qualifications"] = {**r["qualifications"], "affinity": grade}
            r["limitations"] = [reason for reason in r["limitations"] if reason != "GPU_EXECUTION_NOT_TESTED"]
        require(r.get("result_binding") != "INPUT_ONLY_OUTPUT_PROVENANCE_REQUIRED",
                "NATIVE_MATCHING_EXECUTION_EVIDENCE_REQUIRED")
        if r["adapter"] == "BOLTZ_NATIVE_V1":
            from .m22_validation import reserve
            amounts = {"run":1, "pose":len(r["poses"]),
                       "molecule":int(bool(r.get("smiles") and not r["molecule_id"])),
                       "construct":int(bool(r["sequence"] and not r["construct_id"] and r["canonical_start"]))}
            reserve(conn,rid,"native_registration",key,{k:v for k,v in amounts.items() if v},context=r)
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

