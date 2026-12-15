"""Pinned SSH/SFTP transport for the fixed Phase B remote runner."""
import asyncio
from contextlib import asynccontextmanager
import hashlib
import json
import posixpath
import re
import shlex
from pathlib import Path, PurePosixPath
from uuid import UUID

import asyncssh


RUNNER = Path(__file__).resolve().parents[1] / "scientific/m3_remote_boltz_runner.py"
COMMANDS = {"probe", "bootstrap", "submit", "status", "cancel", "pack"}


def parse_target(value):
    try:
        tokens = shlex.split(value.strip())
    except ValueError:
        raise ValueError("M3_SSH_ADDRESS_INVALID") from None
    if tokens[:1] == ["ssh"]:
        tokens.pop(0)
    if len(tokens) == 3 and tokens[0] == "-p" and tokens[1].isdigit():
        port, address = int(tokens[1]), tokens[2]
    elif len(tokens) == 1:
        address, port = tokens[0], 22
    else:
        raise ValueError("M3_SSH_ADDRESS_INVALID")
    match = re.fullmatch(r"([a-zA-Z0-9_][a-zA-Z0-9_.-]{0,63})@([a-zA-Z0-9][a-zA-Z0-9.-]{0,252})", address)
    if not match or not 1 <= port <= 65535:
        raise ValueError("M3_SSH_ADDRESS_INVALID")
    return {"host": match[2], "port": port, "username": match[1]}


def remote_path(value):
    path = PurePosixPath(value)
    if (not path.is_absolute() or len(path.parts) < 2 or ".." in path.parts
            or not re.fullmatch(r"/[A-Za-z0-9_./-]{1,220}", value)):
        raise ValueError("M3_REMOTE_PATH_INVALID")
    return path.as_posix()


async def host_key(profile):
    key = await asyncio.wait_for(
        asyncssh.get_server_host_key(profile["host"], port=profile["port"], config=None), timeout=10,
    )
    if key is None:
        raise ValueError("M3_SSH_HOST_KEY_UNAVAILABLE")
    return key


def fingerprint(key):
    return key.get_fingerprint("sha256")


@asynccontextmanager
async def connect(profile, secret):
    if not profile["host_key_fingerprint"]:
        raise ValueError("M3_SSH_HOST_KEY_CONFIRMATION_REQUIRED")
    key = await host_key(profile)
    if fingerprint(key) != profile["host_key_fingerprint"]:
        raise ValueError("M3_SSH_HOST_KEY_CHANGED")
    authentication = (
        {"password": secret, "client_keys": [], "preferred_auth": "password"}
        if profile["auth_kind"] == "PASSWORD"
        else {"client_keys": [asyncssh.import_private_key(secret)], "preferred_auth": "publickey"}
    )
    async with asyncssh.connect(
        profile["host"], port=profile["port"], username=profile["username"],
        config=None, known_hosts=([key], [], []), agent_path=None, connect_timeout=10,
        login_timeout=20, **authentication,
    ) as connection:
        yield connection


