"""Standalone fixed-action Linux wrapper; importing it never starts a process.

Deployment is a separate authorized operation. An existing, non-symlink job root,
registered wrapper/package hashes, versioned budget authorization and qualified
single-job consumer are mandatory. Never calls the historical 12-job gate,
execute(), or launcher main().
"""
import base64
import ast
import csv
from datetime import datetime, timezone
import hashlib
import json
import os
import platform
from pathlib import Path, PurePosixPath
import re
import signal
import subprocess
import sys
import time
import traceback

def _deployment_configuration():
    if globals().get("__package__") == "skill_agent_phase1_2.scientific":
        from .cloud_deployment import DEPLOYMENT
        return json.loads(DEPLOYMENT.raw_bytes), DEPLOYMENT.sha256
    raw = globals().get("_ASSIGN_DEPLOYMENT_BYTES")
    expected = globals().get("_ASSIGN_DEPLOYMENT_SHA256")
    if raw is None:
        # Only our detached children use this fixed-location, hash-only option.
        if len(sys.argv) < 3 or sys.argv[1] != "--deployment-sha256":
            raise ValueError("HASH_BOUND_DEPLOYMENT_BOOTSTRAP_REQUIRED")
        expected = sys.argv[2]
        del sys.argv[1:3]
        path = Path(__file__).resolve().parent / "cloud_deployment_v1.json"
        if path.is_symlink():
            raise ValueError("DEPLOYMENT_MANIFEST_SYMLINK_FORBIDDEN")
        raw = path.read_bytes()
    if not isinstance(raw, bytes) or len(raw) > 16384 or not isinstance(expected, str) or re.fullmatch("[a-f0-9]{64}", expected) is None or hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError("DEPLOYMENT_MANIFEST_HASH_MISMATCH")
    data = json.loads(raw)
    parent = Path(__file__).resolve().parent
    control = Path(data["storage"]["job_root"]) / "_control"
    versioned = parent.parent == control / 'jobs' and re.fullmatch(r'd2-[a-f0-9]{64}-iv-[a-f0-9]{32}', parent.name)
    if data.get("schema_version") != 1 or not (parent == control or versioned):
        raise ValueError("DEPLOYMENT_WRAPPER_LOCATION_MISMATCH")
    return data, expected


_DEPLOYMENT, DEPLOYMENT_MANIFEST_SHA256 = _deployment_configuration()
HOST = _DEPLOYMENT["host_alias"]
PYTHON = _DEPLOYMENT["environment"]["python"]
CACHE = _DEPLOYMENT["environment"]["chemistry_and_weights_cache"]
SITE_PACKAGES = _DEPLOYMENT["environment"]["site_packages"]
JOB_ROOT = Path(_DEPLOYMENT["storage"]["job_root"])
WRAPPER = (Path(__file__).resolve() if globals().get('__package__') != 'skill_agent_phase1_2.scientific'
           else JOB_ROOT / '_control/remote_boltz_wrapper.py')
REGISTRATION = WRAPPER.parent / 'registration.json'
TERMINAL = {"COMPLETED", "FAILED", "CANCELLED"}
KILL_SIGNAL = getattr(signal, "SIGKILL", 9)
IDENTITY = ("job_id", "attempt_id", "scientific_key")
OWNERSHIP = ("pid", "process_start_time", "host_boot_id", "process_group", "host_id", "gpu_uuid", "submission_key")
MAX_ARTIFACT_BYTES = 32 * 1024 * 1024
MAX_REQUEST_BYTES = 2 * 1024 * 1024
MAX_REGISTRATION_BYTES = 8 * 1024 * 1024
INSTANCE_TIME_ACCEPTED_V1 = "INSTANCE_TIME_ACCEPTED_V1"
PROCESSED_MOL = "outputs/boltz_results_input/processed/mols/input.pkl"
CORE = {"source_main_hash": "main_protocol_d.py", "source_model_hash": "boltz2_overlay.py", "remap_module_hash": "affinity_atom_remap.py", "featurizer_hook_hash": "featurizer_d2_hook.py", "trace_module_hash": "affinity_trace.py"}
CORE_HASHES = {"source_main_hash": "WITHHELD_INSTANCE_DIGEST", "source_model_hash": "WITHHELD_INSTANCE_DIGEST", "remap_module_hash": "WITHHELD_INSTANCE_DIGEST", "featurizer_hook_hash": "WITHHELD_INSTANCE_DIGEST", "trace_module_hash": "WITHHELD_INSTANCE_DIGEST"}
RAW_MSA = None  # Instance-owned input omitted.
MSA_PARSER_SHA256 = "WITHHELD_INSTANCE_DIGEST"
MSA_CONSTANT_SHA256 = "WITHHELD_INSTANCE_DIGEST"
BATCH_CONTRACT_SHA256 = 'WITHHELD_INSTANCE_DIGEST'
V2_HELPER_HASHES = {
    '02_protocol_d_overlay/launch_protocol_d2.py':'WITHHELD_INSTANCE_DIGEST',
    '02_protocol_d_overlay/launch_protocol_d.py':'WITHHELD_INSTANCE_DIGEST',
    '02_protocol_d_overlay/d2_evidence.py':'WITHHELD_INSTANCE_DIGEST',
    '02_protocol_d_overlay/d2_remap_provenance_observer.py':'WITHHELD_INSTANCE_DIGEST',
    '01_source_baseline/EXPECTED_PRODUCTION_ASSETS.json':'WITHHELD_INSTANCE_DIGEST',
}
TRACE_FILENAMES = frozenset({"affinity_trace_manifest.json", "all_affinity_samples.npz", "selected_affinity_sample.npz",
    "head1_input.npz", "head2_input.npz", "mapping_features.npz", "sample_metadata.json", "selected_index.json",
    "head_input_hash.json", "affinity_outputs.json", "TRACE_ERROR.json"})


class WrapperCheckError(ValueError):
    """Only fixed wrapper-owned failure codes may cross the response boundary."""
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason if re.fullmatch('[A-Z][A-Z0-9_]{1,100}', reason) else 'WRAPPER_CHECK_FAILED'


def need(condition, reason):
    if not condition:
        raise WrapperCheckError(reason)


