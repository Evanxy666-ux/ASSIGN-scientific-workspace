"""Stage and switch consecutive M3 releases using the active 20770 baseline."""
import argparse
from contextlib import contextmanager
import hashlib
from importlib import import_module
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from types import ModuleType

from assign_handoff import DEFAULT_STATE, approved, handoff_path, valid_phase
from assign_supervisor import file_lock
from stage_unified_release import git, immutable, launcher_for_release, stage_d2_provider, verify_web_api_binding
import switch_unified_release as switch
from release_quiescence import for_release
from unified_ops_protection import copy_source, dump, hash_file, load, now, put, read, require


HOST = Path("D:/ASSIGN")
CHECKOUT = Path(__file__).resolve().parents[1]
STATE = DEFAULT_STATE
CUTOVER_LOCK = HOST / "qa/m23-formal-20770-acceptance-20261205/official-cutover.lock"
OBSERVER = HOST / "qa/m22/formal-registration-42447e39/registration-observer.py"


def active_baseline(root):
    records = [read(root / "runtime/service" / (role + ".json")) for role in ("Api", "Web")]
    sha = Path(records[0]["repo"]).name
    runtime = records[0]["m2_manifest"]
    require(re.fullmatch("[0-9a-f]{40}", sha) and re.fullmatch("[0-9a-f]{64}", runtime),
            "invalid active formal release metadata")
    for record, port in zip(records, (20771, 20770)):
        require(Path(record["repo"]).resolve() == (root / "releases" / sha).resolve()
                and record["m2_manifest"] == runtime and record["port"] == port,
                "API and Web do not identify the same active release")
    config = root / "runtime/m2-releases" / (runtime + ".json")
    require(hash_file(config) == runtime, "active runtime manifest changed")
    provider = read(config)
    require(provider["release_sha"] == sha and provider["profile"] == "product", "unexpected runtime manifest")
    relative = provider["provider_relative_path"]
    require(re.fullmatch(r"(?:qa/m2/|runtime/)(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_.-]+\.json", relative),
            "invalid old D2 provider path")
    provider_file = root / relative
    require(provider_file.resolve() == provider_file and hash_file(provider_file) == provider["provider_sha256"],
            "old D2 provider changed")
    launcher = (root / "Open-ASSIGN.cmd").read_bytes()
    require(launcher.count(sha.encode()) == 1 and launcher.count(runtime.encode()) == 1,
            "active launcher does not match services")
    return {"sha": sha, "runtime": runtime, "provider": provider, "launcher": launcher}


def stage_metadata(root, release, directory, active, sha):
    config = stage_d2_provider(release, root, active["provider"])
    config["release_sha"] = sha
    runtime_bytes = json.dumps(config, separators=(",", ":"), ensure_ascii=False).encode()
    runtime = hashlib.sha256(runtime_bytes).hexdigest()
    immutable(root / "runtime/m2-releases" / (runtime + ".json"), runtime_bytes)
    updated = launcher_for_release(active["launcher"], active["sha"], active["runtime"], sha, runtime)
    immutable(directory / "old.cmd", active["launcher"])
    immutable(directory / "new.cmd", updated)
    return {
        "old": active["sha"], "new": sha, "old_manifest": active["runtime"], "new_manifest": runtime,
        "old_pointer": hash_file(directory / "old.cmd"), "new_pointer": hash_file(directory / "new.cmd"),
    }


def candidate_lock(candidate_path, lease, operation, state_path=None):
    state = read(handoff_path(STATE, state_path))
    candidate = read(candidate_path)
    phase, sha, tree = candidate["stage"], candidate["sha"], candidate["source_tree"]
    require(valid_phase(state, phase) and re.fullmatch("[0-9a-f]{40}", sha)
            and re.fullmatch("[0-9a-f]{40}", tree), "invalid M3 candidate")
    require(lease and state["active_owner"] == "CODEX" and state["active_lease_id"] == lease
            and state["phase"] == phase, "formal release lease expired")
    if operation != "rollback":
        require(approved(state, status="CANDIDATE_APPROVED", next_gate="FORMAL_CUTOVER", reviewed_gate="CANDIDATE",
                         phase=phase, commit=sha, tree=tree, manifest=hash_file(candidate_path)),
                "candidate SHA, tree or release manifest is unapproved")
    require(git(CHECKOUT, "rev-parse", "HEAD") == sha
            and git(CHECKOUT, "rev-parse", "HEAD^{tree}") == tree
            and not git(CHECKOUT, "status", "--porcelain"), "candidate source worktree changed")
    for name, digest in candidate["receipts_sha256"].items():
        require(Path(name).name == name and hash_file(candidate_path.parent / name) == digest,
                "candidate acceptance receipt changed")
    return candidate


