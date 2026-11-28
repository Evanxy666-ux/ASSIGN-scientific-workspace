"""Version-bound child of the Stage 4 supervisor. Importing this module does not load Boltz or Torch.

The operator supplies a separately approved request digest through the supervisor. No code or
authority inside the uploaded package is executable. A real execution is exclusive and single-use.
"""
import argparse
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
import hashlib
from importlib.metadata import distribution
import io
import json
import os
from pathlib import Path
import platform
import re
import socket
import sys
import time
from unittest.mock import patch
from zipfile import ZipFile

from .m22_native_capture import MAIN_SHA, YAML_SHA, capture_when_parsed
from .m22_native_pose_chemistry import MEMBERS, SOURCE, encoded, require, sha
from .m22_standard_witness_validation import approved_runtime
from .m2_uploads import Expansion, strict_json, zip_members

PINNED = {
    "main.py": MAIN_SHA, "data/parse/yaml.py": YAML_SHA, "data/parse/schema.py": SOURCE["schema_sha256"],
    "data/write/writer.py": SOURCE["writer_sha256"],
    "model/models/boltz2.py": "c3f21a4c5e31bdcb81709da131b201944c48d11e00e52aaadd15b3e2512568ab",
}
P2_FILES = {"model/potentials/potentials.py", "model/modules/diffusionv2.py", "data/feature/featurizerv2.py"}
WEIGHTS = {
    "boltz2_conf.ckpt": "090e82ac8c92f5e943fa1b39e7410a44027bea7243c0bbb3caa67a77fc1428e1",
    "boltz2_aff.ckpt": "dcc5cd3722b1c9eaa34267e4ae32f55cbbf1963f4c19319381ccfa30fdd2ca9e",
}
OPTIONS = ["boltz", "predict", "input.yaml", "--model", "boltz2", "--seed", "17", "--out_dir", "results",
           "--recycling_steps", "3", "--sampling_steps", "200", "--diffusion_samples", "1",
           "--sampling_steps_affinity", "200", "--diffusion_samples_affinity", "3", "--use_potentials"]
PACKAGE_FILES = {"protein.fasta", "ligand.smi", "residue-mapping.json", "msa.a3m", "run_manifest.json",
                 "run_instructions.md", "manifest.json", "checksums.sha256", "input.yaml", "prediction_config.json"}
SHA256 = re.compile("[0-9a-f]{64}")


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def hash_file(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def write_record(path, value):
    with path.open("xb") as stream:
        stream.write(encoded(value))


def validate_request(raw, expected_hash):
    require(SHA256.fullmatch(expected_hash) and sha(raw) == expected_hash, "STANDARD_APPROVAL_PIN_MISMATCH")
    req = strict_json(raw)
    require(isinstance(req, dict) and req.get("schema") == "assign.native-standard-execution.v1"
            and req.get("phase") == "STAGE4" and req.get("attempt_id") == "attempt_0001"
            and req.get("native_cli") == OPTIONS and req.get("wall_seconds") in (3600, 5400)
            and req.get("server") == "paratera", "STANDARD_STAGE4_APPROVAL_REQUIRED")
    for key in ("run_id", "research_id", "package_id", "construct_id"):
        require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}", req.get(key, "")), "STANDARD_APPROVAL_ID_INVALID")
    require(re.fullmatch(r"[A-Z]{14}-[A-Z]{10}-[A-Z]", req.get("full_inchikey", ""))
            and isinstance(req.get("molecule_id"), str) and req["molecule_id"]
            and type(req.get("heavy_atoms")) is int and 0 < req["heavy_atoms"] <= 128
            and re.fullmatch(r"GPU-[0-9a-fA-F-]{36}", req.get("gpu_uuid", "")), "STANDARD_APPROVAL_ID_INVALID")
    for key in ("package_sha256", "handoff_sha256", "specification_sha256", "sequence_sha256", "msa_sha256",
                "wrapper_sha256", "bundle_sha256", "p1_sha256", "p2a_sha256", "p2b_sha256"):
        require(SHA256.fullmatch(req.get(key, "")), "STANDARD_APPROVAL_DIGEST_REQUIRED")
    reviewed_sources = req.get("source_sha256")
    require(isinstance(reviewed_sources, dict) and reviewed_sources.keys() == P2_FILES and
            all(SHA256.fullmatch(v) for v in reviewed_sources.values()), "STANDARD_P2_SOURCE_REVIEW_REQUIRED")
    expiry = datetime.fromisoformat(req["authorized_until"].replace("Z", "+00:00"))
    require(expiry.tzinfo and datetime.now(timezone.utc) < expiry, "STANDARD_APPROVAL_EXPIRED")
    return req


