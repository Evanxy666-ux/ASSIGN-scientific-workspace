"""Unregistered M2.3B decision contract. Inputs are server-verified observations.

This module provides no executor, authorization, ledger or network capability.
The existing native service owns scientific jobs and their immutable results.
"""
from dataclasses import dataclass

from ..scientific.contracts import digest
from ..scientific import geometry_contacts as geometry, m2_contact_methods as methods


@dataclass(frozen=True)
class ContactScope:
    research_id: str
    dataset_version: str
    run_id: str
    native_pose_id: str
    reference_pose_id: str
    native_method_key: str
    reference_result_sha256: str


def _method_availability(scope: ContactScope, *, observed_scope: ContactScope, preflight: dict,
            saved_thresholds: frozenset, reference_verified: bool, ledger_state: str,
            granted: bool) -> str:
    """Determine one method availability status for one exact pair.

    The caller must obtain observed_scope, reference verification and saved rows
    from the scoped scientific repository. A missing or partial ledger is UNKNOWN.
    """
    if (scope != observed_scope or scope.native_pose_id == scope.reference_pose_id
            or not all((scope.research_id, scope.dataset_version, scope.run_id, scope.native_pose_id,
                        scope.reference_pose_id, scope.native_method_key, scope.reference_result_sha256))
            or preflight.get("research_id") != scope.research_id
            or preflight.get("pose_id") != scope.native_pose_id
            or preflight.get("idempotency_key_sha256") != scope.native_method_key
            or preflight.get("method") != methods.DISTANCE):
        return "BLOCK_SCOPE"
    if reference_verified is not True or preflight.get("qualification") != "QUALIFIED":
        return "BLOCK_QUALIFICATION"
    if not saved_thresholds <= frozenset(geometry.THRESHOLDS):
        return "BLOCK_SCOPE"
    state = preflight.get("execution_status")
    result_sha, evidence_id = preflight.get("result_artifact_sha256"), preflight.get("evidence_id")
    has_result = bool(result_sha and evidence_id)
    if bool(result_sha) != bool(evidence_id):
        return "RECONCILE"
    if ledger_state not in {"CLEAR", "ACCOUNTED", "VERIFIED_PRESTART"}:
        return "RECONCILE"
    if state == "CACHED" and has_result:
        if ledger_state == "VERIFIED_PRESTART":
            return "RECONCILE"
        if saved_thresholds == frozenset(geometry.THRESHOLDS):
            return "READ_EXISTING_COMPARISON"
        return "COMPLETE_PAIR_FROM_SAVED_RESULTS" if granted is True else "AWAIT_AUTHORIZATION"
    if (state != "NOT_STARTED" or has_result or preflight.get("task_id")
            or saved_thresholds or ledger_state == "ACCOUNTED"):
        return "RECONCILE"
    if granted is not True:
        return "AWAIT_AUTHORIZATION"
    if ledger_state == "VERIFIED_PRESTART":
        return "RECOVER_ORIGINAL_TASK"
    return "REQUEST_ONE_NATIVE_DISTANCE"


@dataclass(frozen=True)
class ActionMenu:
    observation_id: str
    method_status: str
    actions: tuple[str, ...]


def permitted_actions(scope: ContactScope, *, agent_run_id: str, objective_version: str,
                      source_receipt: dict, observed_scope: ContactScope, preflight: dict,
                      saved_thresholds: frozenset, reference_verified: bool, ledger_state: str,
                      granted: bool) -> ActionMenu:
    """Publish selectable actions and the digest of the exact local observation.

    source_receipt is an independently verified server receipt. For a completed
    task it includes job/operation/terminal IDs and result artifact references.
    Parsing model output or polling this plan never reserves or starts work.
    """
    if not (agent_run_id and objective_version and source_receipt.get("receipt_id")):
        raise ValueError("SCOPED_OBSERVATION_RECEIPT_REQUIRED")
    method = _method_availability(scope, observed_scope=observed_scope, preflight=preflight,
                                  saved_thresholds=saved_thresholds, reference_verified=reference_verified,
                                  ledger_state=ledger_state, granted=granted)
    actions = ["STOP", "ASK_RESEARCHER"]
    if method != "BLOCK_SCOPE":
        actions.append("READ_SCOPED_EVIDENCE")
    if method == "RECONCILE":
        actions.append("RECONCILE_EXISTING_OPERATION")
    if method in {"REQUEST_ONE_NATIVE_DISTANCE", "COMPLETE_PAIR_FROM_SAVED_RESULTS",
                  "READ_EXISTING_COMPARISON", "RECOVER_ORIGINAL_TASK"}:
        if method == "RECOVER_ORIGINAL_TASK" and not (source_receipt.get("operation_id")
                                                      and source_receipt.get("task_id")):
            method = "RECONCILE"
            actions.append("RECONCILE_EXISTING_OPERATION")
        else:
            actions.append(method)
    source = [scope, observed_scope, agent_run_id, objective_version, source_receipt, preflight,
              sorted(saved_thresholds), reference_verified, ledger_state, granted, method, actions]
    return ActionMenu(digest(source), method, tuple(actions))


def validate_choice(menu: ActionMenu, proposal: dict) -> str:
    """Accept one offered model choice for this observation; no side effects."""
    if set(proposal) != {"action", "observation_id"} or proposal["observation_id"] != menu.observation_id:
        raise ValueError("STALE_OR_INVALID_OBSERVATION")
    if proposal["action"] not in menu.actions:
        raise ValueError("ACTION_NOT_OFFERED")
    return proposal["action"]
