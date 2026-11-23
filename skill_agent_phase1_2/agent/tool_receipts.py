"""Hash-checked artifacts from a server-owned immutable registry.

Registry lookup and content access are trusted platform dependencies, never model
tools. This verifies bytes and bindings, not authenticity of an arbitrary dict.
The platform must derive metadata from its artifact registry, not request bodies.
"""
from dataclasses import dataclass
import hashlib
import json
import re
from ..scientific.contracts import digest, is_sha256
from .policy_guard import PolicyViolation, safe_observation


@dataclass(frozen=True)
class ArtifactRegistration:
    artifact_id: str
    registration_id: str
    storage_key: str
    sha256: str
    size_bytes: int
    artifact_type: str
    research_id: str
    call_id: str
    request_sha256: str
    producer_id: str
    mode: str
    execution_status: str
    node_id: str | None = None
    node_spec_sha256: str | None = None


@dataclass(frozen=True)
class ResolvedArtifact:
    registration: ArtifactRegistration
    content: bytes


class RegisteredArtifactResolver:
    """lookup(id)->ArtifactRegistration; read_content(storage_key)->bytes.

    Both callbacks are wired by the platform to the primary database and its
    registered artifact store. No path or content supplied by the Agent is read.
    Fail closed on unknown, non-typed, unbounded, changed, or cross-bound data.
    """
    def __init__(self, lookup, read_content, *, max_artifact_bytes=16*1024*1024):
        self.lookup, self.read_content = lookup, read_content
        self.max_artifact_bytes = max_artifact_bytes

    def resolve(self, artifact_id):
        if not isinstance(artifact_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}", artifact_id) or ".." in artifact_id:
            raise PolicyViolation("REGISTERED_ARTIFACT_ID_REQUIRED")
        registration = self.lookup(artifact_id)
        if not isinstance(registration, ArtifactRegistration) or registration.artifact_id != artifact_id:
            raise PolicyViolation("TYPED_IMMUTABLE_ARTIFACT_REGISTRATION_REQUIRED")
        if not registration.registration_id or not registration.producer_id or not registration.storage_key or not is_sha256(registration.sha256) or not is_sha256(registration.request_sha256):
            raise PolicyViolation("ARTIFACT_REGISTRATION_INCOMPLETE")
        if type(registration.size_bytes) is not int or not 0 <= registration.size_bytes <= self.max_artifact_bytes:
            raise PolicyViolation("ARTIFACT_SIZE_LIMIT")
        content = self.read_content(registration.storage_key)
        if not isinstance(content, bytes) or len(content) != registration.size_bytes or hashlib.sha256(content).hexdigest() != registration.sha256:
            raise PolicyViolation("ARTIFACT_CONTENT_HASH_OR_SIZE_MISMATCH")
        return ResolvedArtifact(registration, content)


def _bound(artifact, snapshot, call, artifact_type):
    record = artifact.registration
    if (record.artifact_type != artifact_type or record.research_id != snapshot["research_id"]
            or record.call_id != call["call_id"] or record.request_sha256 != call["request_sha256"] or record.mode != snapshot["mode"]):
        raise PolicyViolation("ARTIFACT_RESEARCH_CALL_REQUEST_OR_MODE_MISMATCH")
    return record


def verify_evidence(resolver, evidence_id, snapshot, call, *, expected_sha256=None, expected_node_id=None):
    if not isinstance(resolver, RegisteredArtifactResolver):
        raise PolicyViolation("REGISTERED_ARTIFACT_RESOLVER_REQUIRED")
    artifact = resolver.resolve(evidence_id)
    record = _bound(artifact, snapshot, call, "NODE_EVIDENCE")
    node = snapshot["node_specs"].get(record.node_id)
    if (node is None or record.execution_status != "COMPLETED" or record.node_spec_sha256 != digest(node)
            or (expected_sha256 is not None and record.sha256 != expected_sha256)
            or (expected_node_id is not None and record.node_id != expected_node_id)):
        raise PolicyViolation("EVIDENCE_NODE_STATUS_OR_CONTENT_BINDING_MISMATCH")
    requested_node = call["arguments"].get("node_id")
    if requested_node is not None and record.node_id != requested_node:
        raise PolicyViolation("EVIDENCE_DOES_NOT_BELONG_TO_REQUESTED_NODE")
    return evidence_id, record.node_id


