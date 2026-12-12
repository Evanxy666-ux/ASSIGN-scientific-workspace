"""Build-only fault injection and Windows integration using disposable resources."""
import json
from pathlib import Path
import sys
from uuid import uuid4

import pytest

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
SHA = "a" * 40
MANIFEST = "b" * 64
ASSIGNMENTS = (
    'set "ASSIGN_AGENT_AUTH_MODE=local-byok"',
    'set "ASSIGN_ARCHIVED_PROVENANCE_ROOT=archive"',
    'set "ASSIGN_LOOPBACK_WEB_PORT=46770"',
    'set "ASSIGN_DISCOVERY_RECOVER_ON_START=0"',
)


@pytest.fixture
def service(tmp_path):
    import assign_supervisor as module
    launch = tmp_path / "releases" / SHA / "scripts/unified-open.ps1"
    launch.parent.mkdir(parents=True)
    launch.write_text("[ValidateSet('Open','Start','Api','Web','Verify')]", encoding="ascii")
    command = f'"%~dp0releases\\{SHA}\\scripts\\unified-open.ps1" -Action Open -M2RuntimeHash {MANIFEST}'
    (tmp_path / "Open-ASSIGN.cmd").write_text("\n".join((*ASSIGNMENTS, command)), encoding="ascii")
    s = module.Supervisor(tmp_path)
    s.journal.mkdir(parents=True)
    return s


@pytest.mark.parametrize("fence", ["pause", "hold", "cutover"])
def test_fences_prevent_launch(service, monkeypatch, fence):
    import assign_supervisor as module
    monkeypatch.setattr(service, "recover", lambda *_: pytest.fail("launcher was called"))
    if fence == "pause":
        service.pause.touch()
        assert service.tick()["status"] == "PAUSED_BY_OPERATOR"
    elif fence == "hold":
        service.pointer.write_bytes(module.HOLD)
        assert service.tick()["status"] == "YIELDED_CUTOVER_HOLD"
    else:
        service.cutover.parent.mkdir(parents=True)
        with module.file_lock(service.cutover) as acquired:
            assert acquired
            assert service.tick()["status"] == "YIELDED_CUTOVER_LOCK"


def test_web_recovery_is_silent_and_persisted(service, monkeypatch):
    import assign_supervisor as module
    calls = []
    monkeypatch.setattr(module, "run_quiet", lambda args, **options: calls.append(args))
    offline = dict(web_ready=False, api_ready=True, db_listening=True)
    online = dict(web_ready=True, api_ready=True, db_listening=True)
    checks = iter((offline,online))
    monkeypatch.setattr(service,"health",lambda *_: next(checks))
    state = service.tick()
    assert state["status"] == "HEALTHY" and state["recoveries_count"] == 1
    assert calls[0][calls[0].index("-Action")+1] == "Start"
    assert state["active_sha"] == SHA and json.loads(service.status_file.read_bytes()) == state


def test_dynamic_pointer_and_legacy_fallback(service, monkeypatch):
    import assign_supervisor as module
    selected = service.parse_pointer()
    assert selected.sha == SHA and selected.runtime == MANIFEST
    selected.script.write_text("[ValidateSet('Open','Api','Web','Verify')]", encoding="ascii")
    calls = []
    monkeypatch.setattr(module,"run_quiet",lambda args,**options: calls.append(args[args.index("-Action")+1]))
    service.recover(selected)
    assert calls == ["Api","Web"]
    service.pointer.write_bytes(service.pointer.read_bytes()+b"\n"+ASSIGNMENTS[0].encode())
    assert service.parse_pointer() is None


@pytest.mark.skipif(sys.platform != "win32", reason="Windows byte-range lock")
def test_duplicate_daemon_exits_without_inspection(service, monkeypatch):
    import assign_supervisor as module
    monkeypatch.setattr(service, "tick", lambda: pytest.fail("duplicate daemon inspected services"))
    with module.file_lock(service.daemon_lock) as acquired:
        assert acquired
        assert service.daemon(15) == 0


