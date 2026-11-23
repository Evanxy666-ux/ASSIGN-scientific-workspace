"""Bounded reconciliation contracts using synthetic, local-only transports."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor
import json
from types import SimpleNamespace

import pytest

from skill_agent_phase1_2.scientific import remote_job_ledger as ledger_module
from skill_agent_phase1_2.scientific.cloud_boltz import CloudBoltzAdapter
from skill_agent_phase1_2.scientific.remote_job_ledger import MemoryRemoteJobLedger
from skill_agent_phase1_2.scientific import cloud_ssh
from skill_agent_phase1_2.scientific.contracts import ScientificError
from skill_agent_phase1_2.tests.scientific.test_cloud_test_double import TestDoubleTransport, test_double_spec
from skill_agent_phase1_2.tests.scientific.test_cloud_transport import synthetic_registration_and_spec, synthetic_record


NEW_POLICY = 'bounded_reconciliation_v1'
LEGACY_POLICY = 'bounded_legacy_reconciliation_v1'


@pytest.fixture
def scenario(monkeypatch):
    now = [datetime(2026, 11, 13, tzinfo=timezone.utc)]
    monkeypatch.setattr(ledger_module, '_now', lambda: now[0].isoformat())
    spec, registration = test_double_spec()
    ledger, transport = MemoryRemoteJobLedger(), TestDoubleTransport()
    transport.submit_unknown = transport.query_unknown = True
    adapter = CloudBoltzAdapter(ledger, transport, registration, allow_test_double=True)
    job = adapter.submit(spec)
    return now, spec, registration, ledger, transport, adapter, job


def test_persisted_explicit_policy_can_query_after_historical_three(scenario):
    now, _, _, ledger, _, adapter, job = scenario
    for _ in range(3):
        adapter.reconcile(job['job_id'])
    record = ledger._records[job['job_id']]
    record.update(reconciliation_policy_version=LEGACY_POLICY,
                  reconciliation_started_at=now[0].isoformat(),
                  reconciliation_deadline_at=(now[0] + timedelta(hours=1)).isoformat(),
                  last_reconcile_at=None, reconciliation_queries=0, reconciliation_failures=0)
    assert ledger.reserve_query(job['job_id'], job['attempt_id']) is True
    assert ledger.get(job['job_id'])['queries'] == 4


def test_legacy_default_stays_at_three_and_never_resubmits(scenario):
    _, spec, registration, ledger, transport, adapter, job = scenario
    for _ in range(5):
        result = adapter.reconcile(job['job_id'])
    restarted = CloudBoltzAdapter(ledger, transport, registration, allow_test_double=True)
    restarted.submit(spec)
    assert restarted.reconcile(job['job_id'])['queries'] == 3
    assert result['requires_human_reconciliation'] is True
    assert transport.queries == 3 and transport.submissions == 1


def bounded_adapter(scenario):
    _, _, registration, ledger, transport, _, _ = scenario
    return CloudBoltzAdapter(ledger, transport, registration, allow_test_double=True,
                             reconciliation_policy=NEW_POLICY)


def test_existing_unknown_gets_one_immediate_bounded_cycle(scenario):
    now, _, _, ledger, transport, old, job = scenario
    for _ in range(3):
        old.reconcile(job['job_id'])
    adapter = bounded_adapter(scenario)
    result = adapter.reconcile(job['job_id'])
    assert result['queries'] == 4
    assert result['reconciliation_policy_version'] == LEGACY_POLICY
    assert result['reconciliation_queries'] == result['reconciliation_failures'] == 1
    assert result['next_reconcile_at'] == (now[0] + timedelta(seconds=30)).isoformat()
    assert not result['requires_human_reconciliation']
    assert adapter.reconcile(job['job_id'])['queries'] == 4
    for delay in (30, 120, 300, 900):
        now[0] += timedelta(seconds=delay)
        result = adapter.reconcile(job['job_id'])
    assert transport.queries == 8 and transport.submissions == 1
    assert result['reconciliation_queries'] == 5


def test_new_intent_delays_queries_and_uses_execution_deadline(monkeypatch):
    now = [datetime(2026, 11, 13, tzinfo=timezone.utc)]
    monkeypatch.setattr(ledger_module, '_now', lambda: now[0].isoformat())
    spec, registration = test_double_spec()
    ledger, transport = MemoryRemoteJobLedger(), TestDoubleTransport()
    transport.submit_unknown = transport.query_unknown = True
    adapter = CloudBoltzAdapter(ledger, transport, registration, allow_test_double=True,
                               reconciliation_policy=NEW_POLICY)
    job = adapter.submit(spec)
    assert job['reconciliation_policy_version'] == NEW_POLICY
    assert job['reconciliation_deadline_at'] == (now[0] + timedelta(seconds=3660)).isoformat()
    for delay, count in ((0, 0), (29, 0), (1, 1), (119, 1), (1, 2), (300, 3), (900, 4)):
        now[0] += timedelta(seconds=delay)
        result = adapter.reconcile(job['job_id'])
        assert result['queries'] == transport.queries == count
    assert transport.submissions == 1


@pytest.mark.parametrize('first_failure', ['submit', 'status'])
def test_first_unknown_backoff_starts_at_failure_without_extending_deadline(monkeypatch, first_failure):
    start = datetime(2026, 11, 13, tzinfo=timezone.utc)
    now = [start]
    monkeypatch.setattr(ledger_module, '_now', lambda: now[0].isoformat())
    spec, registration = test_double_spec()
    ledger, transport = MemoryRemoteJobLedger(), TestDoubleTransport()
    adapter = CloudBoltzAdapter(ledger, transport, registration, allow_test_double=True,
                               reconciliation_policy=NEW_POLICY)
    if first_failure == 'submit':
        def timed_out(spec, intent):
            transport.submissions += 1
            now[0] += timedelta(seconds=45)
            raise TimeoutError('SYNTHETIC')
        transport.submit = timed_out
    job = adapter.submit(spec)
    if first_failure == 'status':
        now[0] += timedelta(seconds=600)
        transport.query_unknown = True
        job = adapter.status(job['job_id'])
    assert job['state'] == 'EXTERNAL_JOB_UNKNOWN'
    assert job['next_reconcile_at'] == (now[0] + timedelta(seconds=30)).isoformat()
    assert job['reconciliation_deadline_at'] == (start + timedelta(seconds=3660)).isoformat()
    assert adapter.reconcile(job['job_id'])['queries'] == 0


def test_expiration_preserves_unknown_budget_and_does_not_restart(scenario):
    now, spec, _, ledger, transport, _, job = scenario
    adapter = bounded_adapter(scenario)
    started = adapter.reconcile(job['job_id'])
    budget = deepcopy(ledger._grants)
    now[0] += timedelta(hours=1)
    result = bounded_adapter(scenario).reconcile(job['job_id'])
    assert result['state'] == 'EXTERNAL_JOB_UNKNOWN'
    assert result['reconciliation_status'] == 'RECONCILIATION_REQUIRED'
    assert result['requires_human_reconciliation'] and not result['resubmission_allowed']
    assert result['next_reconcile_at'] is None
    assert result['reconciliation_started_at'] == started['reconciliation_started_at']
    assert bounded_adapter(scenario).submit(spec)['new_submission'] is False
    assert transport.queries == 1 and transport.submissions == 1
    assert ledger._grants == budget


def test_concurrent_query_reservations_have_one_winner(scenario):
    _, _, _, ledger, _, _, job = scenario
    ledger.enable_reconciliation(job['job_id'], job['attempt_id'], policy_version=LEGACY_POLICY)
    with ThreadPoolExecutor(max_workers=4) as pool:
        reservations = list(pool.map(lambda _: ledger.reserve_query(job['job_id'], job['attempt_id']), range(4)))
    assert reservations.count(True) == 1
    assert ledger.get(job['job_id'])['reconciliation_queries'] == 1


def test_confirmed_receipt_resets_consecutive_failures(scenario):
    now, _, _, ledger, transport, _, job = scenario
    adapter = bounded_adapter(scenario)
    assert adapter.reconcile(job['job_id'])['reconciliation_failures'] == 1
    now[0] += timedelta(seconds=30)
    transport.query_unknown = False
    result = adapter.reconcile(job['job_id'])
    assert result['state'] == 'RUNNING'
    assert result['reconciliation_failures'] == 0
    assert result['reconciliation_status'] == 'RESOLVED'
    assert result['queries'] == result['reconciliation_queries'] == 2
    assert any(e['event'] == 'EXTERNAL_JOB_UNKNOWN' for e in ledger.events(job['job_id']))


def test_unknown_policy_is_rejected_before_any_transport(scenario):
    _, _, registration, ledger, transport, _, _ = scenario
    with pytest.raises(ValueError):
        CloudBoltzAdapter(ledger, transport, registration, allow_test_double=True,
                          reconciliation_policy='unregistered_policy')
    assert transport.queries == 0


@pytest.mark.parametrize(('failure', 'code', 'exit_code'), [
    ('timeout', 'SSH_TIMEOUT', None),
    ('nonzero', 'SSH_EXIT_NONZERO', 255),
    ('invalid_stdout', 'SSH_RESPONSE_INVALID', None),
    ('oversized', 'SSH_RESPONSE_TOO_LARGE', None),
    ('json', 'SSH_JSON_INVALID', None),
    ('identity', 'SSH_IDENTITY_MISMATCH', None),
])
def test_ssh_retains_only_safe_diagnostic_codes(monkeypatch, failure, code, exit_code):
    reg, _ = synthetic_registration_and_spec()
    marker = 'SYNTHETIC_SECRET_MUST_NOT_BE_RETAINED'
    def runner(*args, **kwargs):
        if failure == 'timeout':
            raise TimeoutError(marker)
        stdout = {'invalid_stdout': marker, 'oversized': b'12345', 'json': b'!',
                  'identity': b'{}'}.get(failure, marker.encode())
        return SimpleNamespace(returncode=255 if failure == 'nonzero' else 0,
                               stdout=stdout, stderr=marker.encode())
    if failure == 'oversized':
        monkeypatch.setattr(cloud_ssh, 'MAX_RESPONSE_BYTES', 4)
    transport = cloud_ssh.FixedSshBoltzTransport(reg, runner=runner, allow_test_double=True)
    with pytest.raises(ScientificError) as caught:
        transport.reconcile(synthetic_record())
    diagnostic = caught.value.details
    assert diagnostic['code'] == code and diagnostic['stage'] == 'RECONCILE'
    assert diagnostic.get('exit_code') == exit_code
    assert set(diagnostic) <= {'code', 'stage', 'exit_code'}
    assert marker not in json.dumps(caught.value.to_dict())


def test_adapter_does_not_persist_arbitrary_exception_names_or_details(scenario):
    _, _, _, ledger, transport, _, job = scenario
    marker = 'SYNTHETIC_SECRET_MUST_NOT_BE_RETAINED'
    secret_error = type(marker, (TimeoutError,), {})
    def disconnected(record):
        raise secret_error(marker)
    transport.reconcile = disconnected
    result = bounded_adapter(scenario).reconcile(job['job_id'])
    event = ledger.events(job['job_id'])[-1]
    assert marker not in json.dumps([result, event])
    assert event['detail']['diagnostic'] == {'code': 'TRANSPORT_TIMEOUT', 'stage': 'RECONCILE'}


@pytest.mark.parametrize('unlisted_code', ['SYNTHETIC_SECRET_MUST_NOT_BE_RETAINED', ['SYNTHETIC_SECRET_MUST_NOT_BE_RETAINED'], None])
def test_adapter_rejects_unlisted_diagnostic_code_and_stage(scenario, unlisted_code):
    _, _, _, ledger, transport, _, job = scenario
    marker = 'SYNTHETIC_SECRET_MUST_NOT_BE_RETAINED'
    def disconnected(record):
        raise ScientificError('EXTERNAL_JOB_UNKNOWN', marker, code=unlisted_code, stage=marker, exit_code=marker)
    transport.reconcile = disconnected
    bounded_adapter(scenario).reconcile(job['job_id'])
    event = ledger.events(job['job_id'])[-1]
    assert marker not in json.dumps(event)
    assert event['detail']['diagnostic'] == {'code': 'TRANSPORT_UNCONFIRMED', 'stage': 'RECONCILE'}
