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


def test_watchdog_stops_without_any_client(tmp_path, monkeypatch):
    import sys
    import time

    job = tmp_path / str(uuid4())
    job.mkdir()
    attempt = str(uuid4())
    remote.save(job / "request.json", {"attempt_id": attempt, "kind": "PREDICTION"})
    remote.save(job / "job_state.json", {"attempt_id": attempt, "status": "SUBMITTED",
                                        "deadline_epoch": time.time() + 1.5})
    monkeypatch.setattr(remote.importlib.metadata, "version", lambda _: "2.2.1")
    remote.save(job / "request.json", {"attempt_id": attempt, "kind": "PREDICTION", "seed": 4})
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

    def bundle(value, **runtime):
        file = io.BytesIO()
        with ZipFile(file, "w") as z:
            z.writestr("output.cif", value)
            z.writestr("m3-result-manifest.json", json.dumps({
                       "job_id": str(record["id"]), "attempt_id": str(record["attempt_id"]),
                       "members": {"output.cif": digest}, **runtime}))
        return file.getvalue()

    assert jobs.unpack(bundle(member), record) == {"output.cif": member}
    prediction = {**record, "job_kind": "PREDICTION", "seed": 1}
    assert jobs.unpack(bundle(member, boltz_version="2.2.1", executed_seed=1), prediction) == {"output.cif": member}
    for version, seed in (("2.2.0", 1), ("2.2.1", 2), ("2.2.1", True)):
        with pytest.raises(ValueError, match="M3_RESULT_EXECUTION_MISMATCH"):
            jobs.unpack(bundle(member, boltz_version=version, executed_seed=seed), prediction)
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

def test_read_only_probe_streams_current_runner_without_sftp():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    import shlex

    session = SimpleNamespace(run=AsyncMock(return_value=SimpleNamespace(stdout='{"status":"READY"}', exit_status=0)))
    transport = ssh.RunnerTransport(session, {"remote_work_dir": "/fixture/work", "remote_python_hint": "/fixture/python"})
    assert asyncio.run(transport.command("probe")) == {"status": "READY"}
    args, kwargs = session.run.await_args
    assert shlex.split(args[0]) == ["/fixture/python", "-I", "-B", "-", "probe"]
    assert kwargs["input"] == ssh.RUNNER.read_text(encoding="utf-8")


def test_offline_cache_resolution_and_prediction_arguments(tmp_path, monkeypatch):
    from pathlib import Path

    local, override, node = (tmp_path / name for name in ("home", "override", "weights"))
    for directory in (local / ".boltz", override, node):
        directory.mkdir(parents=True)
    monkeypatch.setenv("BOLTZ_CACHE", str(override))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: local))
    monkeypatch.setattr(remote, "SYSTEM_CACHES", (node, tmp_path / "root"))
    assert remote.resolve_boltz_cache() is None
    names = ("boltz2_conf.ckpt", "boltz2_aff.ckpt")
    for directory in (node, local / ".boltz", override):
        for name in names:
            (directory / name).write_bytes(b"fixture")
        assert remote.resolve_boltz_cache() == directory.resolve()
    (node / "mols").mkdir()
    assert remote.resolve_boltz_cache() == node.resolve()
    (override / "ccd.pkl").touch()
    assert remote.resolve_boltz_cache() == override.resolve()
    (override / names[1]).unlink()
    (local / ".boltz" / names[0]).unlink()
    assert remote.resolve_boltz_cache() == node.resolve()
    monkeypatch.setattr(remote.importlib.metadata, "version", lambda _: "2.2.1")
    remote.save(tmp_path / "input.yaml", {"sequences":[{"protein":{"msa":"empty"}}]})
    remote.save(tmp_path / "prediction_config.json", dict(recycling=1, sampling=1, samples=1, affinity_sampling=1, affinity_samples=1))
    remote.save(tmp_path / "manifest.json", {"seed":7, "protocol":"STANDARD", "member_hashes":{}})
    request = {"kind":"PREDICTION", "seed":7, "protocol":"STANDARD", "msa_mode":"SINGLE_SEQUENCE"}
    command = remote.execution(tmp_path, request)
    assert command[command.index("--cache") + 1] == str(node.resolve())
    (node / names[0]).unlink()
    assert "--cache" not in remote.execution(tmp_path, request)


