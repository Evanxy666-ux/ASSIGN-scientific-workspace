"""Main PostgreSQL cloud ledger. Unknown submissions are never replayed."""
from copy import deepcopy
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from pathlib import Path
import threading
from .contracts import ScientificError, canonical_json, digest
from .cloud_identity import execution_identity, validate_execution_namespace
from .pilot_budget import COST_CAPPED, INSTANCE_TIME_ACCEPTED_V1, instance_time_issues

BOUNDED_RECONCILIATION_V1 = 'bounded_reconciliation_v1'
BOUNDED_LEGACY_RECONCILIATION_V1 = 'bounded_legacy_reconciliation_v1'
RECONCILIATION_POLICIES = frozenset({BOUNDED_RECONCILIATION_V1, BOUNDED_LEGACY_RECONCILIATION_V1})
RECONCILIATION_FIELDS = ('reconciliation_policy_version', 'reconciliation_started_at',
                         'reconciliation_deadline_at', 'last_reconcile_at',
                         'reconciliation_queries', 'reconciliation_failures')
_UNCONFIRMED = frozenset({'SUBMIT_INTENT', 'EXTERNAL_JOB_UNKNOWN'})
_CONFIRMED = frozenset({'SUBMITTED', 'RUNNING', 'COMPLETED', 'FAILED', 'CANCELLED'})

_ALLOWED = {
    "SUBMIT_INTENT": {"SUBMITTED", "EXTERNAL_JOB_UNKNOWN"},
    "SUBMITTED": {"SUBMITTED", "RUNNING", "COMPLETED", "FAILED", "EXTERNAL_JOB_UNKNOWN", "CANCEL_REQUESTED"},
    "RUNNING": {"RUNNING", "COMPLETED", "FAILED", "EXTERNAL_JOB_UNKNOWN", "CANCEL_REQUESTED"},
    "EXTERNAL_JOB_UNKNOWN": {"EXTERNAL_JOB_UNKNOWN", "SUBMITTED", "RUNNING", "COMPLETED", "FAILED", "CANCEL_REQUESTED"},
    "CANCEL_REQUESTED": {"CANCEL_REQUESTED", "CANCELLED", "COMPLETED", "FAILED"},
    "COMPLETED": {"COMPLETED"}, "FAILED": {"FAILED"}, "CANCELLED": {"CANCELLED"},
}


def _now():
    return datetime.now(timezone.utc).isoformat()


def _decode(value):
    return json.loads(value) if isinstance(value, str) else value


def _moment(value=None):
    value = _now() if value is None else value
    result = datetime.fromisoformat(value.replace('Z', '+00:00')) if isinstance(value, str) else value
    if not isinstance(result, datetime) or result.tzinfo is None:
        raise ScientificError('INPUT_SCHEMA_ERROR', 'Reconciliation requires a timezone-aware timestamp')
    return result.astimezone(timezone.utc)


def _next_reconciliation(record):
    count = record['reconciliation_queries']
    legacy = record['reconciliation_policy_version'] == BOUNDED_LEGACY_RECONCILIATION_V1
    if count == 0:
        return _moment(record['reconciliation_started_at']) + timedelta(seconds=0 if legacy else 30)
    delays = (30, 120, 300, 900) if legacy else (120, 300, 900)
    return _moment(record['last_reconcile_at']) + timedelta(seconds=delays[min(count - 1, len(delays) - 1)])


def _new_reconciliation(record, policy_version, now=None):
    if policy_version not in RECONCILIATION_POLICIES:
        raise ScientificError('INPUT_SCHEMA_ERROR', 'Reconciliation policy is not registered')
    started = _moment(now)
    seconds = 0
    if policy_version == BOUNDED_RECONCILIATION_V1:
        started = _moment(record['created_at'])
        seconds = Decimal(str(record['spec']['budget']['estimated_seconds']))
        if not seconds.is_finite() or seconds <= 0:
            raise ScientificError('INPUT_SCHEMA_ERROR', 'Reconciliation requires a bounded execution deadline')
    return dict(reconciliation_policy_version=policy_version, reconciliation_started_at=started.isoformat(),
                reconciliation_deadline_at=(started + timedelta(seconds=float(seconds) + 3600)).isoformat(),
                last_reconcile_at=None, reconciliation_queries=0, reconciliation_failures=0)


