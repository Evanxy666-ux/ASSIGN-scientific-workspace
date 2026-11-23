"""Synthetic tool lost-receipt recovery; model and tool execution are doubles."""
from dataclasses import replace
import unittest
from skill_agent_phase1_2.agent.service import AgentService, ResumeDecision
from skill_agent_phase1_2.agent.policy_guard import PolicyViolation
from skill_agent_phase1_2.tests.agent.test_agent_contracts import make_service
from skill_agent_phase1_2.tests.agent.tool_receipt_fixtures import ArtifactRegistryTestDouble


def pending_service(*, store=None, research_id="TEST_DOUBLE_RESEARCH"):
    registry, invocations = ArtifactRegistryTestDouble(), []
    def lost_receipt(arguments, context):
        invocations.append(context)
        registry.evidence("artifact1", context, {"operation_class": "LOCAL_DETERMINISTIC", "dependencies": []})
        raise TimeoutError("SYNTHETIC_EFFECT_SUCCEEDED_RECEIPT_LOST")
    decision = {"action": "TOOL", "tool": "execute_registered_node", "arguments": {"node_id": "node1"}, "summary": "Synthetic registered local node"}
    service, transport = make_service(decisions=[decision], handlers={"execute_registered_node": lost_receipt}, evidence_resolver=registry.resolver,
                                      store=store, required_nodes=("node1",), research_id=research_id)
    state = service.step(research_id)
    assert state["status"] == "PAUSED_TOOL_UNKNOWN"
    return service, transport, registry, invocations


