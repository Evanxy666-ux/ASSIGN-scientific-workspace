"""Minimum durable provider response needed to meter and resume a reviewed decision."""
from hashlib import sha256
import json
import re

from ..providers import deepseek_official as official
from ..providers.base import scrub_text
from ..scientific.contracts import digest
from . import m23_agent_policy as policy
from .m23_agent_evidence import TOOLS


def unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("DUPLICATE_DECISION_FIELD")
        result[key] = value
    return result


def safe_decision_value(value, depth=0):
    # Never retain arbitrary supplier fields, URLs, credentials or hidden reasoning.
    if depth > 5:
        return {"unexpected_shape": True}
    if isinstance(value, dict):
        allowed = {"action", "summary", "tool", "arguments", "claims", "limitations",
                   "text", "evidence_ids", "reason", "kind", "source", "why", "s", "f", "l"}
        item = {key: safe_decision_value(v, depth + 1) for key, v in value.items() if key in allowed}
        if value.keys() - allowed:
            item["unexpected_field"] = True
        return item
    if isinstance(value, list):
        return [safe_decision_value(v, depth + 1) for v in value] if len(value) <= 64 else {"too_many": True}
    if isinstance(value, str):
        if len(value) > 1800:
            return {"too_long": True}
        cleaned = scrub_text(value)
        if re.search(r"https?://|[A-Z]:[\\/]|-----BEGIN", cleaned, re.I):
            return {"redacted_external_reference": True}
        return cleaned
    return value if value is None or isinstance(value, (bool, float, int)) else {"unexpected_type": True}


def function_shape(message, offered):
    """Record bounded structural evidence even when a response is truncated."""
    if not isinstance(message, dict) or "tool_calls" not in message:
        return {"kind": "missing", "count": None, "items": []}
    calls = message["tool_calls"]
    if not isinstance(calls, list):
        return {"kind": "invalid", "count": None, "items": []}
    items = []
    for item in calls[:4]:
        fn = item.get("function") if isinstance(item, dict) else None
        fn = fn if isinstance(fn, dict) else {}
        name, arguments = fn.get("name"), fn.get("arguments")
        items.append({"name": name if isinstance(name, str) and name in offered else None,
                      "argument_bytes": len(arguments.encode("utf-8", "replace")) if isinstance(arguments, str) else None})
    return {"kind": "list", "count": len(calls), "items": items}


def read_function_call(message, offered):
    calls = message.get("tool_calls") if isinstance(message, dict) else None
    if not isinstance(calls, list) or len(calls) != 1:
        return "PROVIDER_EXPECTED_ONE_FUNCTION", None
    call = calls[0]
    if not isinstance(call, dict) or call.get("type") != "function" or not isinstance(call.get("function"), dict):
        return "PROVIDER_FUNCTION_SHAPE_INVALID", None
    fn = call["function"]
    name, raw = fn.get("name"), fn.get("arguments")
    if not isinstance(name, str) or name not in offered:
        return "PROVIDER_FUNCTION_NOT_OFFERED", None
    if not isinstance(raw, str):
        return "PROVIDER_FUNCTION_ARGUMENTS_INVALID", None
    try:
        args = safe_decision_value(json.loads(raw, object_pairs_hook=unique_fields))
    except (ValueError, RecursionError):
        return "PROVIDER_FUNCTION_ARGUMENTS_INVALID", None
    if not isinstance(args, dict):
        return "PROVIDER_FUNCTION_ARGUMENTS_INVALID", None
    if name == "read_sources" and set(args) == {"source", "why"}:
        source = args["source"]
        if not isinstance(offered, dict) or not isinstance(source, str) or source not in offered[name] or source not in TOOLS:
            return "PROVIDER_SOURCE_NOT_OFFERED", None
        return None, {"action": "TOOL", "tool": source, "arguments": {}, "summary": args["why"]}
    if name in TOOLS and set(args) == {"summary"}:
        return None, {"action": "TOOL", "tool": name, "arguments": {}, "summary": args["summary"]}
    # A name-only menu identifies a persisted v2 wire fixture or historical reader.
    final_fields = {"s", "f", "l"} if isinstance(offered, dict) else {"summary", "claims", "limitations"}
    if name == "submit_findings" and set(args) == final_fields:
        if message.get("content") not in (None, "") and str(message["content"]).strip():
            return "PROVIDER_FINAL_HAS_UNVERIFIED_TEXT", {"action": "COMPLETE", **args}
        return None, {"action": "COMPLETE", **args}
    if name == "request_review" and set(args) == {"summary", "evidence_ids"}:
        return None, {"action": "REVIEW", **args}
    return "PROVIDER_FUNCTION_ARGUMENT_FIELDS_INVALID", args


def response_receipt(answer, *, offered_functions=None):
    """Accounting is independent of the validity of the JSON decision and citations."""
    fingerprint = digest(answer)
    obj = answer if isinstance(answer, dict) else {}
    rid = obj.get("id")
    model = obj.get("model")
    model = model if isinstance(model, str) and re.fullmatch(r"[A-Za-z0-9._-]{1,96}", model) else None
    if model is not None:
        model = scrub_text(model)
    choices = obj.get("choices")
    choice = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
    finish = choice.get("finish_reason")
    if finish not in ("stop", "length", "content_filter", "tool_calls", "insufficient_system_resource"):
        finish = "unknown" if finish is not None else None
    msg = choice.get("message")
    content = msg.get("content") if isinstance(msg, dict) else None
    u = obj.get("usage")
    usage = None
    if isinstance(u, dict):
        i, o, total = (u.get(k) for k in ("prompt_tokens", "completion_tokens", "total_tokens"))
        if all(type(n) is int and n >= 0 for n in (i, o, total)) and total == i + o:
            usage = {"input_tokens": i, "output_tokens": o, "total_tokens": total,
                     "conservative_cost_micro_CNY": i * 9 + o * 27}
    issue, decision = None, None
    if model != official.MODEL_ID:
        issue = "PROVIDER_MODEL_MISMATCH"
    elif not isinstance(choices, list) or len(choices) != 1:
        issue = "RESPONSE_CHOICE_COUNT"
    elif finish == "length":
        issue = "RESPONSE_TRUNCATED"
    elif offered_functions is not None and finish == "tool_calls":
        issue, decision = read_function_call(msg, offered_functions)
    elif offered_functions is not None and finish == "stop" and isinstance(content, str) and content.strip():
        issue = "PROVIDER_REQUIRED_FUNCTION_MISSING"
    elif content is None or (isinstance(content, str) and not content.strip()):
        issue = "RESPONSE_EMPTY"
    elif finish != "stop":
        issue = "RESPONSE_FINISH_INCOMPLETE"
    elif not isinstance(content, str):
        issue = "RESPONSE_CONTENT_TYPE"
    else:
        try:
            decision = safe_decision_value(json.loads(content, object_pairs_hook=unique_fields))
        except (ValueError, RecursionError):
            issue = "RESPONSE_INVALID_JSON"
    over = bool(usage and (usage["input_tokens"] > policy.INPUT_LIMIT or usage["output_tokens"] > policy.OUTPUT_LIMIT))
    return {"received_at": policy.timestamp(), "provider_id_sha256": sha256(rid.encode()).hexdigest()
            if isinstance(rid, str) and rid else None, "actual_model": model, "finish_reason": finish,
            "usage": usage, "over_limit": over, "response_sha256": fingerprint,
            "format_issue": issue, "candidate": decision,
            "function_shape": function_shape(msg, offered_functions or ())}
