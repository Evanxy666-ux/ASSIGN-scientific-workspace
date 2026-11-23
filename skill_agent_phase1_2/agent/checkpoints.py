"""PostgreSQL checkpoint contract with optimistic revision + row-lock fencing."""
from copy import deepcopy
from contextlib import contextmanager
from pathlib import Path
import json
import threading
from typing import Protocol
from ..scientific.contracts import canonical_json, digest


class CheckpointError(ValueError):
    pass


class CheckpointStore(Protocol):
    def create(self, snapshot): ...
    def load(self, research_id): ...
    def mutate(self, research_id, expected_revision, event, change): ...
    def events(self, research_id): ...


def _decode(value):
    return json.loads(value) if isinstance(value, str) else value


class PostgresCheckpointStore:
    """connection_factory returns a fresh psycopg-compatible connection.

    Credentials remain owned by platform configuration. Schema installation is
    explicit so construction/import cannot perform an unrequested migration.
    """
    kind = "POSTGRESQL"

    def __init__(self, connection_factory):
        self.connection_factory = connection_factory

    @contextmanager
    def _connect(self):
        with self.connection_factory() as connection:
            with connection.transaction():
                yield connection

    def install_schema(self):
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(Path(__file__).with_name("schema.sql").read_text())

    def create(self, snapshot):
        value = deepcopy(snapshot)
        value["revision"] = 0
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute("INSERT INTO assign_agent_checkpoints(research_id,revision,state,snapshot,snapshot_sha256) VALUES(%s,0,%s,%s::jsonb,%s) ON CONFLICT DO NOTHING RETURNING research_id",
                               (value["research_id"], value["status"], canonical_json(value), digest(value)))
                created = cursor.fetchone() is not None
                cursor.execute("SELECT snapshot,snapshot_sha256 FROM assign_agent_checkpoints WHERE research_id=%s", (value["research_id"],))
                row = cursor.fetchone()
                current = _decode(row[0])
                if digest(current) != row[1] or (not created and current["creation_sha256"] != value["creation_sha256"]):
                    raise CheckpointError("RESEARCH_CONFIG_OR_CHECKPOINT_CONFLICT")
        return current

    def load(self, research_id):
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT snapshot,snapshot_sha256 FROM assign_agent_checkpoints WHERE research_id=%s", (research_id,))
                row = cursor.fetchone()
        if row is None:
            raise CheckpointError("RESEARCH_CHECKPOINT_NOT_FOUND")
        value = _decode(row[0])
        if digest(value) != row[1]:
            raise CheckpointError("CHECKPOINT_HASH_DRIFT")
        return value

    def mutate(self, research_id, expected_revision, event, change):
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT revision,snapshot,snapshot_sha256 FROM assign_agent_checkpoints WHERE research_id=%s FOR UPDATE", (research_id,))
                row = cursor.fetchone()
                if row is None or row[0] != expected_revision:
                    raise CheckpointError("STALE_CHECKPOINT_REVISION")
                value = _decode(row[1])
                if digest(value) != row[2]:
                    raise CheckpointError("CHECKPOINT_HASH_DRIFT")
                changed = change(deepcopy(value))
                changed["revision"] = expected_revision + 1
                if changed["research_id"] != research_id or changed["creation_sha256"] != value["creation_sha256"]:
                    raise CheckpointError("IMMUTABLE_RESEARCH_IDENTITY_CHANGED")
                for call in changed.get("calls", []):
                    cursor.execute("SELECT request_sha256 FROM assign_agent_calls WHERE research_id=%s AND call_id=%s", (research_id, call["call_id"]))
                    existing = cursor.fetchone()
                    if existing and existing[0] != call["request_sha256"]:
                        raise CheckpointError("PERSISTED_CALL_IDENTITY_CHANGED")
                    cursor.execute("INSERT INTO assign_agent_calls VALUES(%s,%s,%s,%s,%s,%s::jsonb) ON CONFLICT(research_id,call_id) DO UPDATE SET status=excluded.status,record=excluded.record",
                                   (research_id, call["call_id"], call["kind"], call["status"], call["request_sha256"], canonical_json(call)))
                cursor.execute("SELECT event_hash FROM assign_agent_events WHERE research_id=%s ORDER BY revision DESC LIMIT 1", (research_id,))
                previous = cursor.fetchone()
                record = {"research_id": research_id, "revision": changed["revision"], "event": event, "snapshot_sha256": digest(changed), "previous_hash": previous[0] if previous else None}
                cursor.execute("INSERT INTO assign_agent_events(research_id,revision,event,detail,previous_hash,event_hash) VALUES(%s,%s,%s,%s::jsonb,%s,%s)",
                               (research_id, changed["revision"], event, canonical_json(record), record["previous_hash"], digest(record)))
                cursor.execute("UPDATE assign_agent_checkpoints SET revision=%s,state=%s,snapshot=%s::jsonb,snapshot_sha256=%s,updated_at=now() WHERE research_id=%s AND revision=%s",
                               (changed["revision"], changed["status"], canonical_json(changed), digest(changed), research_id, expected_revision))
        return changed

    def events(self, research_id):
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT detail,event_hash FROM assign_agent_events WHERE research_id=%s ORDER BY revision", (research_id,))
                rows = cursor.fetchall()
        result, previous = [], None
        for data, sha in rows:
            record = _decode(data)
            if digest(record) != sha or record["previous_hash"] != previous:
                raise CheckpointError("AGENT_EVENT_CHAIN_DRIFT")
            result.append({**record, "event_hash": sha})
            previous = sha
        return result


class MemoryCheckpointStore:
    """TEST_DOUBLE only; never represents restart-persistent acceptance."""
    kind = "TEST_DOUBLE"

    def __init__(self):
        self._records, self._events, self._lock = {}, {}, threading.RLock()

    def create(self, snapshot):
        with self._lock:
            old = self._records.get(snapshot["research_id"])
            if old and old["creation_sha256"] != snapshot["creation_sha256"]:
                raise CheckpointError("RESEARCH_CONFIG_OR_CHECKPOINT_CONFLICT")
            if old is None:
                self._records[snapshot["research_id"]] = {**deepcopy(snapshot), "revision": 0}
                self._events[snapshot["research_id"]] = []
            return deepcopy(self._records[snapshot["research_id"]])

    def load(self, research_id):
        with self._lock:
            if research_id not in self._records:
                raise CheckpointError("RESEARCH_CHECKPOINT_NOT_FOUND")
            return deepcopy(self._records[research_id])

    def mutate(self, research_id, expected_revision, event, change):
        with self._lock:
            value = self.load(research_id)
            if value["revision"] != expected_revision:
                raise CheckpointError("STALE_CHECKPOINT_REVISION")
            changed = change(deepcopy(value))
            changed["revision"] = expected_revision + 1
            if changed["research_id"] != research_id or changed["creation_sha256"] != value["creation_sha256"]:
                raise CheckpointError("IMMUTABLE_RESEARCH_IDENTITY_CHANGED")
            records = self._events[research_id]
            record = {"research_id": research_id, "revision": changed["revision"], "event": event, "snapshot_sha256": digest(changed), "previous_hash": records[-1]["event_hash"] if records else None}
            records.append({**record, "event_hash": digest(record)})
            self._records[research_id] = changed
            return deepcopy(changed)

    def events(self, research_id):
        return deepcopy(self._events[research_id])