def batch_contract():
    """Load only the reviewed standard-library contract, never package code."""
    if globals().get('__package__') == 'skill_agent_phase1_2.scientific':
        from . import cloud_job_contract
        need(sha(Path(cloud_job_contract.__file__)) == BATCH_CONTRACT_SHA256, 'BATCH_CONTRACT_CODE_DRIFT')
        return cloud_job_contract
    from types import SimpleNamespace
    path = WRAPPER.parent / 'cloud_job_contract.py'
    need(not path.is_symlink() and sha(path) == BATCH_CONTRACT_SHA256, 'BATCH_CONTRACT_CODE_DRIFT')
    namespace = {'__name__':'assign_frozen_batch_contract','__file__':str(path)}
    exec(compile(path.read_bytes(),str(path),'exec'),namespace)
    return SimpleNamespace(**namespace)


def validate_batch_registration(request, reg):
    module = batch_contract()
    need(request.get('schema_version') == 2 and reg.get('batch_contract_module_sha256') == BATCH_CONTRACT_SHA256,
         'BATCH_CONTRACT_NOT_REGISTERED')
    try:
        row = module.validate_job(reg.get('batch_manifest'),request['spec'],task_id=reg.get('batch_task_id'),
            policy=reg.get('target_policy'),input_manifest_sha256=reg.get('input_manifest_sha256'),
            scientific_key=request['identity']['scientific_key'])
        module.first_seed_gate(reg['batch_manifest'],row,reg.get('first_seed_gate_receipt'))
    except (ValueError,TypeError,KeyError):
        raise WrapperCheckError('EXACT_BATCH_JOB_POLICY_GRANT_OR_FIRST_SEED_GATE_INVALID') from None
    need(row['job_id'] == request['identity']['job_id'], 'EXACT_BATCH_JOB_NAMESPACE_MISMATCH')
    return row


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf8")


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def sha(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def confined(root, relative, *, exists=False):
    need(isinstance(relative, str) and bool(relative) and "\\" not in relative and ":" not in relative, "INVALID_RELATIVE_PATH")
    need(not PurePosixPath(relative).is_absolute() and all(x not in {"", ".", ".."} for x in relative.split("/")), "PATH_TRAVERSAL")
    root = Path(root).resolve(strict=True)
    path = root
    for part in relative.split("/"):
        path = path / part
        need(not path.is_symlink(), "SYMLINK_FORBIDDEN")
    resolved = path.resolve(strict=exists)
    need(root in resolved.parents and resolved != root, "PATH_OUTSIDE_JOB")
    return resolved


def load_json(path, *, max_bytes=MAX_REQUEST_BYTES):
    need(path.stat().st_size <= max_bytes, "JSON_TOO_LARGE")
    with path.open("rb") as stream:
        raw = stream.read(max_bytes + 1)
    need(len(raw) <= max_bytes, "JSON_TOO_LARGE")
    return json.loads(raw)


def validate_execution_budget(grant, budget, reg, wall):
    """Standalone mirror of the versioned local grant contract; no tariff guess."""
    mode = grant.get("cost_mode", "COST_CAPPED")
    if mode=='EXACT_BATCH_INSTANCE_TIME_ACCEPTED':
        module=batch_contract()
        need(not module.instance_time_issues(grant,budget) and wall==14400
             and reg.get('cost_mode')==mode and reg.get('existing_instance_host')==HOST
             and reg.get('authorization_artifact_sha256')==grant.get('authorization_artifact_sha256')
             and grant.get('batch_manifest_sha256')==digest(reg.get('batch_manifest')),
             'NEW_EXACT_BATCH_INSTANCE_TIME_AUTHORIZATION_REQUIRED')
        return
    if mode == INSTANCE_TIME_ACCEPTED_V1:
        expected = {"cost_mode": mode, "max_cost": None, "currency": None,
            "instance_time_accepted": True, "existing_instance_only": True, "existing_instance_host": HOST,
            "new_instance_authorized": False, "instance_shutdown_authorized": False,
            "max_jobs": 1, "max_seconds": 14400, "max_scientific_retries": 0,
            "includes_model_loading": True, "cancellation_authorized": True, "explicit_authorization": True}
        need(all(k in grant and type(grant[k]) is type(v) and grant[k] == v for k, v in expected.items()), "EXACT_EXISTING_INSTANCE_TIME_AUTHORIZATION_REQUIRED")
        auth = grant.get("authorization_artifact_sha256")
        need(isinstance(auth, str) and re.fullmatch("[a-f0-9]{64}", auth) is not None, "INSTANCE_TIME_AUTHORIZATION_EVIDENCE_REQUIRED")
        wanted = {"cost_mode": mode, "estimated_cost": None, "estimated_seconds": 14400, "currency": None}
        need(all(k in budget and type(budget[k]) is type(v) and budget[k] == v for k, v in wanted.items()) and wall == 14400, "INSTANCE_TIME_BUDGET_MISMATCH")
        need(reg.get("cost_mode") == mode and reg.get("authorization_artifact_sha256") == auth and reg.get("existing_instance_host") == HOST, "INSTANCE_TIME_REGISTRATION_AUTHORIZATION_MISMATCH")
    else:
        need(mode in {'COST_CAPPED','EXACT_BATCH_COST_CAPPED_V2'} and reg.get("tariff_status") == "VERIFIED", "CONSUMER_OR_BILLING_UNQUALIFIED")
        if mode == 'EXACT_BATCH_COST_CAPPED_V2':
            need(reg.get('cost_mode') == mode and grant.get('batch_manifest_sha256') == digest(reg.get('batch_manifest')),
                 'NEW_EXACT_BATCH_COST_AUTHORIZATION_REQUIRED')
        need(grant.get("currency") == "CNY" and 0 < grant.get("max_cost", 0) <= 100 and wall <= grant.get("max_seconds", 0) <= 14400, "GRANT_OUTSIDE_PILOT_BUDGET")


def terminal_receipt(receipt, state, *, error_class=None):
    ended = datetime.now(timezone.utc)
    started = receipt.get("started_monotonic")
    return {**receipt, "state": state, "ended_at": ended.isoformat(),
        "elapsed_seconds": max(0.0, time.monotonic() - started) if isinstance(started, (float, int)) else None,
        "error_class": error_class, "scientific_status": "NOT_EVALUATED"}


def record_failure(job, error):
    # Stack locations only: never stringify exception arguments or dump locals.
    path = confined(job, "logs/model.log", exists=True)
    with path.open("a", encoding="utf8") as stream:
        stream.write("\nWORKER_FAILURE " + type(error).__name__ + "\n")
        if isinstance(error, WrapperCheckError):
            stream.write("failure_code=" + error.reason + "\n")
        for frame in traceback.extract_tb(error.__traceback__):
            stream.write(f'  File "{frame.filename}", line {frame.lineno}, in {frame.name}\n')
        stream.flush()


def artifact_allowed(name):
    parts = PurePosixPath(name).parts
    if len(parts) == 2 and parts[0] == "logs":
        return parts[1] == "gpu_telemetry.jsonl" or PurePosixPath(name).suffix == ".log"
    return bool(parts and parts[0] in {"outputs", "trace", "provenance"}
        and (PurePosixPath(name).suffix in {".json", ".npz", ".cif", ".pdb"} or name == PROCESSED_MOL))


def frozen_trace_directory(job_id):
    need(isinstance(job_id, str) and re.fullmatch("[A-Za-z0-9_-]+", job_id) is not None, "TRACE_JOB_IDENTIFIER_INVALID")
    return "11_future_trace/" + job_id + "/attempt_0001"


def collection_source_name(item, job_id, attempt_id):
    """Only the exact owned frozen trace may be exported as a flat trace view.

    Absent metadata denotes an existing, unmodified legacy collection entry.
    No caller-controlled path is used as an additional collection root.
    """
    name = item["name"]
    if "source_relative_path" not in item:
        return name
    parts = name.split("/")
    need(attempt_id == "attempt_0001" and len(parts) == 2 and parts[0] == "trace"
         and parts[1] in TRACE_FILENAMES, "ARTIFACT_TRACE_SOURCE_NOT_OWNED")
    expected = frozen_trace_directory(job_id) + "/" + parts[1]
    need(item["source_relative_path"] == expected, "ARTIFACT_TRACE_SOURCE_NOT_OWNED")
    return expected


def publish_artifacts(job, key):
    files, total = [], 0
    # New publications use the recorder's frozen path. Old flat manifests can
    # still be read by _collect, but cannot bypass the new production contract.
    need(not (job / "trace").exists(), "UNEXPECTED_LEGACY_TRACE_LAYOUT")
    trace_dir = frozen_trace_directory(job.parent.name)
    for dirname in ("outputs", "provenance", "logs", trace_dir):
        directory = job / dirname
        if not directory.is_dir():
            continue
        confined(job, dirname, exists=True)
        # Do not follow directory links or traverse another job's files.
        for parent, dirs, names in os.walk(directory, followlinks=False):
            if dirname == trace_dir:
                need(not dirs, "UNEXPECTED_TRACE_SUBDIRECTORY")
            for directory_name in dirs:
                need(not (Path(parent) / directory_name).is_symlink(), "SYMLINK_FORBIDDEN")
            for filename in sorted(names):
                path = Path(parent) / filename
                source_name = path.relative_to(job).as_posix()
                is_trace = dirname == trace_dir
                if is_trace:
                    need(Path(parent) == directory and filename in TRACE_FILENAMES | {"INVOCATION_STARTED"}, "UNEXPECTED_TRACE_ARTIFACT")
                    if filename == "INVOCATION_STARTED":
                        continue
                name = "trace/" + filename if is_trace else source_name
                if artifact_allowed(name):
                    confined(job, source_name, exists=True)
                    size = path.stat().st_size
                    total += size
                    need(path.is_file() and total <= MAX_ARTIFACT_BYTES and len(files) < 128, "OUTPUT_COLLECTION_LIMIT")
                    item = {"name": name, "size_bytes": size, "sha256": sha(path)}
                    if is_trace:
                        item["source_relative_path"] = source_name
                    files.append(item)
    publish(job / "artifact_manifest.json", {"submission_key": key, "files": sorted(files, key=lambda item: item["name"])}, exclusive=True)


def gpu_sample(receipt):
    """Read-only telemetry for the one registered GPU, without process metadata."""
    sample = {"observed_at": datetime.now(timezone.utc).isoformat(), "gpu_uuid": receipt["gpu_uuid"],
              "submission_key": receipt["submission_key"], "state": receipt["state"]}
    try:
        result = subprocess.run(["nvidia-smi", "--id=" + receipt["gpu_uuid"],
            "--query-gpu=uuid,utilization.gpu,memory.used,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5, check=False)
        rows = list(csv.reader(result.stdout.splitlines()))
        need(result.returncode == 0 and len(rows) == 1 and len(rows[0]) == 4 and rows[0][0].strip() == receipt["gpu_uuid"], "GPU_TELEMETRY_UNAVAILABLE")
        utilization, used, total = [int(v.strip()) for v in rows[0][1:]]
        need(0 <= utilization <= 100 and 0 <= used <= total, "GPU_TELEMETRY_INVALID")
        sample.update(utilization_percent=utilization, memory_used_mib=used, memory_total_mib=total, status="OBSERVED")
    except Exception as error:
        sample.update(status="UNAVAILABLE", error_class=type(error).__name__)
    return sample


def publish(path, value, *, exclusive=False):
    """Complete JSON is atomically published; create-only records never overwrite."""
    tmp = path.with_name(path.name + "." + str(os.getpid()) + ".writing")
    with tmp.open("xb") as stream:
        stream.write(canonical(value))
        stream.flush()
        os.fsync(stream.fileno())
    try:
        if exclusive and os.name == "posix":
            os.link(tmp, path)
        elif exclusive:
            # Windows rename is atomic and refuses an existing destination;
            # this branch supports local synthetic tests, not remote execution.
            os.rename(tmp, path)
        else:
            os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()
    if os.name == "posix":
        fd = os.open(str(path.parent), os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def validate_identity(request):
    identity = request.get("identity", {})
    key = identity.get("scientific_key", "")
    need(isinstance(key, str) and re.fullmatch('[a-f0-9]{64}', key) is not None
         and isinstance(identity.get('job_id'), str)
         and re.fullmatch(re.escape('d2-' + key) + r'(?:-iv-[a-f0-9]{32})?', identity['job_id']) is not None
         and identity.get('attempt_id') == 'attempt_0001', 'INVALID_JOB_IDENTITY')
    need(set(identity) == set(IDENTITY) and request.get("submission_key") == digest(identity), "SUBMISSION_KEY_MISMATCH")
    return identity


def single_boltz_argv(job, seed=17):
    """The historical scientific CLI, with one fixed input and one output root."""
    need(type(seed) is int and seed in (17,29,43), 'REGISTERED_EXACT_SEED_REQUIRED')
    return ["predict", str(job / "input/input.yaml"), "--seed", str(seed), "--out_dir", str(job / "outputs"),
            "--cache", CACHE, "--accelerator", "gpu", "--devices", "1", "--model", "boltz2",
            "--recycling_steps", "3", "--sampling_steps", "200", "--diffusion_samples", "1", "--step_scale", "1.5",
            "--sampling_steps_affinity", "200", "--diffusion_samples_affinity", "5", "--num_workers", "2",
            "--use_potentials", "--affinity_use_physical_guidance", "--affinity_mw_correction"]


def process_identity(pid):
    """Linux stat only. Never reads command lines, environment or credentials."""
    try:
        data = Path("/proc") / str(pid)
        fields = (data / "stat").read_text().rsplit(")", 1)[1].split()
        if fields[0] == "Z":
            return None
        return {"pid": int(pid), "process_group": int(fields[2]), "process_start_time": fields[19],
                "host_boot_id": Path("/proc/sys/kernel/random/boot_id").read_text().strip(), "host_id": HOST}
    except OSError:
        return None


def owned(receipt, current):
    return bool(current and all(current.get(k) == receipt.get(k) for k in ("pid", "process_group", "process_start_time", "host_boot_id", "host_id")) and receipt.get("process_group") == receipt.get("pid"))


def live_group_members(group):
    members = []
    for path in Path("/proc").iterdir():
        if path.name.isdigit():
            item = process_identity(int(path.name))
            if item is not None and item["process_group"] == group:
                members.append(item)
    return members


def pidfd_api():
    """Native bindings or verified Linux x86_64 syscalls; never numeric-PID kill.

    Numbers verified from Linux v5.15 arch/x86/entry/syscalls/syscall_64.tbl:
    https://github.com/torvalds/linux/blob/v5.15/arch/x86/entry/syscalls/syscall_64.tbl
    434 pidfd_open; 424 pidfd_send_signal. x32 and other architectures fail closed.
    """
    if callable(getattr(os, "pidfd_open", None)) and callable(getattr(signal, "pidfd_send_signal", None)):
        return "PYTHON_NATIVE", os.pidfd_open, signal.pidfd_send_signal
    import ctypes
    need(sys.platform == "linux" and platform.machine() == "x86_64"
         and ctypes.sizeof(ctypes.c_void_p) == 8 and ctypes.sizeof(ctypes.c_long) == 8,
         "PIDFD_UNAVAILABLE_TERMINATION_UNCONFIRMED")
    library = ctypes.CDLL(None, use_errno=True)
    syscall = getattr(library, "syscall", None)
    need(callable(syscall), "PIDFD_SYSCALL_UNAVAILABLE")
    syscall.restype = ctypes.c_long
    syscall.argtypes = [ctypes.c_long]  # Remaining arguments use explicit C types.
    def invoke(number, *args):
        result = syscall(ctypes.c_long(number), *args)
        if result < 0:
            raise OSError(ctypes.get_errno(), "PIDFD_SYSCALL_FAILED")
        return int(result)
    def open_pidfd(pid, flags=0):
        need(type(pid) is int and 0 < pid < 2**31 and flags == 0, "PIDFD_OPEN_ARGUMENT_INVALID")
        return invoke(434, ctypes.c_int(pid), ctypes.c_uint(0))
    def send_pidfd(fd, signum, siginfo=None, flags=0):
        need(type(fd) is int and fd >= 0 and siginfo is None and flags == 0
             and isinstance(signum, int) and 0 <= signum < signal.NSIG, "PIDFD_SEND_ARGUMENT_INVALID")
        return invoke(424, ctypes.c_int(fd), ctypes.c_int(signum), ctypes.c_void_p(None), ctypes.c_uint(0))
    return "LINUX_X86_64_SYSCALL", open_pidfd, send_pidfd


def signal_owned_pid(expected, signum):
    """Check birth identity before/after opening; signal only the pinned pidfd."""
    current = process_identity(expected["pid"])
    if current is None:
        return True
    if any(current.get(k) != expected.get(k) for k in ("pid", "process_group", "process_start_time", "host_boot_id", "host_id")):
        return False
    _, open_pidfd, send_pidfd = pidfd_api()
    try:
        fd = open_pidfd(expected["pid"], 0)
    except ProcessLookupError:
        return True
    try:
        current = process_identity(expected["pid"])
        if current is None:
            return True
        if any(current.get(k) != expected.get(k) for k in ("pid", "process_group", "process_start_time", "host_boot_id", "host_id")):
            return False
        try:
            send_pidfd(fd, signum, None, 0)
        except ProcessLookupError:
            return True  # Pinned target exited; never retry against its PID.
        return True
    finally:
        os.close(fd)


def verify_gpu(spec, reg):
    profile = spec["execution_profile"]
    need(profile.get("global_concurrency") == profile.get("physical_gpu_concurrency") == 1, "SINGLE_GPU_CONCURRENCY_REQUIRED")
    need(reg.get("host_boot_id") == Path("/proc/sys/kernel/random/boot_id").read_text().strip(), "HOST_BOOT_ATTESTATION_DRIFT")
    result = subprocess.run(["nvidia-smi", "--query-compute-apps=gpu_uuid,pid", "--format=csv,noheader"], capture_output=True, text=True, timeout=10, check=False)
    need(result.returncode == 0 and not result.stdout.strip(), "EXISTING_GPU_PROCESS_REQUIRES_RECONCILIATION")
    memory = subprocess.run(["nvidia-smi", "--query-gpu=uuid,memory.free", "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=10, check=False)
    need(memory.returncode == 0, "GPU_TELEMETRY_UNAVAILABLE")
    rows = [line.split(",") for line in memory.stdout.splitlines() if line.strip()]
    matches = [row for row in rows if row[0].strip() == profile.get("gpu_uuid")]
    need(len(matches) == 1 and len(matches[0]) == 2 and int(matches[0][1].strip()) >= profile.get("required_free_mib", 10**9), "GPU_NOT_PRESENT_OR_MEMORY_UNQUALIFIED")


def terminate_owned(receipt, *, lookup=process_identity, kill_group=os.killpg if hasattr(os, "killpg") else None, pause=time.sleep, group_members=live_group_members, signal_pid=signal_owned_pid):
    """Never signals a reused PID/PGID or marks unconfirmed cancellation complete."""
    if receipt.get("state") in TERMINAL:
        return {**receipt, "termination_confirmed": receipt.get("state") == "CANCELLED"}
    if not owned(receipt, lookup(receipt["pid"])):
        return {**receipt, "state": "EXTERNAL_JOB_UNKNOWN", "termination_confirmed": False}
    snapshot = {p["pid"]: p for p in group_members(receipt["process_group"])}
    if receipt["pid"] not in snapshot or not owned(receipt, snapshot[receipt["pid"]]):
        return {**receipt, "state": "EXTERNAL_JOB_UNKNOWN", "termination_confirmed": False}
    kill_group(receipt["process_group"], signal.SIGTERM)
    for _ in range(20):
        if lookup(receipt["pid"]) is None:
            break
        pause(0.1)
    current = lookup(receipt["pid"])
    if current is not None:
        if not owned(receipt, current):
            return {**receipt, "state": "EXTERNAL_JOB_UNKNOWN", "termination_confirmed": False}
        kill_group(receipt["process_group"], KILL_SIGNAL)
    else:
        # The leader can exit before a SIGTERM-resistant worker. Only children
        # whose exact birth identity was observed while the group was owned may
        # receive SIGKILL. An unknown/new member is never adopted or signalled.
        for survivor in group_members(receipt["process_group"]):
            expected = snapshot.get(survivor["pid"])
            if expected is None or survivor != expected or not signal_pid(expected, KILL_SIGNAL):
                return {**receipt, "state": "CANCEL_REQUESTED", "termination_confirmed": False}
    # killpg(..., 0) confirms that no live group remains; a surviving child or
    # a zombie keeps this unconfirmed. Never kill an unowned process as cleanup.
    for _ in range(30):
        try:
            kill_group(receipt["process_group"], 0)
        except ProcessLookupError:
            return {**receipt, "state": "CANCELLED", "termination_confirmed": True}
        pause(0.1)
    return {**receipt, "state": "CANCEL_REQUESTED", "termination_confirmed": False}


class RemoteActions:
    def __init__(self, root=JOB_ROOT):
        self.root = Path(root)

    def _root(self):
        need(self.root.is_dir() and self.root.resolve() == self.root.absolute(), "JOB_ROOT_MISSING_OR_SYMLINK_NO_MKDIR")
        need(os.access(self.root, os.W_OK), "JOB_ROOT_NOT_WRITABLE")

    def _job(self, request):
        identity = validate_identity(request)
        self._root()
        return confined(self.root, identity["job_id"] + "/" + identity["attempt_id"])

    def _receipt(self, request):
        job = self._job(request)
        path = confined(job, "receipt.json", exists=True)
        receipt = load_json(path)
        need(receipt.get("submission_key") == request["submission_key"] and all(receipt.get(k) == request["identity"][k] for k in IDENTITY), "RECEIPT_IDENTITY_MISMATCH")
        return job, receipt

    def _update(self, job, receipt):
        publish(job / "receipt.json", receipt)
        return receipt

    def dispatch(self, request):
        need(type(request.get('schema_version')) is int and request['schema_version'] in (1,2) and request.get("action") in {"submit", "status", "reconcile", "cancel", "collect"}, "ACTION_NOT_ALLOWED")
        validate_identity(request)
        self._root()
        # One lock serializes all lease and receipt transitions across SSH calls,
        # worker completion and the detached watchdog. There is no lock takeover.
        import fcntl
        lock_path = confined(self.root, ".assign-control.lock")
        with lock_path.open("a+b") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            return getattr(self, "_" + request["action"])(request)

    def _status(self, request):
        job, receipt = self._receipt(request)
        if receipt["state"] not in TERMINAL and not owned(receipt, process_identity(receipt["pid"])):
            return self._update(job, {**receipt, "state": "EXTERNAL_JOB_UNKNOWN", "termination_confirmed": False})
        return receipt

    _reconcile = _status

    def _cancel(self, request):
        job, receipt = self._receipt(request)
        if receipt["state"] in TERMINAL:
            return receipt
        supplied = request.get("ownership", {})
        need(all(supplied.get(k) == receipt.get(k) and receipt.get(k) is not None for k in OWNERSHIP), "CANCEL_OWNERSHIP_MISMATCH")
        lease = load_json(confined(self.root, ".assign-gpu-lease.json", exists=True))
        need(lease.get("submission_key") == receipt["submission_key"] and lease.get("gpu_uuid") == receipt["gpu_uuid"], "GPU_LEASE_NOT_OWNED")
        reason = request.get("cancellation_reason", "USER_REQUEST")
        need(reason in {"USER_REQUEST", "ENFORCED_DEADLINE"}, "CANCEL_REASON_INVALID")
        if reason == "ENFORCED_DEADLINE":
            need(time.monotonic() >= receipt["deadline_monotonic"] - 10, "DEADLINE_NOT_REACHED")
        pending = {**receipt, "state": "CANCEL_REQUESTED", "cancellation_reason": reason}
        self._update(job, pending)
        result = terminate_owned(pending)
        if result["state"] == "CANCELLED":
            result = terminal_receipt(result, "CANCELLED")
            try:
                publish_artifacts(job, receipt["submission_key"])
            except Exception as error:
                result["collection_error_class"] = type(error).__name__
        return self._update(job, result)

    def _collect(self, request):
        job, receipt = self._receipt(request)
        need(receipt["state"] in TERMINAL, "TERMINAL_STATE_REQUIRED")
        manifest = load_json(confined(job, "artifact_manifest.json", exists=True))
        need(manifest.get("submission_key") == receipt["submission_key"], "ARTIFACT_OWNER_MISMATCH")
        files, seen, total = [], set(), 0
        items = manifest.get("files", [])
        need(isinstance(items, list) and 0 < len(items) <= 128, "ARTIFACT_COUNT_LIMIT")
        for item in items:
            name = item["name"]
            need(name not in seen and artifact_allowed(name), "ARTIFACT_NOT_OWNED")
            source_name = collection_source_name(item, receipt["job_id"], receipt["attempt_id"])
            need((job / source_name).is_file(), "ARTIFACT_MISSING")
            path = confined(job, source_name, exists=True)
            need(path.is_file(), "ARTIFACT_FORMAT_NOT_ALLOWED")
            size = path.stat().st_size
            total += size
            need(total <= MAX_ARTIFACT_BYTES and size == item.get("size_bytes") and sha(path) == item.get("sha256"), "ARTIFACT_HASH_OR_BOUND")
            content = path.read_bytes()
            need(hashlib.sha256(content).hexdigest() == item["sha256"], "ARTIFACT_CHANGED_DURING_READ")
            files.append({**item, "base64": base64.b64encode(content).decode("ascii")})
            seen.add(name)
        return {**receipt, "artifacts": files}

    def _submit(self, request):
        job = self._job(request)
        if (job / "receipt.json").exists():
            # Same key never invokes a process again, even after a dropped reply.
            return self._receipt(request)[1]
        control_relative = ('_control/jobs/' + request['identity']['job_id']
                            if '-iv-' in request['identity']['job_id'] else '_control')
        reg = load_json(confined(self.root, control_relative + '/registration.json', exists=True), max_bytes=MAX_REGISTRATION_BYTES)
        need(reg.get("deployment_manifest_sha256") == DEPLOYMENT_MANIFEST_SHA256 and reg.get("remote_deployment_manifest_status") == "HASH_VERIFIED", "DEPLOYMENT_MANIFEST_NOT_REGISTERED")
        need(reg.get("single_job_consumer_status") == "QUALIFIED", "CONSUMER_OR_BILLING_UNQUALIFIED")
        need(reg.get("single_writer_status") == "VERIFIED" and reg.get("executor") == request.get("spec", {}).get("executor"), "SOLE_WRITER_NOT_REGISTERED")
        need(reg.get("wrapper_sha256") == sha(WRAPPER), "WRAPPER_DRIFT")
        need(request.get("spec_sha256") == digest(request.get("spec")) == reg.get("approved_spec_sha256"), "SPEC_NOT_REGISTERED")
        if request.get('schema_version') == 2:
            validate_batch_registration(request,reg)
        else:
            need('job_contract_version' not in request.get('spec',{}), 'BATCH_REQUIRES_V2_WIRE_CONTRACT')
        need(request["submission_key"] == reg.get("approved_submission_key"), "UNAPPROVED_SUBMISSION")
        wall = request.get("max_wall_seconds")
        need(type(wall) is int and 10 < wall <= min(14400, reg.get("max_wall_seconds", 0)), "DEADLINE_NOT_AUTHORIZED")
        need(sys.executable == PYTHON, "UNREGISTERED_PYTHON")
        need(job.is_dir() and not (job / "request.json").exists(), "INPUT_NOT_STAGED_OR_PREVIOUS_INTENT_UNRESOLVED")
        need(not any((job / name).exists() for name in ("launch_gate.json", "watchdog_ready.json", "artifact_manifest.json")), "PREEXISTING_CONTROL_ARTIFACT")
        grant = request["spec"].get("grant", {})
        namespace = request['spec'].get('execution_namespace')
        if namespace is not None:
            import uuid
            need(isinstance(namespace, dict) and set(namespace) == {'purpose', 'id'}
                 and namespace.get('purpose') == 'INDEPENDENT_VALIDATION', 'INVALID_EXECUTION_NAMESPACE')
            identifier = uuid.UUID(namespace['id'])
            need(str(identifier) == namespace['id'] and grant.get('execution_namespace') == namespace
                 and grant.get('run_id') == namespace['id']
                 and request['identity']['job_id'] == 'd2-' + request['identity']['scientific_key'] + '-iv-' + identifier.hex,
                 'INDEPENDENT_VALIDATION_AUTHORIZATION_MISMATCH')
        else:
            need(request['identity']['job_id'] == 'd2-' + request['identity']['scientific_key'], 'INDEPENDENT_VALIDATION_AUTHORIZATION_MISSING')
        expires = datetime.fromisoformat(grant.get("expires_at", "").replace("Z", "+00:00"))
        need(expires > datetime.now(timezone.utc) and grant.get("explicit_authorization") is True and grant.get("cancellation_authorized") is True and grant.get("max_jobs") == 1 and grant.get("max_scientific_retries") == 0, "GRANT_EXPIRED_OR_OUTSIDE_PILOT")
        validate_execution_budget(grant, request["spec"].get("budget", {}), reg, wall)
        validate_package(job, request, reg)
        verify_gpu(request["spec"], reg)
        # Durable immutable intent + global single-job/GPU lease before Popen.
        gpu = request["spec"]["execution_profile"]["gpu_uuid"]
        need(gpu == reg.get("gpu_uuid"), "GPU_NOT_REGISTERED")
        lease = {"submission_key": request["submission_key"], "gpu_uuid": gpu}
        publish(self.root / ".assign-gpu-lease.json", lease, exclusive=True)
        started = time.monotonic()
        request = {**request, "deadline_monotonic": started + wall, "started_monotonic": started,
                   "started_at": datetime.now(timezone.utc).isoformat(), "gpu_uuid": gpu}
        publish(job / "request.json", request, exclusive=True)
        logs = confined(job, "logs")
        logs.mkdir(exist_ok=True)
        with confined(job, "logs/gpu_telemetry.jsonl").open("xb"):
            pass
        env = {"PATH": "/usr/bin:/bin", "HOME": str(job), "PYTHONDONTWRITEBYTECODE": "1", "CUDA_VISIBLE_DEVICES": gpu}
        log_fd = os.open(str(confined(job, "logs/model.log")), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_APPEND, 0o600)
        with os.fdopen(log_fd, "ab") as model_log:
            child = subprocess.Popen([PYTHON, "-B", "-I", str(WRAPPER), "--deployment-sha256", DEPLOYMENT_MANIFEST_SHA256, "--worker", request["submission_key"]], stdin=subprocess.DEVNULL, stdout=model_log, stderr=subprocess.STDOUT, start_new_session=True, env=env, cwd=job)
        current = process_identity(child.pid)
        need(current is not None and current["process_group"] == child.pid, "WORKER_OWNERSHIP_UNCONFIRMED")
        receipt = {**request["identity"], **current, **lease, "state": "SUBMITTED", "termination_confirmed": False,
                   "deadline_monotonic": request["deadline_monotonic"], "started_monotonic": started,
                   "started_at": request["started_at"], "ended_at": None, "elapsed_seconds": None, "error_class": None,
                   "cost_mode": grant.get("cost_mode", "COST_CAPPED"), "scientific_status": "NOT_EVALUATED"}
        publish(job / "receipt.json", receipt, exclusive=True)
        # Watchdog has its own session and stdin; SSH loss cannot stop it.
        watchdog = subprocess.Popen([PYTHON, "-B", "-I", str(WRAPPER), "--deployment-sha256", DEPLOYMENT_MANIFEST_SHA256, "--watchdog", request["submission_key"]], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True, env=env, cwd=job)
        ready_deadline = min(time.monotonic() + 5, request["deadline_monotonic"] - 10)
        while not (job / "watchdog_ready.json").exists() and time.monotonic() < ready_deadline:
            need(watchdog.poll() is None, "WATCHDOG_START_UNCONFIRMED")
            time.sleep(0.05)
        ready = load_json(confined(job, "watchdog_ready.json", exists=True))
        need(ready.get("submission_key") == request["submission_key"] and ready.get("watchdog_pid") == watchdog.pid, "WATCHDOG_NOT_READY")
        publish(job / "launch_gate.json", {"submission_key": request["submission_key"]}, exclusive=True)
        return receipt


def validate_trace_contract(job, row, *, planned_trace_root):
    """Resolve the hash-bound recorder's actual path expression before inference.

    The frozen helper is never imported or modified. Only its narrow pathlib
    expression is evaluated; this cannot import Torch, create files or run a
    model. The collection view does not change the actual recorder directory.
    """
    source = confined(job, "02_protocol_d_overlay/affinity_trace.py", exists=True)
    need(sha(source) == CORE_HASHES["trace_module_hash"], "FROZEN_TRACE_SOURCE_HASH_MISMATCH")
    tree = ast.parse(source.read_text(encoding="utf8"))
    roots = [n for n in tree.body if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "VALIDATION_ROOT" for t in n.targets)]
    root_expression = ast.parse("Path(__file__).resolve().parent.parent", mode="eval").body
    need(len(roots) == 1 and ast.dump(roots[0].value) == ast.dump(root_expression), "FROZEN_TRACE_ROOT_EXPRESSION_UNSUPPORTED")
    functions = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "begin"]
    need(len(functions) == 1, "FROZEN_TRACE_ENTRY_UNSUPPORTED")
    expressions = [n.value for n in ast.walk(functions[0]) if isinstance(n, ast.Assign)
                   and any(isinstance(t, ast.Name) and t.id == "expected" for t in n.targets)]
    need(len(expressions) == 1, "FROZEN_TRACE_PATH_EXPRESSION_UNSUPPORTED")
    job_id = row.get("job_id", "")
    need(isinstance(job_id, str) and re.fullmatch("[A-Za-z0-9_-]+", job_id) is not None, "TRACE_JOB_IDENTIFIER_INVALID")
    names = {"VALIDATION_ROOT": source.resolve().parent.parent, "job_id": job_id}
    def resolve_expression(node):
        if isinstance(node, ast.Name) and node.id in names:
            return names[node.id]
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            return resolve_expression(node.left) / resolve_expression(node.right)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "resolve" and not node.args and not node.keywords:
            return resolve_expression(node.func.value).resolve()
        raise WrapperCheckError("FROZEN_TRACE_PATH_EXPRESSION_UNSUPPORTED")
    expected = resolve_expression(expressions[0])
    manifest_root = confined(job, row.get("trace_dir", ""))
    need(expected == manifest_root == Path(planned_trace_root).resolve(), "TRACE_DIRECTORY_CONTRACT_MISMATCH")
    return {"status": "MATCHED", "trace_source_sha256": CORE_HASHES["trace_module_hash"], "trace_root": str(expected)}


def validate_package(job, request, reg):
    raise RuntimeError("Instance-bound validation omitted from this source snapshot")


def trace_environment(job, row, context):
    root = confined(job, frozen_trace_directory(row["job_id"]))
    validate_trace_contract(job, row, planned_trace_root=root)
    return {"BOLTZ_AFFINITY_TRACE": "1", "BOLTZ_AFFINITY_TRACE_JOB_ID": row["job_id"],
        "BOLTZ_AFFINITY_TRACE_ROOT": str(root), "BOLTZ_AFFINITY_TRACE_CONTEXT": json.dumps(context, sort_keys=True)}


def execute_single_job(job, request, reg):
    """One isolated Boltz invocation using reviewed hooks, never a legacy main."""
    row = validate_package(job, request, reg)
    sys.dont_write_bytecode = True
    overlay = job / "02_protocol_d_overlay"
    sys.path.insert(0, str(overlay))
    import launch_protocol_d2 as d2
    import launch_protocol_d as legacy
    import d2_evidence as evidence
    assets = load_json(job / "01_source_baseline/EXPECTED_PRODUCTION_ASSETS.json")
    verified = legacy.verify_assets(assets)
    site = Path(SITE_PACKAGES) / "boltz/data"
    need(sha(site / "parse/csv.py") == MSA_PARSER_SHA256 and sha(site / "const.py") == MSA_CONSTANT_SHA256, "LIVE_MSA_PARSER_OR_CONSTANTS_DIFFER_FROM_REFERENCE_PRODUCER")
    modules = {name: __import__(name) for name in ("boltz", "torch", "numpy", "rdkit")}
    runtime = legacy.runtime_metadata(modules, legacy.distribution_versions())
    legacy.verify_runtime(runtime, assets)
    need(runtime["python_version"] == assets["python_version"] and sys.executable == PYTHON, "FROZEN_RUNTIME_MISMATCH")
    need(all(p.startswith(str(legacy.SITE) + "/") for p in runtime["module_origins"].values()), "MODULE_ORIGIN_DRIFT")
    legacy.validate_msa_binding(job, row, job / "input/input.yaml")
    from rdkit import Chem
    sdf = Chem.SDMolSupplier(str(job / "input/molecule.sdf"), removeHs=False)
    mol = Chem.MolFromSmiles(row["frozen_isomeric_smiles"])
    need(len(sdf) == 1 and sdf[0] is not None and mol is not None and Chem.MolToSmiles(Chem.RemoveHs(sdf[0])) == Chem.MolToSmiles(mol) and Chem.MolToInchiKey(mol) == row["expected_inchikey"], "SDF_IDENTITY_MISMATCH")
    seed = request['spec']['seed']
    argv = single_boltz_argv(job,seed)
    ctx = {"job_id": row["job_id"], "cli": {"argv": argv, "input": str(job / "input/input.yaml"), "out_dir": str(job / "outputs"), "seed": seed}, "source_hashes": {"main_overlay": CORE_HASHES["source_main_hash"], "boltz2_overlay": CORE_HASHES["source_model_hash"], "remap_module": CORE_HASHES["remap_module_hash"], "featurizer_hook": CORE_HASHES["featurizer_hook_hash"], "trace_helper": CORE_HASHES["trace_module_hash"]}, "runtime": runtime, "preflight": {"verified_production_assets": verified, "single_job_only": True}, "d2_binding": evidence.binding(job, row)}
    ctx["preflight"].update(job_spec_sha256=digest(request["spec"]), submission_key=request["submission_key"])
    ctx["source_hashes"].update(main_original=legacy.MAIN_SHA, boltz2_original=legacy.BOLTZ2_SHA,
                               launcher=sha(overlay / "launch_protocol_d2.py"), remap_observer=sha(overlay / "d2_remap_provenance_observer.py"))
    # bind_execution installs the real two-worker D2 observer and fail-closed
    # loaded-MSA guards. No scientific RNG/model call occurs before cli.main.
    main, ctx = d2.bind_execution(job, row, ctx)
    def existing_cache_only(cache):
        need(Path(cache) == Path(CACHE) and reg.get("chemistry_cache_status") == "HASH_VERIFIED", "EXISTING_CHEMISTRY_CACHE_REQUIRED")
        molecules = Path(cache) / "mols"
        need(molecules.is_dir() and not molecules.is_symlink(), "CHEMISTRY_CACHE_MISSING_NO_DOWNLOAD")
        registered = reg.get("chemistry_cache_files", {})
        need(isinstance(registered, dict) and 0 < len(registered) <= 100000, "CHEMISTRY_CACHE_MANIFEST_REQUIRED")
        observed = {p.relative_to(molecules).as_posix() for p in molecules.rglob("*") if p.is_file()}
        need(observed == set(registered), "CHEMISTRY_CACHE_FILESET_DRIFT")
        for relative, expected_hash in registered.items():
            need(sha(confined(molecules, relative, exists=True)) == expected_hash, "CHEMISTRY_CACHE_HASH_DRIFT")
    def forbidden_download(*args, **kwargs):
        raise RuntimeError("DOWNLOAD_NOT_AUTHORIZED")
    # Replace only acquisition entry points in memory; do not modify the
    # scientific source, shared cache, environment or model parameters.
    main.download_boltz2 = existing_cache_only
    main.download_boltz1 = forbidden_download
    os.environ.update(trace_environment(job, row, ctx))
    os.chdir(job)
    main.cli.main(args=argv, standalone_mode=False)
    result = evidence.bind_completed_job(job, row)
    need(result["status"] == "BOUND_PENDING_SCIENTIFIC_QC", "OUTPUT_BINDING_INCOMPLETE")


def _internal_request(key):
    need(re.fullmatch("[a-f0-9]{64}", key) is not None, "INTERNAL_KEY_INVALID")
    # Child cwd is fixed at creation; no externally supplied path is accepted.
    job = Path.cwd()
    need(job.resolve() == job and JOB_ROOT in job.parents and job.name == "attempt_0001", "INTERNAL_JOB_PATH_INVALID")
    request = load_json(job / "request.json")
    validate_identity(request)
    need(request["submission_key"] == key and job.parent.name == request["identity"]["job_id"], "INTERNAL_IDENTITY_MISMATCH")
    return job, request


def worker(key):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(line_buffering=True, write_through=True)
    job, request = _internal_request(key)
    while not (job / "launch_gate.json").exists():
        if time.monotonic() >= request["deadline_monotonic"] - 10:
            return
        time.sleep(0.1)
    receipt = load_json(job / "receipt.json")
    need(owned(receipt, process_identity(os.getpid())), "WORKER_PROCESS_IDENTITY_DRIFT")
    # A second, in-process hard-stop is defence in depth; the independent
    # watchdog remains required and must be qualified on the real Linux host.
    def own_deadline(signum, frame):
        os.killpg(os.getpid(), KILL_SIGNAL)
    signal.signal(signal.SIGALRM, own_deadline)
    signal.setitimer(signal.ITIMER_REAL, max(0.01, request["deadline_monotonic"] - time.monotonic()))
    import fcntl
    with (JOB_ROOT / ".assign-control.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        publish(job / "receipt.json", {**receipt, "state": "RUNNING"})
    status, error_class = "FAILED", None
    try:
        reg = load_json(REGISTRATION, max_bytes=MAX_REGISTRATION_BYTES)
        execute_single_job(job, request, reg)
        status = "COMPLETED"
    except BaseException as error:
        error_class = type(error).__name__
        record_failure(job, error)
    sys.stdout.flush()
    sys.stderr.flush()
    # Never publish a terminal job while a child process can still consume GPU.
    # Keep the known leader alive for the watchdog until every child has exited.
    while any(p["pid"] != os.getpid() for p in live_group_members(os.getpid())):
        if time.monotonic() >= request["deadline_monotonic"]:
            own_deadline(None, None)
        time.sleep(0.1)
    with (JOB_ROOT / ".assign-control.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        receipt = load_json(job / "receipt.json")
        if receipt["state"] not in TERMINAL and receipt["state"] != "CANCEL_REQUESTED":
            result = terminal_receipt(receipt, status, error_class=error_class)
            try:
                publish_artifacts(job, key)
            except Exception as error:
                record_failure(job, error)
                result.update(state="FAILED", collection_error_class=type(error).__name__,
                              error_class=error_class or type(error).__name__)
            publish(job / "receipt.json", result)


def watchdog(key):
    job, request = _internal_request(key)
    publish(job / "watchdog_ready.json", {"submission_key": key, "watchdog_pid": os.getpid()}, exclusive=True)
    next_sample = 0.0
    while True:
        receipt = load_json(job / "receipt.json")
        if receipt["state"] in TERMINAL:
            return
        if time.monotonic() >= request["deadline_monotonic"] - 10:
            RemoteActions().dispatch({**request, "action": "cancel", "ownership": receipt, "cancellation_reason": "ENFORCED_DEADLINE"})
            return
        if time.monotonic() >= next_sample:
            sample = gpu_sample(receipt)
            import fcntl
            with (JOB_ROOT / ".assign-control.lock").open("a+b") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                current = load_json(job / "receipt.json")
                # Same lock as terminal manifest publication: no post-manifest writes.
                if current["state"] in TERMINAL:
                    return
                path = confined(job, "logs/gpu_telemetry.jsonl", exists=True)
                with path.open("ab") as stream:
                    need(stream.tell() < 1024 * 1024, "GPU_TELEMETRY_LIMIT")
                    stream.write(canonical(sample) + b"\n")
            next_sample = time.monotonic() + 30
        time.sleep(min(1.0, max(0.01, request["deadline_monotonic"] - 10 - time.monotonic())))


def main():
    if len(sys.argv) == 3 and sys.argv[1] in {"--worker", "--watchdog"}:
        return {"--worker": worker, "--watchdog": watchdog}[sys.argv[1]](sys.argv[2])
    need(len(sys.argv) == 1, "NO_CALLER_COMMANDS_ALLOWED")
    raw = sys.stdin.buffer.read(MAX_REQUEST_BYTES + 1)
    need(len(raw) <= MAX_REQUEST_BYTES, "REQUEST_TOO_LARGE")
    request = json.loads(raw)
    try:
        response = RemoteActions().dispatch(request)
    except Exception as error:
        # This is deliberately unconfirmed, never a false failed/cancelled job.
        response = {**request.get("identity", {}), "submission_key": request.get("submission_key"), "state": "EXTERNAL_JOB_UNKNOWN", "reason": "REMOTE_ACTION_UNCONFIRMED", "termination_confirmed": False,
                    "error_class": type(error).__name__, "failure_code": error.reason if isinstance(error, WrapperCheckError) else None}
    sys.stdout.buffer.write(canonical(response))


if __name__ == "__main__":
    main()
