"""Operator-only, one-shot Linux device witness. Never invoked by a web upload or API."""
import argparse
import csv
import hashlib
import json
import os
import re
import signal
import socket
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from .m2_uploads import strict_json
from . import m22_process_guard

BASE = Path("/mnt/projects/assign_native_validation")
GPU_ID = re.compile(r"GPU-[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
DIGEST = re.compile(r"[a-f0-9]{64}")
STEPS = ("init", "dense", "chiral_atom", "stereo_bond", "fk")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest_file(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def exclusive_json(path, doc):
    with path.open("x", encoding="utf8") as f:
        json.dump(doc, f, allow_nan=False, sort_keys=True)
        f.flush()
        os.fsync(f.fileno())


def start_ticks(pid):
    return int(Path(f"/proc/{pid}/stat").read_text().rsplit(") ", 1)[1].split()[19])


def apps():
    out = subprocess.run(["nvidia-smi", "--query-compute-apps=gpu_uuid,pid,used_gpu_memory",
                          "--format=csv,noheader,nounits"], check=True, timeout=1.5,
                         capture_output=True, text=True)
    return [(gpu.strip(), int(pid), used.strip()) for gpu, pid, used in csv.reader(out.stdout.splitlines())]


def check_binding(req, root):
    uuid = req.get("gpu_uuid", "")
    require(isinstance(uuid, str) and GPU_ID.fullmatch(uuid), "INVALID_PHYSICAL_DEVICE")
    require(req.get("server") == "paratera" and req.get("hostname") == socket.gethostname(), "HOST_IDENTITY_MISMATCH")
    require(Path(req["interpreter"]).resolve() == Path(sys.executable).resolve(), "INTERPRETER_MISMATCH")
    expires = datetime.fromisoformat(req["authorized_until"].replace("Z", "+00:00"))
    require(expires.tzinfo and datetime.now(timezone.utc) < expires, "AUTHORIZATION_EXPIRED")
    manifest = root / "bundle-manifest.json"
    require(root.parent == BASE / "control" and
            digest_file(manifest) == req.get("bundle_sha256") == root.name, "BUNDLE_PIN_MISMATCH")
    files = strict_json(manifest.read_bytes())["files"]
    require(isinstance(files, dict) and len(files) > 0, "EMPTY_BUNDLE")
    for name, expected in files.items():
        p = (root / name).resolve()
        require(p.is_relative_to(root) and digest_file(p) == expected, "BUNDLE_MEMBER_MISMATCH")
    # All locally importable Python files must be covered, including package initializers.
    pyfiles = {p.relative_to(root).as_posix() for p in root.rglob("*.py")}
    require(pyfiles <= files.keys() and not list(root.rglob("*.pyc")), "UNPINNED_EXECUTABLE")
    require(req.get("phase") in {"P2B", "STAGE4"} and req["attempt_id"] == "attempt_0001"
            and re.fullmatch(r"[A-Za-z0-9_-]{1,100}", req["run_id"]), "EXECUTION_SCOPE_INVALID")
    if req["phase"] == "P2B":
        require(req.get("schema") == "assign.cuda-probe-authorization.v1"
                and req.get("wall_seconds") == 60 and req.get("target_mib") == 512
                and req.get("batches") == 1 and req.get("retries") == 0
                and req.get("probe_sha256") == files.get("skill_agent_phase1_2/scientific/m22_cuda_probe.py"),
                "P2B_SEPARATE_AUTHORIZATION_REQUIRED")
    else:
        require(req.get("wall_seconds") in (3600, 5400)
                and req.get("schema") == "assign.native-standard-execution.v1", "STAGE4_AUTHORIZATION_REQUIRED")


def check_gates(req, paths):
    gates = ("p1", "p2a") if req["phase"] == "P2B" else ("p1", "p2a", "p2b")
    for gate in gates:
        p = getattr(paths, gate)
        require(p is not None and digest_file(p) == req.get(gate + "_sha256"), "GATE_PIN_MISMATCH")
        record = strict_json(p.read_bytes())
        require(record.get("status") == "PASS" and record.get("gate") == gate.upper(), "GATE_NOT_PASSED")
        require(record.get("bundle_sha256") == req["bundle_sha256"], "GATE_BUNDLE_MISMATCH")
        if gate in ("p2a", "p2b"):
            require(record.get("bundle_sha256") == req["bundle_sha256"] and record.get("server") == req["server"] and record.get("hostname") == req["hostname"],
                    "REMOTE_GATE_SCOPE_MISMATCH")
        if gate == "p2b":
            require(record.get("gpu_uuid") == req["gpu_uuid"] and record.get("phase") == "P2B", "WRONG_TEST_DEVICE")


def owned_signal(proc, ticks, sig):
    if proc.poll() is None:
        require(start_ticks(proc.pid) == ticks and os.getpgid(proc.pid) == proc.pid, "CHILD_IDENTITY_UNKNOWN")
        os.killpg(proc.pid, sig)


def observe(req, proc, ticks, directory, deadline):
    probe = req["phase"] == "P2B"
    reserve = 10 if probe else 120
    samples, acknowledged = [], set()
    highest = 0
    os_argv = []
    try:
        while proc.poll() is None:
            if time.monotonic() >= deadline - reserve:
                raise TimeoutError("WORK_DEADLINE_REACHED")
            require(start_ticks(proc.pid) == ticks, "CHILD_IDENTITY_CHANGED")
            matches = [(gpu, used) for gpu, pid, used in apps() if pid == proc.pid]
            for gpu, used in matches:
                require(gpu == req["gpu_uuid"] and used.isdigit(), "UNATTRIBUTABLE_GPU_SAMPLE")
                highest = max(highest, int(used))
                require(not probe or highest <= 512, "PROBE_MEMORY_TARGET_EXCEEDED")
                if not os_argv:
                    raw = Path(f"/proc/{proc.pid}/cmdline").read_bytes()
                    os_argv = [os.fsdecode(x) for x in raw.rstrip(b"\0").split(b"\0")]
                    require(start_ticks(proc.pid) == ticks and os_argv == proc.args, "OBSERVED_OS_ARGV_MISMATCH")
                samples.append([time.time(), gpu, proc.pid, int(used)])
                if probe:
                    for label in STEPS:
                        if label not in acknowledged and (directory / ("ready-" + label)).exists():
                            (directory / ("seen-" + label)).touch(exist_ok=False)
                            acknowledged.add(label)
            time.sleep(0.1 if probe else 0.75)
        require(proc.returncode == 0 and samples and (not probe or acknowledged == set(STEPS)), "EXECUTION_NOT_WITNESSED")
        while time.monotonic() < deadline - 1.5:
            guard = directory / "session-exit.json"
            if guard.is_file():
                verdict = strict_json(guard.read_bytes())
                require(verdict.get("session_id") == proc.pid and verdict.get("process_start_ticks") == ticks
                        and verdict.get("reason") == "NORMAL_EXIT" and verdict.get("session_empty") is True,
                        "OWNED_PROCESS_SESSION_NOT_CLEAN")
                if not any(gpu == req["gpu_uuid"] for gpu, _, _ in apps()):
                    return
            time.sleep(0.1)
        raise TimeoutError("DEVICE_RELEASE_UNKNOWN")
    finally:
        if proc.poll() is None:
            owned_signal(proc, ticks, signal.SIGTERM)
            try:
                proc.wait(timeout=min(2, max(0, deadline - time.monotonic() - 2)))
            except subprocess.TimeoutExpired:
                owned_signal(proc, ticks, signal.SIGKILL)
                proc.wait(timeout=max(0.05, deadline-time.monotonic()))
        exclusive_json(directory/"process-observations.json", {"schema":"assign.gpu-process-observations.v1",
            "phase":req["phase"], "run_id":req["run_id"], "attempt_id":req["attempt_id"],
            "pid":proc.pid,"process_start_ticks":ticks,"gpu_uuid":req["gpu_uuid"],"samples":samples,
            "returncode":proc.returncode,"os_argv":os_argv,"sampled_peak_mib":highest,"probe_handshakes":sorted(acknowledged)})


def main():
    import fcntl
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("authorization", "p1", "p2a", "p2b", "package", "handoff"):
        parser.add_argument("--" + name, type=Path, required=name in ("authorization","p1","p2a"))
    parser.add_argument("--authorization-sha256", required=True)
    args = parser.parse_args()
    require(digest_file(args.authorization) == args.authorization_sha256, "AUTHORIZATION_HASH_MISMATCH")
    req = strict_json(args.authorization.read_bytes())
    bundle = Path(__file__).resolve().parents[2]
    check_binding(req, bundle)
    check_gates(req, args)
    phase = req["phase"]
    probe = phase == "P2B"
    require((probe and args.package is None and args.handoff is None) or
            (not probe and args.package is not None and args.handoff is not None), "UNEXPECTED_INPUT")
    # Receipts and one-shot claims survive a supervisor crash. Reconciling never resubmits.
    state = BASE / "p2y14r-fresh-01"
    state.mkdir(exist_ok=True)
    with (state/(req["gpu_uuid"]+".lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        require(not any(gpu == req["gpu_uuid"] for gpu, _, _ in apps()), "GPU_ALREADY_IN_USE")
        out = state / phase
        out.mkdir(exist_ok=False)
        exclusive_json(out/"claim.json", {"authorization_sha256":args.authorization_sha256,"phase":phase,
                       "run_id":req["run_id"], "attempt_id":req["attempt_id"], "utc":time.time()})
        if probe:
            module = "m22_cuda_probe"
            child_args = []
        else:
            module = "m22_standard_runner"
            require(re.fullmatch(r"[0-9a-fA-F-]{36}", req["package_id"]), "INVALID_PACKAGE_ID")
            work = BASE / req["package_id"]
            work.mkdir(exist_ok=True)
            child_args = ["--authorization",str(args.authorization.resolve()),"--authorization-sha256",args.authorization_sha256,
                          "--package",str(args.package.resolve()),"--handoff",str(args.handoff.resolve()),
                          "--attempt-dir",str(work/req["attempt_id"])]
        cmd = [sys.executable, "-B", "-m", "skill_agent_phase1_2.scientific." + module, *child_args]
        start = time.monotonic()
        deadline = start + req["wall_seconds"]
        env = dict(os.environ, CUDA_VISIBLE_DEVICES=req["gpu_uuid"], BOLTZ_CACHE="/data/boltz/weights",
                   PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1", PYTHONPATH=str(bundle),
                   ASSIGN_STANDARD_SUPERVISOR_PID=str(os.getpid()), ASSIGN_APPROVED_GPU_PHASE=phase,
                   ASSIGN_PROBE_DIRECTORY=str(out), ASSIGN_PROBE_STEP_DEADLINE=str(deadline-10))
        receipt = dict(gate="P2B" if probe else "STAGE4_PROCESS", phase=phase, run_id=req["run_id"], attempt_id=req["attempt_id"], server=req["server"], hostname=req["hostname"], gpu_uuid=req["gpu_uuid"],
                       bundle_sha256=req["bundle_sha256"],authorization_sha256=args.authorization_sha256,status="UNKNOWN")
        try:
            with (out/"process.log").open("xb") as log:
                supervisor = os.getpid()
                supervisor_ticks = start_ticks(supervisor)
                shutdown_reserve = 10 if probe else 120
                def arm_deadline():
                    m22_process_guard.arm(supervisor, supervisor_ticks, deadline-shutdown_reserve, out)
                proc = subprocess.Popen(cmd, env=env, cwd=bundle, start_new_session=True, preexec_fn=arm_deadline,
                                        stdout=log, stderr=subprocess.STDOUT)
                ticks = start_ticks(proc.pid)
                observe(req,proc,ticks,out,deadline)
            if probe:
                result = strict_json((out/"probe-result.json").read_bytes())
                require(set(result["steps"]) == set(STEPS)-{"init"} and result["torch"] == "2.10.0+cu128"
                        and result["cuda_build"] == "12.8", "PROBE_WRONG_RUNTIME_OR_STEPS")
            require(time.monotonic() <= deadline,"WALL_LIMIT_EXCEEDED")
            receipt["status"]="PASS"
        finally:
            receipt.update(wall_seconds=time.monotonic()-start,cost="UNKNOWN",models_loaded=0 if probe else None)
            exclusive_json(out/"completion.json",receipt)


if __name__ == "__main__":
    main()
