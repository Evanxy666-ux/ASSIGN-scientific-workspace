"""Record the approved formal UI with real Chrome. Fail closed before study creation."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

HOME = Path("D:/ASSIGN")
BOX = HOME / "qa/v080-d2-full-loop-handoff"
QA = HOME / "qa/v080-d2-full-loop"
OUT = HOME / "exports/v080-full-loop-recording"
PHASE = "PHASE_V080_FULL_LOOP_RELEASE"
CTRL = Path.home() / ".agents/skills/codex-antigravity-dual-loop/scripts/handoff_ctl.py"
FILES = {
    "screen": (HOME / "qa/v050-p2y14r-inputs/P2Y14R_vina_below_minus4p5_14.csv",
               "8c4e5ece4073f85d0ba4b079b2a6c8a0b2d1f78d4ebd8403c9e383075a59f719"),
    "fishing": (Path.home() / "Documents/ROR1项目论文/deliverables/SciAdv_Revision_20261214"
                / "01_local_analyses/p2y14r_drugclip_handoff/P2Y14R_89380218_drugclip_real.csv",
                "59e918daabc280980a36f766ad4037e7356387a03c236c2bfe5e0dd5d6bea099"),
}


def guard(lease):
    state = json.loads((BOX / "handoff_state.json").read_bytes())
    if not lease or state["active_lease_id"] != lease:
        raise SystemExit(3)
    if (state["phase"],state["gate"],state["status"],state["active_owner"]) != (
            PHASE,"FORMAL_CUTOVER","CANDIDATE_APPROVED","CODEX"):
        raise SystemExit("Formal cutover authorization required")
    return state["approved_artifact_lock"]


def heartbeat(lease):
    result = subprocess.run([sys.executable,"-B",str(CTRL),"--handoff-dir",str(BOX),"heartbeat",
                             "--lease-id",lease], capture_output=True)
    if result.returncode:
        raise SystemExit(result.returncode)


def main():
    lease = os.environ.get("V080_QA_LEASE")
    lock = guard(lease)
    import msvcrt
    import m3_unified_release as release
    candidate = release.candidate_lock(QA/"candidate-manifest.json",lease,"switch",BOX/"handoff_state.json")
    if release.active_baseline(HOME)["sha"] != candidate["sha"] or candidate["sha"] != lock["commit_sha"]:
        raise SystemExit("The approved release is not active")
    for path, expected in FILES.values():
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise SystemExit("Input digest changed")
    OUT.mkdir(exist_ok=True,parents=True)
    with (OUT/"recording.lock").open("a+b") as gate:
        gate.seek(0)
        msvcrt.locking(gate.fileno(),msvcrt.LK_NBLCK,1)
        heartbeat(lease)
        env = dict(os.environ,V080_EXPORT=str(OUT),V080_APPROVAL=json.dumps(lock),
                   V080_SCREEN=str(FILES["screen"][0]),V080_FISHING=str(FILES["fishing"][0]))
        child = subprocess.Popen(["node",str(Path(__file__).with_name("full_loop_journey.cjs"))],
                                 env=env,stderr=subprocess.DEVNULL)
        due = time.monotonic()+240
        try:
            while child.poll() is None:
                if guard(lease) != lock:
                    raise SystemExit(3)
                if time.monotonic() >= due:
                    heartbeat(lease)
                    due=time.monotonic()+240
                time.sleep(2)
            return child.returncode
        finally:
            if child.poll() is None:
                child.terminate()
                child.wait()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as error:
        raise SystemExit("Recording preflight stopped: "+type(error).__name__) from None
