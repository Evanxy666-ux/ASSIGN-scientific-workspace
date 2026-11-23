"""Fixed tools accept registered identifiers, never paths, code or grants."""
from copy import deepcopy

CATALOG = {
    "inspect_task": {},
    "search_incident_knowledge": {"fingerprint_id": "id"},
    "get_verified_playbook": {"playbook_id": "id"},
    "list_capabilities": {},
    "observe_node": {"node_id": "id"},
    "plan_construct": {"target_id": "id"},
    "propose_derivatives": {"parent_id": "id"},
    "plan_target_fishing": {"panel_id": "id", "molecule_id": "id"},
    "execute_registered_node": {"node_id": "id"},
    "preflight_registered_node": {"node_id": "id"},
    "propose_evaluation": {"batch_id": "id", "policy_id": "id", "mode_id": "id"},
    "reconcile_registered_job": {"node_id": "id"},
    "generate_report": {"node_id": "id"},
    "inspect_evaluation_plan": {"plan_id": "id"},
    "continue_verified_handoff": {"handoff_id": "id", "approval_id": "id"},
    "enqueue_approved_generation": {"source_run_id": "id", "request_artifact_id": "id", "approval_id": "id"},
    "inspect_research_execution": {"root_id": "id"},
    "inspect_scientific_preflight": {"preflight_revision": "id"},
    "compare_preflight_constructs": {"preflight_revision": "id"},
    "verify_preflight_materials": {"preflight_revision": "id"},
    "queue_research_local_dependencies": {"root_id": "id", "run_id": "id"},
    "queue_research_gpu_slot": {"root_id": "id", "slot_id": "id", "task_id": "id"},
    "start_research_syncraft_batch": {"root_id": "id", "batch_id": "id"},
    "assess_research_objective": {"root_id": "id"},
    "inspect_candidate_recommendation": {"recommendation_id": "id"},
    "inspect_optimization_portfolio": {"portfolio_id": "id"},
    "request_review": {"reason": "text"},
}


def tool_schemas(allowed=None):
    allowed = set(CATALOG if allowed is None else allowed)
    return [{"name": name, "input_schema": {"type": "object", "additionalProperties": False, "required": list(fields),
              "properties": {k: {"type": "string", "maxLength": 120 if kind == "id" else 600} for k, kind in fields.items()}}}
            for name, fields in CATALOG.items() if name in allowed]


def default_capabilities():
    return {"tool_schemas": tool_schemas(), "shell": False, "python_eval": False, "authorization_grant": False,
            "threshold_modification": False, "file_overwrite": False, "external_execution_default": "DISABLED"}
