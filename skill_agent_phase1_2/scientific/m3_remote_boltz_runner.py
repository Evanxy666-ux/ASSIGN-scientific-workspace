"""Remote Boltz execution with an atomically claimed job directory and watchdog."""
import argparse
import csv
import hashlib
import importlib.metadata
import importlib.util
import json
import os
from pathlib import Path
import platform
import re
import signal
import subprocess
import sys
import tarfile
import time
from uuid import UUID, uuid4
from zipfile import ZipFile


TERMINAL = {"COMPLETED", "FAILED", "CANCELLED"}
MAX_RESULT_BYTES = 128 * 1024**2
BOLTZ_VERSION = "2.2.1"
MSA_SERVER = "https://api.colabfold.com"
SYSTEM_CACHES = (Path("/data/boltz/weights"), Path("/root/.boltz"))


def read(path):
    return json.loads(path.read_bytes())


def save(path, record):
    temporary = path.with_name("." + path.name + "." + uuid4().hex)
    try:
        with temporary.open("x", encoding="utf-8") as output:
            json.dump(record, output, sort_keys=True)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def check_job(job):
    if not job.is_absolute() or job.resolve() != job or not job.is_dir():
        raise ValueError("M3_INVALID_REMOTE_JOB_DIRECTORY")
    UUID(job.name)


def resolve_boltz_cache(*, expanded=False) -> Path | None:
    configured = os.environ.get("BOLTZ_CACHE")
    paths = ([Path(configured).expanduser()] if configured else []) + [
        Path.home() / ".boltz", *SYSTEM_CACHES]
    fallback = archived = None
    for path in paths:
        if not all((path / name).is_file() for name in ("boltz2_conf.ckpt", "boltz2_aff.ckpt")):
            continue
        if (path / "mols").is_dir():
            return path.resolve()
        if archived is None and any((path / name).is_file() for name in ("mols.tar", "ccd.pkl")):
            if not expanded:
                return path.resolve()
            archived = path.resolve()
        if fallback is None:
            fallback = path.resolve()
    return archived or fallback


def probe():
    reasons = []
    try:
        installed = importlib.metadata.version("boltz")
    except importlib.metadata.PackageNotFoundError:
        installed = None
    if installed != BOLTZ_VERSION:
        reasons.append("BOLTZ_NOT_INSTALLED" if installed is None else "BOLTZ_VERSION_MISMATCH")
    try:
        os_release = platform.freedesktop_os_release()
    except OSError:
        os_release = {}
    if not sys.platform.startswith("linux") or platform.machine() != "x86_64":
        reasons.append("LINUX_X86_64_REQUIRED")
    if sys.version_info[:2] not in {(3, 10), (3, 11), (3, 12)}:
        reasons.append("PYTHON_VERSION_UNSUPPORTED")

    try:
        output = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=driver_version,name,memory.total", "--format=csv,noheader,nounits"],
            text=True, timeout=8, stderr=subprocess.DEVNULL)
        cards = [(driver.strip(), name.strip(), int(memory)) for driver, name, memory in csv.reader(output.splitlines())]
    except (OSError, ValueError, subprocess.SubprocessError):
        cards = []
    if not cards:
        reasons.append("GPU_NOT_DETECTED")
    elif any(not driver.partition(".")[0].isdigit() or int(driver.partition(".")[0]) < 525
             for driver, _, _ in cards):
        reasons.append("DRIVER_TOO_OLD")

    try:
        output = subprocess.check_output(
            [sys.executable, "-I", "-B", "-c",
             "import json, torch; print(json.dumps([torch.version.cuda, torch.cuda.is_available()]))"],
            text=True, timeout=18, stderr=subprocess.DEVNULL)
        cuda, available = json.loads(output)
    except (OSError, ValueError, subprocess.SubprocessError):
        cuda, available = None, False
    if available is not True:
        reasons.append("CUDA_UNAVAILABLE")
    if not isinstance(cuda, str) or not re.fullmatch(r"12\.[1-9](?:\.[0-9]+)?", cuda):
        reasons.append("CUDA_VERSION_UNSUPPORTED")

    sources = {}
    specification = importlib.util.find_spec("boltz")
    if specification and specification.submodule_search_locations and installed == BOLTZ_VERSION:
        source_root = Path(next(iter(specification.submodule_search_locations))) / "data"
        for name in ("const.py", "parse/csv.py"):
            source = source_root / name
            if source.is_file():
                sources[name] = file_hash(source)
    if len(sources) != 2:
        reasons.append("BOLTZ_SOURCES_MISSING")
    cache = resolve_boltz_cache(expanded=True)
    try:
        processes = subprocess.check_output(
            ["nvidia-smi", "--query-compute-apps=pid", "--format=csv,noheader,nounits"],
            text=True, timeout=8, stderr=subprocess.DEVNULL)
        idle = bool(cards) and not processes.strip()
    except (OSError, subprocess.SubprocessError):
        idle = None
    return {"gpu_idle": idle, "gpu_models": [c[1] for c in cards],
            "offline_mols": bool(cache and (cache / "mols").is_dir()), "boltz_cache": str(cache) if cache else None, "status": "UNVERIFIED" if reasons else "READY", "unverified_reasons": reasons,
            "boltz_source_sha256": sources, "os_id": os_release.get("ID"), "os_version": os_release.get("VERSION_ID"),
            "machine": platform.machine(), "python": platform.python_version(), "boltz": installed,
            "nvidia_driver": cards[0][0] if cards else None, "gpu_name": cards[0][1] if cards else None,
            "gpu_count": len(cards), "vram_mib": cards[0][2] if cards else None,
            "torch_cuda": cuda, "torch_cuda_available": available is True}


