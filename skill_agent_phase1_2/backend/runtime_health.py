"""Small local health observations, separate from scientific qualification."""
from datetime import datetime, timezone
import json
import os
import threading
from pathlib import Path
from uuid import UUID
from .db import new_id, json_value
from ..runtime_windows import RUNTIME, atomic_json, process_identity, identity_matches


class RuntimeHeartbeat:
    def __init__(self, db, role, *, worker_id=None):
        if role not in {'worker', 'agent'}:
            raise ValueError('INVALID_HEARTBEAT_ROLE')
        if role == 'worker' and worker_id is None:
            raise ValueError('REGISTERED_WORKER_ID_REQUIRED')
        self.db, self.role = db, role
        self.worker_id = worker_id or new_id()
        self.register = worker_id is None
        self.stop_event = threading.Event()
        self.thread = None

    def pulse(self):
        instance, boot = os.environ.get('ASSIGN_INSTANCE_ID'), os.environ.get('ASSIGN_BOOT_ID')
        if not instance or not boot or os.environ.get('ASSIGN_PROCESS_ROLE') != self.role:
            raise ValueError('HEARTBEAT_MANAGED_IDENTITY_REQUIRED')
        owner = process_identity(os.getpid())
        if not owner:
            raise RuntimeError('HEARTBEAT_OWNER_IDENTITY_UNAVAILABLE')
        with self.db.transaction() as conn:
            if self.register:
                conn.execute("INSERT INTO workers(id,kind,status,capabilities) VALUES(%s,'AGENT_RUNTIME','IDLE',%s)",
                             (self.worker_id, json_value(['INDEPENDENT_PLANNER'])))
            conn.execute("UPDATE workers SET heartbeat_at=now() WHERE id=%s AND status<>'STOPPED'", (self.worker_id,))
        # Registration becomes durable only after transaction exit succeeds.
        self.register = False
        atomic_json(RUNTIME / 'heartbeats' / (self.role + '.json'), {
            'schema_version': 'assign.runtime_heartbeat.v1',
            'instance_id': instance,
            'boot_id': boot, 'worker_id': str(self.worker_id),
            'role': self.role, 'owner': owner,
            'updated_utc': datetime.now(timezone.utc).isoformat()})

    def start(self):
        if self.thread is not None:
            return self
        self.pulse()
        def loop():
            while not self.stop_event.wait(15):
                try:
                    self.pulse()
                except Exception as error:
                    print(json.dumps({'event': 'RUNTIME_HEARTBEAT_FAILED', 'role': self.role,
                                      'error_class': type(error).__name__}), flush=True)
        self.thread = threading.Thread(target=loop, name='assign-' + self.role + '-heartbeat', daemon=True)
        self.thread.start()
        return self

    def stop(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=6)
        with self.db.transaction() as conn:
            conn.execute("UPDATE workers SET status='STOPPED',heartbeat_at=now() WHERE id=%s", (self.worker_id,))


def observed_heartbeat(conn, role, instance_id, *, root=None, boot_id=None):
    if role not in {'worker', 'agent'}:
        return {'status': 'UNKNOWN', 'reason_code': 'HEARTBEAT_ROLE_INVALID'}
    root = Path(root) if root else RUNTIME
    boot_id = boot_id or os.environ.get('ASSIGN_BOOT_ID')
    try:
        path = root / 'heartbeats' / (role + '.json')
        if path.is_symlink() or path.stat().st_size > 65536:
            raise ValueError('INVALID_HEARTBEAT_FILE')
        record = json.loads(path.read_text(encoding='utf-8'))
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(record['updated_utc'])).total_seconds()
        if (record.get('schema_version') != 'assign.runtime_heartbeat.v1'
            or record.get('role') != role or not instance_id or record.get('instance_id') != instance_id
            or not boot_id or record.get('boot_id') != boot_id or not -5 <= age <= 45
            or not identity_matches(record.get('owner'))):
            return {'status': 'UNKNOWN', 'reason_code': 'HEARTBEAT_IDENTITY_OR_FRESHNESS_FAILED'}
        UUID(record['worker_id'])
        kind = 'LOCAL_CPU' if role == 'worker' else 'AGENT_RUNTIME'
        row = conn.execute("SELECT status,heartbeat_at>now()-interval '45 seconds' AS fresh FROM workers WHERE id=%s AND kind=%s",
                           (record['worker_id'], kind)).fetchone()
        if row and row['fresh'] and row['status'] in {'IDLE', 'BUSY'}:
            return {'status': 'READY', 'reason_code': 'LIVE_PROCESS_AND_DATABASE_HEARTBEAT'}
        return {'status': 'UNKNOWN', 'reason_code': 'DATABASE_HEARTBEAT_NOT_READY'}
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError):
        return {'status': 'UNKNOWN', 'reason_code': 'HEARTBEAT_UNAVAILABLE'}


def api_readiness(db):
    with db.transaction() as conn:
        recovery = conn.execute('SELECT pg_is_in_recovery() AS recovering').fetchone()['recovering']
        migrations = [row['version_num'] for row in conn.execute('SELECT version_num FROM alembic_version').fetchall()]
        connections = conn.execute("SELECT count(*) AS count FROM pg_stat_activity WHERE datname=current_database()").fetchone()['count']
    from .runtime_recovery import gate_status
    return {'status': 'RECOVERING' if recovery else 'READY' if migrations else 'MIGRATION_REQUIRED', 'database': 'RECOVERING' if recovery else 'READY',
            'migration': migrations, 'database_connections': connections,
            'instance_id': os.environ.get('ASSIGN_INSTANCE_ID'), 'recovery_gate': gate_status(),
            'scientific_pass_inferred': False, 'paid_execution_inferred': False}
