"""Versioned, offline Boltz 2.2.1 input compiler. No model imports or execution."""
import csv
import gzip
import io
import json
import math
import re
from hashlib import sha256
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from .experimental_cif import read_categories
from .m1_plip import AA

VERSION = "assign.prediction-package.v1"
CHECKPOINTS = {"boltz2_conf.ckpt":"090e82ac8c92f5e943fa1b39e7410a44027bea7243c0bbb3caa67a77fc1428e1",
               "boltz2_aff.ckpt":"dcc5cd3722b1c9eaa34267e4ae32f55cbbf1963f4c19319381ccfa30fdd2ca9e"}
OVERLAY = {"main_protocol_d.py":"b45044656054a0bf69e8207bc1a400abd37f7c5ad8a83f3843bd211596931d4e",
           "boltz2_overlay.py":"b7ef04561c621ecae37f24c087ddaa23bee485781df2b933972ab2dd368e379b",
           "featurizer_d2_hook.py":"221d952d90346d6106d842183cebc94254be7a65c8dd5a260c90e2f9e72af1f8",
           "affinity_atom_remap.py":"2b470df07a58c37e545f23c08863cdfab73fb7cc2b6356fa88ea42e8a916bdb2",
           "affinity_trace.py":"9bf5c295ea0c0295dcd8481ec1620bf35c08fc644401148945c32a724e903d2c"}
SCHEMA_SOURCE = "950fb9a3315e5085c04b66fe845f4843ea910fd1ea49b3cb34c841fc4657702f"
CLI_SOURCE = "1cc2dd6c4a7d0b6a0d5fc14a8b84e7ede8e444f6add71f60581f804fd4f38323"
AMINO = re.compile(r"[ACDEFGHIKLMNPQRSTVWY]{1,20000}")

def need(condition, message):
    if not condition:
        raise ValueError(message)

def encoded(value):
    return json.dumps(value, allow_nan=False, ensure_ascii=True, sort_keys=True, indent=2).encode() + b"\n"

def fingerprint(raw):
    return sha256(raw).hexdigest()

def unzip_text(raw, limit=16*1024**2):
    if raw.startswith(b"\x1f\x8b"):
        with gzip.GzipFile(fileobj=io.BytesIO(raw)) as f:
            raw = f.read(limit + 1)
    need(0 < len(raw) <= limit, "PREDICTION_FILE_SIZE_LIMIT")
    return raw

def validate_msa(raw, sequence):
    text = raw.decode("utf-8-sig")
    if text.startswith(">"):
        records = []
        rows = None
        for line in text.splitlines():
            line = line.strip()
            if line.startswith(">"):
                rows = []
                records.append(rows)
            elif line and rows is not None:
                rows.append(line)
        values = ["".join(r) for r in records]
        ext = "a3m"
    else:
        reader = csv.DictReader(io.StringIO(text))
        need(reader.fieldnames == ["key","sequence"], "MSA_CSV_HEADER_INVALID")
        values = []
        for row in reader:
            need(None not in row and re.fullmatch(r"-?\d+", row.get("key") or ""), "MSA_PAIRING_KEY_INVALID")
            values.append(row["sequence"])
        ext = "csv"
    need(values and values[0] == sequence, "MSA_QUERY_SEQUENCE_CONFLICT")
    for row in values:
        need(row and re.fullmatch(r"[A-Za-z-]+",row) and len(re.sub("[a-z]","",row)) == len(sequence),
             "MSA_ALIGNMENT_LENGTH_INVALID")
    return ext

