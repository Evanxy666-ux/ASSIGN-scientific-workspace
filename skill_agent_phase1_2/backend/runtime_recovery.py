"""Operational recovery gate. It can withhold execution, never grant approval.

Legacy unsupervised CLI/test callers retain their existing contracts. Managed
production processes must bind the current supervisor instance and boot.
"""
from datetime import datetime, timezone
from contextlib import contextmanager
import json
import os
from pathlib import Path
from ..runtime_windows import RUNTIME, identity_matches, file_lease


class RuntimeRecovering(RuntimeError):
    pass


def managed_runtime(environ=None):
    env = os.environ if environ is None else environ
    return any(env.get(key) for key in ('ASSIGN_INSTANCE_ID', 'ASSIGN_BOOT_ID', 'ASSIGN_PROCESS_ROLE'))


@contextmanager
def runtime_role_lease(role):
    """One managed poller per role, acquired before any bootstrap or DB write."""
    if role not in {'worker', 'agent'}:
        raise ValueError('INVALID_RUNTIME_ROLE_LEASE')
    if not managed_runtime():
        yield
        return
    if (not os.environ.get('ASSIGN_INSTANCE_ID') or not os.environ.get('ASSIGN_BOOT_ID')
            or os.environ.get('ASSIGN_PROCESS_ROLE') != role):
        raise RuntimeRecovering('RUNTIME_ROLE_IDENTITY_REQUIRED')
    with file_lease(RUNTIME / 'locks' / ('service-' + role + '.lock'), timeout=0):
        yield


def gate_status(*, root=None, environ=None, verify_owner=True):
    env = os.environ if environ is None else environ
    if not managed_runtime(env):
        return {'allowed': True, 'reason': 'LEGACY_CALLER_EXISTING_AUTHORITY_ONLY'}
    instance = env.get('ASSIGN_INSTANCE_ID')
    if not instance or not env.get('ASSIGN_BOOT_ID') or env.get('ASSIGN_PROCESS_ROLE') not in {'api', 'worker', 'agent', 'supervisor', 'maintenance'}:
        return {'allowed': False, 'reason': 'RUNTIME_INSTANCE_BOOT_AND_ROLE_REQUIRED'}
    root = Path(root) if root else RUNTIME
    try:
        path = root / 'recovery-gate.json'
        if path.is_symlink() or path.stat().st_size > 65536:
            raise ValueError('INVALID_RECOVERY_FILE')
        value = json.loads(path.read_text(encoding='utf-8'))
        stamp = datetime.fromisoformat(value['updated_utc'].replace('Z', '+00:00'))
        age = (datetime.now(timezone.utc) - stamp).total_seconds()
        if (value.get('schema_version') != 'assign.runtime_recovery.v1'
            or value.get('instance_id') != instance or value.get('boot_id') != env.get('ASSIGN_BOOT_ID')
            or not -5 <= age <= 45):
            return {'allowed': False, 'reason': 'RUNTIME_RECOVERY_IDENTITY_OR_FRESHNESS_FAILED'}
        if verify_owner and not identity_matches(value.get('owner')):
            return {'allowed': False, 'reason': 'SUPERVISOR_OWNER_NOT_VERIFIED'}
        maintenance = root / 'runtime-maintenance.json'
        if maintenance.exists():
            if maintenance.is_symlink() or maintenance.stat().st_size > 65536:
                raise ValueError('INVALID_MAINTENANCE_FILE')
            record = json.loads(maintenance.read_text(encoding='utf-8'))
            if record.get('active') is not False:
                return {'allowed': False, 'reason': 'RUNTIME_MAINTENANCE_ACTIVE'}
        return {'allowed': value.get('state') == 'OPEN',
                'reason': 'EXISTING_APPROVALS_STILL_REQUIRED' if value.get('state') == 'OPEN' else 'RUNTIME_RECOVERY_IN_PROGRESS'}
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
        return {'allowed': False, 'reason': 'RUNTIME_RECOVERY_RECORD_UNAVAILABLE'}


def require_ready():
    status = gate_status()
    if not status['allowed']:
        raise RuntimeRecovering(status['reason'])


def inspect_recovery(db):
    """Read persisted responsibility. Never reset a lease, call or reservation."""
    with db.transaction() as conn:
        tasks = conn.execute('SELECT status,count(*) AS count FROM tasks GROUP BY status').fetchall()
        calls = conn.execute('SELECT status,count(*) AS count FROM provider_budget_calls GROUP BY status').fetchall()
        external = conn.execute('SELECT status,count(*) AS count FROM external_jobs GROUP BY status').fetchall()
        reuse = conn.execute('SELECT count(*) AS count FROM research_root_slot_evidence_reuse').fetchone()
    return {'schema_version': 'assign.runtime_recovery_inspection.v1',
            'updated_utc': datetime.now(timezone.utc).isoformat(),
            'tasks': tasks, 'provider_calls': calls, 'external_jobs': external,
            'reused_slots': reuse['count'], 'records_reset': 0,
            'new_external_requests': 0, 'policy': 'RECONCILE_STABLE_INTENT_BEFORE_EXECUTION'}