def validate_package(package, handoff_raw, req):
    from .m2_external_handoff import pending, validate_standard_contract

    require(len(package) <= 16 * 1024**2 and sha(package) == req["package_sha256"]
            and sha(handoff_raw) == req["handoff_sha256"], "STANDARD_APPROVED_PACKAGE_MISMATCH")
    with ZipFile(io.BytesIO(package)) as bundle:
        infos = bundle.infolist()
        require(len(infos) == len(PACKAGE_FILES) and {i.filename for i in infos} == PACKAGE_FILES
                and sum(i.file_size for i in infos) <= 16 * 1024**2, "STANDARD_UNEXPECTED_PACKAGE_MEMBERS")
        files = dict(zip_members(bundle, Expansion()))
    manifest = strict_json(files["manifest.json"])
    run, config = (strict_json(files[n]) for n in ("run_manifest.json", "prediction_config.json"))
    member_hashes = {k: sha(v) for k, v in files.items() if k not in ("manifest.json", "checksums.sha256")}
    require(manifest.get("specification_version") == 2 and manifest["member_hashes"] == member_hashes
            and files["checksums.sha256"] == "".join(f"{sha(files[k])}  {k}\n" for k in sorted(files)
                                                     if k != "checksums.sha256").encode(),
            "STANDARD_SPEC_OR_MEMBER_HASH_MISMATCH")
    validate_standard_contract(manifest, config, run)
    handoff = strict_json(handoff_raw)
    require(handoff == pending(req["research_id"], req["package_id"], req["package_sha256"], manifest,
                               registered_construct_id=req["construct_id"])
            and handoff["specification_sha256"] == req["specification_sha256"]
            and run["native_cli"] == req["native_cli"] == OPTIONS, "STANDARD_EXECUTION_SPEC_CONFLICT")
    mol, construct = manifest["molecule"], manifest["construct"]
    require(mol["id"] == req["molecule_id"] and mol["role"] == "PARENT"
            and mol["full_inchikey"] == req["full_inchikey"] and mol["heavy_atoms"] == req["heavy_atoms"]
            and handoff.get("registered_construct_id") == req["construct_id"]
            and construct["sequence_sha256"] == req["sequence_sha256"]
            and manifest["seed"] == 17
            and manifest["guidance"]["mode"] == "UNCONSTRAINED" and manifest["protocol"] == "STANDARD"
            and member_hashes["msa.a3m"] == req["msa_sha256"], "STANDARD_RESEARCH_SCOPE_MISMATCH")
    native_input = strict_json(files["input.yaml"])  # Exact Standard web package encoding.
    chains = native_input["sequences"]
    require(len(chains) == 2 and set(chains[0]) == {"protein"} and set(chains[1]) == {"ligand"},
            "STANDARD_INVALID_NATIVE_CHAINS")
    protein = chains[0]["protein"]
    require(protein["id"] == "A" and protein["msa"] == "msa.a3m"
            and sha(protein["sequence"].encode()) == req["sequence_sha256"]
            and chains[1]["ligand"] == {"id": "B", "smiles": mol["smiles"]}
            and native_input["properties"] == [{"affinity": {"binder": "B"}}]
            and not native_input.get("constraints") and not native_input.get("templates")
            and strict_json(files["residue-mapping.json"]) == list(range(1, len(protein["sequence"]) + 1)),
            "STANDARD_INVALID_NATIVE_BINDING")
    return files


