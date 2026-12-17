from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

from pathlib import Path

import pytest

from skill_agent_phase1_2.backend.capabilities_cache import CapabilitiesCache
from skill_agent_phase1_2.backend.unified_assistant import command_key
from skill_agent_phase1_2.scientific import m3_remote_boltz_runner as runner
from fastapi import HTTPException


def test_prewarm_and_concurrent_refresh_share_one_probe():
    ready, release = Event(), Event()
    calls = []
    def probe():
        calls.append(True)
        ready.set()
        assert release.wait(5)
        return len(calls)
    cache = CapabilitiesCache(probe)
    cache.prewarm()
    assert ready.wait(5)
    with ThreadPoolExecutor(2) as pool:
        readers = [pool.submit(cache.get) for _ in range(2)]
        release.set()
        assert [item.result() for item in readers] == [1, 1]
    assert cache.get() == 1
    assert cache.get(refresh=True) == 2
    cache.invalidate()
    assert cache.get() == 3


@pytest.mark.parametrize("key, valid", [("abc12345", True), ("x"*120, True), ("short", False), ("x"*121, False), ("bad key!", False)])
def test_assistant_command_identity_preserved(key, valid):
    request = SimpleNamespace(headers={"idempotency-key":key})
    if valid:
        assert command_key(request) == key
    else:
        with pytest.raises(HTTPException) as failure:
            command_key(request)
        assert failure.value.status_code == 422


@pytest.mark.parametrize("distro,release,cuda", [
    ("ubuntu","20.04","12.1"), ("ubuntu","22.04","12.4"), ("ubuntu","24.04","12.6"),
    ("ubuntu","24.04","12.8"), ("debian","12","12.8"), ("rocky","9","12.6"), ("almalinux","9","12.6")])
def test_probe_mainstream_linux_gpu(monkeypatch, tmp_path, distro, release, cuda):
    package = tmp_path/"boltz"
    (package/"data/parse").mkdir(parents=True)
    for name in ("const.py","parse/csv.py"):
        (package/"data"/name).write_text("# fixture", encoding="utf-8")
    monkeypatch.setattr(runner, "sys", SimpleNamespace(platform="linux",version_info=(3,12),executable="python"))
    monkeypatch.setattr(runner.platform,"machine",lambda:"x86_64")
    monkeypatch.setattr(runner.platform,"freedesktop_os_release",lambda:{"ID":distro,"VERSION_ID":release})
    monkeypatch.setattr(runner.importlib.metadata,"version",lambda name:"2.2.1")
    monkeypatch.setattr(runner.importlib.util,"find_spec",lambda name:SimpleNamespace(submodule_search_locations=[package]))
    monkeypatch.setattr(runner.subprocess,"check_output",lambda args,**kw: "550.1, Demo GPU, 8192" if args[0]=="nvidia-smi" else runner.json.dumps([cuda,True]))
    info=runner.probe()
    assert (info["status"], info["unverified_reasons"], info["vram_mib"], info["gpu_count"]) == ("READY", [], 8192, 1)
    assert set(info["boltz_source_sha256"]) == {"const.py","parse/csv.py"}
    monkeypatch.setattr(runner.subprocess,"check_output",lambda args,**kw: "525.105.17, NVIDIA GeForce RTX 4090, 24564" if args[0]=="nvidia-smi" else runner.json.dumps(["12.8",True]))
    monkeypatch.setattr(runner, "resolve_boltz_cache", lambda **kw: Path("/data/boltz/weights"))
    info = runner.probe()
    assert (info["status"], info["unverified_reasons"], info["vram_mib"]) == ("READY", [], 24564)
    assert Path(info["boltz_cache"]).as_posix() == "/data/boltz/weights"
    monkeypatch.setattr(runner.subprocess,"check_output",lambda args,**kw: "520.61.05, Demo GPU, 8192" if args[0]=="nvidia-smi" else runner.json.dumps([cuda,False]))
    assert set(runner.probe()["unverified_reasons"]) == {"DRIVER_TOO_OLD", "CUDA_UNAVAILABLE"}
