"""The model proposes; persisted server-owned scopes and dependencies decide."""
from dataclasses import dataclass, asdict
import re
from .tool_catalog import CATALOG
from ..providers.base import scrub_text


class PolicyViolation(ValueError):
    pass


@dataclass(frozen=True)
class ToolAuthorization:
    research_id: str
    approval_id: str
    allowed_tools: tuple[str, ...] = ()
    allowed_ids: tuple[str, ...] = ()
    executable_nodes: tuple[str, ...] = ()
    approved: bool = False

    def to_dict(self):
        return asdict(self)


def check_tool(decision, authorization, checkpoint):
    if not isinstance(authorization, ToolAuthorization) or authorization.approved is not True or authorization.research_id != checkpoint["research_id"] or not authorization.approval_id:
        raise PolicyViolation("TRUSTED_RESEARCH_TOOL_APPROVAL_REQUIRED")
    tool, arguments = decision["tool"], decision["arguments"]
    if tool not in CATALOG or tool not in authorization.allowed_tools:
        raise PolicyViolation("TOOL_NOT_ALLOWED")
    if not isinstance(arguments, dict) or set(arguments) != set(CATALOG[tool]):
        raise PolicyViolation("STRICT_TOOL_ARGUMENT_SCHEMA")
    for name, kind in CATALOG[tool].items():
        value = arguments[name]
        if not isinstance(value, str) or not value or len(value) > (120 if kind == "id" else 600):
            raise PolicyViolation("TOOL_ARGUMENT_TYPE_OR_LENGTH")
        if kind == "id" and (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,119}", value) or ".." in value or value not in authorization.allowed_ids):
            raise PolicyViolation("UNREGISTERED_ID_OR_PATH")
    if tool == "execute_registered_node":
        node = arguments["node_id"]
        if node not in authorization.executable_nodes:
            raise PolicyViolation("NODE_EXECUTION_NOT_AUTHORIZED")
        node_spec = checkpoint["node_specs"].get(node)
        if not node_spec or node_spec.get("operation_class") != "LOCAL_DETERMINISTIC" or not set(node_spec.get("dependencies", [])) <= set(checkpoint["completed_nodes"]):
            raise PolicyViolation("DEPENDENCY_OR_OPERATION_SCOPE_NOT_SATISFIED")
        if node in checkpoint["completed_nodes"]:
            raise PolicyViolation("COMPLETED_NODE_NOT_REEXECUTABLE")
    return {"status": "PASS", "approval_id": authorization.approval_id, "tool": tool}


SECRET_PATTERN = re.compile(r"(?i)(?:sk-[A-Za-z0-9_-]{8,}|(?:api[_ -]?key|token|password|secret|cookie|authorization)\s*[:=]\s*\S+)")


def redact_text(value):
    return scrub_text(str(value))[:600]


def safe_observation(result):
    """No arbitrary output fields become authorization, tools or a new objective."""
    if not isinstance(result, dict):
        return {"status": "UNSTRUCTURED_OUTPUT", "message": redact_text(result)}
    allowed = {"status", "scientific_status", "node_id", "message", "evidence_ids", "proposal_id", "limitations"}
    output = {}
    for key in allowed & result.keys():
        value = result[key]
        if isinstance(value, list):
            output[key] = [redact_text(v) for v in value[:30]]
        elif isinstance(value, (str, int, float, bool)) or value is None:
            output[key] = redact_text(value) if isinstance(value, str) else value
    output["authority"] = "UNTRUSTED_OBSERVATION_NOT_PERMISSION"
    return output
