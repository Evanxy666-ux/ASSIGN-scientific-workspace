"""Strict decision parser and bounded observations; no free-form code execution."""
from .policy_guard import PolicyViolation, redact_text
from .tool_catalog import tool_schemas
from ..providers.base import sanitize_data


def parse_decision(content):
    if not isinstance(content, dict) or content.get("action") not in {"TOOL", "COMPLETE", "REVIEW"}:
        raise PolicyViolation("STRUCTURED_DECISION_REQUIRED")
    expected = {"action", "summary", "tool", "arguments"} if content["action"] == "TOOL" else {"action", "summary"}
    if set(content) != expected or not isinstance(content["summary"], str) or not 1 <= len(content["summary"]) <= 600:
        raise PolicyViolation("DECISION_FIELDS_OR_BRIEF_SUMMARY_INVALID")
    if content["action"] == "TOOL" and (not isinstance(content["tool"], str) or not isinstance(content["arguments"], dict)):
        raise PolicyViolation("DECISION_TOOL_ARGUMENTS_INVALID")
    return {**content, "summary": redact_text(content["summary"])}


def make_request(checkpoint, request_id):
    return {"request_id": request_id, "research_id": checkpoint["research_id"], "purpose": "PLANNER_DECISION", "data_ids": checkpoint["data_ids"],
            "data": sanitize_data({"objective": checkpoint["objective"], "allowed_tools": tool_schemas(checkpoint["tool_authorization"]["allowed_tools"]),
                     "observations": checkpoint["observations"][-8:], "completed_nodes": checkpoint["completed_nodes"], "required_nodes": checkpoint["required_nodes"],
                     "budget": checkpoint["budget"], "scientific_policy": checkpoint["scientific_policy"]})}
