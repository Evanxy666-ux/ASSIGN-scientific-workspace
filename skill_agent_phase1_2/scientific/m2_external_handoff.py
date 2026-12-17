"""Versioned, offline handoff for an unexecuted prediction specification."""
from .contracts import digest
from .m22_native_provenance import scientific_command

CONTRACT = "assign.external-prediction-handoff.v1"
STANDARD_CONTRACT = "assign.external-prediction-handoff.v2"
IDENTITY_FIELDS = ("protocol", "research_id", "molecule", "construct", "guidance", "seed")
CONFIG_OPTIONS = {
    "seed": "--seed", "recycling": "--recycling_steps", "sampling": "--sampling_steps",
    "samples": "--diffusion_samples", "affinity_sampling": "--sampling_steps_affinity",
    "affinity_samples": "--diffusion_samples_affinity",
}


def execution_settings(config, run):
    """Pin normalized scientific arguments; machine paths and packaging IDs live in the receipt."""
    options = scientific_command(run["native_cli"])
    expected = {"--model": "boltz2", **{name: str(config[key]) for key, name in CONFIG_OPTIONS.items()}}
    for key, flag in (("potentials", "--use_potentials"), ("mw_correction", "--affinity_mw_correction")):
        if type(config[key]) is not bool:
            raise ValueError("NATIVE_SPECIFICATION_CONFIG_MISMATCH")
        if config[key]:
            expected[flag] = True
    if (config["protocol"] != "STANDARD" or run["model"] != "boltz2"
            or run["expected_boltz_version"] != "2.2.1" or options != expected
            or run["native_cli"][:3] != ["boltz", "predict", "input.yaml"]):
        raise ValueError("NATIVE_SPECIFICATION_CONFIG_MISMATCH")
    return {"model": run["model"], "expected_boltz_version": run["expected_boltz_version"],
            "scientific_options": options}


def validate_standard_contract(manifest, config, run):
    if (manifest.get("specification_version") != 2 or manifest["protocol"] != "STANDARD"
            or config["guidance"] != manifest["guidance"]["mode"] or config["seed"] != manifest["seed"]
            or execution_settings(config, run) != manifest["native_execution"]):
        raise ValueError("NATIVE_SPECIFICATION_CONFIG_MISMATCH")


def specification(manifest):
    result = {key: manifest[key] for key in IDENTITY_FIELDS}
    version = manifest.get("specification_version", 1)
    if version == 1:
        return result
    if version != 2 or result["protocol"] != "STANDARD":
        raise ValueError("UNKNOWN_PREDICTION_SPECIFICATION_VERSION")
    hashes = manifest["member_hashes"]
    # Input YAML covers chains, binder, guidance and native file references. Referenced
    # mapping, MSA and template bytes must also be bound independently of their filenames.
    science_inputs = {name: value for name, value in hashes.items()
                      if name in ("input.yaml", "residue-mapping.json", "template.cif") or name.startswith("msa.")}
    if not {"input.yaml", "residue-mapping.json"} <= science_inputs.keys():
        raise ValueError("NATIVE_SPECIFICATION_INPUT_INCOMPLETE")
    return {**result, "schema": "assign.native-scientific-spec.v2",
            "input_hashes": science_inputs, "execution": manifest["native_execution"]}


def pending(research_id, package_id, package_hash, manifest, *, registered_construct_id=None):
    spec = specification(manifest)
    if spec["research_id"] != str(research_id):
        raise ValueError("PREDICTION_HANDOFF_RESEARCH_MISMATCH")
    return {
        **({"registered_construct_id": str(registered_construct_id)}
           if manifest.get("specification_version") == 2 and registered_construct_id else {}),
        "contract": STANDARD_CONTRACT if manifest.get("specification_version") == 2 else CONTRACT,
        "state": "AWAITING_EXTERNAL_RESULT", "research_id": str(research_id),
        "package_id": str(package_id), "input_sha256": package_hash,
        "specification_sha256": digest(spec), "specification": spec,
        "input_members": manifest["member_hashes"], "input_qualification": manifest["qualification"],
        "authorization": None, "external_job_id": None, "attempt_id": None, "checkpoint": None,
        "execution_environment": None, "output_sha256": None, "transfer_manifest": None,
        "gpu_executions": 0, "protocol_limits": manifest["limits"],
    }
