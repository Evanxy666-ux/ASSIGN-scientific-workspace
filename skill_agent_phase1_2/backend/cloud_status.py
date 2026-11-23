"""Read-only cloud observation model; configuration is never connection proof."""
from datetime import datetime, timezone

import psycopg

from ..scientific.cloud_deployment import DEPLOYMENT
from ..scientific.cloud_identity import execution_identity, execution_key
from ..scientific.cloud_ssh import submission_key
from ..scientific.contracts import ScientificError, digest

FRESH_SECONDS = 90
REMOTE_STATES = ('SUBMITTED', 'RUNNING', 'COMPLETED', 'FAILED', 'CANCELLED',
                 'CANCEL_REQUESTED', 'EXTERNAL_JOB_UNKNOWN')
TERMINAL = {'COMPLETED', 'FAILED', 'CANCELLED'}
QUERY_BASE = '''SELECT j.job_id,j.scientific_key,j.spec,j.spec_sha256,j.mode,
    a.attempt_id,a.state AS ledger_state,a.receipt,t.id AS task_id,t.run_id,e.request_hash,
    observed.created_at AS last_observed,observed.event AS observed_state,
    latest.detail AS latest_detail,latest.created_at AS latest_event_at
    FROM assign_cloud_jobs j JOIN assign_cloud_attempts a USING(job_id)
    JOIN external_jobs e ON e.provider='CLOUD_BOLTZ' AND e.remote_id=j.job_id
      AND (j.spec ? 'execution_namespace' OR e.request_hash=j.scientific_key)
    JOIN tasks t ON t.id=e.task_id
    LEFT JOIN LATERAL (
      SELECT event,created_at FROM assign_cloud_events
      WHERE job_id=a.job_id AND attempt_id=a.attempt_id
        AND event=ANY(%s) AND detail='{}'::jsonb
      ORDER BY id DESC LIMIT 1
    ) observed ON true
    LEFT JOIN LATERAL (
      SELECT detail,created_at FROM assign_cloud_events
      WHERE job_id=a.job_id AND attempt_id=a.attempt_id
      ORDER BY id DESC LIMIT 1
    ) latest ON true
    WHERE j.mode='REGISTERED_PRODUCTION' AND a.receipt IS NOT NULL'''
QUERY = QUERY_BASE + ' ORDER BY observed.created_at DESC NULLS LAST,j.created_at DESC LIMIT 1'
RUN_QUERY = QUERY_BASE + ' AND t.run_id=%s AND t.kind=\'d2\' ORDER BY t.id,a.attempt_id'


def _empty(reason='NO_BOUND_PRODUCTION_RECEIPT'):
    return {'connection_status': 'UNKNOWN', 'external_compute_connected': False,
            'authorization_status': 'NOT_VERIFIED', 'state': 'NOT_OBSERVED',
            'ledger_state': None, 'job_id': None, 'attempt_id': None, 'run_id': None,
            'task_id': None, 'last_observed': None, 'age_seconds': None,
            'freshness': 'NOT_OBSERVED', 'freshness_limit_seconds': FRESH_SECONDS,
            'is_terminal': False, 'reason': reason, 'ssh_performed': False,
            'scientific_prediction_verified': False}