def installed_runtime():
    """Read build metadata without initializing a CUDA device or executing a kernel."""
    import torch

    torch_dist = distribution("torch")
    environment = {"python_version": platform.python_version(), "python_executable": os.path.realpath(sys.executable),
                   "boltz_version": distribution("boltz").version, "torch_distribution": torch_dist.version,
                   "torch_version": str(torch.__version__), "torch_cuda_build": torch.version.cuda}
    require(approved_runtime(environment)
            and Path(torch.__file__).resolve() == Path(torch_dist.locate_file("torch/__init__.py")).resolve(),
            "STANDARD_INSTALLED_VERSION_MISMATCH")
    return environment


def validate_runtime(req):
    require(os.name == "posix" and os.environ.get("ASSIGN_STANDARD_SUPERVISOR_PID") == str(os.getppid())
            and socket.gethostname() == req.get("hostname") and os.environ.get("CUDA_VISIBLE_DEVICES") == req["gpu_uuid"]
            and os.path.realpath(sys.executable) == os.path.realpath(req["interpreter"])
            and sha(Path(__file__).read_bytes()) == req["wrapper_sha256"], "STANDARD_SUPERVISED_CHILD_REQUIRED")
    environment = installed_runtime()
    dist = distribution("boltz")
    for name, expected in {**PINNED, **req["source_sha256"]}.items():
        require(hash_file(Path(dist.locate_file("boltz/" + name))) == expected, "STANDARD_INSTALLED_SOURCE_MISMATCH")
    cache = Path(os.environ.get("BOLTZ_CACHE", "")).resolve(strict=True)
    require(cache == Path("/data/boltz/weights") and (cache/"mols").is_dir()
            and (cache/"mols.tar").is_file(), "STANDARD_OFFLINE_CACHE_REQUIRED")
    for name, expected in WEIGHTS.items():
        require(hash_file(cache/name) == expected, "STANDARD_CHECKPOINT_HASH_MISMATCH")
    return cache, environment


def guard_preprocessing(output, capture_dir, state, req, yaml_hash):
    state.check()
    raw = (capture_dir / MEMBERS["capture"]).read_bytes()
    require(sha(raw) == state.capture_sha256 and hash_file(capture_dir/MEMBERS["graph"]) == state.graph_sha256,
            "STANDARD_CAPTURE_MEMBER_CHANGED")
    capture = strict_json(raw)
    atoms = capture["named_atoms"]
    require(capture.get("run_id") == req["run_id"] and capture.get("attempt_id") == req["attempt_id"]
            and capture.get("input_yaml_sha256") == yaml_hash and capture.get("graph_sha256") == state.graph_sha256
            and capture.get("full_inchikey") == req["full_inchikey"] and capture.get("ligand_chain") == "B"
            and capture.get("job_id") == "input" and capture.get("evidence_version") == 2
            and len(atoms) == req["heavy_atoms"]
            and {a.get("rdkit_index") for a in atoms} == set(range(len(atoms)))
            and all(type(a.get("structure_index")) is int and a["structure_index"] >= 0 for a in atoms)
            and len({a["structure_index"] for a in atoms}) == len(atoms), "STANDARD_CAPTURE_BINDING_FAILED")
    require(capture.get("constraint_coverage", {}).get("covered_chiral_centers", 0) > 0,
            "STANDARD_NO_VERIFIED_LIGAND_CHIRAL_CONSTRAINT")
    manifest = output/"processed"/"manifest.json"
    persisted = strict_json(manifest.read_bytes())
    records = persisted["records"] if isinstance(persisted, dict) else persisted
    require(isinstance(records, list) and len(records) == 1, "STANDARD_SINGLE_RECORD_REQUIRED")
    rec = records[0]
    chains = {c["chain_name"]: c for c in rec["chains"]}
    require(rec["id"] == capture["job_id"] and len(rec["chains"]) == 2 and set(chains) == {"A", "B"}
            and chains["A"]["mol_type"] == 0 and chains["B"]["mol_type"] == 3
            and int(chains["A"]["num_residues"]) == req["sequence_length"]
            and chains["B"]["num_residues"] == 1 and (rec.get("affinity") or {}).get("chain_id") == chains["B"]["chain_id"],
            "STANDARD_PROCESSED_MANIFEST_MISMATCH")
    require(chains["A"].get("msa_id") == "input_0", "STANDARD_PROCESSED_MSA_MISMATCH")
    intermediates = ("structures/input.npz", "constraints/input.npz", "msa/input_0.npz", "mols/input.pkl")
    paths = {name: output/"processed"/name for name in intermediates}
    require(all(p.is_file() and not p.is_symlink() and p.stat().st_size for p in paths.values()),
            "STANDARD_PREPROCESSING_OUTPUT_MISSING")
    return {"processed_sha256": {name: hash_file(p) for name, p in paths.items()},
            "manifest_sha256": hash_file(manifest), "capture_sha256": state.capture_sha256,
            "graph_sha256": state.graph_sha256, "coverage": capture["constraint_coverage"],
            "enters": state.entered, "failures": state.failures, "successes": state.completed}