def status(job):
    path = job / "job_state.json"
    if path.exists():
        return read(path)
    if (job / "launch.lock").exists():
        try:
            lease = read(job / "launch.lock")
        except ValueError:
            return {"status": "SUBMITTING_IN_FLIGHT"}
        return {"status": "SUBMITTING_IN_FLIGHT", "attempt_id": lease.get("attempt_id")}
    return {"status": "NOT_SUBMITTED"}


def submit(job, attempt_id, max_runtime_sec):
    check_job(job)
    attempt = str(UUID(attempt_id))
    if not 1 <= max_runtime_sec <= 14400:
        raise ValueError("M3_INVALID_REMOTE_DEADLINE")
    descriptor = job / "request.json"
    request = read(descriptor)
    if request["attempt_id"] != attempt or request["kind"] not in ("PREDICTION", "MSA_FREEZE"):
        raise ValueError("M3_REMOTE_REQUEST_MISMATCH")
    if (job / "job_state.json").exists():
        current = status(job)
        if current.get("attempt_id") != attempt:
            raise ValueError("M3_REMOTE_ATTEMPT_CONFLICT")
        return current
    try:
        fd = os.open(job / "launch.lock", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        current = status(job)
        if current.get("attempt_id") not in (None, attempt):
            raise ValueError("M3_REMOTE_ATTEMPT_CONFLICT")
        return current
    deadline = time.time() + max_runtime_sec
    with os.fdopen(fd, "w", encoding="utf-8") as output:
        json.dump({"attempt_id": attempt, "deadline_epoch": deadline}, output)
        output.flush()
        os.fsync(output.fileno())
    state = {"job_id": job.name, "attempt_id": attempt, "deadline_epoch": deadline, "status": "SUBMITTED"}
    save(job / "job_state.json", state)
    entry = "import runpy,sys; runpy.run_path(sys.argv[1])['run_worker'](sys.argv[2])"
    try:
        with (job / "supervisor.log").open("ab") as log:
            subprocess.Popen(
                [sys.executable, "-I", "-B", "-c", entry, str(Path(__file__).resolve()), str(job)],
                stdin=subprocess.DEVNULL, stdout=log, stderr=log, cwd=job, start_new_session=True,
            )
    except OSError:
        save(job / "job_state.json", {**state, "status": "FAILED", "error_code": "M3_SUPERVISOR_START_FAILED"})
    return status(job)


def process_identity(pid):
    stat = (Path("/proc") / str(pid) / "stat").read_text()
    return {
        "pid": pid,
        "process_start_time": int(stat.rsplit(")", 1)[1].split()[19]),
        "host_boot_id": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
    }


def group_signal(process, identity, sig):
    if identity is None:
        process.send_signal(sig)
        return
    try:
        if process_identity(process.pid) == identity:
            os.killpg(process.pid, sig)
    except FileNotFoundError:
        pass
    except ProcessLookupError:
        pass


def download_ready(get, url, **kwargs):
    result = get(url, **kwargs)
    if url.startswith(MSA_SERVER + "/result/download/"):
        for _ in range(6):
            if result.status_code != 404:
                break
            time.sleep(2.5)
            result = get(url, **kwargs)
        if result.status_code != 200:
            raise ValueError("M3_MSA_RESULT_NOT_AVAILABLE")
    return result


def alignment_rows(a3m, sequence):
    rows = []
    for line in a3m.replace("\x00", "").splitlines():
        line = line.strip()
        if line.startswith(">"):
            rows.append("")
        elif line:
            if not rows:
                raise ValueError("M3_MSA_HEADER_MISSING")
            rows[-1] += line
    if not rows or rows[0] != sequence:
        raise ValueError("M3_MSA_QUERY_MISMATCH")
    if any(not re.fullmatch("[A-Za-z-]+", row) or sum(not c.islower() for c in row) != len(sequence)
           for row in rows):
        raise ValueError("M3_MSA_ALIGNMENT_LENGTH")
    return rows[:8192]


def msa_worker(job):
    from boltz.data.msa.mmseqs2 import run_mmseqs2

    request = read(job / "request.json")
    sequence = (job / "sequence.txt").read_text(encoding="ascii").strip()
    if not re.fullmatch("[ACDEFGHIKLMNPQRSTVWY]{1,20000}", sequence):
        raise ValueError("M3_INVALID_MSA_SEQUENCE")
    if request.get("msa_mode") != "STAGE0_FREEZE_EXTERNAL" or request.get("external_msa_disclosed") is not True:
        raise ValueError("M3_EXTERNAL_MSA_NOT_APPROVED")
    if not hasattr(tarfile, "data_filter"):
        raise ValueError("M3_REMOTE_SAFE_ARCHIVE_SUPPORT_REQUIRED")
    tarfile.TarFile.extraction_filter = staticmethod(tarfile.data_filter)
    import requests
    from unittest.mock import patch
    get = requests.get
    with patch.object(requests, "get", lambda url, **kw: download_ready(get, url, **kw)):
        matches = run_mmseqs2(sequence, prefix=str(job / "msa_work"), use_pairing=False, host_url=MSA_SERVER)
    rows = alignment_rows(matches[0], sequence)
    (job / "results").mkdir()
    with (job / "results/window.csv").open("x", encoding="ascii", newline="") as output:
        writer = csv.writer(output, lineterminator="\n")
        writer.writerow(("key", "sequence"))
        writer.writerows((-1, row) for row in rows)


def execution(job, request):
    if importlib.metadata.version("boltz") != BOLTZ_VERSION:
        raise ValueError("M3_REMOTE_BOLTZ_VERSION_MISMATCH")
    if request["kind"] == "MSA_FREEZE":
        entry = "from pathlib import Path; import runpy,sys; runpy.run_path(sys.argv[1])['msa_worker'](Path(sys.argv[2]))"
        return [sys.executable, "-I", "-c", entry, str(Path(__file__).resolve()), str(job)]
    if request.get("protocol") not in {"STANDARD", "D2"}:
        raise ValueError("M3_D2_VERIFIED_RUNNER_REQUIRED")
    config = read(job / "prediction_config.json")
    manifest = read(job / "manifest.json")
    for name, expected in manifest["member_hashes"].items():
        if Path(name).name != name or file_hash(job / name) != expected:
            raise ValueError("M3_REMOTE_INPUT_DIGEST_MISMATCH")
    if manifest.get("protocol") != "STANDARD" or manifest.get("seed") != request.get("seed"):
        raise ValueError("M3_REMOTE_INPUT_MANIFEST_MISMATCH")
    document = read(job / "input.yaml")
    msa = document["sequences"][0]["protein"]["msa"]
    pinned_msa = request.get("frozen_msa_sha256")
    if pinned_msa:
        if msa not in {"msa.a3m", "msa.csv"} or file_hash(job / msa) != pinned_msa:
            raise ValueError("M3_REMOTE_MSA_DIGEST_MISMATCH")
    elif msa != "empty" or request.get("msa_mode") != "SINGLE_SEQUENCE":
        raise ValueError("M3_FROZEN_MSA_REQUIRED")
    argv = [sys.executable, "-m", "boltz.main", "predict", "input.yaml", "--model", "boltz2",
            "--seed", str(request["seed"]), "--out_dir", "results"]
    cache = resolve_boltz_cache(expanded=request.get("protocol")=="D2")
    if cache is not None:
        argv.extend(["--cache", str(cache)])
    options = {"recycling": "--recycling_steps", "sampling": "--sampling_steps", "samples": "--diffusion_samples",
               "affinity_sampling": "--sampling_steps_affinity", "affinity_samples": "--diffusion_samples_affinity"}
    for name, flag in options.items():
        value = config[name]
        if type(value) is not int or not 1 <= value <= 1000:
            raise ValueError("M3_REMOTE_PREDICTION_CONFIG_INVALID")
        argv.extend((flag, str(value)))
    for key, flag in (("potentials", "--use_potentials"), ("mw_correction", "--affinity_mw_correction")):
        if config.get(key) is True:
            argv.append(flag)
    if request["protocol"] == "D2":
        if (not pinned_msa or msa != "msa.csv" or not cache or not config.get("potentials")
                or not config.get("mw_correction") or config["affinity_samples"] != 5):
            raise ValueError("M3_D2_FROZEN_CONFIG_REQUIRED")
        if file_hash(job / "d2_runtime.py") != request["runtime_sha256"]:
            raise ValueError("M3_D2_RUNTIME_DRIFT")
        entry = ("from pathlib import Path; import json,sys,runpy; p=Path.cwd(); "
                 "r=json.loads((p/'request.json').read_bytes()); "
                 "runpy.run_path(str(p/'d2_runtime.py'))['predict'](p,r,r['pins'],sys.argv[1:])")
        return [sys.executable, "-I", "-B", "-c", entry, *argv[3:],
                "--affinity_use_physical_guidance", "--max_msa_seqs", "8192", "--num_workers", "2"]
    return argv


def acquire_slot(root, choices, deadline, cancel):
    """Publish an entire lease atomically. flock serializes stale-owner recovery."""
    import fcntl
    folder = root / "gpu_slots"
    folder.mkdir(exist_ok=True)
    if folder.is_symlink():
        raise ValueError("M3_INVALID_SLOT_PATH")
    while time.time() < deadline and not cancel.exists():
        with (folder / ".mutex").open("a") as mutex:
            fcntl.flock(mutex, fcntl.LOCK_EX)
            for card in choices:
                path = folder / f"gpu_{card}.lock"
                if path.exists():
                    lease = read(path)
                    if any(alive(p) for p in lease["owners"]):
                        continue
                owner = process_identity(os.getpid())
                save(path, {"owners": [owner]})
                return path, card, owner
        time.sleep(.4)
    raise ValueError("M3_SLOT_WAIT_EXPIRED")


def alive(owner):
    try:
        return process_identity(owner["pid"]) == owner
    except (FileNotFoundError, ProcessLookupError):
        return False


def release_slot(slot):
    if slot:
        path, _, owner = slot
        if path.is_file() and read(path)["owners"][0] == owner:
            path.unlink()


def transient_init(log):
    initial = log.lower()
    return (any(term in initial for term in (b"cublas_status_not_initialized", b"cuda initialization error",
                    b"cudnn_status_not_initialized", b"cusolver_status_not_initialized", b"openblas blas_thread_init"))
            and not any(term in initial for term in (b"sampling:", b"predicting dataloader", b"device-side assert")))


def run_worker(job_dir, command_factory=execution):
    job = Path(job_dir)
    current = status(job)
    request = read(job / "request.json")
    slot = None
    process = None
    process_info = None
    try:
        if time.time() >= current["deadline_epoch"] or (job / "cancel.request").exists():
            save(job / "job_state.json", {**current, "status": "CANCELLED"})
            return
        command = command_factory(job, request)
        if request["kind"] == "PREDICTION":
            version = importlib.metadata.version("boltz")
            if version != BOLTZ_VERSION:
                raise ValueError("M3_REMOTE_BOLTZ_VERSION_CHANGED")
            current.update(boltz_version=version, executed_seed=request["seed"])
        count = max(1, min(4, int(request.get("gpu_count", 1))))
        choices = list(range(count))
        for trial in range(2):
            env = os.environ.copy()
            process_info = None
            if request["kind"] == "PREDICTION" and sys.platform.startswith("linux"):
                slot = acquire_slot(job.parent.parent, choices, current["deadline_epoch"], job / "cancel.request")
                env["CUDA_VISIBLE_DEVICES"] = str(slot[1])
                current["gpu_index"] = slot[1]
            if time.time() >= current["deadline_epoch"] or (job / "cancel.request").exists():
                save(job / "job_state.json", {**current, "status":"CANCELLED"})
                return
            started = time.monotonic()
            with (job / "execution.log").open("ab") as log:
                offset = log.tell()
                process = subprocess.Popen(
                    command, stdin=subprocess.DEVNULL, stdout=log, stderr=log, cwd=job,
                    start_new_session=True, env=env,
                )
            if sys.platform.startswith("linux") and process.poll() is None:
                try:
                    process_info = process_identity(process.pid)
                except FileNotFoundError:
                    pass
            if slot and process_info:
                save(slot[0], {"owners": [slot[2], process_info]})
            current.update(process_info or {"pid": process.pid}, status="RUNNING")
            save(job / "job_state.json", current)
            while process.poll() is None:
                cancelled = (job / "cancel.request").exists()
                overdue = time.time() >= current["deadline_epoch"]
                if cancelled or overdue:
                    group_signal(process, process_info, signal.SIGTERM)
                    try:
                        process.wait(timeout=8)
                    except subprocess.TimeoutExpired:
                        group_signal(process, process_info, signal.SIGKILL)
                        process.wait(timeout=8)
                    reason = "M3_REMOTE_CANCELLED" if cancelled else "M3_REMOTE_RUNTIME_LIMIT"
                    save(job / "job_state.json", {**current, "status": "CANCELLED", "error_code": reason})
                    return
                time.sleep(0.25)
            if not slot or not process.returncode or trial or count < 2 or time.monotonic()-started > 120:
                break
            with (job / "execution.log").open("rb") as stream:
                stream.seek(offset)
                if not transient_init(stream.read(1024**2)):
                    break
            if (job / "results").exists():
                (job / "results").rename(job / "failed-init")
            choices = [(slot[1] + 1) % count]
            current.update(retry_reason="M3_NUMERICAL_INIT", retry_from_gpu=slot[1])
            release_slot(slot)
            slot = None
        succeeded = process.returncode == 0
        save(job / "job_state.json", {**current, "status": "COMPLETED" if succeeded else "FAILED",
                                      "error_code": None if succeeded else "M3_REMOTE_PROCESS_FAILED"})
    except Exception as exc:
        if process is not None and process.poll() is None:
            group_signal(process, process_info, getattr(signal, "SIGKILL", signal.SIGTERM))
            process.wait(timeout=8)
        message = str(exc)
        safe = message if re.fullmatch("M3_[A-Z0-9_]+", message) else "M3_REMOTE_SUPERVISOR_FAILED"
        save(job / "job_state.json", {**current, "status": "FAILED", "error_code": safe})
    finally:
        if process is None or process.poll() is not None:
            release_slot(slot)


def file_hash(path):
    with path.open("rb") as stream:
        h = hashlib.sha256()
        for block in iter(lambda: stream.read(1024**2), b""):
            h.update(block)
    return h.hexdigest()


def pack(job):
    current = status(job)
    if current["status"] != "COMPLETED":
        raise ValueError("M3_REMOTE_RESULT_NOT_READY")
    result = job / "results"
    if not result.is_dir() or result.resolve() != result:
        raise ValueError("M3_REMOTE_RESULT_PATH_INVALID")
    members = {}
    total = 0
    packed = job / "result.zip"
    temporary = job / ("." + uuid4().hex + ".zip")
    try:
        with ZipFile(temporary, "x") as archive:
            for path in sorted(result.rglob("*")):
                if path.resolve() != path:
                    raise ValueError("M3_REMOTE_RESULT_PATH_INVALID")
                if path.is_file():
                    total += path.stat().st_size
                    if total > MAX_RESULT_BYTES:
                        raise ValueError("M3_REMOTE_RESULT_TOO_LARGE")
                    name = path.relative_to(result).as_posix()
                    archive.write(path, name)
                    members[name] = file_hash(path)
            if not members or "m3-result-manifest.json" in members:
                raise ValueError("M3_REMOTE_RESULT_EMPTY")
            execution_receipt = {key: current[key] for key in ("boltz_version", "executed_seed", "gpu_index", "retry_reason", "retry_from_gpu") if key in current}
            archive.writestr("m3-result-manifest.json", json.dumps({
                **execution_receipt,
                "attempt_id": current["attempt_id"], "job_id": job.name, "members": members,
            }, sort_keys=True))
        os.replace(temporary, packed)
    finally:
        temporary.unlink(missing_ok=True)
    return {"status": "PACKED", "sha256": file_hash(packed), "bytes": packed.stat().st_size}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="command", required=True)
    actions.add_parser("probe")
    bootstrap = actions.add_parser("bootstrap")
    bootstrap.add_argument("--approved", action="store_true")
    for command in ("submit", "status", "cancel", "pack"):
        action = actions.add_parser(command)
        action.add_argument("job", type=Path)
        if command == "submit":
            action.add_argument("--attempt-id", required=True)
            action.add_argument("--max-runtime-sec", type=int, required=True)
    args = parser.parse_args()
    if args.command == "probe":
        response = probe()
    elif args.command == "bootstrap":
        if not args.approved:
            raise ValueError("M3_BOOTSTRAP_APPROVAL_REQUIRED")
        subprocess.run([sys.executable, "-m", "pip", "install", f"boltz=={BOLTZ_VERSION}"],
                       stdout=sys.stderr, check=True, timeout=900)
        response = probe()
    else:
        check_job(args.job)
        if args.command == "submit":
            response = submit(args.job, args.attempt_id, args.max_runtime_sec)
        elif args.command == "pack":
            response = pack(args.job)
        else:
            response = status(args.job)
            if args.command == "cancel" and response["status"] not in TERMINAL | {"NOT_SUBMITTED"}:
                (args.job / "cancel.request").touch()
    print(json.dumps(response))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        message = str(error)
        print(json.dumps({"status": "ERROR", "error_code": (
            message if re.fullmatch("M3_[A-Z0-9_]+", message) else "M3_REMOTE_REQUEST_FAILED"
        )}))
        sys.exit(2)