def _utc(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError('AWARE_OBSERVATION_TIME_REQUIRED')
    return value.astimezone(timezone.utc)


def observation(row, *, now=None):
    """Project only bound receipt identity/state; never expose full spec/receipt."""
    if not row:
        return _empty()
    try:
        spec, receipt = row['spec'], row['receipt']
        identity = {key: row[key] for key in ('job_id', 'attempt_id', 'scientific_key')}
        valid = (row['mode'] == 'REGISTERED_PRODUCTION' and digest(spec) == row['spec_sha256']
                 and execution_identity(spec) == identity
                 and row.get('request_hash', row['scientific_key']) == execution_key(spec)
                 and ('execution_namespace' not in spec or spec['execution_namespace']['id'] == str(row['run_id']))
                 and isinstance(receipt, dict) and all(receipt.get(k) == v for k, v in identity.items())
                 and receipt.get('submission_key') == submission_key(identity)
                 and receipt.get('host_id') == DEPLOYMENT.host_alias
                 and type(receipt.get('pid')) is int and receipt['pid'] > 0
                 and receipt.get('process_group') == receipt['pid']
                 and all(isinstance(receipt.get(k), str) and bool(receipt[k])
                         for k in ('process_start_time', 'host_boot_id', 'gpu_uuid'))
                 and receipt.get('state') in REMOTE_STATES
                 and row['observed_state'] == receipt['state'])
        if not valid:
            return _empty('PRODUCTION_RECEIPT_BINDING_NOT_VERIFIED')
        observed = _utc(row['last_observed'])
        age = ((_utc(now) if now is not None else datetime.now(timezone.utc)) - observed).total_seconds()
        # Production CloudBoltzAdapter writes detail={} only when persisting an
        # actual bound response. Local reservation/collection/error events have
        # other event names or nonempty details, and never refresh this time.
        detail = row.get('latest_detail') or {}
        unconfirmed = detail.get('reason') in {'SUBMISSION_UNCONFIRMED', 'QUERY_UNCONFIRMED',
                      'TERMINATION_NOT_CONFIRMED', 'RECOVERED_INTENT_REQUIRES_RECONCILIATION'}
        fresh = (0 <= age <= FRESH_SECONDS and not unconfirmed
                 and row['ledger_state'] == receipt['state']
                 and receipt['state'] != 'EXTERNAL_JOB_UNKNOWN')
        grant = spec.get('grant', {})
        authorized = grant.get('explicit_authorization') is True and grant.get('scientific_keys') == [row['scientific_key']]
        return {**_empty(), 'connection_status': 'RECENT_PRODUCTION_RECEIPT' if fresh else 'UNKNOWN',
                'external_compute_connected': fresh,
                'authorization_status': 'BOUND_EXECUTION_GRANT' if authorized else 'NOT_VERIFIED',
                'state': receipt['state'], 'ledger_state': row['ledger_state'],
                'job_id': row['job_id'], 'attempt_id': row['attempt_id'],
                'run_id': str(row['run_id']), 'task_id': str(row['task_id']),
                'last_observed': observed.isoformat(), 'age_seconds': int(age) if age >= 0 else None,
                'freshness': 'FRESH' if fresh else ('INVALID_TIME' if age < 0 else 'STALE_OR_UNCONFIRMED'),
                'is_terminal': receipt['state'] in TERMINAL,
                'reason': 'RECENT_BOUND_REMOTE_RESPONSE' if fresh else 'LAST_KNOWN_ONLY_CURRENT_CONNECTION_UNKNOWN'}
    except (KeyError, TypeError, ValueError, AttributeError, ScientificError):
        return _empty('PRODUCTION_RECEIPT_BINDING_NOT_VERIFIED')


def read_cloud_status(db):
    """One bounded main-ledger SELECT, no SSH, ledger update or runtime install."""
    try:
        with db.transaction() as conn:
            row = conn.execute(QUERY, (list(REMOTE_STATES),)).fetchone()
        return observation(row)
    except psycopg.Error:
        return _empty('CLOUD_OBSERVATION_DATABASE_UNAVAILABLE')


def read_run_cloud_status(conn, run_id, *, now=None):
    """Project this Run's exact bound attempts without changing task results."""
    rows = conn.execute(RUN_QUERY, (list(REMOTE_STATES), run_id)).fetchall()
    items = []
    for row in rows:
        if str(row['run_id']) != str(run_id):
            continue
        value = observation(row, now=now)
        items.append({**value, 'task_id': str(row['task_id']), 'run_id': str(run_id)})
    return {'scope': 'EXACT_RUN_BOUND_ATTEMPTS', 'items': items,
            'ssh_performed': False, 'scientific_prediction_verified': False}
