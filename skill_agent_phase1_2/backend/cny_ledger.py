"""One durable, project-wide CNY budget for the two opt-in DeepSeek clients.

All functions taking a connection run in the caller's transaction. Commit a
successful reservation before contacting the provider. Store hashes, not wire
bodies, in financial records.
"""
import hashlib
import re
from uuid import uuid4

import httpx
from fastapi import HTTPException

from ..providers.deepseek_byok import RETURNED_MODELS
from ..scientific.contracts import digest

LEDGER = "deepseek-official-cny-v1"
CEILING = 100_000_000
INPUT_LIMIT = 16_384
MARGIN = 256
INPUT_PRICE = 9
OUTPUT_PRICE = 27
OUTPUT_LIMITS = {"RESEARCH_ASSISTANT": 2200, "SYNCRAFT_AI_EDIT": 4096}
OPEN = ("DISPATCHED", "USAGE_UNKNOWN", "UNKNOWN", "LIMIT_EXCEEDED")


def lock(conn):
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("assign.deepseek.cny_ledger.v1",))


def wire_bounds(body, purpose):
    if purpose not in OUTPUT_LIMITS or body.get("model") not in RETURNED_MODELS:
        raise HTTPException(409, "DEEPSEEK_MODEL_OR_PURPOSE_UNAUTHORIZED")
    output = body.get("max_tokens")
    if type(output) is not int or not 0 < output <= OUTPUT_LIMITS[purpose]:
        raise HTTPException(409, "ASSISTANT_OUTPUT_BOUND_EXCEEDED")
    wire = httpx.Request("POST", "https://api.deepseek.com/chat/completions", json=body).content
    bound = len(wire) + MARGIN
    if bound > INPUT_LIMIT:
        raise HTTPException(409, "ASSISTANT_INPUT_BOUND_EXCEEDED")
    return hashlib.sha256(wire).hexdigest(), bound, output, bound * INPUT_PRICE + output * OUTPUT_PRICE


def summary(conn):
    item = conn.execute("""
        SELECT l.ceiling_micro_cny,l.seeded_historical_micro_cny,l.seeded_unsettled_holds_micro_cny,
            coalesce(sum(c.charged_micro_cny) FILTER (WHERE c.state IN ('ACCOUNTED','ACCOUNTED_UPPER')
                AND c.purpose='RESEARCH_ASSISTANT'),0) AS new_assistant,
            coalesce(sum(c.charged_micro_cny) FILTER (WHERE c.state IN ('ACCOUNTED','ACCOUNTED_UPPER')
                AND c.purpose='SYNCRAFT_AI_EDIT'),0) AS syncraft,
            coalesce(sum(c.charged_micro_cny) FILTER (WHERE c.state = ANY(%s)),0) AS open_micro,
            coalesce(sum(c.charged_micro_cny) FILTER (WHERE c.state <> 'CANCELLED_BEFORE_SEND'),0) AS all_calls
        FROM cny_provider_ledger l LEFT JOIN cny_provider_call c USING(ledger_id)
        WHERE l.ledger_id=%s GROUP BY l.ledger_id""", (list(OPEN), LEDGER)).fetchone()
    if not item:
        raise HTTPException(503, "DEEPSEEK_CNY_LEDGER_NOT_INITIALIZED")
    item = {k:int(v) for k,v in item.items()}
    historical = item["seeded_historical_micro_cny"]
    held = item["seeded_unsettled_holds_micro_cny"]
    return {"currency": "CNY", "ceiling_micro_cny": item["ceiling_micro_cny"],
            "seeded_historical_micro_cny": historical, "assistant_settled_micro_cny": historical-held+item["new_assistant"],
            "syncraft_settled_micro_cny": item["syncraft"], "unsettled_micro_cny": held+item["open_micro"],
            "total_charged_or_reserved_micro_cny": historical+item["all_calls"],
            "remaining_micro_cny": max(0, item["ceiling_micro_cny"]-historical-item["all_calls"]),
            "amount_basis": "CONSERVATIVE_UPPER_BOUND"}


