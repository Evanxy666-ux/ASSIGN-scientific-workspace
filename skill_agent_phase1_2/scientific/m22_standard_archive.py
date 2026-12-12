"""Seal one completed or partial, already stopped Stage 4 attempt. No model/SSH or registration."""
import argparse
import hashlib
import json
import os
import re
import stat
import zipfile
from pathlib import Path

from .contracts import digest
from .m2_prediction_results import read_arrays
from .m2_uploads import EXPANDED_BYTES, FILE_BYTES, TRANSFER_BYTES, safe_name, strict_json, validate_inputs
from .m22_native_pose_chemistry import MEMBERS, encoded, input_ligand, pose_material, require, sha, verify_posed_sdf
from .m22_native_provenance import read_evidence, scientific_command

PREFIX = "P2Y14R_89380218_Seed17_Boltz2"
JOB = "input"
OUT = "input/results/boltz_results_input/predictions/input/"
RAW_MANIFEST = "RAW_MANIFEST.json"
WITNESS = "evidence/device-witness.json"
OBS = "evidence/process-observations.json"
DONE = "evidence/completion.json"
RECEIPT = "assign.external-runtime-receipt.v2.json"
TRACE = "trace.json"
MODEL_FILES = {
    "input_model_0.cif": "coordinates_0", "confidence_input_model_0.json": "confidence_0",
    "affinity_input.json": "affinity", "plddt_input_model_0.npz": "plddt_0",
    "pae_input_model_0.npz": "pae_0", "pde_input_model_0.npz": "pde_0",
    "pre_affinity_input.npz": "pre_affinity",
}


def regular(path, directory=False):
    stat_result = path.lstat()
    require(not (getattr(stat_result, "st_file_attributes", 0) & 1024)
            and (stat.S_ISDIR(stat_result.st_mode) if directory else stat.S_ISREG(stat_result.st_mode)),
            "ARCHIVE_UNSUPPORTED_FILESYSTEM_ENTRY")
    return stat_result


def tree_files(root, rel):
    path = root / rel
    if not path.exists():
        return
    regular(path, directory=True)
    for entry in sorted(path.iterdir()):
        child = rel / entry.name
        if entry.is_symlink():
            raise ValueError("ARCHIVE_UNSUPPORTED_FILESYSTEM_ENTRY")
        if entry.is_dir():
            yield from tree_files(root, child)
        else:
            regular(entry)
            yield safe_name(child.as_posix()), entry


def seal_raw(output, attempt, package, handoff, witness):
    """Only enumerate the owned attempt's dedicated inputs/results/evidence areas."""
    regular(attempt, directory=True)
    if witness.exists():
        regular(witness, directory=True)
    for src in (package, handoff):
        regular(src)
    inventory = {}
    fixed = [("source/ASSIGN_Prediction_Package.zip", package), ("source/external-handoff.json",handoff)]
    for name in (TRACE, "events.jsonl"):
        if (attempt/name).exists():
            fixed.append((name, attempt/name))
    for name in ("completion.json", "process-observations.json", "process.log"):
        if (witness/name).exists():
            fixed.append(("evidence/"+name, witness/name))
    def entries():
        yield from fixed
        for folder in ("input","capture","chemistry"):
            yield from tree_files(attempt, Path(folder))
    with zipfile.ZipFile(output,"x",zipfile.ZIP_DEFLATED,allowZip64=True) as archive:
        names = set()
        for name, path in entries():
            safe_name(name)
            require(name.casefold() not in names, "DUPLICATE_RAW_ARCHIVE_MEMBER")
            names.add(name.casefold())
            initial = regular(path)
            h = hashlib.sha256()
            with path.open("rb") as original, archive.open(name, "w", force_zip64=True) as saved:
                identity = os.fstat(original.fileno())
                require(os.path.samestat(initial,identity), "ARCHIVE_FILE_CHANGED")
                for chunk in iter(lambda: original.read(1024*1024), b""):
                    h.update(chunk)
                    saved.write(chunk)
                final = os.fstat(original.fileno())
            require(identity.st_size == final.st_size and identity.st_mtime_ns == final.st_mtime_ns
                    and os.path.samestat(final, regular(path)), "ARCHIVE_FILE_CHANGED")
            inventory[name] = {"sha256":h.hexdigest(),"size":final.st_size}
        archive.writestr(RAW_MANIFEST, encoded({"schema":"assign.native-raw-inventory.v1", "members":inventory}))
    return inventory


