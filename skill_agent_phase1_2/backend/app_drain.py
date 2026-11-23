"""Transaction-scoped application drain gate; no persistent stale drain flag.

New API mutations, worker claims and agent decision cycles take a shared lock.
The lifecycle controller takes the exclusive lock before observing idle state,
then retains it through application process termination. PostgreSQL releases
locks on connection loss; no code edits or service registry flags are treated
as proof that an already-running process supports this protocol.
"""
from psycopg import sql

KEY = "hashtextextended('ASSIGN_APP_DRAIN_V1:' || current_schema(), 0)"


class ApplicationDraining(RuntimeError):
    pass


def _allowed(row):
    return bool(row['allowed'] if isinstance(row, dict) else row[0])


def try_shared(conn):
    return _allowed(conn.execute('SELECT pg_try_advisory_xact_lock_shared(' + KEY + ') AS allowed').fetchone())


def require_shared(conn):
    if not try_shared(conn):
        raise ApplicationDraining('APPLICATION_DRAINING_RETRY_LATER')


def begin_drain(conn):
    """Fence new and legacy writers without relying on loaded process versions.

    The table fence is essential on the first upgrade: old processes do not take
    the advisory lock. SHARE prevents their row writes/claims/model intents, but
    permits the lifecycle's read-only idle checks. NOWAIT refuses in-flight
    writers rather than waiting under a partial fence. The caller must keep this
    transaction open through process stop, or roll it back before resuming.
    """
    if not _allowed(conn.execute('SELECT pg_try_advisory_xact_lock(' + KEY + ') AS allowed').fetchone()):
        raise ApplicationDraining('ACTIVE_APPLICATION_OPERATION_APP_RELOAD_REFUSED')
    tables = conn.execute("SELECT schemaname,tablename FROM pg_tables WHERE schemaname=current_schema() ORDER BY tablename").fetchall()
    names = [(r['schemaname'], r['tablename']) if isinstance(r, dict) else (r[0], r[1]) for r in tables]
    required = {'tasks', 'runs', 'workers', 'assign_agent_checkpoints', 'assign_agent_calls', 'idempotency_keys'}
    if not required <= {name for _, name in names}:
        raise ApplicationDraining('DRAIN_SCHEMA_INCOMPLETE_APP_RELOAD_REFUSED')
    from psycopg.errors import LockNotAvailable
    try:
        conn.execute(sql.SQL('LOCK TABLE {} IN SHARE MODE NOWAIT').format(
            sql.SQL(', ').join(sql.Identifier(schema, name) for schema, name in names)))
    except LockNotAvailable:
        raise ApplicationDraining('INFLIGHT_LEGACY_WRITER_APP_RELOAD_REFUSED') from None
    return {'protocol': 'ASSIGN_APP_DRAIN_V1', 'legacy_writer_fence': 'SCHEMA_TABLE_SHARE_LOCKS',
            'locked_table_count': len(names)}


def active_work(conn):
    def count(query):
        row = conn.execute(query).fetchone()
        return int(row['count'] if isinstance(row, dict) else row[0])
    return {
        'tasks': count("SELECT count(*) FROM tasks WHERE status IN ('RUNNING','QUEUED','WAITING_EXTERNAL')"),
        # Match agent_worker._process_once's actual research join and pollable
        # states, plus MODEL_INTENT which can represent an in-flight provider.
        # Old unregistered contract fixtures cannot be polled by this service.
        'decisions': count("SELECT count(*) FROM assign_agent_checkpoints a JOIN researches r ON r.id::text=a.research_id WHERE a.state IN ('READY','MODEL_INTENT','MODEL_COMPLETED','TOOL_INTENT','PAUSED_TOOL_UNKNOWN')"),
        'unresolved_calls': count("SELECT count(*) FROM assign_agent_calls c JOIN researches r ON r.id::text=c.research_id WHERE c.status IN ('INTENT','UNKNOWN')"),
        'excluded_unregistered_contract_checkpoints': count("SELECT count(*) FROM assign_agent_checkpoints a LEFT JOIN researches r ON r.id::text=a.research_id WHERE r.id IS NULL AND a.state IN ('READY','MODEL_INTENT','MODEL_COMPLETED','TOOL_INTENT','PAUSED_TOOL_UNKNOWN')"),
        'excluded_unregistered_contract_calls': count("SELECT count(*) FROM assign_agent_calls c LEFT JOIN researches r ON r.id::text=c.research_id WHERE r.id IS NULL AND c.status IN ('INTENT','UNKNOWN')"),
    }
