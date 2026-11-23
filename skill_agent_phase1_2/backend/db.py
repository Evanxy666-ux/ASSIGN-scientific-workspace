"""Short PostgreSQL transactions. No SQLite or in-memory queue fallback."""
from contextlib import contextmanager
from contextvars import ContextVar
import json
import os
from threading import BoundedSemaphore
import uuid
import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from ..runtime_windows import connection_permit, LockBusy


# Shared across all Database instances in this process, including short-lived
# agent helpers. This bounds occupancy; it is not a cross-process connection pool.
_CONNECTION_SLOTS = BoundedSemaphore(8)
_CONNECTION_WAIT_SECONDS = 5.0
_TRANSACTION_DEPTH = ContextVar('assign_database_transaction_depth', default=0)


class DatabaseBusy(psycopg.OperationalError):
    """Local capacity exhausted before any connection or SQL was attempted."""


@contextmanager
def bounded_connection(dsn, *, connect_timeout=5, row_factory=None, role=None, nested=None):
    """One role-wide kernel permit per physical connection, including ledgers."""
    depth = _TRANSACTION_DEPTH.get()
    wait = 0 if (depth if nested is None else nested) else _CONNECTION_WAIT_SECONDS
    try:
        with connection_permit(role=role, timeout=wait):
            token = _TRANSACTION_DEPTH.set(depth + 1)
            try:
                kwargs = {'connect_timeout': connect_timeout,
                          'application_name': 'ASSIGN_' + (role or os.environ.get('ASSIGN_PROCESS_ROLE', 'maintenance'))}
                if row_factory is not None:
                    kwargs['row_factory'] = row_factory
                with psycopg.connect(dsn, **kwargs) as connection:
                    yield connection
            finally:
                _TRANSACTION_DEPTH.reset(token)
    except LockBusy:
        raise DatabaseBusy('LOCAL_DATABASE_BUSY_RETRY_LATER') from None


def new_id():
    return str(uuid.uuid4())


def json_value(value):
    return Jsonb(value)


class Database:
    def __init__(self, settings):
        self.settings = settings

    @contextmanager
    def transaction(self):
        depth = _TRANSACTION_DEPTH.get()
        slots = _CONNECTION_SLOTS
        # Retain independent nested transactions. Never wait for capacity while
        # holding a slot that a nested call (possibly in a copied context) needs.
        acquired = slots.acquire(blocking=False) if depth else slots.acquire(timeout=_CONNECTION_WAIT_SECONDS)
        if not acquired:
            raise DatabaseBusy('LOCAL_DATABASE_BUSY_RETRY_LATER')
        token = None
        try:
            token = None
            with bounded_connection(self.settings.dsn, row_factory=dict_row, connect_timeout=5, nested=depth) as conn:
                with conn.transaction():
                    yield conn
        finally:
            try:
                if token is not None:
                    _TRANSACTION_DEPTH.reset(token)
            finally:
                slots.release()


def event(conn, run_id, kind, payload=None):
    # Serialize a run's event sequence under the same row lock as its mutation.
    conn.execute('SELECT id FROM runs WHERE id=%s FOR UPDATE', (run_id,))
    return conn.execute('INSERT INTO events(run_id,kind,payload) VALUES(%s,%s,%s) RETURNING *',
                        (run_id, kind, Jsonb(payload or {}))).fetchone()


def serializable(value):
    return json.loads(json.dumps(value, default=str, ensure_ascii=False))