def test_completed_runner_packages_actual_version_and_seed(tmp_path, monkeypatch):
    import time
    job = tmp_path / str(uuid4())
    (job / "results").mkdir(parents=True)
    (job / "results" / "fixture.txt").write_bytes(b"test")
    attempt = str(uuid4())
    remote.save(job / "request.json", {"kind":"PREDICTION", "seed":71})
    remote.save(job / "job_state.json", {"status":"SUBMITTED", "attempt_id":attempt, "deadline_epoch":time.time()+30})
    monkeypatch.setattr(remote.importlib.metadata, "version", lambda _: "2.2.1")
    remote.run_worker(str(job), command_factory=lambda *_: [sys.executable, "-I", "-B", "-c", "pass"])
    assert remote.status(job)["status"] == "COMPLETED"
    remote.pack(job)
    with ZipFile(job / "result.zip") as archive:
        manifest = json.loads(archive.read("m3-result-manifest.json"))
    assert (manifest["job_id"], manifest["attempt_id"], manifest["boltz_version"], manifest["executed_seed"]) == (job.name, attempt, "2.2.1", 71)

def pre_affinity_fixture(extra=None):
    def npy(descr, shape, data):
        header = (repr({"descr":descr,"fortran_order":False,"shape":shape}) + "\n").encode("ascii")
        return b"\x93NUMPY\x01\x00" + len(header).to_bytes(2,"little") + header + data
    output = io.BytesIO()
    with ZipFile(output,"w") as archive:
        archive.writestr("atoms.npy",npy([("coordinates","<f4",(3,)),("element","<U2")],(1,),bytes(20)))
        archive.writestr("chains.npy",npy("|O",(1,),b"opaque fixture bytes"))
        archive.writestr("empty.npy",npy([("index","<i4")],(0,),b""))
        if extra:
            archive.writestr("last.npy",npy(*extra))
    return output.getvalue()


def test_opaque_pre_affinity_keeps_strict_validation_for_other_members():
    from skill_agent_phase1_2.scientific.m2_prediction_results import read_arrays
    limit = 128 * 1024**2
    assert read_arrays(pre_affinity_fixture(),[limit],allow_opaque=True)["chains"][1] == "RAW_ONLY"
    with pytest.raises(ValueError,match="NON_NUMERIC_OR_UNSUPPORTED_ARRAY"):
        read_arrays(pre_affinity_fixture(),[limit])
    with pytest.raises(ValueError,match="ARRAY_LENGTH_MISMATCH"):
        read_arrays(pre_affinity_fixture(("<f4",(2,),bytes(4))),[limit],allow_opaque=True)
    with pytest.raises(ValueError,match="ARRAY_LENGTH_MISMATCH"):
        read_arrays(pre_affinity_fixture(([("count","<i4")],(2,),bytes(4))),[limit],allow_opaque=True)