@contextmanager
def native_observers(native, state, root, capture_dir, req, trace, cache, journal):
    """Instrument the single CLI process. Hooks restore the exact original descriptors on exit."""
    original_process, original_seed = native.process_inputs, native.seed_everything
    original_load = native.Boltz2.load_from_checkpoint
    original_predict = native.Trainer.predict
    loaded = []
    inputs = root/"input"
    yaml_path = inputs/"input.yaml"
    output = inputs/"results"/"boltz_results_input"

    def process(**kw):
        require([Path(v).resolve() for v in kw["data"]] == [yaml_path],
                "STANDARD_ONE_NATIVE_INPUT_REQUIRED")
        require(kw["boltz2"] and not kw["use_msa_server"] and kw["out_dir"].resolve() == output
                and not (output/"processed").exists() and not (output/"predictions").exists()
                and not trace.get("preprocessing") and kw.get("preprocessing_threads", 1) == 1,
                "STANDARD_FRESH_PREPROCESSING_REQUIRED")
        result = original_process(**kw)
        trace["preprocessing"] = guard_preprocessing(output, capture_dir, state, req, trace["input_yaml_sha256"])
        journal("PREPROCESSING_VERIFIED", trace["preprocessing"])
        return result

    def seed(value, *args, **kw):
        require(value == req["requested_seed"] and trace.get("executed_seed") is None, "STANDARD_SEED_MISMATCH")
        actual = original_seed(value, *args, **kw)
        require(actual == value, "STANDARD_NATIVE_SEED_FAILED")
        trace["executed_seed"] = actual
        journal("SEED_SET", {"seed": actual})
        return actual

    def offline_only(path):
        require(path.resolve() == cache and (cache/"mols").is_dir()
                and all((cache/n).is_file() for n in WEIGHTS), "STANDARD_OFFLINE_CACHE_REQUIRED")

    def load(path, **kw):
        stage_names = list(WEIGHTS)
        i = len(trace["stages"])
        require(i < 2 and trace.get("preprocessing") and trace.get("executed_seed") == 17,
                "STANDARD_MODEL_GATE_NOT_VERIFIED")
        phase = ("structure", "affinity")[i]
        path = Path(path)
        args, steering = kw["predict_args"], kw["steering_args"]
        require(path.resolve() == cache/stage_names[i] and steering["fk_steering"] is (i == 0)
                and steering["physical_guidance_update"] is (i == 0)
                and steering["contact_guidance_update"] is (i == 0)
                and steering["num_particles"] == 3 and args["recycling_steps"] == (3,5)[i]
                and args["sampling_steps"] == 200 and args["diffusion_samples"] == (1,3)[i]
                and (i == 0 or (args["max_parallel_samples"] == 1 and kw["affinity_mw_correction"] is False)),
                "STANDARD_NATIVE_STAGE_CONFIG_MISMATCH")
        observed = {"stage": phase, "steering": dict(steering), "prediction": dict(args),
                    "checkpoint_sha256": WEIGHTS[stage_names[i]], "at": timestamp()}
        if phase == "affinity":
            observed["affinity_mw_correction"] = kw["affinity_mw_correction"]
        journal("MODEL_LOAD_START", observed)
        model = original_load(path, **kw)
        trace["stages"].append(observed)
        loaded.append(id(model))
        return model

    def predict(trainer, model, *args, **kw):
        require(loaded and loaded[-1] == id(model), "STANDARD_NATIVE_MODEL_IDENTITY")
        stage = trace["stages"][-1]
        require("started_unix" not in stage, "STANDARD_DUPLICATE_STAGE")
        stage["started_unix"] = time.time()
        journal("MODEL_PREDICT_START", {"stage": stage["stage"], "started_unix": stage["started_unix"]})
        try:
            result = original_predict(trainer, model, *args, **kw)
            stage["status"] = "COMPLETED"
            return result
        except BaseException:
            stage["status"] = "FAILED"
            raise
        finally:
            stage["finished_unix"] = time.time()
            journal("MODEL_PREDICT_EXIT", {"stage": stage["stage"], "finished_unix": stage["finished_unix"],
                                           "status": stage["status"]})

    with ExitStack() as stack:
        for target, name, replacement in ((native, "process_inputs", process), (native, "seed_everything", seed),
                                          (native, "download_boltz2", offline_only), (native.Trainer, "predict", predict),
                                          (native.Boltz2, "load_from_checkpoint", staticmethod(load))):
            stack.enter_context(patch.object(target, name, replacement))
        yield


