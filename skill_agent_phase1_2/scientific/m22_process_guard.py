"""Linux deadline guard for one operator-owned session. Runs independently of the witness."""
import ctypes
import json
import os
import signal
import time
from pathlib import Path


def identity(pid):
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(") ", 1)[1].split()
        return fields[0], int(fields[2]), int(fields[3]), int(fields[19])
    except (FileNotFoundError, ProcessLookupError):
        return None


def alive(pid, ticks):
    state = identity(pid)
    return state is not None and state[0] not in ("Z", "X") and state[3] == ticks


def session_members(leader):
    members = []
    for entry in os.scandir("/proc"):
        if entry.name.isdigit():
            pid = int(entry.name)
            state = identity(pid)
            if state and state[2] == leader and state[0] not in ("Z", "X"):
                members.append((pid, state[3]))
    return members


def open_pidfd(pid):
    if hasattr(os, "pidfd_open"):
        return os.pidfd_open(pid)
    libc = ctypes.CDLL(None, use_errno=True)
    if hasattr(libc, "pidfd_open"):
        fd = libc.pidfd_open(pid, 0)
    elif os.uname().machine in ("x86_64", "aarch64"):
        # Linux UAPI __NR_pidfd_open for the two explicit 64-bit ABIs.
        fd = libc.syscall(434, pid, 0)
    else:
        raise RuntimeError("PIDFD_REQUIRED")
    if fd < 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))
    return fd


def stop_members(leader, leader_ticks, sig):
    # A fresh session always starts with the leader as its group and session ID.
    current = identity(leader)
    if current and current[3] != leader_ticks:
        raise RuntimeError("SESSION_ID_REUSED")
    for pid, ticks in session_members(leader):
        try:
            fd = open_pidfd(pid)
        except ProcessLookupError:
            continue
        try:
            state = identity(pid)
            if state and state[2] == leader and state[3] == ticks:
                signal.pidfd_send_signal(fd, sig)
        except ProcessLookupError:
            pass
        finally:
            os.close(fd)


def watch(supervisor, supervisor_ticks, leader, leader_ticks, deadline, result):
    reason = "NORMAL_EXIT"
    while alive(leader, leader_ticks):
        if not alive(supervisor, supervisor_ticks):
            reason = "SUPERVISOR_LOST"
            break
        if time.monotonic() >= deadline:
            reason = "DEADLINE"
            break
        time.sleep(0.08)
    if session_members(leader):
        if reason == "NORMAL_EXIT":
            reason = "RESIDUAL_PROCESS"
        stop_members(leader, leader_ticks, signal.SIGTERM)
        soft_end = time.monotonic() + 0.5
        while time.monotonic() < soft_end and session_members(leader):
            time.sleep(0.05)
        for _ in range(10):
            if not session_members(leader):
                break
            stop_members(leader, leader_ticks, signal.SIGKILL)
            time.sleep(0.05)
    doc = dict(reason=reason, session_id=leader, process_start_ticks=leader_ticks,
               session_empty=not session_members(leader))
    temp = result.with_suffix(".pending")
    with temp.open("x", encoding="utf8") as stream:
        json.dump(doc, stream)
        stream.flush()
        os.fsync(stream.fileno())
    os.link(temp, result)
    temp.unlink()


def arm(supervisor, supervisor_ticks, deadline, directory):
    """Called by the single-threaded launcher after setsid, before scientific exec."""
    if not hasattr(signal, "pidfd_send_signal"):
        raise RuntimeError("PIDFD_REQUIRED")
    leader = os.getpid()
    leader_ticks = identity(leader)[3]
    if os.getsid(leader) != leader:
        raise RuntimeError("PRIVATE_SESSION_REQUIRED")
    # Fail before exec on hosts that do not provide usable pidfds.
    fd = open_pidfd(leader)
    signal.pidfd_send_signal(fd, 0)
    os.close(fd)
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(1, signal.SIGKILL, 0, 0, 0) or os.getppid() != supervisor:
        raise RuntimeError("PARENT_DEATH_GUARD_UNAVAILABLE")
    if os.fork() == 0:
        try:
            os.setsid()
            # Drop inherited subprocess error pipes, logs and locks.
            os.closerange(0, os.sysconf("SC_OPEN_MAX"))
            watch(supervisor, supervisor_ticks, leader, leader_ticks, deadline, directory/"session-exit.json")
        finally:
            os._exit(0)