@pytest.mark.parametrize("scenario", ["native", "large-msa-retry", "pre-affinity-reconcile"])
def test_cloud_result_to_local_analysis_and_reuse(monkeypatch, scenario):
    """Exercise actual intake, geometry and reuse in a disposable PostgreSQL database."""
    from contextlib import asynccontextmanager
    from uuid import UUID

    import psycopg
    from skill_agent_phase1_2.backend import cpu_research, m2_analysis_jobs, m2_historical_assets, research_management
    from skill_agent_phase1_2.backend.config import Settings
    from skill_agent_phase1_2.backend.db import Database
    from skill_agent_phase1_2.backend.models import ResearchCreate

    retry_large_msa = scenario == "large-msa-retry"
    reconcile = scenario == "pre-affinity-reconcile"
    test_dsn = os.environ.get("ASSIGN_V041_TEST_PG_DSN")
    if not test_dsn:
        pytest.skip("Requires a disposable M3 cloud integration database")
    settings = Settings.environment()
    assert settings.dsn == test_dsn
    with psycopg.connect(test_dsn) as connection:
        database, host, port = connection.execute("SELECT current_database(), inet_server_addr()::text, inet_server_port()").fetchone()
    assert database != "assign_unified" and host.split("/")[0] == "127.0.0.1" and port == 46872
    db = Database(settings)
    profile_id = uuid4()
    smiles = "CCO"
    with db.transaction() as conn:
        study = research_management.create(conn, ResearchCreate(
            study_purpose="QA_DEMO", name="Managed transport " + uuid4().hex, target_accession="TESTAL", species="synthetic"))
        rid = UUID(str(study["id"]))
        identity = jobs.m2_prediction_results.cpu_molecule_library.worker(
            {"op":"inspect", "smiles":[smiles]}, 30)["profiles"][smiles]["identity"]
        source = jobs.put_blob(smiles.encode())
        mol = jobs.m2_prediction_results._register_native_identity(conn, rid,
            dict(smiles=smiles, ligand_name="Ethanol", full_inchikey=identity["full_inchikey"], identity_hash=identity["identity_hash"]), source)
        construct = dict(sequence="AL", accession="TESTAL", species="synthetic", type="custom sequence",
                         canonical_positions=[10,11], sequence_sha256=hashlib.sha256(b"AL").hexdigest(),
                         fasta_sha256=jobs.put_blob(b">TESTAL\nAL\n"))
        cid = cpu_research.ticket(conn,rid,m2_historical_assets.CONSTRUCT,jobs.digest(construct),construct)[0]["id"]
        conn.execute("""INSERT INTO m3_cloud_server_profile
            (id,name,host,port,username,auth_kind,secret_ref,remote_work_dir,remote_python_hint,host_key_fingerprint,last_probe_json)
            VALUES (%s,%s,'fixture.invalid',22,'fixture','PASSWORD',%s,'/fixture/work','/fixture/python','fixture-pin',%s)""",
            (profile_id, "Fixture " + str(profile_id), str(profile_id), jobs.json_value({"status":"READY"})))
        if retry_large_msa:
            raw = b"key,sequence\n0,AL\n" + (b"-1,A" + b"a" * 1000 + b"L\n") * 3980
            assert 4_000_000 < len(raw) <= 16 * 1024**2
            frozen = jobs.m3_msa_vault.freeze(conn, rid, "TESTAL", "AL", raw, "USER_UPLOADED")
        scope = jobs.PlanInput(profile_id=profile_id, construct_id=cid, molecule_ids=[str(mol)], seeds=[71],
                               msa_mode="FROZEN_REUSE" if retry_large_msa else "SINGLE_SEQUENCE")
        plan = jobs.create_plan(conn, rid, scope)
        jobs.approve_plan(conn,rid,plan["id"],plan["plan_sha256"])

    headers = ("group_PDB id type_symbol label_atom_id label_alt_id label_comp_id label_asym_id "
               "label_entity_id label_seq_id pdbx_PDB_ins_code Cartn_x Cartn_y Cartn_z occupancy B_iso_or_equiv "
               "auth_seq_id auth_asym_id pdbx_PDB_model_num").split()
    coordinates = ("data_fixture\nloop_\n" + "".join("_atom_site." + column + "\n" for column in headers) +
        "ATOM 1 C CA . ALA A 1 1 ? 0 0 0 1 0 10 A 1\n"
        "ATOM 2 C CA . LEU A 1 2 ? 6 0 0 1 0 11 A 1\n"
        "HETATM 3 C C1 . LIG B 2 . ? 2 0 0 1 0 1 B 1\n"
        "HETATM 4 C C2 . LIG B 2 . ? 3 0 0 1 0 1 B 1\n"
        "HETATM 5 O O1 . LIG B 2 . ? 4 0 0 1 0 1 B 1\n#\n").encode()
    folder = "boltz_results_input/predictions/input/"
    outputs = {folder + "input_model_0.cif": coordinates,
               folder + "confidence_input_model_0.json": b'{"confidence_score":0.8}',
               folder + "affinity_input.json": b'{"affinity_pred_value":-1.0,"affinity_probability_binary":0.7}'}
    optional_name = folder + "pre_affinity_input.npz"
    if reconcile:
        outputs[optional_name] = pre_affinity_fixture()
    submitted = []
    uploads = []
    package = {}
    @asynccontextmanager
    async def connection_stub(profile, unused):
        assert profile["id"] == profile_id and profile["host"] == "fixture.invalid"
        yield None

    class LocalTransport:
        def __init__(self, connection, profile):
            assert connection is None
        async def upload(self, job_id, members):
            uploads.append(str(job_id))
            if retry_large_msa:
                assert str(job_id) == retry_remote_id
                assert any(value == raw for value in members.values())
            package.update(members)
        async def command(self, action, job_id, **kwargs):
            if action == "status":
                if submitted:
                    return {"status":"COMPLETED", "attempt_id":str(submitted[-1])}
                return {"status":"NOT_SUBMITTED"}
            if action == "submit":
                submitted.append(kwargs["attempt_id"])
                return {"status":"COMPLETED", "attempt_id":str(submitted[-1])}
            assert action == "pack"
            return {"status":"PACKED"}
        async def result(self, job_id, evidence):
            with db.transaction() as conn:
                job = conn.execute("SELECT * FROM m3_cloud_boltz_job WHERE plan_id=%s", (plan["id"],)).fetchone()
                assert jobs.remote_job_id(job) == str(job_id)
                # The public native parser sees the same returned bytes without internal SSH custody.
                inputs = {name:package[name] for name in ("manifest.json","input.yaml","prediction_config.json","residue-mapping.json")}
                files = {**inputs, **outputs, "prediction-import.json":json.dumps({
                    "kind":"boltz_native", "registered_package_sha256":job["package_sha256"]}).encode()}
                if reconcile:
                    with pytest.raises(ValueError, match="NON_NUMERIC_OR_UNSUPPORTED_ARRAY"):
                        jobs.m2_prediction_results.validate(conn,rid,files,"boltz_native")
                    files = {key:value for key,value in files.items() if key != optional_name}
                preview = jobs.m2_prediction_results.validate(conn,rid,files,"boltz_native")
                ordinary = preview["runs"][0]
                assert ordinary["result_binding"] == "INPUT_ONLY_OUTPUT_PROVENANCE_REQUIRED"
                assert jobs.m2_prediction_results.qualified_read(ordinary)["affinity"]["ic50_like_nm"] is None
                with pytest.raises(ValueError, match="NATIVE_MATCHING_EXECUTION_EVIDENCE_REQUIRED"):
                    jobs.m2_prediction_results.commit(conn,rid,files,"boltz_native",preview)
            archive = io.BytesIO()
            with ZipFile(archive, "w") as z:
                for name, value in outputs.items():
                    z.writestr(name, value)
                z.writestr("m3-result-manifest.json", json.dumps({
                    "job_id":str(job_id), "attempt_id":str(submitted[-1]), "boltz_version":"2.2.1", "executed_seed":71,
                    "members":{name:hashlib.sha256(value).hexdigest() for name,value in outputs.items()}}))
            return archive.getvalue()

    monkeypatch.setattr(jobs,"connect",connection_stub)
    monkeypatch.setattr(jobs,"secret_for",lambda profile: None)
    monkeypatch.setattr(jobs,"RunnerTransport",LocalTransport)
    if retry_large_msa:
        with monkeypatch.context() as fault:
            def fail_compile(*args, **kwargs):
                assert kwargs["msa_bytes"] == raw
                raise ValueError("unstructured fixture error")
            fault.setattr(jobs.m2_packages, "compile_registered", fail_compile)
            asyncio.run(jobs.CloudWorker(db).step())
        with db.transaction() as conn:
            before = conn.execute("SELECT * FROM m3_cloud_boltz_job WHERE plan_id=%s", (plan["id"],)).fetchone()
            assert (before["status"], before["error_code"]) == ("FAILED", "M3_INPUT_PACKAGE_COMPILE_FAILED")
            renewed = jobs.retry_plan(conn,rid,plan["id"])
            assert renewed["status"] == "RUNNING" and renewed["frozen_msa_sha256"] == frozen["msa_sha256"]
            rows = conn.execute("SELECT * FROM m3_cloud_boltz_job WHERE plan_id=%s", (plan["id"],)).fetchall()
            assert len(rows) == 1 and rows[0]["id"] == before["id"] and rows[0]["status"] == "QUEUED"
            assert rows[0]["attempt_id"] != before["attempt_id"] and rows[0]["error_code"] is None
            retry_remote_id = jobs.remote_job_id(rows[0])
            assert retry_remote_id != jobs.remote_job_id(before)
        with monkeypatch.context() as fault:
            @asynccontextmanager
            async def offline(*args):
                raise ConnectionResetError("fixture")
                yield
            fault.setattr(jobs, "connect", offline)
            asyncio.run(jobs.CloudWorker(db).step())
        with db.transaction() as conn:
            status = conn.execute("SELECT status,error_code FROM m3_cloud_boltz_job WHERE id=%s", (before["id"],)).fetchone()
            assert status == {"status":"UPLOADING","error_code":"M3_SSH_TRANSIENT_RETRY"}
    if reconcile:
        with monkeypatch.context() as fault:
            strict_validate = jobs.m2_prediction_results.validate
            fault.setattr(jobs.m2_prediction_results, "validate", lambda *args, **kwargs: strict_validate(*args))
            asyncio.run(jobs.CloudWorker(db).step())
        with db.transaction() as conn:
            first = conn.execute("SELECT * FROM m3_cloud_boltz_job WHERE plan_id=%s", (plan["id"],)).fetchone()
            assert (first["status"], first["error_code"]) == ("RECONCILE","NON_NUMERIC_OR_UNSUPPORTED_ARRAY")
        assert len(uploads) == len(submitted) == 1
    asyncio.run(jobs.CloudWorker(db).step())
    with db.transaction() as conn:
        job = conn.execute("SELECT * FROM m3_cloud_boltz_job WHERE plan_id=%s", (plan["id"],)).fetchone()
        assert job["status"] == "COMPLETED", job["error_code"]
        rows = jobs.m2_prediction_results.results(conn,rid)["runs"]
        assert len(rows) == 1
        result = rows[0]
        if reconcile:
            assert (job["id"],job["attempt_id"],job["remote_job_dir"]) == (first["id"],first["attempt_id"],first["remote_job_dir"])
            assert len(uploads) == len(submitted) == 1
            assert result["raw_only_attachments"][optional_name] == {
                "sha256":hashlib.sha256(outputs[optional_name]).hexdigest(), "bytes":len(outputs[optional_name]),
                "qualification":"RAW_ONLY", "reason":"NON_NUMERIC_OR_UNSUPPORTED_ARRAY"}
            files = jobs.unpack(jobs.get_blob(job["result_bundle_sha256"]),job)
            assert files[optional_name] == outputs[optional_name]
        assert result["result_binding"] == "M3_CLOUD_TRANSPORT_BOUND_OUTPUT"
        assert result["version_evidence"] == "M3_PINNED_RUNNER_CUSTODY"
        assert result["model_version"] == "2.2.1" and result["executed_seed"] == 71
        assert result["affinity"]["units"] == "PREDICTED_IC50_LIKE" and result["affinity"]["ic50_like_nm"] == pytest.approx(100.0)
        assert result["qualifications"]["affinity"] == "QUALIFIED" and "GPU_EXECUTION_NOT_TESTED" not in result["limitations"]
        pose = jobs.m2_prediction_results.pose(conn,rid,result["pose_id"])
        assert pose["geometry_qualification"] == "QUALIFIED" and pose["mapping"]
        local = m2_analysis_jobs.owned_job(conn,rid,job["analysis_job_id"])
        assert local["methods"] == ["HEAVY_ATOM_DISTANCE"]
        end = m2_analysis_jobs.latest_event(conn,rid,local,(m2_analysis_jobs.END,))["metadata"]
        assert end["status"] == "COMPLETED" and all(stage.get("result") for stage in end["stages"])
        analysis = cpu_research.owned(conn,rid,UUID(end["stages"][0]["result"]),m2_analysis_jobs.RESULT)
        geometry = json.loads(jobs.get_blob(analysis["artifact_hash"]))
        assert geometry["thresholds"] == [3.5, 4.0, 4.5, 5.0] and geometry["primary_threshold"] == 4.0
        assert jobs.create_plan(conn,rid,scope)["status"] == "REUSED" and len(submitted) == 1