def _bounded_query_due(record, now=None):
    current = _moment(now)
    return current < _moment(record['reconciliation_deadline_at']) and current >= _next_reconciliation(record)


def _first_unknown_at(record, state):
    if (state == 'EXTERNAL_JOB_UNKNOWN' and record['state'] != state
            and record.get('reconciliation_policy_version') == BOUNDED_RECONCILIATION_V1
            and record['reconciliation_queries'] == 0):
        # A slow initial send or later connection loss starts the first backoff.
        # The execution-derived outer deadline is never extended.
        return min(_moment(), _moment(record['reconciliation_deadline_at'])).isoformat()
    return None


def _public_record(record):
    value = deepcopy(record)
    value["resubmission_allowed"] = False
    value["requires_human_reconciliation"] = value["state"] == "EXTERNAL_JOB_UNKNOWN" and value["queries"] >= 3
    if value.get('reconciliation_policy_version') in RECONCILIATION_POLICIES:
        unresolved = value['state'] in _UNCONFIRMED
        expired = _moment() >= _moment(value['reconciliation_deadline_at'])
        value['reconciliation_status'] = ('RECONCILIATION_REQUIRED' if expired else 'ACTIVE') if unresolved else 'RESOLVED'
        value['requires_human_reconciliation'] = unresolved and expired
        value['next_reconcile_at'] = (min(_next_reconciliation(value), _moment(value['reconciliation_deadline_at'])).isoformat()
                                      if unresolved and not expired else None)
    return value


def _intent(spec, preflight):
    raise RuntimeError("Instance-bound validation omitted from this source snapshot")


def _transition(previous, state):
    if state not in _ALLOWED.get(previous, set()):
        raise ScientificError("EXTERNAL_JOB_UNKNOWN", "Invalid job transition", previous=previous, requested=state)