def verify_witness(receipt, trace, witness, observations, completion):
    from .m22_standard_witness_validation import verify_standard_observations
    return verify_standard_observations(receipt, trace, witness, observations, completion)


def make_exchange(raw, inventory):
    """Build only from the sealed raw copy. Opaque objects never enter a trusted reader."""

    def get(name, maximum=FILE_BYTES):
        require(name in inventory and 0 < inventory[name]["size"] <= maximum, "RAW_EVIDENCE_MISSING_OR_OVERSIZE")
        value = raw.read(name)
        require(sha(value) == inventory[name]["sha256"], "RAW_MEMBER_CHANGED")
        return value

    trace_bytes = get(TRACE, 1024*1024)
    trace = strict_json(trace_bytes)
    require(trace.get("schema") == "assign.native-standard-trace.v1" and trace.get("status") == "COMPLETED",
            "STANDARD_ATTEMPT_INCOMPLETE")
    pkg = get("source/ASSIGN_Prediction_Package.zip", TRANSFER_BYTES)
    handoff = strict_json(get("source/external-handoff.json", 256*1024))
    require(trace["package_sha256"] == handoff["input_sha256"] == sha(pkg)
            and trace["specification_sha256"] == handoff["specification_sha256"]
            and trace["package_id"] == handoff["package_id"]
            and trace["research_id"] == handoff["research_id"], "STANDARD_INPUT_HANDOFF_CONFLICT")
    inputs = validate_inputs([("source.zip", pkg)])
    manifest = strict_json(inputs["manifest.json"])
    member_hashes = {name:sha(value) for name,value in inputs.items() if name not in {"manifest.json","checksums.sha256"}}
    checksums = "".join(sha(value)+"  "+name+"\n" for name,value in sorted(inputs.items()) if name!="checksums.sha256").encode()
    require(handoff.get("input_members") == manifest.get("member_hashes") == member_hashes
            and inputs.get("checksums.sha256") == checksums, "STANDARD_INPUT_MEMBER_INTEGRITY")
    del pkg
    require(all(("input/"+n in inventory and sha(value)==inventory["input/"+n]["sha256"])
                for n,value in inputs.items()), "STANDARD_EXTRACTED_INPUT_CONFLICT")
    require(trace["input_yaml_sha256"] == sha(inputs["input.yaml"])
            and trace["config_sha256"] == sha(inputs["prediction_config.json"]), "STANDARD_INPUT_CONFIG_CONFLICT")
    native = strict_json(inputs["run_manifest.json"])["native_cli"]
    require(native == trace["actual_command"] and scientific_command(native).get("--use_potentials") is True
            and trace["executed_seed"] == trace["requested_seed"] == 17, "STANDARD_ACTUAL_COMMAND_CONFLICT")
    live_manifest = {k:v["sha256"] for k,v in inventory.items() if k.startswith(OUT) and "/" not in k[len(OUT):]}
    require(live_manifest and trace["outputs"] == live_manifest, "STANDARD_OUTPUT_INVENTORY_CONFLICT")
    # Paths chosen for exchange are identical to their sealed raw original paths.
    files = {"input.yaml":inputs["input.yaml"],"manifest.json":inputs["manifest.json"],TRACE:trace_bytes,
             OBS:get(OBS,2*1024*1024),DONE:get(DONE,128*1024)}
    outputs, omitted = {}, {}
    expansion = [EXPANDED_BYTES]
    for name, label in MODEL_FILES.items():
        path = OUT + name
        if path not in live_manifest:
            continue
        require(sum(map(len, files.values())) + inventory[path]['size'] <= EXPANDED_BYTES,
                'STANDARD_EXCHANGE_EXPANSION_LIMIT')
        value = get(path)
        if name.endswith(".npz"):
            try:
                validate_inputs([(name,value)])
                read_arrays(value,expansion)
            except ValueError as exc:
                # Only a known dtype restriction may result in an opaque raw-only array.
                if str(exc) not in ("UNSUPPORTED_ARRAY_DTYPE", "NON_NUMERIC_OR_UNSUPPORTED_ARRAY"):
                    raise
                omitted[path] = str(exc)
                continue
        elif name.endswith(".json"):
            strict_json(value)
        outputs[label] = live_manifest[path]
        files[path] = value
    require({"coordinates_0","affinity","confidence_0"} <= outputs.keys(), "STANDARD_REQUIRED_OUTPUTS_MISSING")
    completion = strict_json(files[DONE])
    obs = strict_json(files[OBS])
    witness = {"schema":"assign.native-device-witness.v1","standard_observation_version":2,
               "execution_device":"GPU","observation":"MODEL_EXECUTION_DEVICE","run_id":trace["run_id"],
               "attempt_id":trace["attempt_id"],"input_yaml_sha256":trace["input_yaml_sha256"],"output_hashes":outputs,
               "pid":obs["pid"],"process_start_ticks":obs["process_start_ticks"],"gpu_uuid":obs["gpu_uuid"],
               "process_log_member":OBS,"process_log_sha256":sha(files[OBS]),
               "completion_member":DONE,"completion_sha256":sha(files[DONE])}
    files[WITNESS] = encoded(witness)
    receipt = {key:trace[key] for key in ("research_id","run_id","attempt_id","input_yaml_sha256","package_sha256",
                "specification_sha256","config_sha256","requested_seed","executed_seed","actual_command","checkpoint_sha256")}
    receipt.update(schema="assign.external-runtime-receipt.v2",status="COMPLETED",model="boltz2",
                   loaded_boltz_version=trace["loaded_boltz_version"],external_job_id=JOB,output_hashes=outputs,
                   execution_device="GPU",device_evidence={"member":WITNESS,"sha256":sha(files[WITNESS])},
                   trace_member=TRACE, trace_sha256=sha(trace_bytes))
    verify_witness(receipt, trace, witness, obs, completion)
    ctx = {"kind":"boltz_native","job_id":JOB,"registered_package_sha256":trace["package_sha256"],
           "runtime_receipt_member":RECEIPT}
    chem = trace["pose_chemistry"]
    if chem["status"] == "VERIFIED":
        material = {k:get("chemistry/"+v) for k,v in MEMBERS.items()}
        require(material["graph"] == get("capture/"+MEMBERS["graph"])
                and material["capture"] == get("capture/"+MEMBERS["capture"]), "STANDARD_CHEMISTRY_CAPTURE_CHANGED")
        require(trace["preprocessing"]["capture_sha256"] == sha(material["capture"])
                and trace["preprocessing"]["graph_sha256"] == sha(material["graph"]), "STANDARD_CAPTURE_TRACE_CONFLICT")
        mapping, derived = pose_material(material["capture"],material["graph"],files[OUT+"input_model_0.cif"],
            job=JOB,rank=0,input_sha256=trace["input_yaml_sha256"],**input_ligand(inputs["input.yaml"]))
        require(mapping.get("evidence_version")==2 and mapping["full_inchikey"]==trace["full_inchikey"]
                and mapping["run_id"]==trace["run_id"] and mapping["attempt_id"]==trace["attempt_id"],
                "STANDARD_POSE_CHEMISTRY_SCOPE")
        require(encoded(strict_json(material["map"])) == encoded({**mapping, "posed_sdf_sha256":sha(material["posed"])}),
                "STANDARD_POSE_CHEMISTRY_MAP_CONFLICT")
        verify_posed_sdf(derived,material["posed"])
        compiled = {"sample_index":0,"member":MEMBERS["posed"],"sha256":sha(material["posed"]),
                    "coordinates_sha256":outputs["coordinates_0"],"map_member":MEMBERS["map"],"map_sha256":sha(material["map"]),
                    "capture_member":MEMBERS["capture"],"graph_member":MEMBERS["graph"]}
        require(all(chem["attachment"].get(k)==v for k,v in compiled.items()), "STANDARD_POSE_CHEMISTRY_TRACE_CONFLICT")
        for k,v in MEMBERS.items():
            files["chemistry/"+v] = material[k]
        for k in ("member","map_member","capture_member","graph_member"):
            compiled[k] = "chemistry/"+compiled[k]
        ctx["native_pose_ligands"]=[compiled]
        receipt["pose_chemistry_sha256"]={"0":compiled["map_sha256"]}
    else:
        require(chem.get("status")=="SCIENTIFIC_LIMITATION" and chem.get("reason"), "STANDARD_CHEMISTRY_RESULT_MISSING")
        ctx["scientific_limitation"]={"pose_chemistry":chem["reason"]}
    files[RECEIPT] = encoded(receipt)
    files["prediction-import.json"] = encoded(ctx)
    # Assert receipt linkage without adding it to the independent reviewer allowlist.
    ev=read_evidence(files,ctx,JOB,{**outputs,"input_yaml":trace["input_yaml_sha256"]},research_id=trace["research_id"])
    require(ev["status"]=="DECLARED","STANDARD_ARCHIVE_CANNOT_GRANT_REVIEW")
    validate_inputs(files.items())
    return files, {"raw_only_arrays":omitted,"pose_chemistry_status":chem["status"],
                   "runtime_receipt_sha256":sha(files[RECEIPT]),"device_evidence_sha256":sha(files[WITNESS])}