def validate_template(raw, chain, sequence):
    """Accept a CIF when its protein entity sequence equals this construct and selected label chain has CA coordinates."""
    cats = read_categories(raw, {"entity_poly","entity_poly_seq","struct_asym","atom_site"})
    ids = {r["entity_id"] for r in cats.get("struct_asym",[]) if r["id"] == chain}
    need(len(ids)==1,"TEMPLATE_LABEL_CHAIN_AMBIGUOUS")
    entity = ids.pop()
    rows=[r for r in cats.get("entity_poly",[]) if r.get("entity_id")==entity and "polypeptide" in r.get("type","").lower()]
    need(len(rows)==1, "TEMPLATE_POLYMER_ENTITY_UNVERIFIED")
    seq = re.sub(r"\s+","",rows[0].get("pdbx_seq_one_letter_code_can",""))
    if not AMINO.fullmatch(seq):
        residues = sorted((int(r["num"]),AA.get(r["mon_id"],"X")) for r in cats.get("entity_poly_seq",[]) if r["entity_id"]==entity)
        need([n for n,_ in residues]==list(range(1,len(residues)+1)), "TEMPLATE_NUMBERING_UNVERIFIED")
        seq = "".join(a for _,a in residues)
    need(seq==sequence, "TEMPLATE_CONSTRUCT_SEQUENCE_MISMATCH")
    positions=set()
    for r in cats.get("atom_site",[]):
        if r.get("label_asym_id")!=chain or r.get("group_pdb")!="ATOM" or r.get("label_atom_id")!="CA":
            continue
        need(r.get("pdbx_pdb_model_num","1")=="1", "TEMPLATE_MULTIPLE_MODELS")
        n=int(r["label_seq_id"])
        need(0<n<=len(seq) and AA.get(r["label_comp_id"])==seq[n-1],"TEMPLATE_ATOM_MAPPING_CONFLICT")
        coords=[float(r["cartn_"+axis]) for axis in "xyz"]
        need(all(map(math.isfinite,coords)), "TEMPLATE_COORDINATE_INVALID")
        if float(r.get("occupancy","1"))>0: positions.add(n)
    need(len(positions)>=3, "TEMPLATE_OBSERVED_REGION_INSUFFICIENT")
    return sorted(positions)

