"""Rehearse Phase A protection, launcher staging, publish and rollback in a temporary deployment root."""
import importlib.util
from pathlib import Path
import json
import shutil
import sys

import pytest

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
from stage_unified_release import stage_d2_provider
from unified_ops_protection import hash_file

HOST = Path("D:/ASSIGN")
NEW = "3" * 40


def test_current_baseline_stages_once_and_can_switch_both_directions(tmp_path, monkeypatch):
    assert importlib.util.find_spec("m3_unified_release"), "continuous M3 release entry point is missing"
    import m3_unified_release as m3
    import switch_unified_release as switch

    old = "1" * 40
    provider = (SCRIPTS.parent / "config/d2-input-provider/profile-v2.json").read_bytes()
    import hashlib
    prior = {"contract":"assign.m2.runtime.v1","release_sha":old,"profile":"product",
             "provider_relative_path":"runtime/d2-input-provider/profile-v2.json",
             "provider_sha256":hashlib.sha256(provider).hexdigest()}
    raw = json.dumps(prior).encode()
    runtime = hashlib.sha256(raw).hexdigest()
    launcher = (f'@echo off\r\nsetlocal\r\n"releases\\{old}\\scripts\\unified-open.ps1" '
                f'-Action Open -M2RuntimeHash {runtime}\r\n').encode()
    (tmp_path / "Open-ASSIGN.cmd").write_bytes(launcher)
    services = tmp_path / "runtime/service"
    services.mkdir(parents=True)
    for name, port in (("Web",20770),("Api",20771)):
        original = {"port":port,"m2_manifest":runtime,"repo":str(tmp_path / "releases" / old)}
        (services / f"{name}.json").write_text(json.dumps(original),encoding="utf-8")
    cfg = tmp_path / "runtime/m2-releases" / f"{runtime}.json"
    cfg.parent.mkdir()
    cfg.write_bytes(raw)
    previous = json.loads(raw)
    old_provider = tmp_path / previous["provider_relative_path"]
    old_provider.parent.mkdir(parents=True, exist_ok=True)
    old_provider.write_bytes(provider)
    release = tmp_path / "releases" / NEW
    tracked = release / "config/d2-input-provider/profile-v2.json"
    tracked.parent.mkdir(parents=True)
    tracked.write_bytes(provider)

    active = m3.active_baseline(tmp_path)
    assert (active["sha"], active["runtime"]) == (old, runtime)
    artifacts = tmp_path / "staged"
    artifacts.mkdir()
    result = m3.stage_metadata(tmp_path, release, artifacts, active, NEW)
    assert result["old"] == old and result["new"] == NEW
    runtime_receipt = tmp_path / "runtime/m2-releases" / (result["new_manifest"] + ".json")
    assert json.loads(runtime_receipt.read_bytes())["provider_relative_path"] == "runtime/d2-input-provider/profile-v2.json"
    assert (tmp_path / "runtime/d2-input-provider/profile-v2.json").read_bytes() == old_provider.read_bytes() == provider
    new_launcher = (artifacts / "new.cmd").read_bytes()
    for name in (b"ASSIGN_AGENT_AUTH_MODE", b"ASSIGN_ARCHIVED_PROVENANCE_ROOT",
                 b"ASSIGN_LOOPBACK_WEB_PORT", b"ASSIGN_DISCOVERY_RECOVER_ON_START"):
        assert new_launcher.lower().count(b'set "' + name.lower() + b"=") == 1
    assert hash_file(artifacts / "new.cmd") == result["new_pointer"]

    pointer = tmp_path / "Open-ASSIGN.cmd"
    protected_row = tmp_path / "runtime" / "simulated-formal-rows.txt"
    protected_row.write_bytes(b"before\n")
    def restart():
        assert pointer.read_bytes() in {launcher, new_launcher}
    def attest(target):
        assert (target == NEW and pointer.read_bytes() == new_launcher) or (
            target == old and pointer.read_bytes() == launcher
        )
    monkeypatch.setattr(switch, "POINTER", pointer)
    for mode, target_bytes in (("publish", new_launcher), ("rollback", launcher)):
        route = switch.choose_route(mode, artifacts, result, pointer)
        switch.write_pointer(switch.HOLD)
        switch.install_route(route, restart, attest)
        assert pointer.read_bytes() == target_bytes
        if mode == "publish":
            with protected_row.open("ab") as stream:
                stream.write(b"inserted after publish\n")
    assert protected_row.read_bytes() == b"before\ninserted after publish\n"
    assert old_provider.read_bytes() == provider


