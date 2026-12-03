"""Allow an explicitly bound candidate presentation to reopen completed progress runs."""
import os
import re

from . import m23_ab_scope as grants
from . import m23_project_progress_data as science
from .m23_reviewed_scope import canonical_uuid, hex_digest, read_pinned, require


def review_admission(settings, rid, view):
    """Return an admission decision with a funding pin. A historical binding never creates a run."""
    mode = "ASSIGN_M23_PROJECT_READ_BINDING"
    if not any(os.environ.get(mode + suffix) for suffix in ("_FILE", "_SHA256")):
        _, pin = grants.authorized(settings, "P", rid, view)
        return {"grant_sha256": pin, "registered_run_id": None, "may_create": True, "mode": "ACTIVE_GRANT"}
    binding, _ = read_pinned(mode)
    previous, pin = read_pinned("ASSIGN_M23_AB_GRANT")
    approval, approval_pin = read_pinned("ASSIGN_M23_AB_OPERATOR_APPROVAL")
    require(binding.get("schema") == "assign.project.completed-run-binding.v1" and
            binding.get("decision") == "HISTORY_ONLY" and previous.get("mode") == "candidate" and
            previous.get("campaign") == binding.get("campaign") and
            pin == binding.get("original_grant_sha256") and approval_pin == binding.get("original_approval_sha256") and
            approval == {"version": "assign.m23.ab-activation.v4", "family": previous.get("family"),
                         "mode": "candidate", "decision": "APPROVED", "campaign": previous.get("campaign"),
                         "grant_sha256": pin}, "PROJECT_HISTORY_ORIGINAL_APPROVAL_MISMATCH")
    site = previous.get("track_sites", {}).get("P", {})
    release = os.environ.get("ASSIGN_RELEASE_SHA", "")
    web_id = os.environ.get("ASSIGN_M23_AB_WEB_BUILD_ID", "")
    require(settings.origin == site.get("origin") == "http://127.0.0.1:43770" and
            settings.api_host == site.get("api_host") == "127.0.0.1:43771" and site.get("science_pg_port") == 43772 and
            re.fullmatch("[0-9a-f]{40}", release) and binding.get("release_sha") == release and
            release != site.get("release_sha") and binding.get("original_release_sha") == site.get("release_sha") and
            web_id and binding.get("web_build_id") == web_id and
            hex_digest(binding.get("source_scope_sha256")) and
            binding["source_scope_sha256"] == previous.get("inputs", {}).get("scope_p_sha256") ==
            os.environ.get("ASSIGN_M23_PROJECT_SCOPE_SHA256") and
            binding.get("limits") == {"new_runs": 0, "model_calls": 0, "scientific_writes": 0},
            "PROJECT_HISTORY_SITE_MISMATCH")
    rid = str(rid)
    expected = {(previous["studies"][row["study"]], row["view"], row["dataset_version"])
                for row in previous.get("cases", []) if row.get("track") == "P"}
    records = binding.get("completed_runs")
    require(isinstance(records,list) and len(records) == len(expected) == 2 and
            all(isinstance(row,dict) and canonical_uuid(row.get("run_id")) and row.get("status")=="COMPLETE"
                and type(row.get("calls")) is int and row["calls"] > 0 for row in records) and
            {(row.get("study_id"),row.get("view"),row.get("dataset_version")) for row in records} == expected and
            len({row["run_id"] for row in records}) == 2, "PROJECT_HISTORY_NAMED_RUNS_REQUIRED")
    row = next((row for row in records if (row["study_id"],row["view"]) == (rid,view)),None)
    require(row is not None and science.scope_for(settings,rid) == {"view":view,"dataset_version":row["dataset_version"]},
            "PROJECT_HISTORY_STUDY_SCOPE_MISMATCH")
    from .m23_project_agent import control
    with control(settings,read=True) as c:
        source = c.execute("""SELECT id::text AS run_id FROM m23_project_run
            WHERE id=%s AND study_id=%s AND grant_sha=%s AND view_name=%s AND state->>'study'=%s
            AND state->>'grant_sha'=%s AND state->>'view'=%s AND state->>'version'=%s
            AND state->>'status'='COMPLETE' AND jsonb_array_length(state->'calls')=%s""",
            (row["run_id"],rid,pin,view,rid,pin,view,row["dataset_version"],row["calls"])).fetchone()
    require(source and source["run_id"] == row["run_id"], "PROJECT_HISTORY_ORIGINAL_RUN_MISMATCH")
    return {"grant_sha256":pin, "registered_run_id":row["run_id"], "may_create":False, "mode":"READ_ONLY_ARCHIVE"}
