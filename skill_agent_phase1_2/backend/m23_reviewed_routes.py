"""Candidate research Agent API. A historical read has no scheduler or provider side effect."""
from uuid import UUID
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse
from pydantic import Field

from . import m23_reviewed_scope as scope, m23_ab_scope as ab_scope
from . import m23_agent_policy as policy
from .m23_research_agent import ROOT, audit, claim_command, command_key, save
from .m23_reviewed_runtime import OLD_CAMPAIGN, TERMINAL, Runner, create, load_run, verify_current
from .models import StrictModel
from .security import COOKIE


class Start(StrictModel):
    objective: str = Field(min_length=1, max_length=600)
    view: Literal["before", "after"]


def visible_run(db, rid, row, c):
    state = row["state"]
    archived = scope.archive_scope(db.settings, rid, row["view_name"])
    if state.get("dataset_version"):
        policy.reject(archived["dataset_version"] == state["dataset_version"], "AGENT_DATASET_CHANGED")
    public = {k: v for k, v in state.items() if k not in ("received", "pending")}
    public.update(view=row["view_name"], campaign=row["campaign"], dataset_version=archived["dataset_version"],
                  legacy=row["campaign"] == OLD_CAMPAIGN)
    base = f"{ROOT.format(rid=rid)}/reviewed/runs/{state['id']}/sources"
    public["evidence"] = [{**e, "href": base + "/" + e["id"]} for e in state["evidence"]]
    invocations = c.execute(
        "SELECT i.ordinal,i.id::text,i.state,i.accounting,i.reserve_tokens,i.reserve_micro_cny, "
        "now()-i.started_at > interval '120 seconds' AS stale, e.record AS dispatch "
        "FROM m23_agent_invocation i LEFT JOIN m23_agent_event e ON e.run_id=i.run_id "
        "AND e.action='DISPATCH' AND e.record->>'invocation_id'=i.id::text "
        "WHERE i.campaign=%s AND i.run_id=%s ORDER BY i.ordinal", (row["campaign"], state["id"])).fetchall()
    items = []
    for x in invocations:
        info = x["accounting"] or {}
        dispatch = x["dispatch"] or {}
        usage = ({k: info[k] for k in ("input_tokens", "output_tokens", "conservative_cost_micro_CNY")}
                 if all(type(info.get(k)) is int for k in ("input_tokens","output_tokens","conservative_cost_micro_CNY"))
                 else None)
        items.append({"id": x["id"], "ordinal": x["ordinal"], "state": x["state"], "usage": usage,
                      "available_reads": dispatch.get("available_reads"),
                      "offered_functions": dispatch.get("offered_functions"),
                      "visible_sources": dispatch.get("visible_sources"),
                      "format_issue": info.get("format_issue"), "function_shape": info.get("function_shape"),
                                      "accounted_upper_micro_cny":info.get("shared_charged_micro_cny") if x["state"]=="ACCOUNTED_UPPER" else None,
                      "finish_reason": info.get("finish_reason"), "actual_model": info.get("actual_model"),
                      "provider_id_sha256": info.get("provider_id_sha256"), "response_sha256": info.get("response_sha256"),
                      "reserved_ceiling_tokens": x["reserve_tokens"], "reserved_ceiling_micro_CNY": x["reserve_micro_cny"]})
        if public["status"] == "PLANNING" and x["state"] == "DISPATCHED" and x["stale"]:
            public.update(status="RECONCILE", reason="AGENT_PROVIDER_UNKNOWN_NO_RESEND")
    public["invocations"] = items
    return public