def run_native(req, files, root, cache, environment):
    from boltz import main as native
    from .m22_native_pose_chemistry import export_pose
    root.mkdir(mode=0o700, exist_ok=False)
    inputs = root/"input"
    inputs.mkdir()
    for name, data in files.items():
        with (inputs/name).open("xb") as stream:
            stream.write(data)
    capture_dir = root/"capture"
    req = {**req, "requested_seed": 17,
           "sequence_length": len(strict_json(files["residue-mapping.json"]))}
    trace = {k: req[k] for k in ("run_id","attempt_id","research_id","molecule_id","full_inchikey","construct_id",
                                 "package_id","package_sha256","specification_sha256","requested_seed","gpu_uuid")}
    trace.update(schema="assign.native-standard-trace.v1", actual_command=req["native_cli"], os_argv=sys.orig_argv,
                 loaded_boltz_version=environment["boltz_version"], runtime_environment=environment,
                 cuda_visible_devices=os.environ["CUDA_VISIBLE_DEVICES"],
                 source_sha256={**PINNED, **req["source_sha256"]}, authorization_sha256=req["authorization_sha256"],
                 started_utc=timestamp(), pid=os.getpid(), status="RUNNING", executed_seed=None, stages=[],
                 process_start_ticks=int(Path("/proc/self/stat").read_text().rsplit(")", 1)[1].split()[19]),
                 input_yaml_sha256=sha(files["input.yaml"]), config_sha256=sha(files["prediction_config.json"]),
                 checkpoint_sha256=dict(zip(("structure", "affinity"), WEIGHTS.values())))
    prior_cwd = Path.cwd()

    def journal(event, payload):
        with (root/"events.jsonl").open("ab") as stream:
            stream.write(encoded({"event": event, "pid": os.getpid(), "at": timestamp(), "payload": payload}))
            stream.flush()
            os.fsync(stream.fileno())

    try:
        journal("ATTEMPT_START", {"run_id": req["run_id"], "attempt_id": req["attempt_id"]})
        os.chdir(inputs)
        with capture_when_parsed(inputs/"input.yaml", capture_dir, run_id=req["run_id"],
                                 attempt_id=req["attempt_id"], stage3b=True) as state:
            with native_observers(native, state, root, capture_dir, req, trace, cache, journal):
                native.cli.main(args=req["native_cli"][1:], standalone_mode=False)
        require(len(trace["stages"]) == 2 and all(s.get("status") == "COMPLETED" for s in trace["stages"]),
                "STANDARD_BOTH_MODEL_STAGES_REQUIRED")
        predictions = inputs/"results"/"boltz_results_input"/"predictions"/"input"
        cif = predictions/"input_model_0.cif"
        require(cif.is_file() and (predictions/"affinity_input.json").is_file()
                and (predictions/"confidence_input_model_0.json").is_file(), "STANDARD_NATIVE_OUTPUT_MISSING")
        trace["outputs"] = {f.relative_to(root).as_posix(): hash_file(f)
                            for f in sorted(predictions.iterdir()) if f.is_file() and not f.is_symlink()}
        try:
            require(not cif.is_symlink(), "STANDARD_UNEXPECTED_LINK")
            descriptor = export_pose(root/"chemistry", input_path=inputs/"input.yaml",
                                     graph_path=capture_dir/MEMBERS["graph"], capture_path=capture_dir/MEMBERS["capture"],
                                     cif_path=cif, rank=0)
            trace["pose_chemistry"] = {"status": "VERIFIED", "attachment": descriptor}
        except ValueError as exc:
            trace["pose_chemistry"] = {"status": "SCIENTIFIC_LIMITATION", "reason": str(exc)}
        trace["status"] = "COMPLETED"
    except BaseException as exc:
        trace["status"] = "FAILED"
        trace["error_type"] = type(exc).__name__
        if re.fullmatch(r"[A-Z][A-Z0-9_]{1,140}", str(exc)):
            trace["error_code"] = str(exc)
        raise
    finally:
        os.chdir(prior_cwd)
        trace["finished_utc"] = timestamp()
        write_record(root/"trace.json", trace)
    return trace


