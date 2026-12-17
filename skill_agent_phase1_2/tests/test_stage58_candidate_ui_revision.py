from copy import deepcopy
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException

from skill_agent_phase1_2.backend import m22_candidate_ui_revision as ui
from skill_agent_phase1_2.backend.m22_fresh_grant import require


def reviewed_candidate():
    pin = "a" * 64
    commit = "b" * 40
    old_files = {ui.OVERLAY: "c" * 40, "protected-science.py": "d" * 40}
    new_files = {**old_files, ui.OVERLAY: "e" * 40, ui.LABELS: "f" * 40, ui.REPORT_PNG: "9" * 40}
    now = datetime.now(timezone.utc)
    g = {"research_id": "study", "anchor_id": "fixed-reference", "sha256": pin,
         "expires_at": (now + timedelta(hours=1)).isoformat(),
         "analysis_binding": {"run_id": "run", "pose_id": "pose", "u1_sha256": pin,
                              "approved_at": (now - timedelta(hours=2)).isoformat()}}
    identity = {"release_commit": commit, "research_id": "study", "run_id": "run", "pose_id": "pose",
                "anchor_id": "fixed-reference", "grant_sha256": pin, "u1_sha256": pin}
    browser = {**identity, "schema": "assign.stage58.readonly-ui-journey.v1", "status": "PASS",
               "scope": "STAGED_WEB_READONLY_CANDIDATE", "operator": "browser_operator", "browser": "Chrome/145",
               "api_commit": "a" * 40, "writes": [], "errors": [], "checks": {k: True for k in ui.BROWSER_CHECKS},
               "raw_receipt_sha256": "1" * 64, "completed_at": (now - timedelta(minutes=2)).isoformat()}
    review = {**identity, "schema": "assign.stage58.candidate-ui-review.v1", "decision": "APPROVE_PINNED_UI_DELTA",
              "original_ui_git_blobs": old_files, "reviewed_ui_git_blobs": new_files, "browser_receipt_sha256": "2" * 64,
              "regression_sha256": "3" * 64, "prestart_audit_sha256": "4" * 64, "reviewer": "independent_reviewer",
              "lossless_png_verified": True, "upload_limit_unchanged": True,
              "completed_at": (now - timedelta(minutes=1)).isoformat()}
    evidence = {"reviewed_ui_git_blobs": new_files, "browser_receipt_sha256": "2" * 64,
                "independent_review_sha256": "5" * 64, "regression_sha256": "3" * 64, "prestart_audit_sha256": "4" * 64}
    downloads = [{"name": n, "sha256": pin} for n in ("Original", "Aligned")]
    raw = {"scope": "staged", "status": "PASS", "commit": commit, "api_commit": "a" * 40, "browser": "145",
           "writes": [], "errors": [], "refresh_restored": True, "source_build_verified": True,
           "frames": [{"id": i, "mode": m, "screen_sha256": pin, "downloads": downloads if i != "historical" else []}
                      for i, m in (("historical", "GLOBAL"), ("native-global", "GLOBAL"), ("native-pocket", "POCKET"))]}
    return old_files, g, commit, evidence, browser, review, raw


def evaluate(case):
    original, grant, deployed, proof, browser, reviewer, raw = case
    sources = {("ASSIGN_M22_STAGE58_REVISED_UI_BROWSER_FILE", "2"*64): browser,
               ("ASSIGN_M22_STAGE58_REVISED_UI_REVIEW_FILE", "5"*64): reviewer,
               ("ASSIGN_M22_STAGE58_REVISED_UI_RAW_FILE", "1"*64): raw}
    return ui.verified_files(proof, original, grant, deployed, lambda name, pin: sources[name, pin], require)


def test_scoped_ui_revision_returns_exact_files_for_startup_verification():
    case = reviewed_candidate()
    assert evaluate(case) == case[3]["reviewed_ui_git_blobs"]


@pytest.mark.parametrize("document,key,value", [
    (4, "pose_id", "other-pose"), (5, "run_id", "other-run"), (5, "grant_sha256", "e"*64),
    (4, "scope", "PRODUCTION"), (4, "checks", {}), (4, "writes", ["POST"]),
    (5, "reviewer", "browser_operator"), (5, "lossless_png_verified", False),
    (5, "upload_limit_unchanged", False), (5, "browser_receipt_sha256", "e"*64),
    (5, "completed_at", "2050-01-01T00:00:00+00:00"),
    (6, "errors", ["browser error"]), (6, "frames", []), (6, "source_build_verified", False),
    (6, "scope", "isolated"), (6, "commit", "a"*40),
])
def test_rejects_out_of_scope_or_unverified_revision(document, key, value):
    case = reviewed_candidate()
    case[document][key] = value
    with pytest.raises(HTTPException):
        evaluate(case)


def test_protected_science_hash_cannot_be_replaced_or_dropped_and_dependencies_must_be_bound():
    for key, action in [("protected-science.py", "change"), ("protected-science.py", "remove"),
                        (ui.LABELS, "remove"), (ui.REPORT_PNG, "remove"), ("unreviewed.py", "change")]:
        case = list(deepcopy(reviewed_candidate()))
        changed = dict(case[3]["reviewed_ui_git_blobs"])
        if action == "remove":
            del changed[key]
        else:
            changed[key] = "0" * 40
        case[3]["reviewed_ui_git_blobs"] = case[5]["reviewed_ui_git_blobs"] = changed
        with pytest.raises(HTTPException):
            evaluate(case)
