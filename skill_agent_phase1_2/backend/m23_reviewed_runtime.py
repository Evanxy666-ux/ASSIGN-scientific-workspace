"""Candidate-only research run execution. Browser polling never starts a model call."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from threading import Lock
from uuid import UUID, uuid4

from fastapi import HTTPException

from . import m23_agent_policy as policy, m23_ab_scope as ab_scope, m23_ab_budget as ab_budget
from . import m23_reviewed_decision as planner
from . import m23_reviewed_scope as scope
from .db import json_value
from .m23_research_agent import audit, claim_command, save
from .m23_reviewed_receipt import response_receipt
from ..scientific.contracts import digest
from ..providers.openai_compatible import TransportUnknown

CASES_PER_BATCH = 3
CALLS_PER_RUN = 5
MAX_TOOLS = 4
TERMINAL = {"COMPLETE", "BLOCKED", "REVOKED"}
OLD_CAMPAIGN = "assign.m23a.three-case.v1"


def rows_for_budget(c, campaign, family):
    condition = "campaign = ANY(%s)" if family else "campaign = %s"
    arg = [scope.MAIN, scope.REMEDY] if family else campaign
    calls = c.execute(
        "SELECT count(*) AS calls,coalesce(sum(reserve_tokens),0) AS tokens,"
        "coalesce(sum(reserve_micro_cny),0) AS money,count(*) FILTER "
        "(WHERE state NOT IN ('ACCOUNTED','CANCELLED_BEFORE_SEND')) AS unsettled "
        "FROM m23_agent_invocation WHERE " + condition, (arg,)).fetchone()
    return calls


def offered_contract(body):
    if "tools" not in body:
        return None
    contract = {}
    for tool in body["tools"]:
        fn = tool["function"]
        contract[fn["name"]] = set(fn["parameters"]["properties"].get("source", {}).get("enum", []))
    return contract


def wire_inventory(body, state):
    """Trace exactly what was offered without copying prompts, credentials or source text."""
    menu = offered_contract(body) or {}
    result = {"offered_functions": list(menu), "available_reads": sorted(menu.get("read_sources", ())),
              "visible_sources": {}, "remaining_including_this": None}
    if not menu:
        return result
    context = json.loads(body["messages"][-1]["content"])
    visible = {label for label, _ in context["observations"]}
    result["remaining_including_this"] = context["remaining"]
    result["visible_sources"] = {alias: eid for eid, alias in planner.source_aliases(state).items() if alias in visible}
    return result


def verify_increment_history(c, predecessors):
    # The same advisory transaction lock serializes every audited campaign on this database.
    rows = c.execute(
        "SELECT campaign,grant_sha,state->>'status' AS status,state->>'pending' AS pending "
        "FROM m23_agent_run WHERE campaign=ANY(%s)", ([scope.MAIN, scope.REMEDY],)).fetchall()
    policy.reject({r["campaign"] for r in rows} == {scope.MAIN, scope.REMEDY} and all(
        r["grant_sha"] == predecessors.get(r["campaign"]) and r["status"] in TERMINAL
        and not r["pending"] for r in rows), "INCREMENT_PREDECESSOR_LEDGER_NOT_SETTLED", 409)
    for campaign in (OLD_CAMPAIGN, scope.MAIN, scope.REMEDY):
        policy.reject(not rows_for_budget(c,campaign,False)["unsettled"], "AGENT_UNRECONCILED_DISPATCH",409)


def reserve(c, state, body, settings=None):
    if state["campaign"].startswith(ab_scope.FAMILY+"."):
        aid=str(uuid4())
        step=state["call_count"]+1
        ticket=ab_budget.reserve_in(c,settings,"A",state["id"],f"A:{step}",body,state["research_id"],state["view"],
                                    invocation_id=aid)
        state.update(pending=aid,status="PLANNING",call_count=step)
        c.execute("INSERT INTO m23_agent_invocation(id,campaign,run_id,ordinal,state,prompt_sha,reserve_tokens,"
                  "reserve_micro_cny) VALUES (%s,%s,%s,%s,'DISPATCHED',%s,%s,%s)",
                  (aid,state["campaign"],state["id"],step,digest(body),ticket["input_bound"]+ticket["output_bound"],
                   ticket["reserved_micro_cny"]))
        save(c,state,"DISPATCH",{"invocation_id":aid,"ordinal":step,"request_sha256":digest(body),
                                 "max_output_tokens":body["max_tokens"],**wire_inventory(body,state)})
        return aid
    batch = rows_for_budget(c, state["campaign"], False)
    policy.reject(not batch["unsettled"], "AGENT_UNRECONCILED_DISPATCH", 409)
    policy.reject(state["call_count"] < CALLS_PER_RUN and batch["calls"] < 15
                  and batch["tokens"] + policy.TOKEN_RESERVE <= 105000
                  and batch["money"] + policy.MICRO_YUAN_RESERVE <= 1215000, "AGENT_RESOURCE_LIMIT",409)
    if state["campaign"] == scope.INCREMENT:
        verify_increment_history(c, state["predecessors"])
    else:
        family = rows_for_budget(c, state["campaign"], True)
        policy.reject(not family["unsettled"], "AGENT_UNRECONCILED_DISPATCH",409)
        policy.reject(family["calls"] < 30 and family["tokens"] + policy.TOKEN_RESERVE <= 210000
                      and family["money"] + policy.MICRO_YUAN_RESERVE <= 2430000, "AGENT_RESOURCE_LIMIT",409)
    aid = str(uuid4())
    state.update(pending=aid, status="PLANNING", call_count=state["call_count"] + 1)
    c.execute("INSERT INTO m23_agent_invocation(id,campaign,run_id,ordinal,state,prompt_sha,reserve_tokens,"
              "reserve_micro_cny) VALUES (%s,%s,%s,%s,'DISPATCHED',%s,%s,%s)",
              (aid, state["campaign"], state["id"], state["call_count"], digest(body),
               policy.TOKEN_RESERVE, policy.MICRO_YUAN_RESERVE))
    save(c, state, "DISPATCH", {"invocation_id": aid, "ordinal": state["call_count"],
                                "request_sha256": digest(body), "max_output_tokens": body["max_tokens"],
                                **wire_inventory(body, state)})
    return aid


def load_run(c, rid, aid):
    row = c.execute("SELECT state,view_name,campaign,grant_sha FROM m23_agent_run WHERE research_id=%s AND id=%s "
                    "AND (campaign=ANY(%s) OR left(campaign,%s)=%s)",
                    (rid,aid,[scope.MAIN,scope.REMEDY,scope.INCREMENT,OLD_CAMPAIGN],
                     len(ab_scope.FAMILY)+1,ab_scope.FAMILY+".")).fetchone()
    policy.reject(row, "AGENT_RUN_NOT_FOUND", 404)
    return row


def verify_current(settings, rid, state):
    grant, pin = scope.current_grant(settings, rid, state["view"])
    policy.reject(grant["campaign"] == state["campaign"] and pin == state["grant_sha"], "AGENT_GRANT_CHANGED", 409)
    return grant


def verify_remedy_ledger(c, grant, rid, view):
    repair = next(item for item in grant["remediation"]
                  if item["view"] == view and item["research_id"] == str(rid))
    trigger = c.execute(
        "SELECT state FROM m23_agent_run WHERE id=%s AND campaign=%s AND grant_sha=%s "
        "AND research_id=%s AND view_name=%s",
        (repair["failed_run"], scope.MAIN, grant["main_grant_sha256"],
         repair["trigger_research_id"], repair["trigger_view"])).fetchone()
    policy.reject(trigger and trigger["state"]["status"] in {"BLOCKED", "PAUSED"}
                  and trigger["state"].get("reason") and not trigger["state"].get("pending"),
                  "AGENT_REMEDY_TRIGGER_UNVERIFIED", 409)
    unapplied = c.execute(
        "SELECT count(*) AS n FROM m23_agent_run WHERE campaign=%s AND ("
        "state->>'status' NOT IN ('COMPLETE','BLOCKED','REVOKED','PAUSED') "
        "OR state->>'pending' IS NOT NULL)", (scope.MAIN,)).fetchone()
    policy.reject(not unapplied["n"] and not rows_for_budget(c, scope.MAIN, False)["unsettled"],
                  "AGENT_REMEDY_RECONCILE_MAIN_FIRST", 409)


def create(db, rid, view, question, key):
    archived = scope.archive_scope(db.settings, rid, view)
    grant, pin = scope.current_grant(db.settings, rid, view)
    campaign = grant["campaign"]
    policy.reject(campaign in (scope.MAIN, scope.REMEDY, scope.INCREMENT) or campaign.startswith(ab_scope.FAMILY+"."), "AGENT_CAMPAIGN_NOT_AUTHORIZED")
    objective = question.strip()
    policy.reject(sha256(objective.encode()).hexdigest() in grant["objectives_sha256"], "AGENT_OBJECTIVE_NOT_APPROVED")
    with audit(db.settings) as c:
        row = c.execute("SELECT state,grant_sha FROM m23_agent_run WHERE campaign=%s AND research_id=%s "
                        "AND view_name=%s", (campaign, rid, view)).fetchone()
        if row:
            policy.reject(row["grant_sha"] == pin and row["state"]["objective"] == objective,
                          "AGENT_CASE_ALREADY_CLAIMED", 409)
            return row["state"], False
        if campaign == scope.INCREMENT:
            verify_increment_history(c, grant["predecessors"])
        if campaign == scope.REMEDY:
            verify_remedy_ledger(c, grant, rid, view)
        count = c.execute("SELECT count(*) AS n FROM m23_agent_run WHERE campaign=%s", (campaign,)).fetchone()["n"]
        policy.reject(count < CASES_PER_BATCH, "AGENT_CAMPAIGN_RUN_LIMIT", 409)
        target, inventory = scope.read_science(db, rid, view, "inventory")
        aid = str(uuid4())
        state = {"id": aid, "research_id": str(rid), "objective": objective, "objective_version": 1, "view": view,
                 "dataset_version": archived["dataset_version"], "campaign": campaign, "grant_sha": pin,
                 "release_sha": grant["release_sha"], "target": target, "inventory": inventory, "status": "READY",
                 "plan": [], "receipts": [{"tool": "inventory", "origin": "preload", "coverage": "COMPLETE",
                                            "evidence_ids": [], "summary": "已核对本版本的登记清单"}],
                 "decisions": [], "evidence": [], "claims": [], "limitations": [], "rejected_claims": [],
                 "call_count": 0, "max_calls": CALLS_PER_RUN, "checkpoint": 0, "pending": None, "reason": None}
        if campaign.startswith(ab_scope.FAMILY+"."):
            with_limit=grant["limits"]["A"]
            state.update(max_calls=with_limit["max_calls"],input_limit=with_limit["input_bound"],
                         output_limit=with_limit["output_bound"])
            ab_budget.check_database(c,grant["mode"])
            ab_budget.bind_case(c,grant,pin,"A",aid,rid,view)
        if campaign == scope.INCREMENT:
            state["predecessors"] = grant["predecessors"]
        c.execute("INSERT INTO m23_agent_run(id,research_id,view_name,campaign,grant_sha,state) VALUES "
                  "(%s,%s,%s,%s,%s,%s)", (aid, rid, view, campaign, pin, json_value(state)))
        claim_command(c, aid, "create", key, {"objective": objective, "view": view})
        save(c, state, "OBJECTIVE", {"objective": objective, "grant_sha": pin, "version": state["dataset_version"]})
        return state, True


def record_response(db, rid, aid, invocation, answer, *, offered_functions=None):
    receipt = response_receipt(answer, offered_functions=offered_functions)
    accounting = {k: v for k, v in receipt.items() if k != "candidate"}
    usage = receipt["usage"]
    accounting.update(usage or {})
    classification = "LIMIT_EXCEEDED" if receipt["over_limit"] else "ACCOUNTED" if usage is not None else "USAGE_UNKNOWN"
    with audit(db.settings) as c:
        state=load_run(c,rid,aid)["state"]
        if state["campaign"].startswith(ab_scope.FAMILY+"."):
            duplicate=c.execute("SELECT state FROM m23_agent_invocation WHERE id=%s AND run_id=%s FOR UPDATE",
                                (invocation,aid)).fetchone()
            if not duplicate or duplicate["state"]!="DISPATCHED":
                return
            shared=ab_budget.finish_in(c,invocation,answer)
            classification=shared["state"]
            accounting.update(shared_reserved_micro_cny=shared["reserved_micro_cny"],
                              shared_charged_micro_cny=shared["conservative_micro_cny"],
                              over_limit=classification=="LIMIT_EXCEEDED")
        row = c.execute("UPDATE m23_agent_invocation SET state=%s,accounting=%s,response_sha=%s "
                        "WHERE id=%s AND run_id=%s AND state='DISPATCHED' RETURNING id",
                        (classification, json_value(accounting), receipt["response_sha256"], invocation, aid)).fetchone()
        if not row:
            return
        state = load_run(c, rid, aid)["state"]
        if state["status"] == "REVOKED" or state.get("pending") != invocation:
            if state.get("pending") == invocation and classification in ab_budget.SETTLED:
                state["pending"] = None
            save(c, state, "LATE_RESPONSE_DISCARDED", {"id": invocation, "accounting": accounting})
            return
        # This transaction commits before any decision, citation, or tool validation.
        state["received"] = {"invocation": invocation, "format_issue": receipt["format_issue"],
                             "candidate": receipt["candidate"]}
        if classification not in ab_budget.SETTLED:
            state.update(status="RECONCILE", reason="AGENT_" + classification)
        elif state["status"] != "PAUSED":
            state.update(status="VERIFYING", reason=None)
        save(c, state, "RECEIVED", {"id": invocation, "accounting": accounting})


def verify_response(db, rid, aid):
    with audit(db.settings) as c:
        state = load_run(c, rid, aid)["state"]
        if state["status"] != "VERIFYING":
            return
        verify_current(db.settings, rid, state)
        received = state["received"]
        prior = dict(state, call_count=state["call_count"] - 1, remaining=state.get("max_calls",CALLS_PER_RUN) - state["call_count"] + 1)
        issue = received["format_issue"]
        if issue:
            decision = {"status": "INVALID_RESPONSE", "action": None, "summary": "", "feedback": issue}
        else:
            try:
                decision = planner.validate(received["candidate"], prior)
            except HTTPException as error:
                decision = {"status": "INVALID_RESPONSE", "action": None, "summary": "", "feedback": str(error.detail)}
        outcome = decision["action"] if decision["status"] == "ACCEPTED" else decision["status"]
        record = dict(decision, invocation_id=received["invocation"], submitted=received["candidate"])
        state["decisions"].append(record)
        state["plan"].append(decision["summary"] or decision.get("feedback") or outcome)
        state["feedback"] = decision.get("feedback")
        state["reason"] = None
        if outcome == "TOOL":
            name = decision["tool"]
            already = [r["tool"] for r in state["receipts"] if r["origin"] == "model"]
            policy.reject(name not in already and len(already) < MAX_TOOLS and state["call_count"] < state.get("max_calls",CALLS_PER_RUN),
                          "AGENT_TOOL_LIMIT", 409)
            facts, partial = scope.read_science(db, rid, state["view"], name)
            known = {e["id"]: e for e in state["evidence"]}
            for item in facts:
                if item["id"] in known:
                    policy.reject(known[item["id"]] == item, "AGENT_EVIDENCE_COLLISION", 409)
                else:
                    known[item["id"]] = item
                    state["evidence"].append(item)
            state["receipts"].append({"tool": name, "origin": "model", "evidence_ids": [e["id"] for e in facts],
                                      "summary": decision["summary"], "truncated": partial, "coverage": "PARTIAL" if partial else "COMPLETE"})
            state["status"] = "READY"
        else:
            if decision.get("claims") or decision.get("limitations") or decision.get("rejected_claims"):
                state["claims"] = decision.get("claims", [])
                state["limitations"] = decision.get("limitations", [])
            state["rejected_claims"].extend(decision.get("rejected_claims", []))
            if outcome == "COMPLETE" and not decision.get("rejected_claims"):
                state["status"] = "COMPLETE"
            elif outcome == "REVIEW" or issue == "PROVIDER_MODEL_MISMATCH" or state["call_count"] >= state.get("max_calls",CALLS_PER_RUN):
                state.update(status="BLOCKED", reason=decision.get("feedback") or outcome)
            else:
                state.update(status="READY", reason=decision.get("feedback") or outcome)
        if state["status"] in TERMINAL and state["campaign"].startswith(ab_scope.FAMILY+"."):
            c.execute("UPDATE m23_ab_case SET case_state=%s WHERE run_id=%s AND case_state='OPEN'",(state["status"],aid))
        state.update(pending=None)
        state.pop("received", None)
        save(c, state, "DECISION_VERIFIED", {"id": received["invocation"], "result": outcome, "status": state["status"]})


class Runner:
    def __init__(self, db, vault):
        self.db = db
        self.vault = vault
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="assign-reviewed")
        self.lock = Lock()
        self.active = set()

    def schedule(self, rid, aid, sid):
        with self.lock:
            if aid in self.active:
                return
            self.active.add(aid)
            self.pool.submit(self.drive, rid, aid, sid)

    def fail(self, rid, aid, code, transport=None):
        with audit(self.db.settings) as c:
            state = load_run(c, rid, aid)["state"]
            if state["campaign"].startswith(ab_scope.FAMILY+".") and state.get("pending") and not state.get("received"):
                pending=c.execute("SELECT state FROM m23_ab_call WHERE id=%s FOR UPDATE",(state["pending"],)).fetchone()
                if pending and pending["state"]=="DISPATCHED":
                    ab_budget.finish_in(c,state["pending"],None)
            if state["status"] == "REVOKED" and state.get("pending"):
                unknown = c.execute("UPDATE m23_agent_invocation SET state='UNKNOWN' WHERE id=%s AND run_id=%s "
                                    "AND state='DISPATCHED' RETURNING id", (state["pending"], aid)).fetchone()
                if unknown:
                    save(c, state, "REVOKED_DISPATCH_UNKNOWN", {"invocation_id":state["pending"], "reason":code})
                return
            if state["status"] in TERMINAL:
                return
            if state["status"] == "PAUSED" and (not state.get("pending") or state.get("received")):
                return
            if state.get("received"):
                # A response already in durable storage must never go back on the wire.
                state.update(status="PAUSED", reason=code)
            elif state.get("pending"):
                c.execute("UPDATE m23_agent_invocation SET state='UNKNOWN' WHERE id=%s AND state='DISPATCHED'",
                          (state["pending"],))
                state.update(status="RECONCILE", reason="AGENT_PROVIDER_UNKNOWN_NO_RESEND")
            elif code in ("BYOK_KEY_REQUIRED", "LOCAL_SESSION_REQUIRED", "AGENT_SESSION_CREDENTIAL_REQUIRED"):
                state.update(status="WAITING_SESSION", reason="AGENT_SESSION_EXPIRED")
            else:
                state.update(status="BLOCKED", reason=code)
            if state["status"] in TERMINAL and state["campaign"].startswith(ab_scope.FAMILY+"."):
                c.execute("UPDATE m23_ab_case SET case_state=%s WHERE run_id=%s AND case_state='OPEN'",
                          (state["status"],aid))
            stop = {"reason": state["reason"]}
            if transport is not None:
                stop["transport"] = transport
            save(c, state, "STOP", stop)

    def drive(self, rid, aid, sid):
        try:
            while True:
                with audit(self.db.settings, False) as c:
                    state = load_run(c, rid, aid)["state"]
                if state["status"] == "VERIFYING":
                    verify_response(self.db, rid, aid)
                    continue
                if state["status"] != "READY":
                    return
                verify_current(self.db.settings, rid, state)
                policy.reject(self.vault.status(sid)["configured"], "AGENT_SESSION_CREDENTIAL_REQUIRED", 409)
                def resolve(_):
                    return self.vault.acquire(sid)
                if not state["campaign"].startswith(ab_scope.FAMILY+"."):
                    policy.provider_probe(resolve)
                with audit(self.db.settings) as c:
                    state = load_run(c, rid, aid)["state"]
                    if state["status"] != "READY" or state.get("pending"):
                        return
                    verify_current(self.db.settings, rid, state)
                    body = planner.request_body(dict(state, remaining=state.get("max_calls",CALLS_PER_RUN) - state["call_count"]))
                    policy.reject(body["max_tokens"] == state.get("output_limit",policy.OUTPUT_LIMIT) and
                                  len(planner.compact(body).encode("utf-8")) + planner.CHAT_OVERHEAD <= state.get("input_limit",policy.INPUT_LIMIT),
                                  "AGENT_REQUEST_SIZE", 409)
                    invocation = reserve(c, state, body, self.db.settings)
                answer = policy.call_provider(resolve, body, invocation)
                offered = offered_contract(body)
                record_response(self.db, rid, aid, invocation, answer, offered_functions=offered)
        except HTTPException as error:
            self.fail(rid, aid, str(error.detail))
        except TransportUnknown as error:
            self.fail(rid, aid, "AGENT_PROVIDER_UNKNOWN_NO_RESEND", error.diagnostic)
        except Exception:
            self.fail(rid, aid, "AGENT_WORKER_INTERRUPTED")
        finally:
            with self.lock:
                self.active.discard(aid)

    def shutdown(self):
        self.pool.shutdown(wait=True, cancel_futures=False)