def compile_input(study, molecule, construct, config, *, msa=None, template=None, d2_inputs=None, standard_version=2):
    sequence=construct["sequence"]
    mapping=construct["canonical_positions"]
    need(construct["accession"]==study["target_accession"] and construct["species"].casefold()==study["species"].casefold(),
         "CONSTRUCT_STUDY_MISMATCH")
    need(AMINO.fullmatch(sequence) and fingerprint(sequence.encode())==construct["sequence_sha256"],"BOLTZ_CONSTRUCT_SEQUENCE_INVALID")
    mapped=[n for n in mapping if n is not None]
    need(len(mapping)==len(sequence) and mapped and all(type(n) is int and n>0 for n in mapped)
         and mapped==sorted(set(mapped)), "BOLTZ_CANONICAL_MAPPING_INVALID")
    need(molecule["grade"] in ("A","C") and re.fullmatch("[A-Z]{14}-[A-Z]{10}-[A-Z]",molecule["full_inchikey"] or "")
         and molecule.get("identity_hash") and molecule.get("smiles") and 0<molecule["heavy_atoms"]<=128,"LIGAND_AFFINITY_IDENTITY_RESTRICTED")
    protein={"id":"A","sequence":sequence,"msa":"empty"}
    ligand={"id":"B","smiles":molecule["smiles"]}
    schema={"version":1,"sequences":[{"protein":protein},{"ligand":ligand}],"properties":[{"affinity":{"binder":"B"}}]}
    protocol=config["protocol"]
    mode=config["guidance"]
    d2=protocol=="D2"
    need(protocol in ("STANDARD","D2","RECONSTRUCTED"),"PACKAGE_PROTOCOL_INVALID")
    need(mode in ("UNCONSTRAINED","POCKET","TEMPLATE"),"PACKAGE_GUIDANCE_INVALID")
    if protocol=="RECONSTRUCTED":
        need(molecule.get("historical_source") and mode=="UNCONSTRAINED","HISTORICAL_SOURCE_REQUIRED")
    files={"protein.fasta":(">"+construct["accession"]+"\n"+sequence+"\n").encode(),
           "ligand.smi":(molecule["smiles"]+"\n").encode(),"residue-mapping.json":encoded(mapping)}
    if msa:
        ext=validate_msa(msa,sequence)
        files["msa."+ext]=msa
        protein["msa"]="msa."+ext
    guidance={"mode":mode,"force":False}
    if mode=="POCKET":
        chosen=config["canonical_contacts"]
        need(chosen and len(set(chosen))==len(chosen) and all(n in mapped for n in chosen),"POCKET_CANONICAL_POSITION_UNAVAILABLE")
        pocket={"binder":"B","contacts":[["A",mapping.index(n)+1] for n in chosen],
                "max_distance":config["pocket_distance"],"force":config["force"]}
        schema["constraints"]=[{"pocket":pocket}]
        guidance.update(source="USER_SELECTED_CANONICAL_RESIDUES",canonical_contacts=chosen,force=config["force"],local_contacts=pocket["contacts"])
    else:
        need(not config["canonical_contacts"], "UNEXPECTED_POCKET_CONSTRAINT")
    if mode=="TEMPLATE":
        need(template is not None and config.get("template_chain"),"TEMPLATE_REQUIRED")
        chain=config["template_chain"]
        positions=validate_template(template,chain,sequence)
        files["template.cif"]=template
        entry={"cif":"template.cif","chain_id":"A","template_id":chain,"force":config["force"]}
        if config["force"]: entry["threshold"]=config["template_threshold"]
        schema["templates"]=[entry]
        guidance.update(source_sha256=fingerprint(template),template_chain=chain,observed_local_positions=positions,force=config["force"])
    else:
        need(template is None,"UNEXPECTED_TEMPLATE")
    d2_reasons=[]
    if d2:
        if mode!="UNCONSTRAINED": d2_reasons.append("D2_GUIDED_OVERLAY_NOT_QUALIFIED")
        if not msa: d2_reasons.append("BOUND_HISTORICAL_MSA_REQUIRED")
        d2_reasons.extend(["SPEC_BOUND_EXTERNAL_D2_RUNNER_NOT_ATTESTED","OVERLAY_AND_CHECKPOINTS_EXTERNAL","PROCESSED_MSA_REFERENCE_NOT_BOUND"])
    warnings=["LIGAND_EXCEEDS_56_HEAVY_ATOM_TRAINING_GUIDANCE"] if molecule["heavy_atoms"]>56 else []
    if not msa: warnings.append("SINGLE_SEQUENCE_MODE")
    if mode!="UNCONSTRAINED": warnings.append("GUIDED_POSE_REQUIRES_CONDITIONED_INTERPRETATION")
    seed=config["seed"]
    argv=["boltz","predict","input.yaml","--model","boltz2","--seed",str(seed),"--out_dir","results",
          "--recycling_steps",str(config["recycling"]),"--sampling_steps",str(config["sampling"]),
          "--diffusion_samples",str(config["samples"]),"--sampling_steps_affinity",str(config["affinity_sampling"]),
          "--diffusion_samples_affinity",str(config["affinity_samples"])]
    if config["potentials"]: argv.append("--use_potentials")
    if config["mw_correction"]: argv.append("--affinity_mw_correction")
    if d2:
        need((config["recycling"],config["sampling"],config["samples"],config["affinity_sampling"],config["affinity_samples"],config["potentials"],config["mw_correction"])
             ==(3,200,1,200,5,True,True),"D2_FROZEN_PARAMETER_CONFLICT")
    manifest={"schema":VERSION,"protocol":protocol,"research_id":str(study["id"]),
              "molecule":{k:molecule[k] for k in ("id","smiles","full_inchikey","identity_hash","role","heavy_atoms")},
              "construct":{k:construct[k] for k in ("accession","species","sequence_sha256","type")},
              "guidance":guidance,"seed":seed,"packaged_input_provenance":"RECONSTRUCTED_INPUT" if protocol=="RECONSTRUCTED" else "NEW_PREDICTION_SPECIFICATION",
              "historical_source":molecule.get("historical_source"),"scientific_warnings":warnings,
              "schema_validation":"SOURCE_CONTRACT_SUBSET_BOLTZ_2_2_1","reviewed_local_schema_sha256":SCHEMA_SOURCE,
              "reviewed_local_cli_sha256":CLI_SOURCE,"gpu_execution":"NOT_TESTED_M3","budget_consumed":0}
    run={"working_directory":"extracted_package_root","model":"boltz2","expected_boltz_version":"2.2.1",
         "external_requirements":["compatible Boltz 2.2.1 runtime","locally provisioned chemistry cache","structure and affinity model weights","separate execution authorization"],
         "native_cli":argv if protocol=="STANDARD" else None,"server_executes_package":False}
    if d2:
        run["required_d2_contract"]={"reviewed_overlay_sha256":OVERLAY,"checkpoints_sha256":CHECKPOINTS,
            "structure":{"recycling":3,"sampling":200,"samples":1,"step_scale":1.5,"structure_potentials":True},
            "affinity":{"recycling":5,"sampling":200,"samples":5,"max_parallel":1,"physical_guidance":True,
                        "mw_correction":True,"fk_guidance":False,"contact_guidance":False},
            "selection":"maximum ipTM within the five affinity-stage samples","required_outputs":["trace","all affinity samples","selected sample","head input provenance"],
            "historical_batch_launcher_scope":"fixed twelve-job pilot","external_entry_status":"DEPENDENCY_REQUIRED",
            "runtime":{"python":"3.10.20","torch":"2.10.0+cu128","numpy_runtime":"2.0.2","rdkit":"2025.09.6"}}
    manifest["qualification"]={"STANDARD":"NATIVE_INPUT_VALIDATED","D2":"DEPENDENCY_REQUIRED","RECONSTRUCTED":"RECONSTRUCTED_INPUT"}[protocol]
    manifest["limits"]=d2_reasons
    if d2 and d2_inputs is not None:
        from .m2_d2_package import compile_d2
        additions,evidence=compile_d2(manifest,schema,molecule,construct,msa,**d2_inputs)
        files.update(additions)
        manifest["qualification"]="D2_EXTERNAL_INPUT_VERIFIED"
        manifest["limits"]=["EXTERNAL_DEPENDENCIES_REQUIRED","M3_RESOURCE_AUTHORIZATION_REQUIRED"]
        run["required_d2_contract"]["external_entry_status"]="HASH_BOUND_EXTERNAL_SINGLE_JOB_RUNNER"
        run["d2_external_input"]=evidence
        run["runner_contract"]="d2/RUNNER_CONTRACT.json"
        run["offline_verifier"]="check_d2.py"
    files["input.yaml"]=encoded(schema) # JSON is a valid YAML 1.2 document; no implicit string typing.
    if protocol == "STANDARD":
        from .m2_boltz_yaml import load_sequences
        load_sequences(files["input.yaml"])
    files["prediction_config.json"]=encoded({k:v for k,v in config.items()})
    files["run_manifest.json"]=encoded(run)
    if protocol == "STANDARD" and standard_version == 2:
        from .m2_external_handoff import execution_settings
        manifest["specification_version"] = 2
        manifest["native_execution"] = execution_settings(config, run)
    if protocol=="STANDARD":
        guide="From the extracted package root, provision the listed runtime and weights, verify checksums, then run after external authorization:\n\n"+" ".join(argv)+"\n"
    elif manifest["qualification"]=="D2_EXTERNAL_INPUT_VERIFIED":
        guide=("This is an unexecuted, prepared single-job D2 input. From its extracted directory, run python -I -B check_d2.py. "
               "To assemble with separately licensed prerequisites run python -I -B check_d2.py --source-root <private-source-tree> "
               "--runner <provisioned-wrapper.py> --assemble <new-directory> --execution-directory <external-job-path> "
               "--cache-directory <external-cache-path>. Optionally verify both checkpoints with --weights <weights-directory>. "
               "The output contains JOB_SPEC.json, INPUT_MANIFEST.json and the verified package tree. "
               "An authorized M3 executor must register that exact materialized layout and issue a separate grant before prediction. "
               "The included verifier performs no prediction, dependency installation, or network operation.\n")
    elif d2:
        guide="Historical D2 preparation. Read run_manifest.json and the qualification reasons. A validated, separately authorized external D2 runtime and compatible runner are required. The standard Boltz CLI does not reproduce this protocol.\n"
    else:
        guide="Historical input reconstruction. The new YAML has a new hash. Original execution and byte-level reproducibility are not established by this package.\n"
    files["run_instructions.md"]=guide.encode()
    manifest["member_hashes"]={k:fingerprint(v) for k,v in sorted(files.items())}
    files["manifest.json"]=encoded(manifest)
    files["checksums.sha256"]="".join(f"{fingerprint(v)}  {k}\n" for k,v in sorted(files.items())).encode()
    out=io.BytesIO()
    with ZipFile(out,"w") as z:
        for name,raw in sorted(files.items()):
            z.writestr(ZipInfo(name),raw,compress_type=ZIP_DEFLATED)
    return out.getvalue(),manifest