class RemoteJobLedger:
    """Fresh psycopg-compatible tuple-row connections to the platform's main DB.

    Construction never connects or discovers credentials. Schema installation is
    explicit. NUMERIC budgets remain reserved for unknown and cancelled attempts.
    """
    kind = "POSTGRESQL"

    def __init__(self, connection_factory):
        if not callable(connection_factory):
            raise TypeError("A platform PostgreSQL connection_factory is required")
        self.connection_factory = connection_factory

    @contextmanager
    def _connect(self):
        with self.connection_factory() as connection:
            # Explicit transaction also protects callers using autocommit=True.
            with connection.transaction():
                yield connection

    def install_schema(self):
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(Path(__file__).with_name("remote_job_schema.sql").read_text(encoding="utf-8"))

    @staticmethod
    def _get(cursor, job_id, attempt_id="attempt_0001"):
        cursor.execute("""SELECT j.job_id,j.scientific_key,j.spec,j.spec_sha256,j.mode,j.created_at,
            a.attempt_id,a.state,a.receipt,a.queries,a.updated_at,to_jsonb(a) FROM assign_cloud_jobs j
            JOIN assign_cloud_attempts a USING(job_id) WHERE j.job_id=%s AND a.attempt_id=%s""", (job_id, attempt_id))
        row = cursor.fetchone()
        if row is None:
            raise ScientificError("EXTERNAL_JOB_UNKNOWN", "Job/attempt not present in PostgreSQL ledger")
        spec = _decode(row[2])
        if digest(spec) != row[3]:
            raise ScientificError("INPUT_SCHEMA_ERROR", "Persisted job specification hash drift")
        # JSON projection keeps legacy reads compatible before the optional migration.
        optional = _decode(row[11])
        for key in ('reconciliation_started_at', 'reconciliation_deadline_at', 'last_reconcile_at'):
            if optional.get(key) is not None:
                optional[key] = _moment(optional[key]).isoformat()
        return _public_record({"job_id": row[0], "scientific_key": row[1], "spec": spec, "mode": row[4], "created_at": row[5].isoformat(),
                               "attempt_id": row[6], "state": row[7], "receipt": _decode(row[8]), "queries": row[9], "updated_at": row[10].isoformat(),
                               **{key: optional[key] for key in RECONCILIATION_FIELDS if key in optional}})

    def find(self, scientific_key):
        """Legacy lookup only; never select a namespaced job by scientific input."""
        return self._find_job('d2-' + scientific_key)

    def find_execution(self, spec):
        return self._find_job(execution_identity(spec)['job_id'])

    def _find_job(self, job_id):
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT job_id FROM assign_cloud_jobs WHERE job_id=%s", (job_id,))
                row = cursor.fetchone()
                return self._get(cursor, row[0]) if row else None

    def get(self, job_id, attempt_id="attempt_0001"):
        with self._connect() as connection:
            with connection.cursor() as cursor:
                return self._get(cursor, job_id, attempt_id)

    def create_intent(self, spec, preflight):
        key, job_id, attempt_id, limits, numbers = _intent(spec, preflight)
        max_cost, max_seconds, cost, seconds = numbers
        with self._connect() as connection:
            with connection.cursor() as cursor:
                # Stable transaction advisory lock serializes duplicate keys.
                lock_id = int(digest({"cloud_job_id": job_id})[:16], 16)
                if lock_id >= 2**63:
                    lock_id -= 2**64
                cursor.execute("SELECT pg_advisory_xact_lock(%s)", (lock_id,))
                cursor.execute("SELECT job_id FROM assign_cloud_jobs WHERE job_id=%s", (job_id,))
                found = cursor.fetchone()
                if found:
                    return self._get(cursor, found[0]), False
                cost_mode = limits.get("cost_mode", COST_CAPPED)
                cursor.execute("""INSERT INTO assign_cloud_grants(grant_id,limits_sha256,max_jobs,max_cost,max_seconds,cost_mode,reserved_cost)
                    VALUES(%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""", (limits["grant_id"], digest(limits), limits["max_jobs"], max_cost, max_seconds, cost_mode, None if cost is None else Decimal(0)))
                cursor.execute("SELECT limits_sha256,reserved_jobs,reserved_cost,reserved_seconds FROM assign_cloud_grants WHERE grant_id=%s FOR UPDATE", (limits["grant_id"],))
                used = cursor.fetchone()
                if used[0] != digest(limits):
                    raise ScientificError("INPUT_SCHEMA_ERROR", "Grant limits changed under an existing grant ID")
                if used[1]+1 > limits["max_jobs"] or (cost is not None and used[2]+cost > max_cost) or used[3]+seconds > max_seconds:
                    raise ScientificError("INPUT_SCHEMA_ERROR", "Persistent execution grant budget exhausted")
                cursor.execute("UPDATE assign_cloud_grants SET reserved_jobs=reserved_jobs+1,reserved_cost=reserved_cost+%s,reserved_seconds=reserved_seconds+%s WHERE grant_id=%s", (cost, seconds, limits["grant_id"]))
                cursor.execute("INSERT INTO assign_cloud_jobs(job_id,scientific_key,spec,spec_sha256,mode) VALUES(%s,%s,%s::jsonb,%s,%s)", (job_id, key, canonical_json(spec), digest(spec), preflight["mode"]))
                cursor.execute("""INSERT INTO assign_cloud_attempts(job_id,attempt_id,state,grant_id,reserved_cost,reserved_seconds,cost_mode)
                    VALUES(%s,%s,'SUBMIT_INTENT',%s,%s,%s,%s)""", (job_id, attempt_id, limits["grant_id"], cost, seconds, cost_mode))
                cursor.execute("INSERT INTO assign_cloud_events(job_id,attempt_id,event,detail) VALUES(%s,%s,'PREFLIGHT_AND_INTENT',%s::jsonb)", (job_id, attempt_id, canonical_json(preflight)))
                record = self._get(cursor, job_id, attempt_id)
        return record, True

    def enable_reconciliation(self, job_id, attempt_id, *, policy_version, now=None):
        """Explicit, once-only policy activation; never reopens an expired cycle."""
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute('SELECT to_jsonb(a) FROM assign_cloud_attempts a WHERE job_id=%s AND attempt_id=%s FOR UPDATE', (job_id, attempt_id))
                row = cursor.fetchone()
                if row is None:
                    raise ScientificError('EXTERNAL_JOB_UNKNOWN', 'Unknown reconciliation target')
                columns = _decode(row[0])
                if not all(key in columns for key in RECONCILIATION_FIELDS):
                    raise ScientificError('INPUT_SCHEMA_ERROR', 'RECONCILIATION_MIGRATION_REQUIRED')
                record = self._get(cursor, job_id, attempt_id)
                if record.get('reconciliation_policy_version') is not None:
                    return record
                if record['state'] not in _UNCONFIRMED:
                    raise ScientificError('INPUT_SCHEMA_ERROR', 'Reconciliation activation requires an unconfirmed attempt')
                fields = _new_reconciliation(record, policy_version, now)
                cursor.execute('''UPDATE assign_cloud_attempts SET reconciliation_policy_version=%s,
                    reconciliation_started_at=%s,reconciliation_deadline_at=%s,last_reconcile_at=NULL,
                    reconciliation_queries=0,reconciliation_failures=0 WHERE job_id=%s AND attempt_id=%s''',
                    (fields['reconciliation_policy_version'], fields['reconciliation_started_at'], fields['reconciliation_deadline_at'], job_id, attempt_id))
                cursor.execute("INSERT INTO assign_cloud_events(job_id,attempt_id,event,detail) VALUES(%s,%s,'RECONCILIATION_POLICY_ENABLED',%s::jsonb)",
                               (job_id, attempt_id, canonical_json(fields)))
                return self._get(cursor, job_id, attempt_id)

    def record(self, job_id, attempt_id, state, *, receipt=None, detail=None, reconciliation_failed=False):
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT state,to_jsonb(a) FROM assign_cloud_attempts a WHERE job_id=%s AND attempt_id=%s FOR UPDATE", (job_id, attempt_id))
                old = cursor.fetchone()
                _transition(old[0] if old else None, state)
                previous = _decode(old[1])
                first_unknown = _first_unknown_at(previous, state)
                cursor.execute("UPDATE assign_cloud_attempts SET state=%s,receipt=COALESCE(%s::jsonb,receipt),updated_at=now() WHERE job_id=%s AND attempt_id=%s", (state, canonical_json(receipt) if receipt is not None else None, job_id, attempt_id))
                if first_unknown is not None:
                    cursor.execute('UPDATE assign_cloud_attempts SET reconciliation_started_at=%s WHERE job_id=%s AND attempt_id=%s', (first_unknown, job_id, attempt_id))
                    detail = {**(detail or {}), 'reconciliation_started_at': first_unknown}
                if previous.get('reconciliation_policy_version') in RECONCILIATION_POLICIES:
                    if state in _CONFIRMED or reconciliation_failed:
                        failures = 0 if state in _CONFIRMED else previous['reconciliation_failures'] + 1
                        cursor.execute('UPDATE assign_cloud_attempts SET reconciliation_failures=%s WHERE job_id=%s AND attempt_id=%s', (failures, job_id, attempt_id))
                cursor.execute("INSERT INTO assign_cloud_events(job_id,attempt_id,event,detail) VALUES(%s,%s,%s,%s::jsonb)", (job_id, attempt_id, state, canonical_json(detail or {})))
                record = self._get(cursor, job_id, attempt_id)
        return record

    def reserve_query(self, job_id, attempt_id, *, now=None):
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT state,queries,to_jsonb(a) FROM assign_cloud_attempts a WHERE job_id=%s AND attempt_id=%s FOR UPDATE", (job_id, attempt_id))
                row = cursor.fetchone()
                if row is None:
                    raise ScientificError("EXTERNAL_JOB_UNKNOWN", "Unknown query target")
                if row[0] in {"EXTERNAL_JOB_UNKNOWN", "SUBMIT_INTENT"}:
                    record = _decode(row[2])
                    if record.get('reconciliation_policy_version') in RECONCILIATION_POLICIES:
                        current = _moment(now)
                        if not _bounded_query_due(record, current):
                            return False
                        cursor.execute('''UPDATE assign_cloud_attempts SET queries=queries+1,
                            reconciliation_queries=reconciliation_queries+1,last_reconcile_at=%s,updated_at=now()
                            WHERE job_id=%s AND attempt_id=%s''', (current, job_id, attempt_id))
                        cursor.execute("INSERT INTO assign_cloud_events(job_id,attempt_id,event,detail) VALUES(%s,%s,'RECONCILIATION_QUERY_RESERVED',%s::jsonb)",
                                       (job_id, attempt_id, canonical_json({'policy_version': record['reconciliation_policy_version'],
                                        'reconciliation_queries': record['reconciliation_queries'] + 1, 'queried_at': current.isoformat()})))
                        return True
                    if row[1] >= 3:
                        return False
                    cursor.execute("UPDATE assign_cloud_attempts SET queries=queries+1,updated_at=now() WHERE job_id=%s AND attempt_id=%s", (job_id, attempt_id))
                    cursor.execute("INSERT INTO assign_cloud_events(job_id,attempt_id,event,detail) VALUES(%s,%s,'RECONCILIATION_QUERY_RESERVED','{}'::jsonb)", (job_id, attempt_id))
        return True

    def events(self, job_id):
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT id,job_id,attempt_id,event,detail,created_at FROM assign_cloud_events WHERE job_id=%s ORDER BY id", (job_id,))
                return [{"id": r[0], "job_id": r[1], "attempt_id": r[2], "event": r[3], "detail": _decode(r[4]), "created_at": r[5].isoformat()} for r in cursor.fetchall()]


