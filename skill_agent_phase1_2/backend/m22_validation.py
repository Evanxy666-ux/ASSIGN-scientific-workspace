"""Release-only acceptance reservations. Ordinary product work uses its own policy."""
import os

import psycopg
from fastapi import HTTPException
from psycopg.rows import dict_row

from .cpu_research import ticket
from ..scientific.contracts import digest

KIND = "M22_VALIDATION_RESERVATION"
LIMITS = {"run": 2, "pose": 2, "molecule": 2, "construct": 1, "study": 1,
          "distance": 2, "plip": 1, "global": 1, "pocket": 1, "pair": 1,
          "threshold": 4, "plip_pair": 1, "snapshot": 1, "report_files": 8,
          "figures": 10, "group": 0, "occupancy": 0, "ligand_rmsd": 0}
PORTS = {"candidate": {35872, 36872}, "formal": {20872}}


def check_limits(used, amounts):
    for name, quantity in amounts.items():
        if name not in LIMITS or type(quantity) is not int or quantity < 0:
            raise ValueError("M22_UNKNOWN_BUDGET_UNIT")
        if used.get(name, 0) + quantity > LIMITS[name]:
            raise HTTPException(409, "M22_ACCEPTANCE_BUDGET_EXHAUSTED")


def _reserve(c, rid, env, operation, key, amounts, pair, durable):
    port = c.execute("SELECT inet_server_port() AS port").fetchone()["port"]
    if port not in PORTS.get(env, ()):
        raise ValueError("M22_ACCEPTANCE_ENVIRONMENT_MISMATCH")
    c.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("m22:acceptance:" + env,))
    rows = c.execute("SELECT metadata FROM input_batches WHERE kind=%s AND metadata->>'environment'=%s",
                     (KIND, env)).fetchall()
    identity = digest([env, str(rid), operation, key])
    used = {}
    pair_key = None
    if pair is not None:
        if len(pair) != 2 or len(set(map(str, pair))) != 2:
            raise ValueError("M22_DISTINCT_POSE_PAIR_REQUIRED")
        pair_key = digest([str(rid), sorted(map(str, pair))])
    seen_pair = False
    for row in rows:
        record = row["metadata"]
        if record["operation_id"] == identity:
            if durable:
                raise HTTPException(409, "M22_STARTED_ACTION_REQUIRES_RECONCILIATION")
            return
        seen_pair |= bool(pair_key and record.get("pair_key") == pair_key)
        for unit, n in record["units"].items():
            used[unit] = used.get(unit, 0) + n
    new_units = dict(amounts)
    if pair_key and not seen_pair:
        new_units["pair"] = 1
    check_limits(used, new_units)
    ticket(c, rid, KIND, identity, {"environment": env, "operation": operation,
           "operation_id": identity, "units": new_units, "pair_key": pair_key})


def reserve(conn, rid, operation, key, amounts, *, pair=None, durable=False):
    """Call after qualification/cache and before work. Durable starts survive caller rollback."""
    env = os.environ.get("ASSIGN_M22_ACCEPTANCE")
    if env is None:
        return
    if env not in PORTS:
        raise ValueError("M22_ACCEPTANCE_ENVIRONMENT_MISMATCH")
    if durable:
        with psycopg.connect(conn.info.dsn, row_factory=dict_row, connect_timeout=5) as ledger:
            _reserve(ledger, rid, env, operation, key, amounts, pair, durable)
    else:
        _reserve(conn, rid, env, operation, key, amounts, pair, durable)