@pytest.mark.skipif(sys.platform != "win32", reason="Windows HKCU")
def test_temporary_registry_scope_roundtrip(service):
    import assign_supervisor as module
    import winreg
    key = r"Software\ASSIGN\M31Tests" + "\\" + uuid4().hex
    try:
        assert not service.registered(key)
        service.set_autostart(key, True)
        assert service.registered(key)
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as handle:
            assert winreg.QueryValueEx(handle,module.RUN_VALUE)[0] == service.autostart_value()
        service.set_autostart(key, False)
        assert not service.registered(key)
    finally:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER,key)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows shortcut format")
def test_desktop_shortcut_backup_preserves_original_bytes(service,tmp_path):
    import assign_supervisor as module
    desktop = tmp_path / "fake-desktop"
    desktop.mkdir()
    shortcut = desktop / module.SHORTCUT_NAME
    target = tmp_path / "legacy.cmd"
    target.write_text("@echo off",encoding="ascii")
    module.shortcut_metadata(shortcut,target=target,working=tmp_path)
    original = shortcut.read_bytes()
    proof = service.update_shortcut(desktop,tmp_path/"backup")
    assert proof["status"] == "PASS"
    assert (tmp_path/"backup"/shortcut.name).read_bytes() == original
    assert Path(proof["after"]["target"]) == service.pointer
    assert Path(proof["after"]["working_directory"]) == tmp_path


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PostgreSQL launcher")
@pytest.mark.parametrize("situation,removed", [("missing",False),("reused",True),("postgres",False),("listening",False)])
def test_stale_postmaster_requires_proven_non_postgres_pid(tmp_path,situation,removed):
    import os
    import subprocess
    import assign_supervisor as module

    data = tmp_path / "data"
    data.mkdir()
    marker = data / "postmaster.pid"
    original = b"99999\nfixture\n"
    marker.write_bytes(original)
    ps = r"""
$ErrorActionPreference='Stop'
. $env:M31_TEST_HELPER
function Listening {return ($env:M31_PID_CASE -eq 'listening')}
function Get-Process {
  param([int]$Id,$ErrorAction)
  if($env:M31_PID_CASE -eq 'missing'){return}
  return [pscustomobject]@{ProcessName=$(if($env:M31_PID_CASE -eq 'postgres'){'postgres'}else{'unrelated'});Id=$Id}
}
function Get-CimInstance {param($ClassName,$Filter,$ErrorAction)}
Repair-ReusedPostmasterPid $env:M31_TEST_DATA $env:M31_TEST_ROOT
"""
    env = dict(os.environ,M31_TEST_HELPER=str(SCRIPTS/"unified-postgres-recovery.ps1"),
               M31_TEST_DATA=str(data),M31_TEST_ROOT=str(tmp_path),M31_PID_CASE=situation)
    subprocess.run(module.powershell("-Command",ps),check=True,env=env,creationflags=subprocess.CREATE_NO_WINDOW)
    assert marker.exists() is not removed
    if removed:
        assert [p.read_bytes() for p in tmp_path.glob("stale-postmaster-*.pid")] == [original]
    else:
        assert not list(tmp_path.glob("stale-postmaster-*.pid"))


@pytest.mark.parametrize("exits", [True, False])
@pytest.mark.skipif(sys.platform != "win32", reason="Windows process termination semantics")
def test_stop_accepts_access_denied_only_when_the_held_process_exits(tmp_path, exits):
    import os
    import subprocess
    import assign_supervisor as module

    script = r'''
$ErrorActionPreference='Stop'
. $env:M31_PROCESS_HELPER
$p=[pscustomobject]@{HasExited=$false;id=1}
$p|Add-Member ScriptMethod Kill {throw [ComponentModel.Win32Exception]::new(5)}
$p|Add-Member ScriptMethod WaitForExit {param($ms); return $env:M31_SIMULATED_EXIT -eq 'yes'}
Stop-UnifiedProcess $p
'''
    result = subprocess.run(module.powershell("-Command",script),
                            env=dict(os.environ,M31_PROCESS_HELPER=str(SCRIPTS/"unified-process.ps1"),
                                     M31_SIMULATED_EXIT="yes" if exits else "no"),
                            capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
    assert (result.returncode == 0) is exits
