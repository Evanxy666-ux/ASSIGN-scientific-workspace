"""Phase B regressions for pinned SSH, the DPAPI profile vault and atomic remote work."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import json
import os
from uuid import uuid4
from zipfile import ZipFile

import asyncssh
import pytest

from skill_agent_phase1_2.backend import m3_cloud_jobs as jobs, m3_construct_window as windows
from skill_agent_phase1_2.backend import m3_ssh_client as ssh
from skill_agent_phase1_2.backend.dpapi_vault import DPAPIVault
from skill_agent_phase1_2.scientific import m3_remote_boltz_runner as remote


def test_pinned_host_and_password_or_key_authentication(tmp_path):
    async def exercise():
        auth_key = asyncssh.generate_private_key("ssh-ed25519")
        host_key = asyncssh.generate_private_key("ssh-ed25519")
        password = "".join(("synthetic", "-transport-only"))
        private = auth_key.export_private_key().decode("ascii")

        class AuthServer(asyncssh.SSHServer):
            def password_auth_supported(self):
                return True

            def public_key_auth_supported(self):
                return True

            def validate_password(self, username, value):
                return username == "operator" and value == password

            def validate_public_key(self, username, key):
                return username == "operator" and key == auth_key.convert_to_public()

        server = await asyncssh.create_server(AuthServer, "127.0.0.1", 0, server_host_keys=[host_key], config=None)
        try:
            base = ssh.parse_target("ssh -p " + str(server.get_port()) + " operator@127.0.0.1")
            peer = await ssh.host_key(base)
            profile = {**base, "host_key_fingerprint": ssh.fingerprint(peer)}
            for method, credential in (("PASSWORD", password), ("PRIVATE_KEY", private)):
                vault_name = "cloud-profile-" + str(uuid4()) + ".dpapi"
                vault = DPAPIVault(tmp_path, filename=vault_name)
                vault.save(credential)
                assert credential.encode() not in (tmp_path / vault_name).read_bytes()
                reopened = DPAPIVault(tmp_path, filename=vault_name)
                async with ssh.connect({**profile, "auth_kind": method}, reopened.read()["key"]) as connection:
                    assert connection.get_extra_info("username") == "operator"
            wrong = {**profile, "auth_kind": "PASSWORD", "host_key_fingerprint": "SHA256:" + "x" * 43}
            with pytest.raises(ValueError, match="M3_SSH_HOST_KEY_CHANGED"):
                async with ssh.connect(wrong, password):
                    pytest.fail("A changed server key must block authentication")
        finally:
            server.close()
            await server.wait_closed()

    if os.name != "nt":
        pytest.skip("DPAPI is intentionally Windows-only")
    asyncio.run(exercise())


def test_remote_half_submit_replay_starts_one_worker(tmp_path, monkeypatch):
    job = tmp_path / str(uuid4())
    job.mkdir()
    attempt = str(uuid4())
    remote.save(job / "request.json", {"attempt_id": attempt, "kind": "PREDICTION"})
    started = []

    def start(*args, **kwargs):
        started.append(args[0])
        return object()

    monkeypatch.setattr(remote.subprocess, "Popen", start)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: remote.submit(job, attempt, 60), range(8)))
    # One caller can lose its reply. The next process reconciles the same persistent state.
    assert len(started) == 1
    assert remote.status(job)["attempt_id"] == attempt
    assert all(item["status"] in {"SUBMITTED", "SUBMITTING_IN_FLIGHT"} for item in results)
    assert remote.submit(job, attempt, 60)["attempt_id"] == attempt
    assert len(started) == 1


def test_watchdog_stops_without_any_client(tmp_path):
    import sys
    import time

    job = tmp_path / str(uuid4())
    job.mkdir()
    attempt = str(uuid4())
    remote.save(job / "request.json", {"attempt_id": attempt, "kind": "PREDICTION"})
    remote.save(job / "job_state.json", {"attempt_id": attempt, "status": "SUBMITTED",
                                        "deadline_epoch": time.time() + 1.5})
    remote.run_worker(str(job), command_factory=lambda *_: [sys.executable, "-c", "import time;time.sleep(30)"])
    result = remote.status(job)
    assert result["status"] == "CANCELLED"
    assert result["error_code"] == "M3_REMOTE_RUNTIME_LIMIT"


def test_ror1_window_and_cross_target_mismatch():
    canonical = "A" * 937
    constructed, doc = windows.construct_window("Q01973", canonical, 473, 746)
    assert len(doc["sequence"]) == len(constructed.canonical_positions) == 274
    assert constructed.canonical_positions == list(range(473, 747))
    source = {"study_id": "study", "target_accession": "Q01973", "canonical_reference_sha256": doc["canonical_reference_sha256"],
              "construct_start": 473, "construct_end": 746, "identity_hash": "synthetic", "protocol": "STANDARD",
              "evaluable_positions": [500, 505]}
    assert windows.comparable_positions(source, {**source, "evaluable_positions": [505, 506]}) == [505]
    with pytest.raises(ValueError, match="M3_INCOMPATIBLE_TARGET_ACCESSION"):
        windows.comparable_positions(source, {**source, "target_accession": "Q15391"})


def test_result_archive_requires_matching_job_and_exact_bytes():
    record = {"id": uuid4(), "attempt_id": uuid4()}
    member = b"synthetic result"
    digest = hashlib.sha256(member).hexdigest()

    def bundle(value):
        file = io.BytesIO()
        with ZipFile(file, "w") as z:
            z.writestr("output.cif", value)
            z.writestr("m3-result-manifest.json", json.dumps({
                       "job_id": str(record["id"]), "attempt_id": str(record["attempt_id"]),
                       "members": {"output.cif": digest}}))
        return file.getvalue()

    assert jobs.unpack(bundle(member), record) == {"output.cif": member}
    with pytest.raises(ValueError, match="M3_RESULT_MEMBER_DIGEST_MISMATCH"):
        jobs.unpack(bundle(b"decoded incorrectly"), record)
    with pytest.raises(ValueError, match="M3_RESULT_ATTEMPT_MISMATCH"):
        jobs.unpack(bundle(member), {**record, "attempt_id": uuid4()})
