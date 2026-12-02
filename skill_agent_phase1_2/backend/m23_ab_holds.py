"""Permit independent local work while reviewed, abandoned dispatches remain fully reserved."""
from . import m23_reviewed_scope as scope

HOLD_FIELDS = {"run_id", "invocation_id", "campaign", "step_key", "track", "study", "view", "grant_sha256",
               "prompt_sha256", "reserved_micro", "local_reconciliation_sha256"}

def validate_holds(grant, selected):
    holds = grant["independent_unknown_holds"]
    scope.require(isinstance(holds, list) and len(holds) <= 2, "AB_UNREVIEWED_UNKNOWN_HOLD")
    ids = set()
    for h in holds:
        scope.require(isinstance(h,dict) and set(h)==HOLD_FIELDS
                      and h["track"] == "A" and h["study"] in grant["studies"] and h["view"] in {"before","after"}
                      and all(scope.canonical_uuid(h[k]) for k in ("run_id","invocation_id"))
                      and all(scope.hex_digest(h[k]) for k in ("grant_sha256","prompt_sha256","local_reconciliation_sha256"))
                      and isinstance(h["step_key"],str) and h["step_key"].startswith("A:")
                      and type(h["reserved_micro"]) is int and h["reserved_micro"] > 0
                      and h["campaign"].startswith(grant["family"]+".")
                      and h["campaign"] != grant["campaign"], "AB_INVALID_UNKNOWN_HOLD")
        scope.require(h["invocation_id"] not in ids, "AB_DUPLICATE_UNKNOWN_HOLD")
        ids.add(h["invocation_id"])
        scope.require((h["track"],h["study"],h["view"]) not in selected, "AB_UNKNOWN_CASE_MUST_REMAIN_SEALED")

def verify_abandoned(c, h, research_id):
    # Only a fully reserved, unreplayable A request with its own confirmed local STOP is eligible.
    # No row is changed. The provider charge and final provider status stay unknown.
    row = c.execute("""
        SELECT x.id::text AS id, x.run_id::text AS run_id, x.step_key, x.prompt_sha, x.reserved_micro,
               b.campaign, b.grant_sha, b.track, b.view_name, b.research_id::text AS rid,
               x.settled_at, e.created_at AS stopped_at
        FROM m23_ab_call x JOIN m23_ab_case b ON b.run_id=x.run_id
        JOIN m23_agent_invocation i ON i.id=x.id AND i.run_id=x.run_id AND i.campaign=b.campaign
        JOIN m23_agent_run r ON r.id=x.run_id AND r.research_id=b.research_id AND r.campaign=b.campaign
                            AND r.view_name=b.view_name AND r.grant_sha=b.grant_sha
        JOIN LATERAL (SELECT action,record,created_at FROM m23_agent_event WHERE run_id=r.id
                      ORDER BY revision DESC LIMIT 1) e ON true
        WHERE x.id=%s AND x.state='UNKNOWN' AND i.state='UNKNOWN' AND b.case_state='OPEN'
          AND x.charged_micro=x.reserved_micro AND i.reserve_micro_cny=x.reserved_micro
          AND x.prompt_sha=i.prompt_sha AND x.step_key='A:' || i.ordinal::text
          AND x.input_tokens IS NULL AND x.output_tokens IS NULL AND x.response_sha IS NULL
          AND i.accounting IS NULL AND i.response_sha IS NULL
          AND r.state->>'status'='RECONCILE' AND r.state->>'reason'='AGENT_PROVIDER_UNKNOWN_NO_RESEND'
          AND r.state->>'pending'=x.id::text AND r.state->>'received' IS NULL
          AND e.action='STOP' AND e.record->>'reason'='AGENT_PROVIDER_UNKNOWN_NO_RESEND'
          AND x.settled_at IS NOT NULL AND now()>e.created_at+interval '45 seconds'
        """, (h["invocation_id"],)).fetchone()
    scope.require(row and row["id"] == h["invocation_id"] and row["run_id"] == h["run_id"]
                  and row["track"] == h["track"] and row["rid"] == research_id and row["view_name"] == h["view"]
                  and row["campaign"] == h["campaign"] and row["grant_sha"] == h["grant_sha256"]
                  and row["step_key"] == h["step_key"] and row["prompt_sha"] == h["prompt_sha256"]
                  and row["reserved_micro"] == h["reserved_micro"], "AB_UNKNOWN_HOLD_RECONCILIATION_MISMATCH",409)
    return row

def admit_independent(c, grant, balance, run_id, track, rid, view):
    holds = grant.get("independent_unknown_holds", [])
    for h in holds:
        failed_rid = grant["studies"][h["study"]]
        independent = any(i["reason"]=="independent_unknown_acceptance" and i["prior_run_id"]==h["run_id"]
                          and i.get("prior_invocation_id")==h["invocation_id"] and i["track"]==track
                          and grant["studies"][i["study"]]==rid and i["view"]==view
                          for i in grant.get("repairs",[]) if grant.get("version")=="assign.m23.independent-delivery-grant.v1")
        scope.require(run_id != h["run_id"] and (independent or (track,rid,view) != (h["track"],failed_rid,h["view"])) ,
                      "AB_UNKNOWN_CASE_MUST_REMAIN_SEALED",409)
        verify_abandoned(c, h, failed_rid)
    scope.require(balance["unsettled"] == len(holds), "AB_PREVIOUS_CALL_REQUIRES_RECONCILIATION",409)