def protected_snapshot(directory, active):
    directory.mkdir()
    observer = for_release(load("m3_formal_observer", OBSERVER))
    before = observer.snapshot()
    require(before["status"] == "PASS", "formal operations are not quiescent")
    backup = dump(directory, 20872, "assign_unified", None)
    artifacts = copy_source(HOST / "runtime/artifacts", directory / "artifacts")
    after = observer.snapshot()
    require(after["status"] == "PASS" and after["second_digest"] == before["second_digest"], "formal watermark changed")
    require(active_baseline(HOST) == active, "formal service identity changed during capture")
    put(directory / "artifact-manifest.json", artifacts)
    put(directory / "protection.json", {
        "database": backup, "formal_sha": active["sha"], "observed_at": now(),
        "quiescence_sha256": before["second_digest"], "stationary_workflow_fixtures": before.get("stationary_workflow_fixtures", []),
        "stationary_declared_holds": before.get("stationary_declared_holds", []),
        "artifact_manifest_sha256": hash_file(directory / "artifact-manifest.json"),
    })


def stage(candidate_path, lease, state_path=None):
    candidate = candidate_lock(candidate_path, lease, "stage", state_path)
    sha = candidate["sha"]
    active = active_baseline(HOST)
    directory = candidate_path.parent / "formal"
    directory.mkdir(exist_ok=True)
    release = HOST / "releases" / sha
    if not release.exists():
        subprocess.run(["git", "-c", "core.autocrlf=false", "clone", "--no-hardlinks", "--local",
                        "--no-checkout", str(CHECKOUT), str(release)], check=True)
        git(release, "-c", "core.autocrlf=false", "checkout", "--detach", sha)
    tree = git(release, "rev-parse", "HEAD^{tree}")
    require(git(release, "rev-parse", "HEAD") == sha and tree == candidate["source_tree"]
            and not git(release, "status", "--porcelain"), "formal release source differs from candidate")
    web = release / "skill_agent_phase1_2/web"
    tested = candidate_path.parent / "web"
    release_lock = (web / "package-lock.json").read_bytes()
    tested_lock = (tested / "package-lock.json").read_bytes()
    require(release_lock.replace(b"\r\n", b"\n") == tested_lock.replace(b"\r\n", b"\n"),
            "tested Next lockfile differs")
    if not (web / "node_modules").exists():
        shutil.copytree(tested / "node_modules", web / "node_modules", symlinks=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ASSIGN_", "NEXT_PUBLIC_", "DEEPSEEK_"))}
    env.update(ASSIGN_LOOPBACK_WEB_PORT="20770", ASSIGN_LOOPBACK_API_PORT="20771",
               NEXT_TELEMETRY_DISABLED="1", npm_config_offline="true")
    if not (web / ".next/BUILD_ID").exists():
        with (directory / "build.log").open("x", encoding="utf-8") as output:
            subprocess.run(["node", str(web / "node_modules/next/dist/bin/next"), "build", "--webpack"],
                           cwd=web, check=True, timeout=600, env=env, stdout=output, stderr=subprocess.STDOUT)
    verify_web_api_binding(web, 20771)
    candidate_lock(candidate_path, lease, "stage", state_path)
    proof = directory / "protection"
    protected_snapshot(proof, active)
    candidate_lock(candidate_path, lease, "stage", state_path)
    result = stage_metadata(HOST, release, directory, active, sha)
    assets = {
        path.relative_to(web).as_posix(): hash_file(path)
        for path in sorted((web / ".next").rglob("*"))
        if path.is_file() and "cache" not in path.relative_to(web / ".next").parts
    }
    put(directory / "formal-web-files.json", assets)
    result.update(status="PASS", git_tree=tree, candidate_manifest_sha256=hash_file(candidate_path),
                  routes_sha256=hash_file(web / ".next/routes-manifest.json"),
                  formal_web_sha256=hash_file(directory / "formal-web-files.json"),
                  protection_sha256=hash_file(proof / "protection.json"), recorded_at=now())
    staged = directory / "RELEASE_STAGED.json"
    put(staged, result)
    print(staged, flush=True)


def apply_m3_extension(connection, release):
    """Apply the target's migration in the existing cutover transaction."""
    from psycopg.rows import dict_row

    target = release.resolve(strict=True)
    require(git(target, "rev-parse", "HEAD") == target.name and not git(target, "status", "--porcelain"),
            "unexpected migration release")
    package = target / "skill_agent_phase1_2"
    require(package.resolve(strict=True).parent == target, "migration package outside release")
    namespace = "_assign_m3_release_" + target.name
    require(namespace not in sys.modules, "migration release namespace already loaded")
    root = ModuleType(namespace)
    root.__path__ = [str(package)]
    sys.modules[namespace] = root
    original = connection.row_factory
    try:
        module = import_module(namespace + ".backend.extension_migrations")
        require(Path(module.__file__).resolve().is_relative_to(package), "migration source outside release")
        connection.row_factory = dict_row
        return module.verify_or_apply_m3(connection)
    finally:
        connection.row_factory = original
        for name in tuple(sys.modules):
            if name == namespace or name.startswith(namespace + "."):
                del sys.modules[name]


@contextmanager
def cutover_locks():
    recovery_lock = HOST / "runtime/service/supervisor-recovery.lock"
    with file_lock(recovery_lock) as idle, file_lock(CUTOVER_LOCK) as acquired:
        require(idle and acquired, "another managed recovery or cutover is active")
        yield


def switch_release(mode, candidate_path, lease, state_path=None):
    with cutover_locks():
        switch_locked(mode, candidate_path, lease, state_path)


def switch_locked(mode, candidate_path, lease, state_path=None):
    candidate = candidate_lock(candidate_path, lease, mode, state_path)
    directory = candidate_path.parent / "formal"
    staged = directory / "RELEASE_STAGED.json"
    manifest = read(staged)
    sha = candidate["sha"]

    def verify(record, receipt):
        candidate_lock(candidate_path, lease, mode, state_path)
        require(record == manifest and receipt == staged and record["new"] == sha
                and record["candidate_manifest_sha256"] == hash_file(candidate_path), "formal evidence does not match review")
        proof = directory / "protection"
        require(hash_file(proof / "protection.json") == record["protection_sha256"], "protection evidence changed")
        backup = read(proof / "protection.json")
        require(hash_file(proof / "artifact-manifest.json") == backup["artifact_manifest_sha256"], "artifact index changed")
        db = proof / "databases/20872/assign_unified"
        require(hash_file(db / "row-hashes.json") == backup["database"]["row_digest"]
                and hash_file(db / "tables.json") == backup["database"]["table_digest"]
                and hash_file(db / "database.dump") == backup["database"]["dumps"]["database.dump"]["sha256"],
                "protected database backup changed")
        web = HOST / "releases" / sha / "skill_agent_phase1_2/web"
        require(git(web.parents[1], "rev-parse", "HEAD") == sha
                and git(web.parents[1], "rev-parse", "HEAD^{tree}") == record["git_tree"]
                and not git(web.parents[1], "status", "--porcelain"), "formal source changed")
        verify_web_api_binding(web, 20771)
        require(hash_file(directory / "formal-web-files.json") == record["formal_web_sha256"], "formal asset index changed")
        for file, expected in read(directory / "formal-web-files.json").items():
            require(hash_file(web / file) == expected, "formal asset changed")
        for side in ("old", "new"):
            require(hash_file(directory / (side + ".cmd")) == record[side + "_pointer"], "launcher evidence changed")
            runtime = record[side + "_manifest"]
            require(hash_file(HOST / "runtime/m2-releases" / (runtime + ".json")) == runtime, "runtime evidence changed")
        return proof

    def restart():
        live = switch.POINTER.read_bytes()
        matches = [side for side in ("old", "new") if (directory / (side + ".cmd")).read_bytes() == live]
        require(len(matches) == 1, "unknown launcher bytes during formal restart")
        side = matches[0]
        repo = HOST / "releases" / manifest[side]
        settings = dict(os.environ)
        for key in ("ASSIGN_AGENT_AUTH_MODE", "ASSIGN_ARCHIVED_PROVENANCE_ROOT",
                    "ASSIGN_LOOPBACK_WEB_PORT", "ASSIGN_DISCOVERY_RECOVER_ON_START"):
            pattern = rb'(?im)^[ \t]*set[ \t]+"'+key.encode()+rb'=([^"\r\n]*)"'
            values = re.findall(pattern, live)
            require(len(values) == 1, "formal launcher configuration not unique")
            settings[key] = values[0].decode("ascii")
        for role in ("Api", "Web"):
            subprocess.run(
                [str(switch.PWSH), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "RemoteSigned",
                 "-File", str(repo / "scripts/unified-open.ps1"), "-Action", role,
                 "-WorkspaceRoot", str(HOST), "-ManagedDatabase", "-M2RuntimeHash", manifest[side + "_manifest"],
                 "-SettingsFile", str(HOST / "runtime/local-science.json")],
                env=settings, check=True, timeout=190, stdout=subprocess.DEVNULL,
            )

    switch.operation(mode, staged, prepare=verify, restart=restart, observer=for_release(load("m3_formal_observer", OBSERVER)),
                     after_drain=(lambda connection: apply_m3_extension(connection, HOST / "releases" / sha))
                     if (HOST / "releases" / sha / "skill_agent_phase1_2/backend/extension_migrations.py").is_file() else None)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("stage", "publish", "switch", "rollback", "stage-and-switch"))
    parser.add_argument("--candidate-manifest", required=True, type=Path)
    parser.add_argument("--lease-id", required=True)
    parser.add_argument("--handoff-state", type=Path)
    args = parser.parse_args()
    candidate_path = args.candidate_manifest.resolve()
    require(candidate_path.is_relative_to((HOST / "qa").resolve()), "formal release evidence must be in ASSIGN QA")
    if args.operation == "stage-and-switch":
        with cutover_locks():
            stage(candidate_path, args.lease_id, args.handoff_state)
            switch_locked("publish", candidate_path, args.lease_id, args.handoff_state)
    elif args.operation == "stage":
        stage(candidate_path, args.lease_id, args.handoff_state)
    else:
        switch_release("publish" if args.operation == "switch" else args.operation,
                       candidate_path, args.lease_id, args.handoff_state)
