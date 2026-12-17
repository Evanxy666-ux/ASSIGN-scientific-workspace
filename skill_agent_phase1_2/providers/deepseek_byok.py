"""One explicit user gesture, one bounded official HTTPS request, no retries or account probes."""
import hashlib
import json
import re
from time import monotonic
from typing import Literal

import httpx

from ..scientific.contracts import digest

DEFAULT_MODEL = "deepseek-flash"
MODELS = (DEFAULT_MODEL, "deepseek-v4-pro")
# Exact version labels from the official Models & Pricing table.
RETURNED_MODELS = {"deepseek-flash":{"deepseek-flash","DeepSeek-V4.1-Flash-1017"},
                   "deepseek-v4-pro":{"deepseek-v4-pro","DeepSeek-V4-Pro-0813"}}
Model = Literal["deepseek-flash", "deepseek-v4-pro"]
ENDPOINT = "https://api.deepseek.com/beta/chat/completions"
MAX_BYTES = 256 * 1024


class GenerationFailure(Exception):
    def __init__(self, reason, *, unknown=False, response_hash=None):
        super().__init__(reason)
        self.reason = reason
        self.unknown = unknown
        self.response_hash = response_hash


def request_body(binding, objective, model, count):
    from ..scientific.byok_edit_schema import PROMPT, strict_tool, FUNCTION_NAME
    if model not in MODELS or type(count) is not int or not 1 <= count <= 3:
        raise ValueError("BYOK_SCOPE_INVALID")
    data = {k: binding[k] for k in ("mapped_smiles", "allowed_map_ids", "anchors")}
    data.update(objective=objective, candidate_count=count)
    return {"model":model, "stream":False, "thinking":{"type":"disabled"}, "max_tokens":4096,
            "messages":[{"role":"system","content":PROMPT},
                        {"role":"user","content":json.dumps(data,ensure_ascii=False,separators=(",",":"))}],
            "tools":[strict_tool(count)], "tool_choice":{"type":"function","function":{"name":FUNCTION_NAME}}}


def _unique_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("Duplicate provider field")
        value[key] = item
    return value


def generate_once(secret, body, count, *, transport=None):
    """Transport injection is restricted to the Python test API."""
    from ..scientific.byok_edit_schema import FUNCTION_NAME, parse_candidates, validate_proposal
    deadline = monotonic() + 70
    try:
        with httpx.Client(timeout=httpx.Timeout(45.0, connect=10.0), transport=transport,
                          follow_redirects=False, trust_env=False) as client:
            with client.stream("POST", ENDPOINT, json=body,
                               headers={"Authorization": "Bearer " + secret,"Accept-Encoding":"identity"}) as response:
                status = response.status_code
                if status != 200:
                    reasons = {400:"BYOK_MODEL_OR_SCHEMA_REJECTED",401:"BYOK_INVALID_KEY",
                               402:"BYOK_ACCOUNT_UNAVAILABLE",403:"BYOK_ACCESS_DENIED",404:"BYOK_MODEL_UNAVAILABLE",
                               422:"BYOK_MODEL_OR_SCHEMA_REJECTED",429:"BYOK_RATE_LIMITED"}
                    raise GenerationFailure(reasons.get(status,"BYOK_EXTERNAL_STATUS_UNKNOWN"),unknown=status not in reasons)
                raw = bytearray()
                if response.headers.get("content-encoding","identity").lower()!="identity":
                    raise GenerationFailure("BYOK_RESPONSE_ENCODING")
                for chunk in response.iter_bytes():
                    if monotonic() > deadline:
                        raise GenerationFailure("BYOK_EXTERNAL_STATUS_UNKNOWN", unknown=True)
                    if len(raw)+len(chunk)>MAX_BYTES:
                        raise GenerationFailure("BYOK_RESPONSE_LIMIT")
                    raw.extend(chunk)
    except httpx.HTTPError:
        raise GenerationFailure("BYOK_EXTERNAL_STATUS_UNKNOWN", unknown=True) from None

    response_hash = hashlib.sha256(raw).hexdigest()
    try:
        result=json.loads(raw, object_pairs_hook=_unique_object)
        if not isinstance(result["model"],str) or result["model"] not in RETURNED_MODELS[body["model"]] or len(result["choices"]) != 1:
            raise ValueError
        choice = result["choices"][0]
        calls = choice["message"]["tool_calls"]
        if choice["finish_reason"] != "tool_calls" or len(calls)!=1 or calls[0]["type"]!="function":
            raise ValueError
        function = calls[0]["function"]
        args = function["arguments"]
        if function["name"] != FUNCTION_NAME or not isinstance(args,str) or secret in args:
            raise ValueError
        candidates=[]
        for candidate in parse_candidates(args,count):
            try:
                validate_proposal(candidate)
                explanation = candidate["brief_rationale"]
                if secret in explanation or re.search(r"(?i)(?:\bsk-[a-z0-9_-]{12,}|\bbearer\s+\S+)",explanation):
                    raise ValueError("CREDENTIAL_LIKE_MODEL_RESPONSE")
                candidates.append(candidate)
            except ValueError as invalid:
                candidates.append({"schema_rejection":str(invalid),"proposal_sha256":digest(candidate)})
    except (KeyError, TypeError, ValueError, IndexError, RecursionError):
        raise GenerationFailure("BYOK_PROPOSAL_SCHEMA_REJECTED", response_hash=response_hash) from None
    usage = result.get("usage")
    fields = ("prompt_tokens","completion_tokens","total_tokens")
    usage = {k:usage[k] for k in fields if type(usage.get(k)) is int and usage[k]>=0} if isinstance(usage,dict) else {}
    return {"requested_model":body["model"],"response_model":result["model"],"proposals":candidates,"proposal_provenance":"SIMULATED" if transport is not None else "REAL_COMPUTED",
            "usage":usage or None,"output_sha256":response_hash,"input_sha256":digest(body)}
