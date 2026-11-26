"""Build an inert, source-bound D2 single-job exchange for an external executor."""
import csv
import io
import json
import os
from hashlib import sha256
from pathlib import Path

from . import m2_d2_package_check as checker, m2_d2_msa
from .contracts import digest
from .m2_prediction_package import CHECKPOINTS, OVERLAY, encoded, need

RAW="04_inputs/frozen_msa/target_raw.csv"
NPZ="input/processed_msa.npz"
YAML="input/input.yaml"
SDF="input/molecule.sdf"
VALIDATION="05_manifest/PROTOCOL_D2_VALIDATION_MANIFEST.csv"
CONSTRAINT="input/constraint-binding.json"

def hx(raw):
    return sha256(raw).hexdigest()

def input_provider():
    value=os.environ.get("ASSIGN_M2_D2_INPUT_PROVIDER")
    pin=os.environ.get("ASSIGN_M2_D2_INPUT_PROVIDER_SHA256")
    if not value or not pin:
        return None
    path=Path(value)
    need(path.is_absolute() and path.is_file() and not path.is_symlink() and path.stat().st_size<100_000,
         "D2_SOURCE_PROVIDER_INVALID")
    raw=path.read_bytes()
    need(hx(raw)==pin,"D2_SOURCE_PROVIDER_DRIFT")
    data=json.loads(raw)
    need(data["schema"]=="assign.d2.input-provider.v1" and
         data["protocol"]["model"]["weights"]==CHECKPOINTS and
         data["protocol"]["selection"]["method"]=="IPTM_BEST_IDX","D2_PROVIDER_PROTOCOL_CONFLICT")
    deps=checker.entries(data["dependency_files"])
    for name,h in OVERLAY.items():
        need(deps["02_protocol_d_overlay/"+name]["sha256"]==h,"D2_PROVIDER_OVERLAY_CONFLICT")
    a=data["protocol"]["affinity"]
    need(a=={"contact_guidance":False,"diffusion_samples":5,"fk_guidance":False,"max_parallel_samples":1,
             "mw_correction":True,"physical_guidance":True,"recycling_steps":5,"sampling_steps":200} and
         data["protocol"]["structure"]=={"diffusion_samples":1,"recycling_steps":3,"sampling_steps":200,"step_scale":1.5,"use_potentials":True},
         "D2_PROVIDER_PROTOCOL_CONFLICT")
    return data

SCIENTIFIC_FIELDS = ("molecule", "target", "construct", "mapping_sha256", "policy_sha256", "binding_region", "seed", "protocol", "msa", "templates", "constraints", "model_weights", "d2_sources", "environment")


def scientific_key(spec):
    missing = [k for k in SCIENTIFIC_FIELDS if k not in spec]
    if missing:
        raise ValueError("D2_SCIENTIFIC_BINDING_INCOMPLETE")
    def pick(value, fields):
        if not isinstance(value, dict):
            raise ValueError("D2_SCIENTIFIC_BINDING_INCOMPLETE")
        return {k: value.get(k) for k in fields}
    # Artifact paths, rationale text, approval renewal and attestation timestamps
    # do not change the scientific input. Full provenance stays in JobSpec hash.
    identity = {k: spec[k] for k in SCIENTIFIC_FIELDS if k not in {"molecule", "target", "construct", "mapping_sha256", "msa", "environment"}}
    identity["molecule"] = pick(spec["molecule"], ("isomeric_smiles", "inchikey", "sdf_sha256", "stereo"))
    identity["target"] = pick(spec["target"], ("accession", "isoform", "sequence_sha256"))
    identity["construct"] = pick(spec["construct"], ("target", "isoform", "canonical_sequence_sha256", "segments", "sequence_sha256"))
    identity["mapping"] = pick(spec.get("mapping_manifest", {}), ("target", "isoform", "canonical_sequence_sha256", "construct_sequence_sha256", "stage", "rows", "method", "unsupported"))
    identity["msa"] = pick(spec["msa"], ("query_sequence_sha256", "raw_sha256", "parser_cap", "parser_version", "parsed_sequences_sha256", "parsed_deletions_sha256", "loaded_sequences_sha256", "loaded_deletions_sha256", "remote_generation_allowed"))
    identity["environment"] = pick(spec["environment"], ("scientific_fingerprint_sha256",))
    return digest(identity)


