"""Phase B regressions for pinned SSH, the DPAPI profile vault and atomic remote work."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import json
import os
import sys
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


@pytest.mark.parametrize("branch", ["reuse", "draft", "stop"])
def test_golden_assistant_choices_and_no_automatic_dispatch(monkeypatch, branch):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from skill_agent_phase1_2.backend import unified_assistant_decision as decision, unified_assistant_tools as tools

    rid, aid, profile, construct = uuid4(), uuid4(), uuid4(), uuid4()
    objective = "ROR1 FixtureLigand 473-746 Seed 29: check for a Boltz result or draft a cloud plan"
    current = {"allow_local_action":False, "checkpoint":0, "side_effects_used":0, "objective":objective,
               "platform_preload":{"m3_cloud":True}, "actual_observations":[]}
    results = [{"requested_seed":29}] if branch == "reuse" else []
    servers = [] if branch == "stop" else [{"id":profile,"name":"Fixture host"}]
    conn = SimpleNamespace(execute=lambda *args: SimpleNamespace(fetchall=lambda: servers))
    db = SimpleNamespace(transaction=lambda: nullcontext(conn))
    monkeypatch.setattr(jobs, "evidence_targets", lambda *_: {"target_accession":"Q01973",
        "molecules":[{"id":"fixture-ligand","name":"FixtureLigand"}],
        "constructs":[{"id":construct,"positions":list(range(473,747))}]})
    monkeypatch.setattr(jobs, "existing_run", lambda *args: results)
    monkeypatch.setattr(jobs.m2_packages, "available", lambda *_: (
        {"target_accession":"Q01973"}, {}, [{"id":construct,"sequence":"AAA"}]))
    calls = []
    monkeypatch.setattr(jobs, "create_plan", lambda c, r, body, **kwargs: (
        calls.append((body,kwargs)) or {"status":"PROPOSED"}))

    def available_actions():
        selector = decision.request_body(current)["tools"][0]["function"]
        return selector["parameters"]["properties"]["action"]["enum"]

    assert "inspect_cloud_servers" in available_actions()
    assert "create_cloud_boltz_plan_card" not in available_actions()
    assert "submit" not in available_actions()
    observation = tools.cloud_observation(db, rid, aid, "propose_construct_window", current, {})
    current["actual_observations"].append(observation)
    detail = observation["evidence"][0]["statements"][0]
    if branch == "draft":
        assert "create_cloud_boltz_plan_card" in available_actions()
        ref = next(iter(decision.targets(current)))
        for frozen in (None, ({"msa_sha256":"a"*64},b"fixture")):
            monkeypatch.setattr(jobs.m3_msa_vault, "frozen_record", lambda *args: frozen)
            tools.cloud_observation(db, rid, aid, "create_cloud_boltz_plan_card", current, {"target":ref})
            body, kwargs = calls[-1]
            assert body.seeds == [29] and kwargs == {"assistant_run_id":aid}
            assert body.msa_mode == ("FROZEN_REUSE" if frozen else "STAGE0_FREEZE_EXTERNAL")
            assert body.external_msa_disclosed is False
    else:
        assert "create_cloud_boltz_plan_card" not in available_actions()
        assert not calls
        assert ("已有" if branch == "reuse" else "已停止") in detail


def test_external_msa_requires_explicit_approval(monkeypatch):
    from types import SimpleNamespace
    from fastapi import HTTPException

    plan = {"id":uuid4(),"server_profile_id":uuid4(),"status":"PROPOSED","plan_sha256":"a"*64,
            "msa_mode":"STAGE0_FREEZE_EXTERNAL","frozen_msa_sha256":None,
            "approved_scope_json":{"external_msa_recipient":"https://api.colabfold.com"}}
    monkeypatch.setattr(jobs,"plan_by_id",lambda *a,**kw: plan)
    monkeypatch.setattr(jobs,"lock_profile",lambda *a: None)
    monkeypatch.setattr(jobs,"verify_scope",lambda *a: ({"id":plan["server_profile_id"],"last_probe_json":{"status":"READY"}}, None))
    conn = SimpleNamespace(execute=lambda *_: pytest.fail("approval performed a write without consent"))
    with pytest.raises(HTTPException,match="M3_EXTERNAL_MSA_DISCLOSURE_REQUIRED"):
        jobs.approve_plan(conn,uuid4(),plan["id"],plan["plan_sha256"])


@pytest.mark.skipif(sys.platform != "win32", reason="uses native Windows DPAPI")
@pytest.mark.parametrize("terminal_history,delete", [(False,True),(True,False)])
def test_profile_retirement_wipes_credential_and_retains_history(tmp_path,monkeypatch,terminal_history,delete):
    from types import SimpleNamespace
    from fastapi import HTTPException
    from skill_agent_phase1_2.backend import m3_cloud_profiles as profiles

    profile = uuid4()
    monkeypatch.setenv("ASSIGN_SECRETS_ROOT",str(tmp_path))
    vault = profiles.key_vault(str(profile))
    vault.save("disposable test credential")
    assert vault.path.is_file()
    statements = []
    rows = [{"status":"RUNNING"}]
    def execute(sql,args):
        statements.append(sql)
        if "SELECT * FROM m3_cloud_server_profile" in sql:
            return SimpleNamespace(fetchone=lambda: {"secret_ref":str(profile)})
        return SimpleNamespace(fetchall=lambda: rows)
    conn = SimpleNamespace(execute=execute)
    with pytest.raises(HTTPException,match="M3_CLOUD_SERVER_BUSY"):
        profiles.retire_profile(conn,profile,delete=delete)
    assert vault.path.is_file()
    rows[:] = [{"status":"CANCELLED"}] if terminal_history else []
    if terminal_history:
        with pytest.raises(HTTPException,match="M3_PROFILE_HAS_PLAN_HISTORY"):
            profiles.retire_profile(conn,profile,delete=True)
        assert vault.path.is_file()
    assert profiles.retire_profile(conn,profile,delete=delete)["status"] == (
        "DELETED" if delete else "CREDENTIAL_CLEARED")
    assert not vault.path.exists()
    assert any("DELETE FROM m3_cloud_server_profile" in sql for sql in statements) is delete


@pytest.mark.parametrize("status",["PROPOSED","RUNNING"])
def test_plan_cancel_records_intent_and_only_cancels_undispatched_jobs(monkeypatch,status):
    from types import SimpleNamespace

    plan = {"id":uuid4(),"status":status}
    monkeypatch.setattr(jobs,"plan_by_id",lambda *a,**kw: plan)
    evaluations = []
    statements = []
    monkeypatch.setattr(jobs,"finish_plan",lambda conn, ident: evaluations.append(ident))
    def execute(sql,args):
        statements.append(sql)
        if "SET status='CANCELLED'" in sql and "m3_cloud_boltz_plan" in sql:
            plan["status"] = "CANCELLED"
    response = jobs.cancel_plan(SimpleNamespace(execute=execute), uuid4(), plan["id"])
    assert any("cancel_requested_at" in statement for statement in statements)
    if status == "PROPOSED":
        assert response["status"] == "CANCELLED" and not evaluations
    else:
        assert evaluations == [plan["id"]]
        assert any("AND status='QUEUED'" in statement for statement in statements)