def router(db, runner: Runner):
    api = APIRouter(prefix=ROOT + "/reviewed")

    @api.get("")
    def listing(rid: UUID, request: Request):
        datasets = []
        for view in ("before", "after"):
            try:
                item = scope.archive_scope(db.settings, rid, view)
            except HTTPException:
                continue
            try:
                scope.current_grant(db.settings, rid, view)
                can_start = True
            except HTTPException:
                can_start = False
            datasets.append({"view": view, "label": item.get("label") or view,
                             "dataset_version": item["dataset_version"], "can_start": can_start})
        data = []
        if datasets:
            with audit(db.settings, False) as c:
                rows = c.execute("SELECT state,campaign,view_name FROM m23_agent_run WHERE research_id=%s "
                                 "AND view_name=ANY(%s) AND (campaign=ANY(%s) OR left(campaign,%s)=%s) ORDER BY updated_at DESC",
                                 (rid, [d["view"] for d in datasets], [OLD_CAMPAIGN, scope.MAIN, scope.REMEDY, scope.INCREMENT],len(ab_scope.FAMILY)+1,ab_scope.FAMILY+".")).fetchall()
                for row in rows:
                    s = row["state"]
                    data.append({**{k:s[k] for k in ("id", "objective", "status", "updated_at")},
                                 "campaign":row["campaign"], "view":row["view_name"], "legacy":row["campaign"]==OLD_CAMPAIGN})
        if datasets:
            known = {item["id"] for item in data}
            data.extend({k: old[k] for k in ("id", "objective", "status", "updated_at", "campaign", "view", "legacy")}
                        for old in scope.archived_runs(db.settings, rid) if old["id"] not in known)
        return {"research_id": str(rid), "enabled": any(d["can_start"] for d in datasets), "datasets": datasets,
                "runs": data, "provider_ready": runner.vault.status(request.cookies.get(COOKIE))["configured"],
                "credential_mode": "session-vault"}

    @api.post("/runs")
    def start(rid: UUID, body: Start, request: Request):
        sid = request.cookies.get(COOKIE)
        policy.reject(runner.vault.status(sid)["configured"], "AGENT_SESSION_CREDENTIAL_REQUIRED", 409)
        s, created = create(db, rid, body.view, body.objective, command_key(request))
        if created:
            runner.schedule(rid, s["id"], sid)
        return get(rid, UUID(s["id"]))

    @api.get("/runs/{aid}")
    def get(rid: UUID, aid: UUID):
        try:
            with audit(db.settings, False) as c:
                row = load_run(c, rid, aid)
                item = visible_run(db, rid, row, c)
                with runner.lock:
                    active = str(aid) in runner.active
                item["can_resume"] = (not item["legacy"] and not active and
                                      (not scope.increment_only(db.settings) or (row["campaign"] == scope.INCREMENT or row["campaign"].startswith(ab_scope.FAMILY+"."))) and
                                      item["status"] in ("READY","VERIFYING","WAITING_SESSION","PAUSED") and
                                      (not row["state"].get("pending") or bool(row["state"].get("received"))))
                if item["can_resume"]:
                    try:
                        verify_current(db.settings, rid, row["state"])
                    except HTTPException:
                        item["can_resume"] = False
                return item
        except HTTPException as error:
            if error.detail != "AGENT_RUN_NOT_FOUND":
                raise
            return scope.archived_run(db.settings, rid, aid)

    @api.get("/runs/{aid}/sources/{eid}")
    def source(rid: UUID, aid: UUID, eid: str):
        with audit(db.settings, False) as c:
            row = load_run(c, rid, aid)
            s = row["state"]
            archived = scope.archive_scope(db.settings, rid, row["view_name"])
            policy.reject(not s.get("dataset_version") or archived["dataset_version"] == s["dataset_version"],
                          "AGENT_DATASET_CHANGED", 409)
            policy.reject(s["status"] != "REVOKED", "AGENT_RUN_REVOKED")
            item = next((e for e in s["evidence"] if e["id"] == eid), None)
            tool = next((r["tool"] for r in s["receipts"] if eid in r["evidence_ids"]), None)
            policy.reject(item and tool, "AGENT_SOURCE_NOT_FOUND", 404)
        facts, _ = scope.read_science(db, rid, row["view_name"], tool, legacy=row["campaign"] == OLD_CAMPAIGN,
                                      evidence_id=eid)
        policy.reject(any(f == item for f in facts), "AGENT_SOURCE_VERSION_CHANGED", 409)
        return RedirectResponse(scope.source_destination(db.settings, rid, row["view_name"], item["href"]), status_code=303)

    @api.post("/runs/{aid}/{operation}")
    def control(rid: UUID, aid: UUID, operation: str, request: Request):
        policy.reject(operation in ("resume","pause","revoke"), "AGENT_ACTION_UNKNOWN", 404)
        key = command_key(request)
        sid = request.cookies.get(COOKIE)
        enqueue = False
        with audit(db.settings) as c:
            row = load_run(c, rid, aid)
            s = row["state"]
            scope.archive_scope(db.settings, rid, row["view_name"])
            if ab_scope.active():
                policy.reject(row["campaign"].startswith(ab_scope.FAMILY+"."),"AGENT_HISTORY_READ_ONLY")
            policy.reject(row["campaign"] != OLD_CAMPAIGN and (
                not scope.increment_only(db.settings) or (row["campaign"] == scope.INCREMENT or row["campaign"].startswith(ab_scope.FAMILY+"."))), "AGENT_HISTORY_READ_ONLY")
            if claim_command(c, aid, operation, key, {}):
                if operation == "revoke":
                    s.update(status="REVOKED", reason="AGENT_RUN_REVOKED")
                elif operation == "pause":
                    policy.reject(s["status"] not in TERMINAL and s["status"] != "RECONCILE", "AGENT_PAUSE_STATE",409)
                    s.update(status="PAUSED", reason="AGENT_USER_PAUSED")
                else:
                    policy.reject(s["status"] in ("WAITING_SESSION","PAUSED","READY","VERIFYING"),
                                  "AGENT_RECONCILE_BEFORE_RESUME",409)
                    policy.reject(not s.get("pending") or s.get("received"),"AGENT_RECONCILE_BEFORE_RESUME",409)
                    verify_current(db.settings, rid, s)
                    policy.reject(runner.vault.status(sid)["configured"],"AGENT_SESSION_CREDENTIAL_REQUIRED",409)
                    s.update(status="VERIFYING" if s.get("received") else "READY", reason=None)
                    enqueue = True
                save(c,s,operation.upper(),{"status":s["status"]})
        if enqueue:
            runner.schedule(rid, str(aid), sid)
        return get(rid, aid)

    return api
