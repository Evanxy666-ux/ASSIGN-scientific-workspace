"""Native prediction execution evidence. Uploaded declarations and reviewed records are separate."""
import hashlib
import os
import re
from pathlib import PurePosixPath

from .m2_uploads import strict_json


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def trusted_receipt_hashes():
    """Deployment-owned hashes of independently reviewed execution receipts; never read from uploads."""
    value = os.environ.get("ASSIGN_REVIEWED_NATIVE_RECEIPTS_SHA256", "")
    hashes = value.split()
    require(len(hashes) <= 256 and all(re.fullmatch("[0-9a-f]{64}", item) for item in hashes),
            "NATIVE_RUNTIME_REVIEW_CONFIGURATION_INVALID")
    return frozenset(hashes)


def seed_number(value):
    return type(value) is int and 0 <= value < 2**31


def scientific_command(argv):
    """Only preserve Boltz options with scientific meaning; machine paths stay in the original receipt."""
    require(isinstance(argv, list) and 3 <= len(argv) <= 128
            and all(isinstance(t, str) and 0 < len(t) <= 512 for t in argv), "INVALID_NATIVE_EXECUTION_COMMAND")
    require(PurePosixPath(argv[0].replace("\\", "/")).name.lower() in {"boltz", "boltz.exe"}
            and argv[1] == "predict", "INVALID_NATIVE_EXECUTION_COMMAND")
    value_options = {"--model", "--seed", "--recycling_steps", "--sampling_steps", "--diffusion_samples",
                     "--sampling_steps_affinity", "--diffusion_samples_affinity"}
    flags = {"--use_potentials", "--affinity_mw_correction"}
    options = {}
    i = 3
    while i < len(argv):
        name, sep, attached = argv[i].partition("=")
        i += 1
        if name in value_options or name == "--out_dir":
            require(sep or i < len(argv), "INVALID_NATIVE_EXECUTION_COMMAND")
            value = attached if sep else argv[i]
            if not sep:
                i += 1
            require(bool(value) and not value.startswith("--"), "INVALID_NATIVE_EXECUTION_COMMAND")
            if name == "--out_dir":
                continue
            require(name not in options and re.fullmatch(r"[a-zA-Z0-9._-]{1,32}",value),
                    "INVALID_NATIVE_EXECUTION_COMMAND")
            options[name] = value
        elif name in flags:
            require(not sep and name not in options, "INVALID_NATIVE_EXECUTION_COMMAND")
            options[name] = True
        else:
            # An unrecognized switch could change scientific behavior. Never silently match it.
            raise ValueError("UNREVIEWED_NATIVE_EXECUTION_OPTION")
    return options


def read_evidence(files, context, job, hashes, *, research_id=None, reviewed=()):
    output_hashes = {k:v for k,v in hashes.items() if k != "input_yaml"}
    empty = {"status": "UNKNOWN", "requested_seed": None, "reported_executed_seed": None,
             "executed_seed": None, "verified_result_seed": None, "verified_model_version": None}
    member = context.get("runtime_receipt_member")
    if not member:
        return empty
    require(isinstance(member,str) and member in files and len(files[member]) <= 128*1024,
            "NATIVE_RUNTIME_RECEIPT_INVALID")
    raw = files[member]
    receipt = strict_json(raw)
    require(isinstance(receipt, dict) and receipt.get("schema") in {
            "assign.external-runtime-receipt.v1","assign.external-runtime-receipt.v2"}
            and receipt.get("status") == "COMPLETED" and receipt.get("external_job_id") == job
            and hashes.get("input_yaml") and receipt.get("input_yaml_sha256") == hashes["input_yaml"]
            and isinstance(receipt.get("loaded_boltz_version"), str)
            and re.fullmatch(r"[0-9A-Za-z.+-]{1,40}",receipt["loaded_boltz_version"]),
            "RUNTIME_RECEIPT_NOT_BOUND_TO_RESULT")
    receipt_hash = digest(raw)
    evidence = {**empty, "status":"DECLARED", "receipt_sha256":receipt_hash, "schema":receipt["schema"],
                "reported_model_version":receipt["loaded_boltz_version"]}
    # V1 covered affinity, with no run/attempt/seed/complete output or checkpoint contract.
    if receipt["schema"].endswith(".v1"):
        require(hashes.get("affinity") and receipt.get("affinity_output_sha256") == hashes["affinity"],
                "RUNTIME_RECEIPT_NOT_BOUND_TO_RESULT")
        return evidence
    require(research_id and receipt.get("research_id") == str(research_id)
            and receipt.get("model") == "boltz2" and receipt.get("output_hashes") == output_hashes
            and output_hashes and all(isinstance(receipt.get(k), str) and
                re.fullmatch(r"[A-Za-z0-9_.:-]{1,160}", receipt[k]) for k in ("run_id","attempt_id")),
            "RUNTIME_RECEIPT_NOT_BOUND_TO_RESULT")
    executed = receipt.get("executed_seed")
    requested = receipt.get("requested_seed")
    require(seed_number(executed) and (requested is None or seed_number(requested)), "INVALID_NATIVE_EXECUTION_SEED")
    command = scientific_command(receipt.get("actual_command"))
    require(command.get("--seed") == str(executed) and command.get("--model","boltz2") == "boltz2",
            "NATIVE_EXECUTION_SEED_CONFLICT")
    checkpoints = receipt.get("checkpoint_sha256")
    required = {"structure", "affinity"} if "affinity" in output_hashes else {"structure"}
    require(isinstance(checkpoints,dict) and required <= checkpoints.keys() <= {"structure","affinity"}
            and all(isinstance(v,str) and re.fullmatch("[0-9a-f]{64}",v) for v in checkpoints.values()),
            "NATIVE_CHECKPOINT_EVIDENCE_REQUIRED")
    trace = receipt.get("trace_member")
    require(isinstance(trace,str) and trace in files and trace != member and len(files[trace]) > 0
            and digest(files[trace]) == receipt.get("trace_sha256")
            and receipt["trace_sha256"] not in set(hashes.values()), "NATIVE_EXECUTION_TRACE_NOT_BOUND")
    evidence.update(run_id=receipt["run_id"], attempt_id=receipt["attempt_id"], model=receipt["model"],
                    requested_seed=requested, reported_executed_seed=executed, checkpoint_sha256=checkpoints,
                    command_scientific_options=command, trace_sha256=receipt["trace_sha256"],
                    input_yaml_sha256=hashes["input_yaml"],output_hashes=output_hashes)
    for name in ("package_sha256", "specification_sha256", "config_sha256"):
        if name in receipt:
            require(isinstance(receipt[name],str) and re.fullmatch("[0-9a-f]{64}",receipt[name]),
                    "INVALID_NATIVE_SPECIFICATION_REFERENCE")
            evidence[name] = receipt[name]
    if receipt_hash in reviewed:
        evidence.update(status="INDEPENDENTLY_REVIEWED", executed_seed=executed, verified_result_seed=executed,
                        verified_model_version=receipt["loaded_boltz_version"])
    return evidence
