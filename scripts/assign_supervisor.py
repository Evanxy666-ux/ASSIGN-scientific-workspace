"""Current-user ASSIGN launcher and loopback watchdog. Windows, standard library only."""
import argparse
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import time
from urllib.error import URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener
from uuid import uuid4

if os.name == "nt":
    import msvcrt
    import winreg
else:
    import fcntl


FORMAL_ROOT = Path("D:/ASSIGN")
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = "ASSIGN_Unified_20770_Supervisor"
SHORTCUT_NAME = "ASSIGN 本机所有者工作台.lnk"
HOLD = b"@echo off\r\necho ASSIGN update in progress. Please reopen shortly.\r\nexit /b 3\r\n"
ENVIRONMENT = (
    "ASSIGN_AGENT_AUTH_MODE", "ASSIGN_ARCHIVED_PROVENANCE_ROOT",
    "ASSIGN_LOOPBACK_WEB_PORT", "ASSIGN_DISCOVERY_RECOVER_ON_START",
)
PORTS = {"formal": (20770, 20771, 20872), "candidate": (46770, 46771, 46872)}
BACKOFF = (5, 15, 30, 60)


def stamp():
    return datetime.now(timezone.utc).isoformat()


def atomic_write(path, data):
    temp = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        with temp.open("xb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write_json(path, data):
    atomic_write(path, (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))


@contextmanager
def file_lock(path):
    """Probe or retain one byte-range lock, shared with the release controller."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as stream:
        stream.seek(0)
        try:
            if os.name == "nt":
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        try:
            yield True
        finally:
            stream.seek(0)
            if os.name == "nt":
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream, fcntl.LOCK_UN)


def run_quiet(args, **kwargs):
    kwargs.setdefault("stdin", subprocess.DEVNULL)
    kwargs.setdefault("stdout", subprocess.DEVNULL)
    kwargs.setdefault("stderr", subprocess.DEVNULL)
    return subprocess.run(args, check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), **kwargs)


def windows_powershell():
    return str(Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe")


def powershell(*args):
    return [windows_powershell(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "RemoteSigned", *args]


def launch_environment():
    settings = {k: v for k, v in os.environ.items() if not k.upper().startswith(("ASSIGN_", "DEEPSEEK_", "PG"))}
    settings["PSModulePath"] = str(Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/Modules") + ";" + settings.get("PSModulePath", "")
    return settings


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def tcp_listens(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return True
    except OSError:
        return False


@dataclass(frozen=True)
class Release:
    sha: str
    runtime: str
    script: Path
    settings: dict


def shortcut_metadata(path, *, target=None, working=None):
    ps = r"""
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
$shortcut=(New-Object -ComObject WScript.Shell).CreateShortcut($env:ASSIGN_M31_LNK)
if($env:ASSIGN_M31_LNK_TARGET){
  $shortcut.TargetPath=$env:ASSIGN_M31_LNK_TARGET
  $shortcut.WorkingDirectory=$env:ASSIGN_M31_LNK_WORKING
  $shortcut.Arguments=''
  $shortcut.Save()
}
[ordered]@{target=$shortcut.TargetPath;working_directory=$shortcut.WorkingDirectory;arguments=$shortcut.Arguments;
description=$shortcut.Description;icon_location=$shortcut.IconLocation;window_style=$shortcut.WindowStyle}|ConvertTo-Json -Compress
"""
    env = dict(launch_environment(), ASSIGN_M31_LNK=str(path))
    if target is not None:
        env.update(ASSIGN_M31_LNK_TARGET=str(target), ASSIGN_M31_LNK_WORKING=str(working))
    response = run_quiet(powershell("-Command", ps), env=env, stdout=subprocess.PIPE, encoding="utf-8", timeout=15)
    return json.loads(response.stdout)


def current_desktop():
    cmd = "[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); [Environment]::GetFolderPath('Desktop')"
    result = run_quiet(powershell("-Command", cmd), stdout=subprocess.PIPE, encoding="utf-8", timeout=10)
    path = Path(result.stdout.strip())
    if not path.is_absolute() or not path.is_dir():
        raise RuntimeError("DESKTOP_DIRECTORY_UNAVAILABLE")
    return path


class Supervisor:
    def __init__(self, root, *, profile=None, registry_path=RUN_KEY):
        if not root.is_absolute():
            raise ValueError("WORKSPACE_MUST_BE_ABSOLUTE")
        self.root = root.resolve()
        self.formal = self.root == FORMAL_ROOT.resolve()
        expected_profile = "formal" if self.formal else "candidate"
        if profile is not None and profile != expected_profile:
            raise ValueError("PORT_PROFILE_WORKSPACE_MISMATCH")
        self.web, self.api, self.db = PORTS[expected_profile]
        self.journal = self.root / "runtime/service"
        if self.journal.resolve() != self.journal:
            raise ValueError("INDIRECT_SERVICE_DIRECTORY")
        self.pointer = self.root / "Open-ASSIGN.cmd"
        self.pause = self.journal / "supervisor.paused"
        self.status_file = self.journal / "supervisor-status.json"
        self.daemon_lock = self.journal / "supervisor.lock"
        self.recovery_lock = self.journal / "supervisor-recovery.lock"
        self.cutover = self.root / "qa/m23-formal-20770-acceptance-20261205/official-cutover.lock"
        self.python = self.root / "environments/platform-m3/Scripts/python.exe"
        self.pythonw = self.python.with_name("pythonw.exe")
        self.installed = self.journal / "assign_supervisor.py"
        self.registry_path = registry_path
        self.opener = build_opener(ProxyHandler({}), NoRedirect())
        self.started = stamp()
        self.last_healthy = self.last_recovery = self.error = None
        self.recoveries = self.failures = 0
        self.retry_after = 0.0

    def parse_pointer(self):
        try:
            if self.pointer.resolve(strict=True) != self.pointer:
                return None
            raw = self.pointer.read_bytes()
            if raw == HOLD or len(raw) > 32768:
                return None
            lines = raw.decode("utf-8-sig").replace("\r\n", "\n")
            pins = re.findall(r"(?i)(?:%~dp0|[\\/])releases[\\/]([0-9a-f]{40})[\\/]scripts[\\/]unified-open\.ps1", lines)
            hashes = re.findall(r'(?i)(?:^|\s)-M2RuntimeHash\s+"?([0-9a-f]{64})(?:"|\s|$)', lines)
            if len(pins) != 1 or len(hashes) != 1:
                return None
            sha, runtime = pins[0].lower(), hashes[0].lower()
            if lines.lower().count(sha) != 1 or lines.lower().count(runtime) != 1:
                return None
            script = self.root / "releases" / sha / "scripts/unified-open.ps1"
            if script.resolve(strict=True) != script or not script.is_file():
                return None
            settings = {}
            for name in ENVIRONMENT:
                values = re.findall(r'(?im)^[ \t]*set[ \t]+"'+name+r'=([^"\n]+)"[ \t]*$', lines)
                if len(values) != 1 or len(re.findall(r'(?im)^\s*set\s+"?'+name+"=", lines)) != 1:
                    return None
                settings[name] = values[0]
            if settings["ASSIGN_LOOPBACK_WEB_PORT"] != str(self.web):
                return None
            return Release(sha, runtime, script, settings)
        except (OSError, UnicodeError):
            return None

    def owns_receipt(self, release, role, port):
        try:
            row = read_json(self.journal / f"{role}.json")
            return (row["port"] == port and row["m2_manifest"] == release.runtime
                    and Path(row["repo"]).resolve() == release.script.parents[1])
        except (OSError, ValueError, KeyError, TypeError):
            return False

    def health(self, release):
        db = tcp_listens(self.db)
        api = web = False
        if release and self.owns_receipt(release, "Api", self.api):
            try:
                url = f"http://127.0.0.1:{self.api}/api/v1/health/local-review"
                with self.opener.open(url, timeout=2) as response:
                    row = json.loads(response.read(32768))
                    api = response.status == 200 and (
                        row.get("mode"), row.get("status"), row.get("revision")
                    ) == ("local-review", "READY", "0034_research_management")
            except (OSError, URLError, ValueError, AttributeError, TimeoutError):
                pass
        if release and self.owns_receipt(release, "Web", self.web):
            try:
                with self.opener.open(f"http://127.0.0.1:{self.web}/", timeout=2) as response:
                    web = response.status == 200
            except (OSError, URLError, TimeoutError):
                pass
        return {"web_ready": web, "api_ready": api, "db_listening": db}

    def fence(self):
        if self.pause.exists():
            return "PAUSED_BY_OPERATOR", self.parse_pointer()
        release = self.parse_pointer()
        if release is None:
            return "YIELDED_CUTOVER_HOLD", None
        with file_lock(self.cutover) as available:
            if not available:
                return "YIELDED_CUTOVER_LOCK", release
        return None, release

    def action_arguments(self, release, action):
        argv = powershell("-File", str(release.script), "-Action", action,
                          "-WorkspaceRoot", str(self.root), "-ManagedDatabase", "-M2RuntimeHash", release.runtime,
                          "-WebPort", str(self.web), "-ApiPort", str(self.api), "-DatabasePort", str(self.db))
        optional = self.root / "runtime/local-science.json"
        if optional.is_file():
            argv += ["-SettingsFile", str(optional)]
        return argv

    def recover(self, release):
        source = release.script.read_text(encoding="utf-8-sig")
        actions = re.search(r"(?i)\[ValidateSet\(([^)]+)\)\]", source)
        modern = actions is not None and re.search(r"""(?i)['"]Start['"]""", actions[1])
        env = dict(launch_environment(), **release.settings, ASSIGN_SUPERVISOR_CHILD="1")
        for action in ("Start",) if modern else ("Api", "Web"):
            run_quiet(self.action_arguments(release, action), env=env, timeout=255)

    def snapshot(self, status, release, health):
        return {"schema_version": "1.0", "status": status, "pid": os.getpid(),
                "started_at": self.started, "active_sha": release.sha if release else None,
                "m2_manifest": release.runtime if release else None,
                "autostart_registered": self.registered(self.registry_path), "paused": self.pause.exists(),
                **health, "recoveries_count": self.recoveries, "consecutive_failures": self.failures,
                "last_check_at": stamp(), "last_healthy_at": self.last_healthy,
                "last_recovery_at": self.last_recovery, "last_error": self.error}

    def tick(self):
        status, release = self.fence()
        health = {"web_ready": False, "api_ready": False, "db_listening": False}
        if status is None:
            health = self.health(release)
            if all(health.values()):
                status = "HEALTHY"
            elif time.monotonic() < self.retry_after:
                status = "RECOVERY_BACKOFF"
            else:
                with file_lock(self.recovery_lock) as acquired:
                    if not acquired:
                        status = "RECOVERY_IN_PROGRESS"
                    else:
                        status, current = self.fence()
                        if status is None and current != release:
                            status = "YIELDED_POINTER_CHANGED"
                        if status is None:
                            try:
                                self.recover(current)
                                health = self.health(current)
                                if not all(health.values()):
                                    raise RuntimeError("SERVICE_READINESS_NOT_REESTABLISHED")
                            except (OSError, subprocess.SubprocessError, RuntimeError):
                                self.failures += 1
                                self.retry_after = time.monotonic() + BACKOFF[min(self.failures - 1, len(BACKOFF) - 1)]
                                self.error = "SERVICE_RECOVERY_FAILED"
                                status = "DEGRADED"
                            else:
                                self.recoveries += 1
                                self.last_recovery = stamp()
                                status = "HEALTHY"
            if status == "HEALTHY":
                self.last_healthy, self.failures, self.retry_after, self.error = stamp(), 0, 0, None
        result = self.snapshot(status, release, health)
        write_json(self.status_file, result)
        return result

    def daemon(self, interval):
        self.journal.mkdir(parents=True, exist_ok=True)
        with file_lock(self.daemon_lock) as acquired:
            if not acquired:
                return 0
            logger = logging.getLogger("assign_supervisor")
            logger.setLevel(logging.INFO)
            handler = RotatingFileHandler(self.journal / "supervisor.log", maxBytes=2_000_000, backupCount=2, encoding="utf-8")
            logger.addHandler(handler)
            try:
                previous = None
                while True:
                    try:
                        state = self.tick()
                        info = state["status"], state["active_sha"], state["recoveries_count"], state["consecutive_failures"]
                        if info != previous:
                            logger.info("%s status=%s sha=%s recoveries=%s consecutive_failures=%s", stamp(), *info)
                            previous = info
                    except (OSError, ValueError, RuntimeError):
                        logger.warning("%s supervisor check could not be recorded", stamp())
                    remaining = self.retry_after - time.monotonic()
                    time.sleep(min(interval, remaining) if remaining > 0 else interval)
            finally:
                logger.removeHandler(handler)
                handler.close()

    def registry_allowed(self, key):
        if os.name != "nt":
            return False
        return (self.formal and key.casefold() == RUN_KEY.casefold()) or (
            key.casefold().startswith("software\\assign\\m31tests\\") and "\\" not in key[len("Software\\ASSIGN\\M31Tests\\"):]
        )

    def autostart_value(self):
        return f'"{self.pythonw}" "{self.installed}" daemon --workspace-root "{self.root}"'

    def registered(self, key):
        if not self.registry_allowed(key):
            return False
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as handle:
                return winreg.QueryValueEx(handle, RUN_VALUE) == (self.autostart_value(), winreg.REG_SZ)
        except FileNotFoundError:
            return False

    def set_autostart(self, key, install):
        if not self.registry_allowed(key):
            raise ValueError("UNAUTHORIZED_REGISTRY_SCOPE")
        if install:
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE | winreg.KEY_QUERY_VALUE) as handle:
                try:
                    current = winreg.QueryValueEx(handle, RUN_VALUE)
                except FileNotFoundError:
                    current = None
                wanted = (self.autostart_value(), winreg.REG_SZ)
                if current is not None and current != wanted:
                    raise RuntimeError("AUTOSTART_OWNER_MISMATCH")
                winreg.SetValueEx(handle, RUN_VALUE, 0, winreg.REG_SZ, wanted[0])
        else:
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE | winreg.KEY_QUERY_VALUE) as handle:
                    value, _ = winreg.QueryValueEx(handle, RUN_VALUE)
                    if value != self.autostart_value():
                        raise RuntimeError("AUTOSTART_OWNER_MISMATCH")
                    winreg.DeleteValue(handle, RUN_VALUE)
            except FileNotFoundError:
                pass

    def update_shortcut(self, desktop, backup):
        link = desktop / SHORTCUT_NAME
        original = link.read_bytes()
        old = shortcut_metadata(link)
        backup.mkdir(parents=True)
        with (backup / link.name).open("xb") as copied:
            copied.write(original)
        write_json(backup / "previous-shortcut-metadata.json", old)
        pending = desktop / f".ASSIGN-{uuid4().hex}.lnk"
        try:
            shutil.copyfile(link, pending)
            shortcut_metadata(pending, target=self.pointer, working=self.root)
            new = shortcut_metadata(pending)
            if Path(new["target"]).resolve() != self.pointer or Path(new["working_directory"]).resolve() != self.root or new["arguments"]:
                raise RuntimeError("DESKTOP_SHORTCUT_VERIFICATION_FAILED")
            if link.read_bytes() != original:
                raise RuntimeError("DESKTOP_SHORTCUT_CHANGED_DURING_BACKUP")
            os.replace(pending, link)
        finally:
            pending.unlink(missing_ok=True)
        return {"status": "PASS", "before": old, "after": new,
                "original_sha256": hashlib.sha256(original).hexdigest(),
                "updated_sha256": hashlib.sha256(link.read_bytes()).hexdigest(),
                "backup": str(backup / link.name)}

    def install(self, desktop=False, backup=None):
        if not self.registry_allowed(self.registry_path):
            raise ValueError("UNAUTHORIZED_REGISTRY_SCOPE")
        if not self.python.is_file() or not self.pythonw.is_file():
            raise RuntimeError("ASSIGN_PYTHON_RUNTIME_MISSING")
        if desktop and (not self.formal or backup is None or not backup.is_relative_to(self.root / "qa")):
            raise ValueError("DESKTOP_BACKUP_SCOPE_REQUIRED")
        self.journal.mkdir(parents=True, exist_ok=True)
        code = Path(__file__).read_bytes()
        atomic_write(self.installed, code)
        for helper in ("stop-assign-services.ps1", "unified-env.ps1", "unified-process.ps1", "unified-postgres.ps1", "unified-postgres-recovery.ps1"):
            source = Path(__file__).with_name(helper)
            atomic_write(self.journal / helper, source.read_bytes())
        for name, action in (("Start-ASSIGN-Background.cmd", "resume"), ("Stop-ASSIGN.cmd", "stop"), ("Status-ASSIGN.cmd", "status")):
            script = (f'@echo off\r\nsetlocal\r\n"%~dp0environments\\platform-m3\\Scripts\\python.exe" -B '
                      f'"%~dp0runtime\\service\\assign_supervisor.py" {action} --workspace-root "%~dp0."\r\nexit /b %errorlevel%\r\n')
            atomic_write(self.root / name, script.encode("ascii"))
        if desktop:
            receipt = self.update_shortcut(current_desktop(), backup)
            write_json(backup.parent / "desktop-shortcut-receipt.json", receipt)
        self.set_autostart(self.registry_path, True)
        return {"status": "INSTALLED", "autostart_registered": self.registered(self.registry_path)}

    def daemon_online(self):
        if not self.daemon_lock.is_file():
            return False
        with file_lock(self.daemon_lock) as free:
            return not free

    def status(self):
        release = self.parse_pointer()
        health = self.health(release)
        online = self.daemon_online()
        try:
            recorded = read_json(self.status_file) if online else {}
        except (OSError, ValueError):
            recorded = {}
        status = "PAUSED_BY_OPERATOR" if self.pause.exists() else ("HEALTHY" if online and all(health.values()) else "DEGRADED")
        current = self.snapshot(status, release, health)
        if online:
            for key in ("pid", "started_at", "consecutive_failures", "recoveries_count", "last_healthy_at", "last_recovery_at", "last_error"):
                current[key] = recorded.get(key)
        else:
            current.update(pid=None, started_at=None)
        return {**current, "daemon_online": online}

    def ensure_daemon(self):
        if not self.installed.is_file() or not self.pythonw.is_file():
            raise RuntimeError("ASSIGN_SUPERVISOR_NOT_INSTALLED")
        if not self.daemon_online():
            subprocess.Popen(
                [str(self.pythonw), "-B", str(self.installed), "daemon", "--workspace-root", str(self.root),
                 "--registry-path", self.registry_path], cwd=self.root, env=launch_environment(),
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )

    def resume(self):
        self.journal.mkdir(parents=True, exist_ok=True)
        with file_lock(self.recovery_lock) as acquired:
            if not acquired:
                raise RuntimeError("SUPERVISOR_OPERATION_IN_PROGRESS_RETRY")
            with file_lock(self.cutover) as available:
                if not available or self.parse_pointer() is None:
                    raise RuntimeError("SUPERVISOR_YIELDS_TO_CUTOVER")
                self.pause.unlink(missing_ok=True)
                self.ensure_daemon()
        deadline = time.monotonic() + 260
        while time.monotonic() < deadline:
            result = self.status()
            if result["status"] == "HEALTHY" or self.pause.exists():
                return result
            time.sleep(.5)
        raise RuntimeError("SUPERVISOR_RESUME_READINESS_TIMEOUT")

    def stop(self):
        self.journal.mkdir(parents=True, exist_ok=True)
        atomic_write(self.pause, (stamp() + "\n").encode("ascii"))
        deadline = time.monotonic() + 260
        while time.monotonic() < deadline:
            with file_lock(self.recovery_lock) as acquired:
                if acquired:
                    with file_lock(self.cutover) as available:
                        release = self.parse_pointer()
                        if not available or release is None:
                            raise RuntimeError("SUPERVISOR_YIELDS_TO_CUTOVER")
                        helper = release.script.with_name("stop-assign-services.ps1")
                        if not helper.is_file():
                            helper = Path(__file__).with_name("stop-assign-services.ps1")
                        try:
                            run_quiet(powershell("-File", str(helper), "-WorkspaceRoot", str(self.root),
                                                 "-ReleaseRoot", str(release.script.parents[1]), "-RuntimeHash", release.runtime,
                                                 "-WebPort", str(self.web), "-ApiPort", str(self.api), "-DatabasePort", str(self.db)),
                                      env=launch_environment(), timeout=120, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
                        except subprocess.CalledProcessError as error:
                            atomic_write(self.journal / "supervisor-stop.err", (error.stdout or b"")[-32768:])
                            raise RuntimeError("OWNED_SERVICE_STOP_FAILED_SEE_SUPERVISOR_STOP_ERR") from None
                        if any(tcp_listens(port) for port in (self.web, self.api, self.db)):
                            raise RuntimeError("UNEXPECTED_LISTENER_AFTER_STOP")
                        return self.status()
            time.sleep(.25)
        raise RuntimeError("SUPERVISOR_STOP_OPERATION_TIMEOUT")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("daemon", "ensure-once", "status", "stop", "resume", "install-autostart", "uninstall-autostart"))
    parser.add_argument("--workspace-root", type=Path, required=True)
    parser.add_argument("--profile", choices=PORTS)
    parser.add_argument("--interval-sec", type=float, default=15)
    parser.add_argument("--registry-path", default=RUN_KEY)
    parser.add_argument("--update-desktop-shortcut", action="store_true")
    parser.add_argument("--shortcut-backup-dir", type=Path)
    args = parser.parse_args(argv)
    if not 1 <= args.interval_sec <= 60:
        parser.error("--interval-sec must be between 1 and 60")
    try:
        service = Supervisor(args.workspace_root, profile=args.profile, registry_path=args.registry_path)
        if args.command == "daemon":
            return service.daemon(args.interval_sec)
        if args.command == "uninstall-autostart":
            service.set_autostart(args.registry_path, False)
            result = {"status": "UNINSTALLED"}
        elif args.command == "install-autostart":
            backup = args.shortcut_backup_dir.resolve() if args.shortcut_backup_dir else None
            result = service.install(args.update_desktop_shortcut, backup)
        elif args.command == "ensure-once":
            service.journal.mkdir(parents=True, exist_ok=True)
            result = service.tick()
        else:
            result = getattr(service, args.command)()
        print(json.dumps(result, ensure_ascii=True, indent=2))
        return 2 if args.command == "ensure-once" and result["status"] != "HEALTHY" else 0
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        label = str(error)
        code = label if re.fullmatch("[A-Z0-9_]+", label) else "ASSIGN_SUPERVISOR_OPERATION_FAILED"
        if sys.stderr:
            print(json.dumps({"status": "ERROR", "error_code": code}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