def verify_tool_receipt(resolver, receipt_id, snapshot):
    if not isinstance(resolver, RegisteredArtifactResolver):
        raise PolicyViolation("REGISTERED_ARTIFACT_RESOLVER_REQUIRED")
    artifact = resolver.resolve(receipt_id)
    if len(artifact.content) > 256*1024:
        raise PolicyViolation("TOOL_RECEIPT_TOO_LARGE")
    # Reject duplicate JSON members; do not let a later field replace a binding.
    def members(items):
        result = {}
        for key, value in items:
            if key in result:
                raise PolicyViolation("DUPLICATE_RECEIPT_FIELD")
            result[key] = value
        return result
    try:
        receipt = json.loads(artifact.content.decode("utf-8"), object_pairs_hook=members,
                             parse_constant=lambda value: (_ for _ in ()).throw(ValueError("Nonfinite JSON")))
    except (UnicodeError, ValueError) as error:
        raise PolicyViolation("INVALID_REGISTERED_TOOL_RECEIPT") from error
    fields = {"schema_version", "receipt_id", "research_id", "call_id", "request_sha256", "tool", "approval_id", "mode", "execution_status", "observation", "observation_sha256", "evidence"}
    if not isinstance(receipt, dict) or set(receipt) != fields or receipt["schema_version"] != "assign.tool_receipt.v1":
        raise PolicyViolation("STRICT_REGISTERED_TOOL_RECEIPT_SCHEMA")
    matches = [c for c in snapshot["calls"] if c["kind"] == "TOOL" and c["call_id"] == receipt["call_id"]]
    if len(matches) != 1:
        raise PolicyViolation("TOOL_RECEIPT_CALL_ID_UNKNOWN")
    call = matches[0]
    record = _bound(artifact, snapshot, call, "TOOL_EXECUTION_RECEIPT")
    expected = {"receipt_id": receipt_id, "research_id": snapshot["research_id"], "call_id": call["call_id"],
                "request_sha256": call["request_sha256"], "tool": call["tool"], "approval_id": call["approval_id"], "mode": snapshot["mode"]}
    if any(receipt[k] != v for k, v in expected.items()) or receipt["execution_status"] != record.execution_status or record.execution_status not in {"COMPLETED", "FAILED"}:
        raise PolicyViolation("TOOL_RECEIPT_IDENTITY_OR_STATUS_MISMATCH")
    observation = receipt["observation"]
    if not isinstance(observation, dict) or safe_observation(observation) != observation or digest(observation) != receipt["observation_sha256"]:
        raise PolicyViolation("TOOL_RECEIPT_OBSERVATION_HASH_OR_SCHEMA_MISMATCH")
    evidence = receipt["evidence"]
    evidence_ids = observation.get("evidence_ids", [])
    if not isinstance(evidence_ids, list) or len(set(evidence_ids)) != len(evidence_ids) or not isinstance(evidence, list) or len(evidence) != len(evidence_ids):
        raise PolicyViolation("TOOL_RECEIPT_EVIDENCE_LIST_MISMATCH")
    verified = []
    for item in evidence:
        if not isinstance(item, dict) or set(item) != {"artifact_id", "sha256", "node_id"} or not is_sha256(item["sha256"]):
            raise PolicyViolation("TOOL_RECEIPT_EVIDENCE_SCHEMA")
        verified.append(verify_evidence(resolver, item["artifact_id"], snapshot, call, expected_sha256=item["sha256"], expected_node_id=item["node_id"]))
    if [eid for eid, _ in verified] != evidence_ids:
        raise PolicyViolation("TOOL_RECEIPT_EVIDENCE_LIST_MISMATCH")
    if record.execution_status == "COMPLETED" and call["tool"] == "execute_registered_node" and call["arguments"]["node_id"] not in {node for _, node in verified}:
        raise PolicyViolation("COMPLETED_NODE_RECEIPT_REQUIRES_BOUND_EVIDENCE")
    if record.execution_status == "FAILED" and evidence:
        raise PolicyViolation("FAILED_RECEIPT_CANNOT_COMPLETE_NODES")
    return call, observation, verified, {"receipt_id": receipt_id, "receipt_sha256": record.sha256,
        "registration_id": record.registration_id, "producer_id": record.producer_id, "execution_status": record.execution_status}