def reserve(conn, *, purpose, study_id, run_or_generation_id, step_key, body, operation_fingerprint=None):
    sha, bound, output, upper = wire_bounds(body, purpose)
    if not isinstance(step_key, str) or not 0 < len(step_key) <= 128:
        raise HTTPException(409,"DEEPSEEK_STEP_KEY_REQUIRED")
    if operation_fingerprint is not None and not re.fullmatch(r"[a-f0-9]{64}", operation_fingerprint):
        raise HTTPException(409,"DEEPSEEK_OPERATION_FINGERPRINT_INVALID")
    fingerprint = digest([purpose,str(study_id),operation_fingerprint or sha])
    lock(conn)
    params = (purpose, run_or_generation_id, step_key, fingerprint)
    prior = conn.execute("""
        SELECT 1 FROM cny_unknown_fence WHERE (purpose,run_or_generation_id,step_key)=(%s,%s,%s)
            OR operation_fingerprint=%s LIMIT 1""", params).fetchone()
    if prior:
        raise HTTPException(409, "DEEPSEEK_UNKNOWN_OPERATION_FENCED")
    existing = conn.execute("""
        SELECT 1 FROM cny_provider_call WHERE (purpose,run_or_generation_id,step_key)=(%s,%s,%s)
            OR (operation_fingerprint=%s AND state=ANY(%s)) LIMIT 1""", (*params, list(OPEN))).fetchone()
    if existing:
        raise HTTPException(409, "DEEPSEEK_OPERATION_ALREADY_DISPATCHED")
    if purpose == "RESEARCH_ASSISTANT":
        used = conn.execute("""SELECT count(*) AS n FROM cny_provider_call
            WHERE purpose=%s AND run_or_generation_id=%s AND state<>'CANCELLED_BEFORE_SEND'""",
            (purpose,run_or_generation_id)).fetchone()["n"]
        if used >= 8:
            raise HTTPException(409, "ASSISTANT_RUN_CALL_LIMIT")
    if upper > summary(conn)["remaining_micro_cny"]:
        raise HTTPException(409, "DEEPSEEK_CNY_CAP_EXCEEDED")
    invocation = uuid4()
    conn.execute("""INSERT INTO cny_provider_call
        (id,ledger_id,purpose,study_id,run_or_generation_id,step_key,model_id,prompt_sha256,
        input_bound_bytes,max_output_tokens,reserved_micro_cny,charged_micro_cny,state,operation_fingerprint)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'DISPATCHED',%s)""",
        (invocation,LEDGER,purpose,study_id,run_or_generation_id,step_key,body["model"],sha,bound,output,upper,upper,fingerprint))
    return invocation


def usage_counts(usage):
    if not isinstance(usage,dict):
        return None
    i,o,total=(usage.get(k) for k in ("prompt_tokens","completion_tokens","total_tokens"))
    if any(type(n) is not int for n in (i,o,total)) or i <= 0 or o < 0 or i+o != total:
        return None
    return i,o


def settle(conn, call_id, *, model=None, usage=None, response_sha256=None, reason=None):
    lock(conn)
    row=conn.execute("SELECT * FROM cny_provider_call WHERE id=%s FOR UPDATE",(call_id,)).fetchone()
    if not row:
        raise HTTPException(409, "DEEPSEEK_RESERVATION_NOT_FOUND")
    if row["state"] != "DISPATCHED":
        return row
    counts=usage_counts(usage)
    upper=row["reserved_micro_cny"]
    valid_model=model in RETURNED_MODELS[row["model_id"]]
    i,o=counts or (None,None)
    cost=i*INPUT_PRICE+o*OUTPUT_PRICE if counts else 0
    if counts and (i > row["input_bound_bytes"] or o > row["max_output_tokens"]):
        state="LIMIT_EXCEEDED"
    elif reason:
        state="UNKNOWN"
    elif not counts or not valid_model:
        state="USAGE_UNKNOWN"
    else:
        state="ACCOUNTED"
    charged=cost if state=="ACCOUNTED" else max(upper,cost)
    # Out-of-contract usage keeps the budget closed even for implausibly
    # large provider numbers; PostgreSQL BIGINT is the storage ceiling.
    charged=min(charged, 2**63-1)
    if counts and (i>2**31-1 or o>2**31-1):
        i=o=None
    if not isinstance(response_sha256,str) or not re.fullmatch("[0-9a-f]{64}",response_sha256):
        response_sha256=None
    settled=conn.execute("""UPDATE cny_provider_call SET state=%s,input_tokens=%s,output_tokens=%s,
        charged_micro_cny=%s,response_sha256=%s,settled_at=now() WHERE id=%s RETURNING *""",
        (state,i,o,charged,response_sha256,call_id)).fetchone()
    if state!="ACCOUNTED":
        label=reason if isinstance(reason,str) and re.fullmatch("[A-Z][A-Z_0-9]{0,79}",reason) else state
        conn.execute("""INSERT INTO cny_unknown_fence (invocation_id,purpose,run_or_generation_id,step_key,
            prompt_sha256,operation_fingerprint,reserved_micro_cny,reason)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",(call_id,row["purpose"],row["run_or_generation_id"],
            row["step_key"],row["prompt_sha256"],row["operation_fingerprint"],upper,label))
    return settled