class ToolReconciliationTests(unittest.TestCase):
    def test_verified_receipt_settles_without_replay_and_identical_is_idempotent(self):
        service, transport, registry, invocations = pending_service()
        before = service.store.load("TEST_DOUBLE_RESEARCH")
        registry.receipt("receipt1", before)
        restarted = AgentService(service.store, service.provider, service.tool_handlers, evidence_resolver=registry.resolver)
        after = restarted.reconcile_tool("TEST_DOUBLE_RESEARCH", "receipt1")
        self.assertEqual(after["status"], "READY")
        self.assertEqual(after["completed_nodes"], ["node1"])
        self.assertEqual(after["calls"][-1]["status"], "COMPLETED")
        self.assertEqual(after["budget"], before["budget"])
        self.assertEqual(restarted.reconcile_tool("TEST_DOUBLE_RESEARCH", "receipt1"), after)
        self.assertEqual((len(transport.calls), len(invocations)), (1, 1))
        self.assertEqual(restarted.recover("TEST_DOUBLE_RESEARCH")["recovery_action"], "CONTINUE_FROM_CHECKPOINT")

    def test_wrong_call_research_request_tool_approval_mode_or_receipt_id_rejected(self):
        for key, bad in (("call_id", "wrong-call"), ("research_id", "wrong-research"), ("request_sha256", "0"*64),
                         ("tool", "inspect_task"), ("approval_id", "wrong-approval"), ("mode", "INDEPENDENT_LLM"), ("receipt_id", "other-receipt")):
            with self.subTest(field=key):
                service, _, registry, invocations = pending_service()
                before = service.store.load("TEST_DOUBLE_RESEARCH")
                registry.receipt("receipt1", before, overrides={key: bad})
                with self.assertRaises(PolicyViolation):
                    service.reconcile_tool("TEST_DOUBLE_RESEARCH", "receipt1")
                self.assertEqual(service.store.load("TEST_DOUBLE_RESEARCH"), before)
                self.assertEqual(len(invocations), 1)

    def test_conflicting_receipt_after_completion_is_rejected(self):
        service, _, registry, _ = pending_service()
        before = service.store.load("TEST_DOUBLE_RESEARCH")
        registry.receipt("receipt1", before)
        registry.receipt("receipt2", before)
        after = service.reconcile_tool("TEST_DOUBLE_RESEARCH", "receipt1")
        with self.assertRaisesRegex(PolicyViolation, "CONFLICT"):
            service.reconcile_tool("TEST_DOUBLE_RESEARCH", "receipt2")
        self.assertEqual(service.store.load("TEST_DOUBLE_RESEARCH"), after)

    def test_bare_callback_boolean_and_raw_model_receipt_cannot_authorize(self):
        service, _, registry, _ = pending_service()
        registry.receipt("receipt1", service.store.load("TEST_DOUBLE_RESEARCH"))
        with self.assertRaises(PolicyViolation):
            service.reconcile_tool("TEST_DOUBLE_RESEARCH", {"verified": True, "receipt_id": "receipt1"})
        service.evidence_resolver = lambda artifact_id: {"verified": True, "research_id": "TEST_DOUBLE_RESEARCH"}
        with self.assertRaisesRegex(PolicyViolation, "RESOLVER_REQUIRED"):
            service.reconcile_tool("TEST_DOUBLE_RESEARCH", "receipt1")
        registry.registrations["receipt1"] = {"verified": True}
        service.evidence_resolver = registry.resolver
        with self.assertRaisesRegex(PolicyViolation, "REGISTRATION_REQUIRED"):
            service.reconcile_tool("TEST_DOUBLE_RESEARCH", "receipt1")

    def test_receipt_and_evidence_actual_byte_tamper_rejected(self):
        for target in ("receipt1", "artifact1"):
            with self.subTest(target=target):
                service, _, registry, _ = pending_service()
                before = service.store.load("TEST_DOUBLE_RESEARCH")
                registry.receipt("receipt1", before)
                registration = registry.registrations[target]
                registry.contents[registration.storage_key] += b"TAMPER"
                with self.assertRaisesRegex(PolicyViolation, "HASH_OR_SIZE"):
                    service.reconcile_tool("TEST_DOUBLE_RESEARCH", "receipt1")
                self.assertEqual(service.store.load("TEST_DOUBLE_RESEARCH"), before)

    def test_evidence_scope_node_status_and_hash_bindings_rejected(self):
        for changes in ({"research_id": "wrong"}, {"call_id": "wrong"}, {"request_sha256": "0"*64},
                        {"node_id": "wrong-node"}, {"node_spec_sha256": "0"*64}, {"execution_status": "FAILED"}):
            with self.subTest(changes=changes):
                service, _, registry, _ = pending_service()
                before = service.store.load("TEST_DOUBLE_RESEARCH")
                registry.receipt("receipt1", before)
                registry.registrations["artifact1"] = replace(registry.registrations["artifact1"], **changes)
                with self.assertRaises(PolicyViolation):
                    service.reconcile_tool("TEST_DOUBLE_RESEARCH", "receipt1")
                self.assertEqual(service.store.load("TEST_DOUBLE_RESEARCH"), before)

    def test_completed_execution_requires_node_evidence_and_observation_hash(self):
        for overrides, ids in (({}, ()), ({"observation_sha256": "0"*64}, ("artifact1",)),
                               ({"evidence": [{"artifact_id": "artifact1", "sha256": "0"*64, "node_id": "node1"}]}, ("artifact1",))):
            service, _, registry, _ = pending_service()
            registry.receipt("receipt1", service.store.load("TEST_DOUBLE_RESEARCH"), overrides=overrides, evidence_ids=ids)
            with self.assertRaises(PolicyViolation):
                service.reconcile_tool("TEST_DOUBLE_RESEARCH", "receipt1")

    def test_confirmed_failure_settles_then_requires_explicit_review(self):
        service, transport, registry, invocations = pending_service()
        registry.receipt("receipt1", service.store.load("TEST_DOUBLE_RESEARCH"), execution_status="FAILED", evidence_ids=())
        state = service.reconcile_tool("TEST_DOUBLE_RESEARCH", "receipt1")
        self.assertEqual(state["status"], "PAUSED_REVIEW")
        self.assertEqual(state["completed_nodes"], [])
        self.assertEqual(state["calls"][-1]["status"], "FAILED")
        self.assertEqual(service.reconcile_tool("TEST_DOUBLE_RESEARCH", "receipt1"), state)
        state = service.resume("TEST_DOUBLE_RESEARCH", ResumeDecision("TEST_DOUBLE_RESEARCH", "explicit-review", state["revision"], True))
        self.assertEqual(state["status"], "READY")
        self.assertEqual((len(transport.calls), len(invocations)), (1, 1))

    def test_crash_after_intent_persistence_can_be_reconciled(self):
        service, _, registry, _ = pending_service()
        state = service.store.load("TEST_DOUBLE_RESEARCH")
        def intent_only(value):
            value["status"], value["calls"][-1]["status"] = "TOOL_INTENT", "INTENT"
            return value
        state = service.store.mutate("TEST_DOUBLE_RESEARCH", state["revision"], "SYNTHETIC_CRASH_STATE", intent_only)
        registry.receipt("receipt1", state)
        self.assertEqual(service.reconcile_tool("TEST_DOUBLE_RESEARCH", "receipt1")["completed_nodes"], ["node1"])


if __name__ == "__main__":
    unittest.main()
