"""Validate the explicit independent acceptance and project-progress seats in the shared account."""
import hashlib

from . import m23_reviewed_scope as scope

VERSION = "assign.m23.independent-delivery-grant.v1"
PROJECT_TARGET = "检查当前研究做到哪一步了，有哪些任务卡住？能安全恢复的请处理，完成后告诉我依据和下一步。"
PROJECT_LIMIT = {"max_calls":10, "input_bound":16384, "output_bound":1000}
PROJECT_VIEWS = {("P","ror1","project_progress"), ("P","p2y14r","project_recovery")}
A_VIEWS = {("A","ror1","before"), ("A","p2y14r","before"), ("A","p2y14r","after")}


def validate(grant, selected, track):
    from . import m23_ab_scope as authority
    from .m23_ab_holds import validate_holds

    require = scope.require
    parent, parent_pin = scope.read_pinned("ASSIGN_M23_AB_PARENT_GRANT")
    require(parent_pin == grant["parent_grant_sha256"] and parent.get("version") == "assign.m23.ab-grant.v4"
            and parent["revision"] == 1 and parent["campaign"] == authority.name(1)
            and grant["revision"] >= 6, "DELIVERY_PARENT_MISMATCH")
    frozen = {"family","mode","studies","dataset_versions","objective_sha256","approved_at","expires_at",
              "currency","family_micro_cny","max_concurrency","historical","provider","endpoint","model","credential_reference"}
    require(all(grant[k] == parent[k] for k in frozen) and
            all(grant["inputs"].get(k) == v for k,v in parent["inputs"].items()), "DELIVERY_PARENT_CHANGED")
    expected = A_VIEWS if track == "A" else PROJECT_VIEWS
    require(selected == expected, "DELIVERY_NAMED_CASES_ONLY")
    holds = grant["independent_unknown_holds"]
    require(isinstance(holds,list) and len(holds) == 2, "DELIVERY_TWO_ORIGINAL_HOLDS_REQUIRED")
    # The independent re-acceptance is an explicit exception for its own new Run only.
    # Both original requests remain ineligible everywhere, including inside their successors.
    validate_holds(grant,set())
    require({(h["track"],h["study"],h["view"]) for h in holds} ==
            {("A","ror1","before"),("A","p2y14r","before")}, "DELIVERY_ORIGINAL_HOLDS_MISMATCH")
    require(len({h["prompt_sha256"] for h in holds}) == 2 and len({h["run_id"] for h in holds}) == 2,
            "DELIVERY_ORIGINAL_HOLDS_MISMATCH")
    cases = {(c["track"],c["study"],c["view"]):c for c in grant["cases"]}
    if track == "P":
        require(not grant["repairs"], "DELIVERY_PROJECT_NO_SCIENCE_RETRY")
        registry, project_pin = scope.read_pinned("ASSIGN_M23_PROJECT_SCOPE")
        require(registry.get("schema") == "assign.project-progress.sources.v1"
                and project_pin == grant["inputs"]["scope_p_sha256"], "DELIVERY_PROJECT_SCOPE_MISMATCH")
        for (_,study,view), case in cases.items():
            source = registry["studies"].get(grant["studies"][study],{})
            require(source.get("view") == view and source.get("dataset_version") == case["dataset_version"]
                    and case["objective_sha256"] == hashlib.sha256(PROJECT_TARGET.encode()).hexdigest(),
                    "DELIVERY_PROJECT_DATA_OR_GOAL_MISMATCH")
        return
    require(grant["track_sites"]["A"]["release_sha"] != parent["track_sites"]["A"]["release_sha"],
            "DELIVERY_NEW_BUILD_REQUIRED")
    repairs = grant["repairs"]
    require(isinstance(repairs,list) and len(repairs)==3, "DELIVERY_INDEPENDENT_REVIEW_REQUIRED")
    keys = {"track","study","view","reason","prior_run_id","prior_invocation_id","prior_campaign","prior_grant_sha256",
            "source_receipt_sha256","acceptance_protocol_sha256"}
    checked = set()
    for item in repairs:
        require(isinstance(item,dict) and set(item)==keys, "DELIVERY_INDEPENDENT_REVIEW_REQUIRED")
        key = item["track"], item["study"], item["view"]
        require(key in cases and key not in checked and scope.canonical_uuid(item["prior_run_id"])
                and all(scope.hex_digest(item[x]) for x in ("source_receipt_sha256","acceptance_protocol_sha256","prior_grant_sha256"))
                and item["prior_campaign"].startswith(authority.FAMILY+".") and item["prior_campaign"] != grant["campaign"],
                "DELIVERY_INDEPENDENT_REVIEW_REQUIRED")
        checked.add(key)
        if item["view"]=="before":
            prior=next(h for h in holds if h["study"]==item["study"])
            require(item["reason"]=="independent_unknown_acceptance" and item["prior_run_id"]==prior["run_id"]
                    and item["prior_invocation_id"]==prior["invocation_id"] and item["prior_campaign"]==prior["campaign"]
                    and item["prior_grant_sha256"]==prior["grant_sha256"]
                    and item["source_receipt_sha256"]==prior["local_reconciliation_sha256"],
                    "DELIVERY_UNKNOWN_PREDECESSOR_MISMATCH")
        else:
            require(item["reason"]=="affected_acceptance" and item["prior_invocation_id"] is None,
                    "DELIVERY_AFFECTED_COMPLETE_REQUIRED")


def bind_prior(c, grant, track, rid, view, run_id):
    from .m23_ab_holds import verify_abandoned
    for h in grant["independent_unknown_holds"]:
        verify_abandoned(c,h,grant["studies"][h["study"]])
        entry = c.execute("SELECT invocation_id::text, prompt_sha, reserved_micro FROM m23_ab_fenced_run "
                          "WHERE run_id=%s",(h["run_id"],)).fetchone()
        scope.require(entry and entry["invocation_id"]==h["invocation_id"] and entry["prompt_sha"]==h["prompt_sha256"]
                      and entry["reserved_micro"]==h["reserved_micro"] and str(run_id)!=h["run_id"],
                      "DELIVERY_ORIGINAL_WRITER_FENCE_REQUIRED",409)
    if track=="P":
        scope.require(not c.execute("SELECT 1 FROM m23_ab_case WHERE track='P' AND research_id=%s AND view_name=%s",
                                    (rid,view)).fetchone(),"AB_EXISTING_CASE_REQUIRES_REVIEWED_REPAIR",409)
        return None
    item=next((i for i in grant["repairs"] if i["view"]==view and grant["studies"][i["study"]]==str(rid)),None)
    scope.require(item,"DELIVERY_INDEPENDENT_REVIEW_REQUIRED")
    prior=item["prior_run_id"]
    existing=c.execute("SELECT case_state,campaign,grant_sha FROM m23_ab_case WHERE run_id=%s "
                       "AND track=%s AND research_id=%s AND view_name=%s",(prior,track,rid,view)).fetchone()
    expected="OPEN" if item["reason"]=="independent_unknown_acceptance" else "COMPLETE"
    scope.require(existing and existing["campaign"]==item["prior_campaign"]
                  and existing["grant_sha"]==item["prior_grant_sha256"] and existing["case_state"]==expected
                  and not c.execute("SELECT 1 FROM m23_ab_case WHERE prior_run_id=%s",(prior,)).fetchone(),
                  "DELIVERY_PRIOR_ALREADY_USED_OR_INVALID",409)
    return prior
