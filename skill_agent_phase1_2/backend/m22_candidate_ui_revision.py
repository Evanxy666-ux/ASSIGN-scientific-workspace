"""Operator-reviewed Stage 5–8 candidate UI revisions under the existing scientific grant."""
import re
from datetime import datetime, timezone

SCHEMA = "assign.stage58.same-grant-ui-repair.v2"
OVERLAY = "skill_agent_phase1_2/web/components/local-science/binding-overlay.tsx"
LABELS = "skill_agent_phase1_2/web/lib/saved-frame-options.ts"
REPORT_PNG = "skill_agent_phase1_2/web/lib/report-png.ts"
BROWSER_CHECKS = {
    "candidate_source_build", "original_u1_controls", "three_frame_choices",
    "frame_members_and_metrics", "original_and_aligned_download_hashes",
    "refresh_restored", "same_research_scope",
}


def verified_files(evidence, original, grant, deployed, read_proof, require):
    """Pin a reviewed display-only delta, preserving all other original U1 sources."""
    reason = "FRESH_ANALYSIS_REVISED_UI_EVIDENCE"
    revised = evidence.get("reviewed_ui_git_blobs")
    require(isinstance(revised, dict) and set(revised) == set(original) | {LABELS, REPORT_PNG}
            and OVERLAY in original and revised[OVERLAY] != original[OVERLAY]
            and all(isinstance(v, str) and re.fullmatch("[0-9a-f]{40}", v) for v in revised.values())
            and all(revised[k] == old for k, old in original.items() if k != OVERLAY), reason)
    browser_sha = evidence.get("browser_receipt_sha256")
    require(isinstance(browser_sha, str) and re.fullmatch("[0-9a-f]{64}", browser_sha), reason)
    browser = read_proof("ASSIGN_M22_STAGE58_REVISED_UI_BROWSER_FILE", browser_sha)
    reviewer = read_proof("ASSIGN_M22_STAGE58_REVISED_UI_REVIEW_FILE", evidence["independent_review_sha256"])
    binding = grant["analysis_binding"]
    identity = {"release_commit": deployed, "grant_sha256": grant["sha256"],
                "u1_sha256": binding["u1_sha256"], "research_id": grant["research_id"],
                "run_id": binding["run_id"], "pose_id": binding["pose_id"], "anchor_id": grant["anchor_id"]}
    require(all(record.get(k) == v for record in (browser, reviewer) for k, v in identity.items()), reason)
    require(browser.get("schema") == "assign.stage58.readonly-ui-journey.v1"
            and browser.get("status") == "PASS"
            and browser.get("scope") in {"ISOLATED_CANDIDATE_RESTORE", "STAGED_WEB_READONLY_CANDIDATE"}
            and isinstance(browser.get("operator"), str) and bool(browser["operator"].strip())
            and isinstance(browser.get("browser"), str) and browser["browser"].startswith("Chrome/")
            and isinstance(browser.get("api_commit"), str) and re.fullmatch("[0-9a-f]{40}", browser["api_commit"])
            and browser.get("writes") == [] and browser.get("errors") == []
            and browser.get("checks") == {k: True for k in BROWSER_CHECKS}
            and re.fullmatch("[0-9a-f]{64}", browser.get("raw_receipt_sha256") or ""), reason)
    raw = read_proof("ASSIGN_M22_STAGE58_REVISED_UI_RAW_FILE", browser["raw_receipt_sha256"])
    frames = raw.get("frames")
    scopes = {"isolated": "ISOLATED_CANDIDATE_RESTORE", "staged": "STAGED_WEB_READONLY_CANDIDATE"}
    require(raw.get("status") == "PASS" and raw.get("commit") == deployed
            and scopes.get(raw.get("scope")) == browser["scope"] and raw.get("api_commit") == browser["api_commit"]
            and "Chrome/" + str(raw.get("browser")) == browser["browser"]
            and raw.get("writes") == [] and raw.get("errors") == []
            and raw.get("refresh_restored") is True and raw.get("source_build_verified") is True
            and isinstance(frames, list) and sorted(row["mode"] for row in frames) == ["GLOBAL", "GLOBAL", "POCKET"]
            and len({row["id"] for row in frames}) == 3
            and all(re.fullmatch("[0-9a-f]{64}", row.get("screen_sha256") or "") for row in frames)
            and sum(bool(row.get("downloads")) for row in frames) == 2
            and all({v["name"] for v in row["downloads"]} == {"Original", "Aligned"} and
                    all(re.fullmatch("[0-9a-f]{64}", v["sha256"]) for v in row["downloads"])
                    for row in frames if row.get("downloads")), reason)
    require(reviewer.get("schema") == "assign.stage58.candidate-ui-review.v1"
            and reviewer.get("decision") == "APPROVE_PINNED_UI_DELTA"
            and reviewer.get("original_ui_git_blobs") == original
            and reviewer.get("reviewed_ui_git_blobs") == revised
            and reviewer.get("browser_receipt_sha256") == browser_sha
            and reviewer.get("regression_sha256") == evidence["regression_sha256"]
            and reviewer.get("lossless_png_verified") is True and reviewer.get("upload_limit_unchanged") is True
            and reviewer.get("prestart_audit_sha256") == evidence["prestart_audit_sha256"]
            and isinstance(reviewer.get("reviewer"), str) and bool(reviewer["reviewer"].strip())
            and reviewer["reviewer"] != browser["operator"], reason)
    start, end = (datetime.fromisoformat(v) for v in (binding["approved_at"], grant["expires_at"]))
    seen, signed = (datetime.fromisoformat(report["completed_at"]) for report in (browser, reviewer))
    require(all(dt.tzinfo is not None for dt in (start, end, seen, signed))
            and start <= seen <= signed < end and signed <= datetime.now(timezone.utc), reason)
    return revised