def archive_attempt(*, attempt, package, handoff, witness_dir, destination):
    attempt, package, handoff, witness_dir, destination = map(Path,(attempt,package,handoff,witness_dir,destination))
    for source in (attempt,witness_dir):
        require(not destination.resolve().is_relative_to(source.resolve()), "ARCHIVE_OUTPUT_INSIDE_INPUT")
    destination.mkdir(exist_ok=False)
    raw_path = destination/(PREFIX+"_Raw.zip")
    exchange_path=destination/(PREFIX+"_Native_Result.zip")
    # Final names only appear after successful closes. On interruption retain partial files for reconciliation.
    raw_partial=raw_path.with_suffix(".zip.partial")
    inventory=seal_raw(raw_partial,attempt,package,handoff,witness_dir)
    raw_partial.rename(raw_path)
    with raw_path.open("rb") as raw_file:
        h=hashlib.sha256()
        for chunk in iter(lambda:raw_file.read(1024*1024),b""):
            h.update(chunk)
    report={"schema":"assign.standard-archive-review.v1","raw_name":raw_path.name,"raw_sha256":h.hexdigest(),
            "exchange_status":"BLOCKED","review_status":"AWAITING_INDEPENDENT_REVIEW"}
    try:
        with zipfile.ZipFile(raw_path) as raw:
            files,details=make_exchange(raw,inventory)
        partial=exchange_path.with_suffix(".zip.partial")
        with zipfile.ZipFile(partial,"x",zipfile.ZIP_DEFLATED) as exchange:
            for name,value in sorted(files.items()):
                exchange.writestr(zipfile.ZipInfo(name),value,compress_type=zipfile.ZIP_DEFLATED)
        require(partial.stat().st_size <= TRANSFER_BYTES, "STANDARD_EXCHANGE_TRANSFER_LIMIT")
        transport = partial.read_bytes()
        require(validate_inputs([(exchange_path.name,transport)]) == files, "STANDARD_EXCHANGE_REOPEN_MISMATCH")
        file_hash=sha(transport)
        report.update(details,exchange_status="READY_FOR_REVIEW",exchange_name=exchange_path.name,
                      exchange_sha256=file_hash,exchange_bytes=len(transport),
                      result_members_sha256=digest({n:sha(v) for n,v in files.items()}),
                      result_transfer_sha256=digest({exchange_path.name:{"size":len(transport),"sha256":file_hash}}))
        partial.rename(exchange_path)
    except (KeyError,ValueError,TypeError,OSError,zipfile.BadZipFile) as exc:
        code=str(exc)
        report["reason"] = code if re.fullmatch("[A-Z0-9_]{2,120}",code) else "STANDARD_EXCHANGE_EVIDENCE_INCOMPLETE"
    with (destination/"archive-review.json").open("xb") as out:
        out.write(encoded(report))
    return report


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ("attempt","package","handoff","witness-dir","destination"):
        parser.add_argument("--"+name,required=True,type=Path)
    report=archive_attempt(**vars(parser.parse_args()))
    print(json.dumps(report,sort_keys=True))
    return 0 if report["exchange_status"]=="READY_FOR_REVIEW" else 2


if __name__=="__main__":
    raise SystemExit(main())