def test_route_refuses_unexpected_live_pointer(tmp_path):
    import switch_unified_release as switch
    pointer = tmp_path / "Open-ASSIGN.cmd"
    pointer.write_bytes(b"unexpected active launcher")
    (tmp_path / "old.cmd").write_bytes(b"known baseline")
    (tmp_path / "new.cmd").write_bytes(b"reviewed new")
    with pytest.raises(RuntimeError, match="unexpected active pointer"):
        switch.choose_route("publish", tmp_path, {"old": "1" * 40, "new": NEW}, pointer)


def test_publish_restart_failure_reinstalls_known_baseline(tmp_path, monkeypatch):
    import switch_unified_release as switch
    from skill_agent_phase1_2.backend import app_drain

    old, new = "1" * 40, NEW
    for sha in (old, new):
        (tmp_path / "releases" / sha).mkdir(parents=True)
    proof = tmp_path / "databases/20872/assign_unified"
    proof.mkdir(parents=True)
    table_names = ("assign_extension_migrations", "assistant_run", "cny_provider_call",
                   "cny_provider_ledger", "cny_unknown_fence")
    tables = {name: {"rows": 0} for name in table_names}
    (proof / "tables.json").write_text(json.dumps(tables), encoding="utf-8")
    services = tmp_path / "runtime/service"
    services.mkdir(parents=True)
    for role in ("Api", "Web"):
        (services / (role + ".json")).write_text(
            json.dumps({"repo": str(tmp_path / "releases" / old)}), encoding="utf-8"
        )
    (tmp_path / "old.cmd").write_bytes(b"old launcher")
    (tmp_path / "new.cmd").write_bytes(b"new launcher")
    pointer = tmp_path / "Open-ASSIGN.cmd"
    pointer.write_bytes(b"old launcher")
    staged = tmp_path / "RELEASE_STAGED.json"
    staged.write_text(json.dumps({
        "old": old, "new": new, "old_manifest": "a"*64, "new_manifest": "b"*64,
    }), encoding="utf-8")

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            pass

        def execute(self, _statement):
            return self

        def fetchone(self):
            return (7,)

        def commit(self):
            pass

    monkeypatch.setattr(switch, "D", tmp_path)
    monkeypatch.setattr(switch, "POINTER", pointer)
    monkeypatch.setattr(switch, "db", Connection)
    monkeypatch.setattr(switch.lib, "inventory", lambda _connection: (tables, {}))
    monkeypatch.setattr(switch, "load", lambda _name, _path: None)
    monkeypatch.setattr(switch, "stop", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(switch, "attest", lambda *_args: None)
    monkeypatch.setattr(app_drain, "begin_drain", lambda _connection: None)
    for key in ("ASSIGN_INSTANCE_MODE", "ASSIGN_INSTANCE_DATA_ROOT", "ASSIGN_DISCOVERY_RECOVER_ON_START"):
        monkeypatch.setenv(key, "")
    monkeypatch.setattr(sys, "path", list(sys.path))
    seen = []

    def restart():
        seen.append(pointer.read_bytes())
        if pointer.read_bytes() == b"new launcher":
            raise RuntimeError("synthetic readiness failure")

    with pytest.raises(RuntimeError, match="synthetic readiness failure"):
        switch.operation("publish", staged, prepare=lambda *_args: tmp_path, restart=restart)

    assert seen == [b"new launcher", b"old launcher"]
    assert pointer.read_bytes() == b"old launcher"
    report = json.loads(next(tmp_path.glob("publish-*/SWITCH.json")).read_bytes())
    assert report["status"] == "BLOCKED" and report["previous_service_restored"] is True


def test_m3_extension_loads_only_the_reviewed_release_and_restores_connection(tmp_path, monkeypatch):
    import sys
    from types import SimpleNamespace
    from psycopg.rows import dict_row
    import m3_unified_release as release

    sha = "a" * 40
    target = tmp_path / sha
    package = target / "skill_agent_phase1_2"
    backend = package / "backend"
    backend.mkdir(parents=True)
    scientific = package / "scientific"
    scientific.mkdir()
    (scientific / "contracts.py").write_text("ORIGIN = 'target release'\n",encoding="utf-8")
    (backend / "extension_migrations.py").write_text(
        "from ..scientific.contracts import ORIGIN\n"
        "def verify_or_apply_m3(connection):\n"
        "    return ORIGIN, connection.row_factory.__name__\n",encoding="utf-8")
    old = object()
    monkeypatch.setitem(sys.modules, "skill_agent_phase1_2.backend.extension_migrations", old)
    monkeypatch.setattr(release, "git", lambda directory, *args: "" if args[0] == "status" else directory.name)
    sentinel = object()
    conn = SimpleNamespace(row_factory=sentinel)
    assert release.apply_m3_extension(conn,target) == ("target release",dict_row.__name__)
    assert conn.row_factory is sentinel
    assert sys.modules["skill_agent_phase1_2.backend.extension_migrations"] is old
    assert not any(name.startswith("_assign_m3_release_") for name in sys.modules)

@pytest.mark.parametrize("schema,phase", [("1.2","PHASE_A"),("2.0","PHASE_M31")])
def test_candidate_release_matches_selected_handoff_and_live_git_tree(tmp_path, monkeypatch, schema, phase):
    import m3_unified_release as m3

    sha, tree = "a"*40, "b"*40
    candidate = tmp_path / "candidate-manifest.json"
    candidate.write_text(json.dumps({"stage":phase,"sha":sha,"source_tree":tree,"receipts_sha256":{}}),encoding="utf-8")
    digest = hash_file(candidate)
    path = tmp_path / "handoff_state.json"
    key = {"commit_sha":sha,"tree_sha":tree,"release_manifest_sha256":digest}
    review = {"reviewed_phase":phase,"reviewed_gate":"CANDIDATE","reviewed_commit_sha":sha,
              "approved_tree_sha":tree,"release_manifest_sha256":digest,"verdict":"CANDIDATE_APPROVED"}
    state = {"schema_version":schema,"config":{"phases":[phase]},"phase":phase,"active_lease_id":"test-lease",
             "status":"CANDIDATE_APPROVED","gate":"FORMAL_CUTOVER","active_owner":"CODEX",
             "approved_artifact_lock":{"approved_phase":phase,**key},
             "codex_submission":{"phase":phase,"gate":"CANDIDATE","submitted_with_lease_id":"test-lease",**key},
             "agy_review":review}
    def record():
        path.write_text(json.dumps(state),encoding="utf-8")
    record()
    monkeypatch.setenv("ASSIGN_HANDOFF_STATE",str(path))
    values = {"HEAD":sha,"HEAD^{tree}":tree,"--porcelain":""}
    monkeypatch.setattr(m3,"git",lambda root,*args: values[args[-1]])
    assert m3.candidate_lock(candidate,"test-lease","stage")["sha"]==sha
    values["HEAD^{tree}"]="c"*40
    with pytest.raises(RuntimeError):
        m3.candidate_lock(candidate,"test-lease","stage")
    values["HEAD^{tree}"]=tree
    if schema=="2.0":
        state["config"]["phases"]=["PHASE_UNRELATED"]
        record()
        with pytest.raises(RuntimeError):
            m3.candidate_lock(candidate,"test-lease","stage")