def check_engineering_writers(native, processed, root):
    """Call the unmodified installed writer twice on the SAME synthetic CPU tensors. No prediction."""
    import torch
    from boltz.data.types import StructureV2
    require(torch.cuda.is_initialized() is False, "STANDARD_CPU_REHEARSAL_ONLY")
    record = native.Manifest.load(processed/"manifest.json").records[0]
    structure = StructureV2.load(processed/"structures"/"input.npz").remove_invalid_chains()
    n = len(structure.atoms)
    coordinates = torch.arange(3*n, dtype=torch.float32, device="cpu").reshape(1,n,3) / 10
    predictions = {"exception":False, "coords":coordinates, "masks":torch.ones((1,n), dtype=torch.bool)}
    affinity = {"exception":False,"affinity_pred_value":torch.tensor(0.25),"affinity_probability_binary":torch.tensor(0.75)}
    checks = []
    for name in ("writer-a","writer-b"):
        out = root/name
        native.BoltzWriter(processed/"structures", out, boltz2=True).write_on_batch_end(
            None, None, predictions, [], {"record":[record]}, 0, 0)
        native.BoltzAffinityWriter(processed/"structures", out).write_on_batch_end(
            None, None, affinity, [], {"record":[record]}, 0, 0)
        checks.append({leaf: hash_file(out/"input"/leaf) for leaf in ("input_model_0.cif","affinity_input.json")})
    require(checks[0] == checks[1], "STANDARD_FIXED_WRITER_OUTPUT_CHANGED")
    return checks[0]


