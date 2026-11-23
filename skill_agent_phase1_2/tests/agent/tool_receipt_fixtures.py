"""Synthetic immutable artifact registry; never production evidence."""
import hashlib
from skill_agent_phase1_2.agent.tool_receipts import ArtifactRegistration, RegisteredArtifactResolver
from skill_agent_phase1_2.agent.policy_guard import safe_observation
from skill_agent_phase1_2.scientific.contracts import canonical_json, digest


class ArtifactRegistryTestDouble:
    kind = "TEST_DOUBLE"

    def __init__(self):
        self.registrations, self.contents = {}, {}
        self.resolver = RegisteredArtifactResolver(self.registrations.get, self.contents.__getitem__)

    def add(self, artifact_id, content, context, *, artifact_type, execution_status="COMPLETED", node_id=None, node_spec=None):
        if artifact_id in self.registrations:
            raise ValueError("SYNTHETIC_IMMUTABLE_REGISTRATION_CONFLICT")
        record = ArtifactRegistration(artifact_id, "SYNTHETIC_REGISTRATION:"+artifact_id, "SYNTHETIC_STORAGE:"+artifact_id,
            hashlib.sha256(content).hexdigest(), len(content), artifact_type, context["research_id"], context["call_id"],
            context["request_sha256"], "TEST_DOUBLE_WORKER", context["mode"], execution_status, node_id, digest(node_spec) if node_spec is not None else None)
        self.registrations[artifact_id], self.contents[record.storage_key] = record, content
        return record

    def evidence(self, artifact_id, context, node_spec):
        return self.add(artifact_id, b"SYNTHETIC_LOCAL_NODE_OUTPUT", context, artifact_type="NODE_EVIDENCE", node_id="node1", node_spec=node_spec)

    def receipt(self, receipt_id, snapshot, *, overrides=None, execution_status="COMPLETED", evidence_ids=("artifact1",)):
        call = next(c for c in reversed(snapshot["calls"]) if c["kind"] == "TOOL")
        context = {"research_id": snapshot["research_id"], "call_id": call["call_id"], "request_sha256": call["request_sha256"], "mode": snapshot["mode"]}
        observation = safe_observation({"status": "PASS" if execution_status == "COMPLETED" else "FAILED", "evidence_ids": list(evidence_ids)})
        value = {"schema_version": "assign.tool_receipt.v1", "receipt_id": receipt_id, **context, "tool": call["tool"], "approval_id": call["approval_id"],
                 "execution_status": execution_status, "observation": observation, "observation_sha256": digest(observation),
                 "evidence": [{"artifact_id": eid, "sha256": self.registrations[eid].sha256, "node_id": self.registrations[eid].node_id} for eid in evidence_ids]}
        value.update(overrides or {})
        return self.add(receipt_id, canonical_json(value).encode("utf-8"), context, artifact_type="TOOL_EXECUTION_RECEIPT", execution_status=execution_status)