class MemoryRemoteJobLedger:
    """Explicit TEST_DOUBLE: shared object lifetime only, no persistence claim."""
    kind = "TEST_DOUBLE"

    def __init__(self):
        self._records, self._events, self._grants = {}, [], {}
        self._lock = threading.RLock()

    def find(self, scientific_key):
        """Legacy lookup only, matching the durable ledger."""
        return self._find_job('d2-' + scientific_key)

    def find_execution(self, spec):
        return self._find_job(execution_identity(spec)['job_id'])

    def _find_job(self, job_id):
        with self._lock:
            record = self._records.get(job_id)
            return _public_record(record) if record else None

    def get(self, job_id, attempt_id="attempt_0001"):
        with self._lock:
            record = self._records.get(job_id)
            if not record or record["attempt_id"] != attempt_id:
                raise ScientificError("EXTERNAL_JOB_UNKNOWN", "Job/attempt not present in TEST_DOUBLE ledger")
            return _public_record(record)

    def _event(self, job_id, attempt_id, event, detail):
        self._events.append({"id": len(self._events)+1, "job_id": job_id, "attempt_id": attempt_id, "event": event, "detail": deepcopy(detail), "created_at": _now()})

    def create_intent(self, spec, preflight):
        key, job_id, attempt_id, limits, numbers = _intent(spec, preflight)
        if preflight["mode"] != "TEST_DOUBLE":
            raise ScientificError("INPUT_SCHEMA_ERROR", "Memory ledger is restricted to TEST_DOUBLE mode")
        max_cost, max_seconds, cost, seconds = numbers
        with self._lock:
            old = self._find_job(job_id)
            if old:
                return old, False
            used = self._grants.get(limits["grant_id"], (digest(limits), 0, None if cost is None else Decimal(0), Decimal(0)))
            if used[0] != digest(limits):
                raise ScientificError("INPUT_SCHEMA_ERROR", "Grant limits changed under an existing grant ID")
            if used[1]+1 > limits["max_jobs"] or (cost is not None and used[2]+cost > max_cost) or used[3]+seconds > max_seconds:
                raise ScientificError("INPUT_SCHEMA_ERROR", "Persistent execution grant budget exhausted")
            self._grants[limits["grant_id"]] = (used[0], used[1]+1, None if cost is None else used[2]+cost, used[3]+seconds)
            self._records[job_id] = {"job_id": job_id, "attempt_id": attempt_id, "scientific_key": key, "spec": deepcopy(spec), "mode": preflight["mode"],
                                     "created_at": _now(), "updated_at": _now(), "state": "SUBMIT_INTENT", "receipt": None, "queries": 0}
            self._event(job_id, attempt_id, "PREFLIGHT_AND_INTENT", preflight)
            return self.get(job_id), True

    def enable_reconciliation(self, job_id, attempt_id, *, policy_version, now=None):
        with self._lock:
            record = self.get(job_id, attempt_id)
            if record.get('reconciliation_policy_version') is not None:
                return record
            if record['state'] not in _UNCONFIRMED:
                raise ScientificError('INPUT_SCHEMA_ERROR', 'Reconciliation activation requires an unconfirmed attempt')
            fields = _new_reconciliation(record, policy_version, now)
            self._records[job_id].update(fields)
            self._event(job_id, attempt_id, 'RECONCILIATION_POLICY_ENABLED', fields)
            return self.get(job_id, attempt_id)

    def record(self, job_id, attempt_id, state, *, receipt=None, detail=None, reconciliation_failed=False):
        with self._lock:
            old = self.get(job_id, attempt_id)
            _transition(old["state"], state)
            first_unknown = _first_unknown_at(old, state)
            if first_unknown is not None:
                old['reconciliation_started_at'] = first_unknown
                detail = {**(detail or {}), 'reconciliation_started_at': first_unknown}
            old.update(state=state, updated_at=_now())
            if receipt is not None:
                old["receipt"] = deepcopy(receipt)
            if old.get('reconciliation_policy_version') in RECONCILIATION_POLICIES:
                if state in _CONFIRMED:
                    old['reconciliation_failures'] = 0
                elif reconciliation_failed:
                    old['reconciliation_failures'] += 1
            self._records[job_id] = old
            self._event(job_id, attempt_id, state, detail or {})
            return self.get(job_id, attempt_id)

    def reserve_query(self, job_id, attempt_id, *, now=None):
        with self._lock:
            record = self.get(job_id, attempt_id)
            if record["state"] in {"EXTERNAL_JOB_UNKNOWN", "SUBMIT_INTENT"}:
                if record.get('reconciliation_policy_version') in RECONCILIATION_POLICIES:
                    current = _moment(now)
                    if not _bounded_query_due(record, current):
                        return False
                    stored = self._records[job_id]
                    stored.update(queries=stored['queries'] + 1, reconciliation_queries=stored['reconciliation_queries'] + 1,
                                  last_reconcile_at=current.isoformat(), updated_at=current.isoformat())
                    self._event(job_id, attempt_id, 'RECONCILIATION_QUERY_RESERVED',
                                {'policy_version': stored['reconciliation_policy_version'],
                                 'reconciliation_queries': stored['reconciliation_queries'], 'queried_at': current.isoformat()})
                    return True
                if record["queries"] >= 3:
                    return False
                self._records[job_id]["queries"] += 1
                self._event(job_id, attempt_id, "RECONCILIATION_QUERY_RESERVED", {})
            return True

    def events(self, job_id):
        with self._lock:
            return deepcopy([r for r in self._events if r["job_id"] == job_id])