class RunnerTransport:
    def __init__(self, connection, profile):
        self.connection = connection
        self.python = remote_path(profile["remote_python_hint"])
        self.root = posixpath.join(remote_path(profile["remote_work_dir"]), "assign_m3")

    def job(self, job_id):
        return posixpath.join(self.root, "jobs", str(UUID(str(job_id))))

    async def install_runner(self):
        data = RUNNER.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        folder = posixpath.join(self.root, "runner")
        path = posixpath.join(folder, "m3_" + digest + ".py")
        async with self.connection.start_sftp_client() as sftp:
            await sftp.makedirs(folder, exist_ok=True)
            if not await sftp.exists(path):
                async with sftp.open(path, "xb") as output:
                    await output.write(data)
            async with sftp.open(path, "rb") as staged:
                if hashlib.sha256(await staged.read(len(data) + 1)).hexdigest() != digest:
                    raise ValueError("M3_REMOTE_RUNNER_DIGEST_MISMATCH")
        return path

    async def command(self, action, job_id=None, *, attempt_id=None, timeout=None, approved=False):
        if action not in COMMANDS:
            raise ValueError("M3_REMOTE_COMMAND_NOT_ALLOWED")
        # A probe can run against a fresh host without creating a work directory or a runner file.
        probe_source = RUNNER.read_text(encoding="utf-8") if action == "probe" else None
        script = "-" if probe_source is not None else await self.install_runner()
        arguments = [self.python, "-I", "-B", script, action]
        if action in {"submit", "status", "cancel", "pack"}:
            arguments.append(self.job(job_id))
        if action == "submit":
            if not isinstance(timeout, int) or not 1 <= timeout <= 14400:
                raise ValueError("M3_REMOTE_DEADLINE_INVALID")
            arguments += ["--attempt-id", str(UUID(str(attempt_id))), "--max-runtime-sec", str(timeout)]
        if action == "bootstrap":
            if approved is not True:
                raise ValueError("M3_BOOTSTRAP_APPROVAL_REQUIRED")
            arguments += ["--approved"]
        result = await self.connection.run(shlex.join(arguments), input=probe_source, check=False,
                                           timeout=920 if action == "bootstrap" else 25)
        data = json.loads(result.stdout) if result.stdout else {}
        if result.exit_status or not isinstance(data, dict):
            error = data.get("error_code") if isinstance(data, dict) else None
            raise ValueError(error if isinstance(error, str) and re.fullmatch("M3_[A-Z0-9_]+", error)
                             else "M3_REMOTE_COMMAND_FAILED")
        return data

    async def inspect_d2_overlay(self, profile, receipt, *, sync=False):
        pins = json.loads(RUNNER.with_name("d2_pins.json").read_bytes())
        path = remote_path(profile.get("remote_d2_overlay_dir") or posixpath.join(self.root, "d2_overlay"))
        if receipt.get("offline_mols") is False:
            return {"status": "D2_OFFLINE_CACHE_REQUIRED", "verified_files": 0}
        required = {"const.py": pins["sources"]["data/const.py"], "parse/csv.py": pins["sources"]["data/parse/csv.py"]}
        if receipt.get("status") != "READY" or receipt.get("boltz_source_sha256") != required:
            return {"status": "D2_BASELINE_SOURCE_MISMATCH", "verified_files": 0}
        async with self.connection.start_sftp_client() as sftp:
            if sync:
                await sftp.makedirs(path, exist_ok=True)
            for name, (size, digest) in pins["files"].items():
                local = (RUNNER.parent / "d2_overlay_assets" / name).read_bytes()
                if len(local) != size or b"\r" in local or hashlib.sha256(local).hexdigest() != digest:
                    raise ValueError("M3_D2_LOCAL_ASSET_DRIFT")
                remote = posixpath.join(path, name)
                if not await sftp.exists(remote):
                    if not sync:
                        return {"status": "D2_ORIGINALS_REQUIRED", "verified_files": 0}
                    from uuid import uuid4
                    tmp = remote + "." + uuid4().hex
                    async with sftp.open(tmp, "xb") as out:
                        await out.write(local)
                    await sftp.rename(tmp, remote)
                async with sftp.open(remote, "rb") as stream:
                    if await stream.read(size + 1) != local:
                        # Never replace an existing installation with unknown content.
                        return {"status": "D2_REMOTE_ORIGINAL_DRIFT", "verified_files": 0}
        src = RUNNER.with_name("m3_d2_runtime.py").read_text(encoding="utf8")
        src += f"\nprint(json.dumps(attest({path!r}, {pins!r})))\n"
        result = await self.connection.run(shlex.join([self.python, "-I", "-B", "-"]),
                                           input=src, timeout=65, check=False)
        if result.exit_status:
            return {"status": "D2_HOOK_OR_SOURCE_CHECK_FAILED", "verified_files": 0}
        data = json.loads(result.stdout)
        if data != {"status": "D2_READY", "verified_files": 9, "source_sha256": pins["sources"],
                    "asset_sha256": {k: v[1] for k, v in pins["files"].items()}}:
            raise ValueError("M3_D2_ATTESTATION_MISMATCH")
        return data

    async def upload(self, job_id, members):
        root = self.job(job_id)
        async with self.connection.start_sftp_client() as sftp:
            await sftp.makedirs(root, exist_ok=True)
            for name, raw in members.items():
                if not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", name) or name in {".", ".."}:
                    raise ValueError("M3_INVALID_REMOTE_INPUT_PATH")
                path = posixpath.join(root, name)
                if await sftp.exists(path):
                    async with sftp.open(path, "rb") as existing:
                        if await existing.read(len(raw) + 1) != raw:
                            raise ValueError("M3_REMOTE_INPUT_CHANGED")
                else:
                    temporary = path + ".upload"
                    async with sftp.open(temporary, "wb") as output:
                        await output.write(raw)
                    await sftp.rename(temporary, path)

    async def result(self, job_id, evidence):
        size = evidence.get("bytes")
        if evidence.get("status") != "PACKED" or type(size) is not int or not 0 < size <= 140 * 1024**2:
            raise ValueError("M3_REMOTE_RESULT_RECEIPT_INVALID")
        async with self.connection.start_sftp_client() as sftp:
            async with sftp.open(posixpath.join(self.job(job_id), "result.zip"), "rb") as result:
                raw = await result.read(size + 1)
        if len(raw) != size or hashlib.sha256(raw).hexdigest() != evidence.get("sha256"):
            raise ValueError("M3_REMOTE_RESULT_DIGEST_MISMATCH")
        return raw