def rehearsal_cli(argv):
    """P2A uses only built-in synthetic data and the real parser, with no model or Trainer call."""
    parser = argparse.ArgumentParser(description="CPU rehearsal with a fixed non-private fixture")
    parser.add_argument("--destination", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True)
    args = parser.parse_args(argv)
    require(os.environ.get("CUDA_VISIBLE_DEVICES") == "", "STANDARD_CPU_REHEARSAL_ONLY")
    cache = args.cache.resolve(strict=True)
    require((cache/"mols").is_dir(), "STANDARD_OFFLINE_CACHE_REQUIRED")

    from boltz import main as native
    from rdkit import Chem
    root = args.destination.absolute()
    root.mkdir(mode=0o700, exist_ok=False)
    sequence, smiles = "AGGA", "C[C@H](F)Cl"
    molecule = Chem.MolFromSmiles(smiles)
    scope = {"run_id":"engineering-rehearsal","attempt_id":"cpu-1","heavy_atoms":molecule.GetNumHeavyAtoms(),
             "sequence_length":len(sequence),"full_inchikey":Chem.MolToInchiKey(molecule)}
    inputs, capture_dir, output = root/"input", root/"capture", root/"processed-output"
    inputs.mkdir()
    yaml = inputs/"input.yaml"
    yaml.write_bytes(encoded({"version":1,"sequences":[{"protein":{"id":"A","sequence":sequence,"msa":"msa.a3m"}},
                                            {"ligand":{"id":"B","smiles":smiles}}],
                              "properties":[{"affinity":{"binder":"B"}}]}))
    (inputs/"msa.a3m").write_text(">engineering\n" + sequence + "\n", encoding="ascii")
    cwd = Path.cwd()
    try:
        os.chdir(inputs)
        with capture_when_parsed(yaml, capture_dir, run_id=scope["run_id"], attempt_id=scope["attempt_id"],
                                 stage3b=True) as state:
            native.process_inputs(data=[yaml], out_dir=output, ccd_path=cache/"ccd.pkl", mol_dir=cache/"mols",
                                  msa_server_url="", msa_pairing_strategy="greedy", use_msa_server=False,
                                  boltz2=True, preprocessing_threads=1)
            result = guard_preprocessing(output, capture_dir, state, scope, hash_file(yaml))
    finally:
        os.chdir(cwd)
    writers = check_engineering_writers(native, output/"processed", root)
    write_record(root/"rehearsal.json", {"schema":"assign.native-standard-cpu-rehearsal.v1",
                                         "fixed_cpu_writer_outputs":writers,
                                         "engineering_only":True, "source_sha256":hash_file(Path(native.__file__)),
                                         "preprocessing":result, "prediction_count":0})


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["rehearse"]:
        return rehearsal_cli(argv[1:])
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("authorization", "authorization-sha256", "package", "handoff", "attempt-dir"):
        parser.add_argument("--" + key, required=True)
    args = parser.parse_args(argv)
    req = validate_request(Path(args.authorization).read_bytes(), args.authorization_sha256)
    cache, environment = validate_runtime(req)
    root = Path(args.attempt_dir).absolute()
    require(root == Path("/mnt/projects/assign_native_validation")/req["package_id"]/req["attempt_id"]
            and root.parent.resolve(strict=True) == root.parent and not root.exists(),
            "STANDARD_NEW_APPROVED_ATTEMPT_REQUIRED")
    package_path, handoff_path = Path(args.package), Path(args.handoff)
    require(0 < package_path.stat().st_size <= 16*1024**2 and 0 < handoff_path.stat().st_size <= 128*1024,
            "STANDARD_TRANSFER_SIZE_LIMIT")
    files = validate_package(package_path.read_bytes(), handoff_path.read_bytes(), req)
    req["authorization_sha256"] = args.authorization_sha256
    run_native(req, files, root, cache, environment)


if __name__ == "__main__":
    main()
