"""One durable model decision and at most one allowlisted tool per step."""
from copy import deepcopy
from dataclasses import dataclass
from ..providers.base import ProviderAuthorization, ProviderDisabled, ProviderError, ProviderResult, money, sanitize_data
from ..scientific.contracts import digest
from .checkpoints import CheckpointError
from .planner import make_request, parse_decision
from .policy_guard import ToolAuthorization, PolicyViolation, check_tool, redact_text, safe_observation
from .tool_receipts import RegisteredArtifactResolver, verify_evidence, verify_tool_receipt


@dataclass(frozen=True)
class ResumeDecision:
    research_id: str
    review_id: str
    expected_revision: int
    approved: bool = False


class AgentService:
    def __init__(self, store, provider, tool_handlers, *, evidence_resolver=None):
        if provider.mode == "REGISTERED_PRODUCTION" and store.kind != "POSTGRESQL":
            raise ProviderDisabled("PRODUCTION_AGENT_REQUIRES_POSTGRESQL_CHECKPOINTS")
        self.store, self.provider = store, provider
        self.tool_handlers = dict(tool_handlers)
        self.evidence_resolver = evidence_resolver

    def create(self, *, research_id, objective, provider_authorization, tool_authorization,
               data_ids=(), node_specs=None, required_nodes=(), scientific_policy=None):
        if not isinstance(provider_authorization, ProviderAuthorization) or not isinstance(tool_authorization, ToolAuthorization):
            raise PolicyViolation("SERVER_OWNED_APPROVALS_REQUIRED")
        if provider_authorization.research_id != research_id or tool_authorization.research_id != research_id or provider_authorization.purpose != "PLANNER_DECISION":
            raise PolicyViolation("RESEARCH_OR_PURPOSE_MISMATCH")
        node_specs = node_specs or {}
        if not set(required_nodes) <= node_specs.keys():
            raise PolicyViolation("REQUIRED_NODES_MUST_BE_REGISTERED")
        value = {"research_id": research_id, "objective": redact_text(objective), "data_ids": list(data_ids), "node_specs": node_specs,
                 "required_nodes": list(required_nodes), "scientific_policy": sanitize_data(scientific_policy or {}),
                 "provider_config_sha256": self.provider.config.sha256, "provider_authorization": provider_authorization.to_dict(), "tool_authorization": tool_authorization.to_dict(),
                 "mode": "TEST_DOUBLE" if self.provider.mode == "TEST_DOUBLE" else "INDEPENDENT_LLM", "status": "READY", "calls": [], "observations": [],
                 "completed_nodes": [], "verified_evidence_ids": [], "last_action_sha256": None, "same_no_progress_count": 0,
                 "budget": {"calls_used": 0, "tokens_reserved": 0, "cost_reserved": "0", "actual_tokens": 0, "actual_cost": "0"}, "revision": 0}
        value["creation_sha256"] = digest(value)
        return self.store.create(value)

    def _update(self, snapshot, event, mutate):
        return self.store.mutate(snapshot["research_id"], snapshot["revision"], event, mutate)

    def _pause(self, snapshot, status, reason):
        def change(value):
            value["status"], value["pause_reason"] = status, reason
            return value
        return self._update(snapshot, status, change)

    def inspect(self, research_id):
        snapshot = self.store.load(research_id)
        return {k: snapshot[k] for k in ("research_id", "revision", "mode", "status", "completed_nodes", "required_nodes", "budget", "same_no_progress_count")} | {
            "pause_reason": snapshot.get("pause_reason"), "persistent_store": self.store.kind,
            "real_agent_acceptance": False, "benchmark_status": "NOT_RUN", "calls": [{k: c[k] for k in ("call_id", "kind", "status", "request_sha256")} for c in snapshot["calls"]]}

    def step(self, research_id):
        snapshot = self.store.load(research_id)
        if self.provider.mode == "REGISTERED_PRODUCTION" and self.store.kind != "POSTGRESQL":
            return self._pause(snapshot, "DISABLED", "PRODUCTION_AGENT_REQUIRES_POSTGRESQL_CHECKPOINTS")
        if snapshot["provider_config_sha256"] != self.provider.config.sha256:
            return self._pause(snapshot, "PAUSED_CONFIG_DRIFT", "PROVIDER_CONFIGURATION_CHANGED")
        if snapshot["status"] == "MODEL_COMPLETED":
            return self._execute_decision(snapshot)
        if snapshot["status"] != "READY":
            return snapshot
        if snapshot["budget"]["calls_used"] >= min(32, snapshot["provider_authorization"]["max_calls"]):
            return self._pause(snapshot, "PAUSED_BUDGET", "MAXIMUM_MODEL_DECISIONS_REACHED")
        request_id = f"{research_id}:decision:{snapshot['budget']['calls_used']+1:02d}"
        request = make_request(snapshot, request_id)
        authorization = ProviderAuthorization(**snapshot["provider_authorization"])
        try:
            preflight = self.provider.preflight(request, authorization, snapshot["budget"])
        except ProviderError as error:
            return self._pause(snapshot, "DISABLED", str(error))
        def reserve(value):
            if value["status"] != "READY" or any(c["status"] in {"INTENT", "UNKNOWN"} for c in value["calls"]):
                raise CheckpointError("OPEN_CALL_REQUIRES_RECONCILIATION")
            value["calls"].append({"call_id": request_id, "kind": "MODEL", "status": "INTENT", "request_sha256": digest(request), "request": request,
                                   "reservation": preflight, "budget_before": deepcopy(value["budget"])})
            value["budget"]["calls_used"] += 1
            value["budget"]["tokens_reserved"] += preflight["reserve_tokens"]
            value["budget"]["cost_reserved"] = str(money(value["budget"]["cost_reserved"]) + money(preflight["reserve_cost"]))
            value["status"] = "MODEL_INTENT"
            return value
        reserved = self._update(snapshot, "MODEL_INTENT_PERSISTED", reserve)
        try:
            result = self.provider.complete(request, authorization, reserved["calls"][-1]["budget_before"])
        except Exception as error:
            current = self.store.load(research_id)
            def unknown(value):
                call = next(c for c in value["calls"] if c["call_id"] == request_id)
                call["status"] = "NOT_SENT" if isinstance(error, ProviderDisabled) else "UNKNOWN"
                call["error_class"] = type(error).__name__
                value["status"] = "PAUSED_PROVIDER_UNKNOWN" if call["status"] == "UNKNOWN" else "DISABLED"
                value["pause_reason"] = "RECONCILE_EXISTING_CALL_NO_RESUBMISSION"
                return value
            return self._update(current, "MODEL_RECEIPT_UNCONFIRMED", unknown)
        completed = self._settle_model(research_id, result)
        return self._execute_decision(completed) if completed["status"] == "MODEL_COMPLETED" else completed

    def _settle_model(self, research_id, result):
        if not isinstance(result, ProviderResult):
            raise PolicyViolation("VERIFIED_PROVIDER_RESULT_REQUIRED")
        snapshot = self.store.load(research_id)
        matches = [c for c in snapshot["calls"] if c["call_id"] == result.request_id and c["kind"] == "MODEL"]
        if len(matches) != 1:
            raise PolicyViolation("RESULT_CALL_ID_UNKNOWN")
        call = matches[0]
        if call["status"] == "COMPLETED":
            if call["receipt"]["response_sha256"] != result.response_sha256:
                raise PolicyViolation("RESULT_RECEIPT_CONFLICT")
            return snapshot
        if call["status"] not in {"INTENT", "UNKNOWN"} or result.request_sha256 != call["request_sha256"] or result.model_id != self.provider.config.model_id or result.provider_id != self.provider.config.provider_id or result.purpose != "PLANNER_DECISION" or result.mode != self.provider.mode:
            raise PolicyViolation("RESULT_IDENTITY_OR_PURPOSE_MISMATCH")
        reservation = call["reservation"]
        if result.input_tokens > reservation["input_token_bound"] or result.output_tokens > reservation["output_token_bound"] or money(result.actual_cost) > money(reservation["reserve_cost"]):
            raise PolicyViolation("RESULT_EXCEEDS_RESERVATION")
        try:
            decision, error = parse_decision(result.content), None
        except PolicyViolation as exc:
            decision, error = None, str(exc)
        def settle(value):
            current = next(c for c in value["calls"] if c["call_id"] == result.request_id)
            current["status"] = "COMPLETED"
            current["receipt"] = {k: v for k, v in result.to_dict().items() if k != "content"}
            current["decision"] = decision
            budget = value["budget"]
            used_tokens = result.input_tokens + result.output_tokens
            budget["tokens_reserved"] += used_tokens - reservation["reserve_tokens"]
            budget["cost_reserved"] = str(money(budget["cost_reserved"]) - money(reservation["reserve_cost"]) + money(result.actual_cost))
            budget["actual_tokens"] += used_tokens
            budget["actual_cost"] = str(money(budget["actual_cost"]) + money(result.actual_cost))
            value["status"] = "PAUSED_POLICY" if error else "MODEL_COMPLETED"
            if error:
                value["pause_reason"] = error
            return value
        return self._update(snapshot, "MODEL_RECEIPT_AND_USAGE_RECORDED", settle)

    def reconcile_model(self, research_id, verified_receipt):
        """Accept an independently recovered receipt; never calls a provider."""
        return self._settle_model(research_id, verified_receipt)

    def reconcile_tool(self, research_id, receipt_id):
        """Settle a registered receipt only; never calls model or tool handlers."""
        snapshot = self.store.load(research_id)
        call, observation, verified, receipt = verify_tool_receipt(self.evidence_resolver, receipt_id, snapshot)
        if call["status"] in {"COMPLETED", "FAILED"}:
            if call.get("reconciliation_receipt") != receipt:
                raise PolicyViolation("TOOL_RECEIPT_CONFLICT")
            return snapshot
        if call["status"] not in {"INTENT", "UNKNOWN"} or snapshot["status"] not in {"TOOL_INTENT", "PAUSED_TOOL_UNKNOWN"}:
            raise PolicyViolation("TOOL_CALL_NOT_RECONCILABLE")
        return self._finish_tool(snapshot, call, observation, verified, receipt=receipt)

    def _finish_tool(self, snapshot, call, observation, verified, *, receipt=None):
        """Single atomic settlement shared by direct results and recovery."""
        def finish(value):
            current = next(c for c in value["calls"] if c["call_id"] == call["call_id"] and c["kind"] == "TOOL")
            if current["status"] not in {"INTENT", "UNKNOWN"}:
                raise CheckpointError("TOOL_CALL_ALREADY_SETTLED")
            failed = receipt is not None and receipt["execution_status"] == "FAILED"
            current.update(status="FAILED" if failed else "COMPLETED", observation=observation, response_sha256=digest(observation))
            if receipt is not None:
                current["reconciliation_receipt"] = receipt
            new = [(eid, node) for eid, node in verified if eid not in value["verified_evidence_ids"]]
            value["verified_evidence_ids"].extend(eid for eid, _ in new)
            value["completed_nodes"] = sorted(set(value["completed_nodes"]) | {node for _, node in new})
            action_sha = call["request_sha256"]
            value["same_no_progress_count"] = 0 if new else (value["same_no_progress_count"]+1 if value["last_action_sha256"] == action_sha else 1)
            value["last_action_sha256"] = action_sha
            value["observations"].append(observation)
            value.pop("pause_reason", None)
            value["status"] = "PAUSED_NO_PROGRESS" if value["same_no_progress_count"] >= 3 else "READY"
            if failed or call["tool"] == "request_review":
                value["status"] = "PAUSED_REVIEW"
                value["pause_reason"] = "CONFIRMED_TOOL_FAILURE_REQUIRES_REVIEW" if failed else "TOOL_REQUESTED_REVIEW"
            return value
        return self._update(snapshot, "TOOL_RECEIPT_RECONCILED" if receipt else "TOOL_RESULT_AND_CHECKPOINT_RECORDED", finish)

    def _execute_decision(self, snapshot):
        model_call = next(c for c in reversed(snapshot["calls"]) if c["kind"] == "MODEL")
        decision = model_call["decision"]
        if decision["action"] == "COMPLETE":
            status = "COMPLETED" if set(snapshot["required_nodes"]) <= set(snapshot["completed_nodes"]) else "PAUSED_POLICY"
            return self._pause(snapshot, status, "AGENT_FINISHED" if status == "COMPLETED" else "REQUIRED_EVIDENCE_NODES_INCOMPLETE")
        if decision["action"] == "REVIEW":
            return self._pause(snapshot, "PAUSED_REVIEW", decision["summary"])
        try:
            check_tool(decision, ToolAuthorization(**snapshot["tool_authorization"]), snapshot)
            if decision["tool"] not in self.tool_handlers:
                raise PolicyViolation("TOOL_HANDLER_NOT_CONNECTED")
        except PolicyViolation as error:
            return self._pause(snapshot, "PAUSED_POLICY", str(error))
        action_sha = digest({"tool": decision["tool"], "arguments": decision["arguments"]})
        call_id = model_call["call_id"] + ":tool"
        def intent(value):
            if any(c["call_id"] == call_id for c in value["calls"]):
                raise CheckpointError("TOOL_CALL_ALREADY_RECORDED_NO_REPLAY")
            value["calls"].append({"call_id": call_id, "kind": "TOOL", "status": "INTENT", "request_sha256": action_sha,
                                   "tool": decision["tool"], "arguments": decision["arguments"], "approval_id": value["tool_authorization"]["approval_id"]})
            value["status"] = "TOOL_INTENT"
            return value
        snapshot = self._update(snapshot, "TOOL_INTENT_PERSISTED", intent)
        context = {"research_id": snapshot["research_id"], "call_id": call_id, "request_sha256": action_sha, "mode": snapshot["mode"], "scientific_policy": snapshot["scientific_policy"]}
        try:
            result = self.tool_handlers[decision["tool"]](deepcopy(decision["arguments"]), context)
            observation = safe_observation(result)
            verified = []
            for evidence_id in observation.get("evidence_ids", []):
                if self.evidence_resolver is not None:
                    verified.append(verify_evidence(self.evidence_resolver, evidence_id, snapshot, snapshot["calls"][-1]))
        except Exception as error:
            def unknown(value):
                value["calls"][-1].update(status="UNKNOWN", error_class=type(error).__name__)
                value["status"], value["pause_reason"] = "PAUSED_TOOL_UNKNOWN", "RECONCILE_TOOL_SIDE_EFFECTS_NO_REPLAY"
                return value
            return self._update(snapshot, "TOOL_RECEIPT_UNCONFIRMED", unknown)
        return self._finish_tool(snapshot, snapshot["calls"][-1], observation, verified)

    def recover(self, research_id):
        value = self.store.load(research_id)
        return {"checkpoint": value, "recovery_action": "RECONCILE_ONLY" if any(c["status"] in {"INTENT", "UNKNOWN"} for c in value["calls"]) else "CONTINUE_FROM_CHECKPOINT",
                "repeat_external_call": False, "source": self.store.kind}

    def resume(self, research_id, review):
        value = self.store.load(research_id)
        if not isinstance(review, ResumeDecision) or review.approved is not True or not review.review_id or review.research_id != research_id or review.expected_revision != value["revision"]:
            raise PolicyViolation("EXPLICIT_CURRENT_REVIEW_REQUIRED")
        if value["status"] not in {"PAUSED_NO_PROGRESS", "PAUSED_REVIEW", "PAUSED_POLICY"} or any(c["status"] in {"INTENT", "UNKNOWN"} for c in value["calls"]):
            raise PolicyViolation("STATE_REQUIRES_RECONCILIATION_OR_NEW_CONFIGURATION")
        def change(snapshot):
            snapshot["status"], snapshot["same_no_progress_count"] = "READY", 0
            snapshot["resume_review_id"] = review.review_id
            return snapshot
        return self._update(value, "EXPLICIT_REVIEW_RESUME", change)
