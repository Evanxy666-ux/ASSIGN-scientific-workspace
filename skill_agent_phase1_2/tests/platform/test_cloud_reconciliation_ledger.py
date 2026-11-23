"""Real PostgreSQL in disposable test_platform_ schemas; no remote execution."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import psycopg
from psycopg import sql
import pytest

from skill_agent_phase1_2.scientific import remote_job_ledger as module
from skill_agent_phase1_2.scientific.cloud_boltz import CloudBoltzAdapter
from skill_agent_phase1_2.scientific.contracts import ScientificError
from skill_agent_phase1_2.scientific.remote_job_ledger import RemoteJobLedger, RECONCILIATION_FIELDS
from skill_agent_phase1_2.tests.platform.test_platform import database
from skill_agent_phase1_2.tests.scientific.test_cloud_test_double import TestDoubleTransport, test_double_spec


def setup_case(database):
    factory = lambda: psycopg.connect(database.settings.dsn, connect_timeout=5)
    ledger, transport = RemoteJobLedger(factory), TestDoubleTransport()
    spec, registration = test_double_spec()
    transport.submit_unknown = transport.query_unknown = True
    adapter = CloudBoltzAdapter(ledger, transport, registration, allow_test_double=True)
    return factory, ledger, transport, spec, registration, adapter


def test_policy_counters_deadline_and_query_lock_survive_connections(database, monkeypatch):
    factory, ledger, transport, spec, registration, adapter = setup_case(database)
    now = [datetime.now(timezone.utc)]
    monkeypatch.setattr(module, '_now', lambda: now[0].isoformat())
    job = adapter.submit(spec)
    for _ in range(3):
        adapter.reconcile(job['job_id'])
    with database.transaction() as conn:
        held = conn.execute('SELECT * FROM assign_cloud_grants').fetchone()
    fresh = CloudBoltzAdapter(RemoteJobLedger(factory), transport, registration, allow_test_double=True,
                             reconciliation_policy=module.BOUNDED_RECONCILIATION_V1)
    result = fresh.reconcile(job['job_id'])
    assert result['queries'] == 4 and result['reconciliation_failures'] == 1
    assert result['reconciliation_policy_version'] == module.BOUNDED_LEGACY_RECONCILIATION_V1
    started, deadline = result['reconciliation_started_at'], result['reconciliation_deadline_at']
    # Even a default adapter must honor the policy already explicitly persisted.
    restarted = CloudBoltzAdapter(RemoteJobLedger(factory), transport, registration, allow_test_double=True)
    assert restarted.reconcile(job['job_id'])['queries'] == 4
    now[0] += timedelta(seconds=30)
    assert restarted.reconcile(job['job_id'])['reconciliation_failures'] == 2
    now[0] += timedelta(seconds=120)
    with ThreadPoolExecutor(max_workers=4) as pool:
        winners = list(pool.map(lambda _: RemoteJobLedger(factory).reserve_query(job['job_id'], job['attempt_id']), range(4)))
    assert winners.count(True) == 1
    durable = RemoteJobLedger(factory).get(job['job_id'])
    assert durable['queries'] == 6 and durable['reconciliation_queries'] == 3
    assert durable['reconciliation_failures'] == 2  # A crash after reservation does not invent an outcome.
    assert durable['last_reconcile_at'] == now[0].isoformat()
    now[0] = datetime.fromisoformat(deadline)
    expired = fresh.reconcile(job['job_id'])
    assert expired['state'] == 'EXTERNAL_JOB_UNKNOWN'
    assert expired['reconciliation_status'] == 'RECONCILIATION_REQUIRED'
    assert expired['reconciliation_started_at'] == started and expired['queries'] == 6
    assert fresh.submit(spec)['new_submission'] is False
    assert transport.submissions == 1 and transport.queries == 5
    with database.transaction() as conn:
        assert conn.execute('SELECT * FROM assign_cloud_grants').fetchone() == held


def test_legacy_database_without_policy_columns_remains_usable(database):
    factory, ledger, transport, spec, registration, adapter = setup_case(database)
    with database.transaction() as conn:
        assert conn.execute('SELECT current_schema() AS name').fetchone()['name'].startswith('test_platform_')
        for field in RECONCILIATION_FIELDS:
            conn.execute(sql.SQL('ALTER TABLE assign_cloud_attempts DROP COLUMN IF EXISTS {} CASCADE').format(sql.Identifier(field)))
    job = adapter.submit(spec)
    for _ in range(4):
        result = adapter.reconcile(job['job_id'])
    assert result['queries'] == 3 and transport.queries == 3
    assert RemoteJobLedger(factory).get(job['job_id'])['state'] == 'EXTERNAL_JOB_UNKNOWN'
    with pytest.raises(ScientificError, match='RECONCILIATION_MIGRATION_REQUIRED'):
        ledger.enable_reconciliation(job['job_id'], job['attempt_id'],
                                     policy_version=module.BOUNDED_LEGACY_RECONCILIATION_V1)
    assert transport.submissions == 1


def test_postgres_confirmed_receipt_clears_only_consecutive_failures(database, monkeypatch):
    factory, ledger, transport, spec, registration, adapter = setup_case(database)
    now = [datetime.now(timezone.utc)]
    monkeypatch.setattr(module, '_now', lambda: now[0].isoformat())
    job = adapter.submit(spec)
    enabled = CloudBoltzAdapter(ledger, transport, registration, allow_test_double=True,
                               reconciliation_policy=module.BOUNDED_RECONCILIATION_V1)
    assert enabled.reconcile(job['job_id'])['reconciliation_failures'] == 1
    now[0] += timedelta(seconds=30)
    transport.query_unknown = False
    result = enabled.reconcile(job['job_id'])
    assert result['state'] == 'RUNNING' and result['reconciliation_failures'] == 0
    durable = RemoteJobLedger(factory).get(job['job_id'])
    assert durable['queries'] == durable['reconciliation_queries'] == 2
    assert durable['reconciliation_status'] == 'RESOLVED'
