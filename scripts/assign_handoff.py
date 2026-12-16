"""Shared M3-family handoff binding checks for audited release operations."""
import os
from pathlib import Path
import re


DEFAULT_STATE = Path("D:/ASSIGN/qa/v082-biological-english-showcase-handoff/handoff_state.json")


def handoff_path(default=DEFAULT_STATE, explicit=None):
    return Path(explicit or os.environ.get("ASSIGN_HANDOFF_STATE") or default)


def valid_phase(state, phase):
    if state.get("schema_version") == "1.2":
        return phase in {"PHASE_A", "PHASE_B"}
    config = state.get("config")
    phases = config.get("phases") if isinstance(config, dict) else None
    return state.get("schema_version") == "2.0" and isinstance(phases, list) and (
        isinstance(phase, str) and phase in phases and all(isinstance(value, str) for value in phases)
    )


def approved(state, *, status, next_gate, reviewed_gate, phase, commit, tree, manifest):
    """Require the exact approved submission, present lease and independent verdict."""
    try:
        lock, review, submission = (state[key] for key in ("approved_artifact_lock", "agy_review", "codex_submission"))
        v2 = state["schema_version"] == "2.0"
        return (
            valid_phase(state, phase)
            and state["phase"] == phase
            and state["status"] == review["verdict"] == status
            and state["gate"] == next_gate
            and state["active_owner"] == "CODEX"
            and (not v2 or (state.get("active_lease_id") and
                           submission["submitted_with_lease_id"] == state["active_lease_id"]))
            and review["reviewed_gate"] == submission["gate"] == reviewed_gate
            and lock["approved_phase"] == review["reviewed_phase"] == submission["phase"] == phase
            and lock["commit_sha"] == review["reviewed_commit_sha"] == submission["commit_sha"] == commit
            and re.fullmatch("[a-f0-9]{40}", commit) is not None
            and lock["tree_sha"] == submission["tree_sha"] == tree
            and (review.get("approved_tree_sha") if v2 else (review.get("approved_tree_sha") or tree)) == tree
            and re.fullmatch("[a-f0-9]{40}", tree) is not None
            and lock["release_manifest_sha256"] == review["release_manifest_sha256"] == submission["release_manifest_sha256"] == manifest
            and re.fullmatch("[a-f0-9]{64}", manifest) is not None
        )
    except (KeyError, TypeError, ValueError):
        return False