def compile_d2(manifest,schema,molecule,construct,msa,processed,sdf,stereo,provider):
    seed=manifest["seed"]
    need(seed in (17,29,43),"D2_REGISTERED_SEED_REQUIRED")
    need(not schema.get("templates") and not schema.get("constraints") and
         manifest["guidance"]["mode"]=="UNCONSTRAINED","D2_GUIDANCE_NOT_QUALIFIED")
    positions=construct["canonical_positions"]
    need(all(type(x) is int for x in positions) and positions==list(range(positions[0],positions[-1]+1)),
         "D2_CONTIGUOUS_CANONICAL_CONSTRUCT_REQUIRED")
    binding=m2_d2_msa.verify(msa,processed,construct["sequence"])
    schema=json.loads(json.dumps(schema))
    schema["sequences"][0]["protein"]["msa"]=RAW
    sdf_digest=hx(sdf)
    need(molecule["historical_source"]["sdf_sha256"]==sdf_digest,"D2_AUTHORITY_SDF_BINDING_CONFLICT")
    json_molecule={"molecule_id":molecule.get("name") or str(molecule["id"]),"study_molecule_id":molecule["id"],
        "isomeric_smiles":molecule["smiles"],"inchikey":molecule["full_inchikey"],"sdf_sha256":sdf_digest,
        "identity_registry_sha256":molecule["identity_hash"],"stereo":stereo}
    mapping={"target":construct["accession"],"construct_sequence_sha256":construct["sequence_sha256"],
             "rows":[{"aa":aa,"canonical_position":p,"construct_position":i+1} for i,(p,aa) in enumerate(zip(positions,construct["sequence"]))],
             "method":"REGISTERED_CONSTRUCT_CANONICAL_POSITIONS"}
    map_sha=digest(mapping)
    constraint={"user_pocket_contact":"NONE","automatic_chemistry":"D2_IDENTITY_REMAP",
                 "d2_sources":provider["protocol"]["source_hashes"],"molecule_sdf_sha256":sdf_digest,
                 "mapping_sha256":map_sha,"runtime_consumption":"NOT_YET_GENERATED","new_prediction_performed":False}
    files={RAW:msa,NPZ:processed,YAML:encoded(schema),SDF:sdf,CONSTRAINT:encoded(constraint)}
    scientific={"molecule":json_molecule,"target":{"accession":construct["accession"],"species":construct["species"]},
        "construct":{"sequence":construct["sequence"],"sequence_sha256":construct["sequence_sha256"],
                     "segments":[[positions[0],positions[-1]]],"type":construct["type"]},
        "mapping_manifest":mapping,"mapping_sha256":map_sha,"msa":{**binding,"raw_sha256":hx(msa),"raw_relative_path":RAW,
                     "remote_generation_allowed":False,"source_parser_sha256":provider["parser_source_hashes"]["parse/csv.py"],
                     "source_constants_sha256":provider["parser_source_hashes"]["const.py"]},
        "protocol":provider["protocol"],"model_weights":CHECKPOINTS,"seed":seed,"d2_sources":provider["protocol"]["source_hashes"],
        "constraints":{"status":"BOUND","manifest_sha256":hx(files[CONSTRAINT]),"user_pocket_contact":"NONE"},"templates":{"mode":"NONE"}}
    target_source=next((r for r in provider.get("scope_evidence",[]) if r["target"]["accession"]==construct["accession"] and
                        r["sequence_sha256"]==construct["sequence_sha256"] and r["segments"]==scientific["construct"]["segments"]),None)
    full_sha=(target_source or {}).get("canonical_sequence_sha256")
    if construct["type"]=="full length" and positions==list(range(1,len(positions)+1)):
        full_sha=construct["sequence_sha256"]
    isoform=(target_source or {}).get("isoform","unspecified")
    policy={"accession":construct["accession"],"species":construct["species"],"isoform":isoform,
            "canonical_sequence_sha256":full_sha,"construct_sequence_sha256":construct["sequence_sha256"],
            "segments":scientific["construct"]["segments"],"seeds":[17,29,43],"protocol":provider["protocol"],
            "source_qualification":"VERIFIED_CANONICAL" if full_sha else "CONSTRUCT_ONLY"}
    scientific["target"].update(sequence_sha256=full_sha,isoform=isoform)
    scientific["construct"].update(target=construct["accession"],isoform=isoform,canonical_sequence_sha256=full_sha)
    mapping.update(isoform=isoform,canonical_sequence_sha256=full_sha,stage="PREPARED_INPUT",unsupported=[])
    scientific["mapping_sha256"]=digest(mapping)
    constraint["mapping_sha256"]=scientific["mapping_sha256"]
    files[CONSTRAINT]=encoded(constraint)
    scientific["constraints"]["manifest_sha256"]=hx(files[CONSTRAINT])
    scientific.update(policy_sha256=digest(policy),binding_region={"scope":"REGISTERED_COMPLETE_CONSTRUCT","pocket_status":"UNCONSTRAINED",
                      "required_residues":[]},environment={"scientific_fingerprint_sha256":provider["environment_scientific_fingerprint"],
                      "status":"HISTORICAL_EXPECTATION_REQUIRES_NEW_EXTERNAL_ATTESTATION"})
    key=scientific_key(scientific)
    planned="d2-"+key+"-iv-"+str(manifest["research_id"]).replace("-","")
    spec={**scientific,"schema":"assign.d2.pending-external-job.v1","job_contract_version":"assign.cloud_exact_batch.v2","scientific_input_sha256":key,
          "job_id":planned,"research_id":manifest["research_id"],"source_provider_manifest_sha256":provider["source_manifest_sha256"],
          "execution_namespace":{"purpose":"INDEPENDENT_VALIDATION","id":str(manifest["research_id"])},
          "execution_authorized":False,"grant":{"explicit_authorization":False,"max_jobs":0,"max_scientific_retries":0,
          "execution_namespace":{"purpose":"INDEPENDENT_VALIDATION","id":str(manifest["research_id"])},"run_id":str(manifest["research_id"])},
          "target_policy":policy,"state":"AWAITING_EXTERNAL_RESULT"}
    argv=[v.replace("{SEED}",str(seed)) for v in provider["argv_template"]]
    abi={"runner":provider["runner"],"entry":"execute_single_job","argv_template":argv,"external_sources":provider["dependency_files"],
         "expected_runtime_assets":provider["production_assets"],"new_prediction":False,"expected_versions":
             {"boltz":"2.2.1","python":"3.10.20","torch":"2.10.0+cu128","numpy_loaded":"2.0.2","rdkit":"2025.09.6"},
         "registration_required_before_execution":"M3_OPERATOR_REGISTRATION_AND_SEPARATE_EXPLICIT_RESOURCE_GRANT",
         "model_weights":CHECKPOINTS,"trace_layout":provider["trace_layout"],"historical_source_spec_sha256":provider["scientific_template_sha256"]}
    row={**provider["job_row_defaults"],**spec["d2_sources"],"job_id":planned,"compound":json_molecule["molecule_id"],
        "construct":construct["type"],"seed":str(seed),"canonical_start":positions[0],"canonical_end":positions[-1],
        "protein_length":len(positions),"target_accession":construct["accession"],"status":"NOT_STARTED",
        "protocol":"D2_IDENTITY_CONSTRAINT_REMAP","execution_authorized":"NO_PENDING_ROOT_APPROVAL",
        "input_yaml":YAML,"input_record_id":"input","input_yaml_hash":hx(files[YAML]),"authoritative_sdf":SDF,"sdf_hash":sdf_digest,
        "frozen_isomeric_smiles":molecule["smiles"],"expected_inchikey":molecule["full_inchikey"],
        "protein_sequence_sha256":construct["sequence_sha256"],"source_registry_sha256":molecule["identity_hash"],
        "expected_stereo":json.dumps({**stereo,"unspecified":[]}),"expected_explicit_R_S":json.dumps(stereo["explicit_R_S"]),
        "expected_explicit_E_Z":json.dumps(stereo["explicit_E_Z"]),"explicit_R_S":json.dumps(stereo["explicit_R_S"]),
        "explicit_E_Z":json.dumps(stereo["explicit_E_Z"]),"raw_msa_relative_path":RAW,"raw_msa_sha256":hx(msa),
        "raw_msa_source_B_sha256":hx(msa),"frozen_raw_msa":RAW,"frozen_raw_msa_sha256":hx(msa),"msa_binding_status":"FROZEN_EXPLICIT",
        "msa_remote_generation_allowed":"NO","processed_msa_reference_path":NPZ,"processed_msa_reference_sha256":hx(processed),
        "output_dir":"outputs","log_dir":"logs","provenance_dir":"provenance","trace_dir":provider["trace_layout"].replace("{JOB_ID}",planned),
        "expected_argv_json":json.dumps(argv,separators=(",",":"))}
    buf=io.StringIO(newline="")
    wr=csv.DictWriter(buf,fieldnames=list(row),lineterminator="\n")
    wr.writeheader()
    wr.writerow(row)
    files[VALIDATION]=buf.getvalue().encode()
    listed=[{"name":name,"size_bytes":len(data),"sha256":hx(data)} for name,data in files.items()]
    listed=sorted([*listed,*provider["dependency_files"]],key=lambda f:f["name"])
    checker.entries(listed)
    members={"d2/package/"+name:raw for name,raw in files.items()}
    members.update({"d2/JOB_SPEC.json":encoded(spec),"d2/INPUT_MANIFEST.json":encoded(listed),
                    "d2/RUNNER_CONTRACT.json":encoded(abi),"check_d2.py":Path(checker.__file__).read_bytes()})
    return members,{"prepared_job_id":planned,"scientific_input_sha256":key,"raw_msa_sha256":hx(msa),
                    "processed_msa_sha256":hx(processed),"authority_sdf_sha256":sdf_digest,
                    "runner_sha256":abi["runner"]["sha256"],"msa_validation":binding,"execution_authorized":False}

