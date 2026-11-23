"""Synthetic engineering checks only; no SSH, GPU, model or actual tariff."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, timezone
from types import SimpleNamespace
import json
import sys
import time

import pytest

from skill_agent_phase1_2.scientific import remote_boltz_wrapper as remote
from skill_agent_phase1_2.scientific.cloud_ssh import FixedSshBoltzTransport
from skill_agent_phase1_2.scientific.cloud_preflight import preflight_job, scientific_key
from skill_agent_phase1_2.scientific.contracts import ScientificError, digest
from skill_agent_phase1_2.scientific.pilot_budget import INSTANCE_TIME_ACCEPTED_V1, assess_pilot_budget, instance_time_issues
from skill_agent_phase1_2.scientific.remote_job_ledger import MemoryRemoteJobLedger
from skill_agent_phase1_2.tests.scientific.test_cloud_transport import synthetic_registration_and_spec, synthetic_record
from skill_agent_phase1_2.tests.scientific.test_cloud_test_double import test_double_spec


def accepted_instance_case():
    registration, spec = synthetic_registration_and_spec()
    _, backend = test_double_spec()
    spec['grant'].update(cost_mode=INSTANCE_TIME_ACCEPTED_V1, max_cost=None, currency=None,
        instance_time_accepted=True, existing_instance_only=True, existing_instance_host='assign-gpu',
        new_instance_authorized=False, instance_shutdown_authorized=False, includes_model_loading=True,
        authorization_artifact_sha256='b' * 64)
    spec['grant']['scientific_keys'] = [scientific_key(spec)]
    spec['budget'] = {'cost_mode': INSTANCE_TIME_ACCEPTED_V1, 'estimated_cost': None, 'estimated_seconds': 14400, 'currency': None}
    registration.update(cost_mode=INSTANCE_TIME_ACCEPTED_V1, authorization_artifact_sha256='b' * 64,
        existing_instance_host='assign-gpu', approved_spec_sha256=digest(spec), tariff={'status': 'UNKNOWN'})
    return spec, backend, registration


def test_unknown_cost_stays_null_and_old_unverified_tariff_stays_blocked():
    spec, backend, _ = accepted_instance_case()
    report = assess_pilot_budget(spec['grant'], {})
    assert report['status'] == 'PASS' and report['max_wall_seconds'] == 14400
    assert report['reserved_cost_cny'] is None and report['currency'] is None
    assert report['cost_estimate_status'] == 'UNKNOWN_NOT_ESTIMATED'
    assert not report['process_kill_is_billing_stop'] and not report['instance_shutdown_authorized']
    assert preflight_job(spec, backend, test_double=True)['status'] == 'PASS'
    _, old = synthetic_registration_and_spec()
    assert assess_pilot_budget(old['grant'], {})['status'] == 'BLOCKED'
    old['grant']['cost_mode'] = 'UNREGISTERED'
    assert assess_pilot_budget(old['grant'], {})['status'] == 'BLOCKED'


@pytest.mark.parametrize('field,value', [('max_cost', 0), ('currency', 'CNY'), ('max_jobs', 2), ('max_jobs', True),
    ('max_seconds', 14401), ('max_scientific_retries', 1), ('existing_instance_only', False),
    ('existing_instance_host', 'another'), ('new_instance_authorized', True), ('instance_shutdown_authorized', True),
    ('includes_model_loading', False), ('instance_time_accepted', False), ('authorization_artifact_sha256', '')])
def test_local_remote_authorization_contracts_reject_same_mutations(field, value):
    spec, backend, reg = accepted_instance_case()
    spec['grant'][field] = value
    assert instance_time_issues(spec['grant'], spec['budget'])
    assert preflight_job(spec, backend, test_double=True)['status'] == 'BLOCKED'
    with pytest.raises(ValueError):
        remote.validate_execution_budget(spec['grant'], spec['budget'], reg, 14400)


def test_transport_no_tariff_requirement_but_exact_authorization_and_full_time_required():
    spec, _, reg = accepted_instance_case()
    transport = FixedSshBoltzTransport(reg, runner=lambda *a, **k: pytest.fail('NO_NETWORK'), allow_test_double=True)
    assert transport.preflight(spec)['status'] == 'PASS'
    remote.validate_execution_budget(spec['grant'], spec['budget'], reg, 14400)
    for change in ({'authorization_artifact_sha256': 'c' * 64}, {'cost_mode': 'COST_CAPPED'}, {'existing_instance_host': 'other'}):
        transport.registration = {**reg, **change}
        assert transport.preflight(spec)['status'] == 'BLOCKED'
        with pytest.raises(ValueError):
            remote.validate_execution_budget(spec['grant'], spec['budget'], transport.registration, 14400)
    for change in ({'estimated_cost': 0}, {'estimated_seconds': 60}, {'currency': 'CNY'}):
        assert instance_time_issues(spec['grant'], {**spec['budget'], **change})


def test_budget_change_keeps_scientific_key_and_duplicate_never_replays():
    spec, backend, _ = accepted_instance_case()
    ledger = MemoryRemoteJobLedger()
    report = preflight_job(spec, backend, test_double=True)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: ledger.create_intent(spec, report), range(2)))
    assert sum(created for _, created in results) == 1
    assert ledger._grants[spec['grant']['grant_id']][1:] == (1, None, 14400)
    renewed = deepcopy(spec)
    renewed['grant'].update(grant_id='SYNTHETIC_RENEWED', authorization_artifact_sha256='d' * 64)
    assert scientific_key(renewed) == scientific_key(spec)
    assert ledger.create_intent(renewed, preflight_job(renewed, backend, test_double=True))[1] is False
    alternate = deepcopy(spec)
    alternate['molecule']['sdf_sha256'] = 'e' * 64
    alternate['grant']['scientific_keys'] = [scientific_key(alternate)]
    with pytest.raises(ScientificError, match='exhausted'):
        ledger.create_intent(alternate, preflight_job(alternate, backend, test_double=True))


def test_registration_has_separate_eight_mib_bound(tmp_path):
    path = tmp_path / 'registration.json'
    path.write_text(json.dumps({'synthetic': 'x' * (remote.MAX_REQUEST_BYTES + 1)}), encoding='utf8')
    assert remote.load_json(path, max_bytes=remote.MAX_REGISTRATION_BYTES)['synthetic']
    with pytest.raises(ValueError, match='JSON_TOO_LARGE'):
        remote.load_json(path)
    with path.open('wb') as stream:
        stream.truncate(remote.MAX_REGISTRATION_BYTES + 1)
    with pytest.raises(ValueError, match='JSON_TOO_LARGE'):
        remote.load_json(path, max_bytes=remote.MAX_REGISTRATION_BYTES)


def test_failed_worker_persists_safe_trace_timing_and_collectable_logs(tmp_path, monkeypatch):
    record = synthetic_record()
    # Keep Windows paths below the legacy MAX_PATH limit in the audit folder.
    root = (tmp_path.parent / 'w').resolve()
    job = root / record['job_id'] / 'attempt_0001'
    (job / 'logs').mkdir(parents=True)
    (job / 'logs/model.log').write_text('SYNTHETIC_MODEL_STDOUT\n', encoding='utf8')
    (job / 'logs/gpu_telemetry.jsonl').write_text('{"synthetic":true}\n', encoding='utf8')
    record.update(started_at=datetime.now(timezone.utc).isoformat(), started_monotonic=time.monotonic() - 2)
    remote.publish(job / 'receipt.json', record)
    remote.publish(job / 'launch_gate.json', {'submission_key': record['submission_key']})
    request = {'identity': {k: record[k] for k in remote.IDENTITY}, 'submission_key': record['submission_key'], 'deadline_monotonic': time.monotonic() + 120}
    registration = root / 'registration.json'
    remote.publish(registration, {'synthetic': True})
    monkeypatch.setattr(remote, 'JOB_ROOT', root)
    monkeypatch.setattr(remote, 'REGISTRATION', registration)
    monkeypatch.setattr(remote, '_internal_request', lambda key: (job, request))
    monkeypatch.setattr(remote, 'owned', lambda *args: True)
    monkeypatch.setattr(remote, 'process_identity', lambda *args: record)
    monkeypatch.setattr(remote, 'live_group_members', lambda *args: [])
    monkeypatch.setitem(sys.modules, 'fcntl', SimpleNamespace(flock=lambda *args: None, LOCK_EX=1))
    for name, value in [('SIGALRM', 14), ('ITIMER_REAL', 0), ('signal', lambda *args: None), ('setitimer', lambda *args: None)]:
        monkeypatch.setattr(remote.signal, name, value, raising=False)
    def fail(*args):
        raise RuntimeError('SYNTHETIC_SECRET_MUST_NOT_BE_LOGGED')
    monkeypatch.setattr(remote, 'execute_single_job', fail)
    remote.worker(record['submission_key'])
    result = remote.load_json(job / 'receipt.json')
    assert result['state'] == 'FAILED' and result['error_class'] == 'RuntimeError'
    assert result['ended_at'] and result['elapsed_seconds'] >= 2 and result['scientific_status'] == 'NOT_EVALUATED'
    logged = (job / 'logs/model.log').read_text(encoding='utf8')
    assert 'SYNTHETIC_MODEL_STDOUT' in logged and 'WORKER_FAILURE RuntimeError' in logged and 'in fail' in logged
    assert 'SYNTHETIC_SECRET_MUST_NOT_BE_LOGGED' not in logged
    collected = remote.RemoteActions(root)._collect(request)
    assert {item['name'] for item in collected['artifacts']} == {'logs/model.log', 'logs/gpu_telemetry.jsonl'}
    assert all(item['sha256'] and item['size_bytes'] > 0 for item in collected['artifacts'])
    with pytest.raises(FileExistsError):
        remote.publish_artifacts(job, record['submission_key'])


def test_gpu_telemetry_uses_only_registered_gpu_and_keeps_missing_unknown(monkeypatch):
    record = synthetic_record()
    calls = []
    def observed(argv, **kwargs):
        calls.append((argv, kwargs))
        return SimpleNamespace(returncode=0, stdout='TEST_DOUBLE_GPU, 50, 1200, 24000\n')
    monkeypatch.setattr(remote.subprocess, 'run', observed)
    result = remote.gpu_sample(record)
    assert result['status'] == 'OBSERVED' and result['memory_used_mib'] == 1200 and result['observed_at']
    assert '--id=TEST_DOUBLE_GPU' in calls[0][0] and calls[0][1]['timeout'] == 5
    monkeypatch.setattr(remote.subprocess, 'run', lambda *a, **k: SimpleNamespace(returncode=1, stdout=''))
    missing = remote.gpu_sample(record)
    assert missing['status'] == 'UNAVAILABLE' and 'utilization_percent' not in missing


def test_submit_redirects_actual_stdout_and_cancel_keeps_logs(tmp_path, monkeypatch):
    real_sha = remote.sha
    spec, _, reg = accepted_instance_case()
    record = synthetic_record()
    root = (tmp_path.parent / 's').resolve()
    job = root / record['job_id'] / 'attempt_0001'
    job.mkdir(parents=True)
    (root / '_control').mkdir()
    request = {'schema_version': 1, 'action': 'submit', 'identity': {k: record[k] for k in remote.IDENTITY},
        'submission_key': record['submission_key'], 'spec': spec, 'spec_sha256': digest(spec), 'max_wall_seconds': 14400}
    reg.update(approved_submission_key=record['submission_key'], max_wall_seconds=14400, gpu_uuid=record['gpu_uuid'])
    remote.publish(root / '_control/registration.json', reg)
    monkeypatch.setattr(remote, 'validate_package', lambda *args: None)
    monkeypatch.setattr(remote, 'verify_gpu', lambda *args: None)
    monkeypatch.setattr(remote, 'sha', lambda *args: 'a' * 64)
    monkeypatch.setattr(remote.sys, 'executable', remote.PYTHON)
    monkeypatch.setattr(remote, 'process_identity', lambda *args: record)
    launches = []
    def launch(argv, **kwargs):
        launches.append(argv)
        if '--worker' in argv:
            assert kwargs['stderr'] == remote.subprocess.STDOUT
            kwargs['stdout'].write(b'SYNTHETIC_ACTUAL_STDOUT\n')
            kwargs['stdout'].flush()
            return SimpleNamespace(pid=123, poll=lambda: None)
        remote.publish(job / 'watchdog_ready.json', {'submission_key': record['submission_key'], 'watchdog_pid': 456})
        return SimpleNamespace(pid=456, poll=lambda: None)
    monkeypatch.setattr(remote.subprocess, 'Popen', launch)
    actions = remote.RemoteActions(root)
    submitted = actions._submit(request)
    assert submitted['started_at'] and submitted['ended_at'] is None
    assert (job / 'logs/model.log').read_bytes() == b'SYNTHETIC_ACTUAL_STDOUT\n'
    assert actions._submit(request) == submitted and len(launches) == 2
    monkeypatch.setattr(remote, 'sha', real_sha)
    monkeypatch.setattr(remote, 'terminate_owned', lambda receipt: {**receipt, 'state': 'CANCELLED', 'termination_confirmed': True})
    cancelled = actions._cancel({**request, 'action': 'cancel', 'ownership': submitted})
    assert cancelled['state'] == 'CANCELLED' and cancelled['ended_at'] and cancelled['elapsed_seconds'] >= 0
    assert {item['name'] for item in actions._collect(request)['artifacts']} == {'logs/model.log', 'logs/gpu_telemetry.jsonl'}
