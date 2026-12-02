"""Synthetic M2.3B contract exercises. No scientific worker, PG or provider is started."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import replace
from hashlib import sha256
from threading import Barrier, Lock
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import HTTPException

from skill_agent_phase1_2.backend import (
    m2_analysis_jobs as jobs, m22_native_analysis as native,
    m22_native_preflight as preflight, m22_validation as validation,
    m23_reviewed_evidence as evidence, m23_reviewed_runtime as runtime,
    m23b_contact_contract as contract,
)
from skill_agent_phase1_2.scientific import geometry_contacts as g, m2_contact_methods as m
from skill_agent_phase1_2.scientific.contracts import canonical_json, digest


def synthetic_analysis(label, states):
    rows = [{"canonical_position": i, "aa": "A", "observed": s != g.UNKNOWN,
             "states": {str(t): s for t in g.THRESHOLDS}} for i, s in enumerate(states, start=1)]
    return {"status": "COMPUTED", "id": "analysis-" + label, "research_id": "study",
            "pose_id": label, "pose_label": label, "molecule_id": "molecule-" + label,
            "role": "PARENT" if label == "native" else "REFERENCE",
            "source_type": "M2_STANDARD_BOLTZ" if label == "native" else "EXPERIMENTAL_COMPLEX",
            "accession": "synthetic-target", "species": "synthetic", "sequence_sha256": digest("seq"),
            "version_id": None, "source_review": digest(label), "method": m.DISTANCE,
            "protocol": g.PROTOCOL, "method_version": g.PROTOCOL, "mapping_basis": digest(rows),
            "scope_contract": m.SCOPE, "result_sha256": digest([label, rows]),
            "provenance": "ENGINEERING_FIXTURE", "rows": rows}


@pytest.mark.parametrize("left,right,common,n,d,value,reason", [
    ([g.POS, g.POS, g.UNKNOWN, g.NEG], [g.POS, g.NEG, g.POS, g.POS], [1, 2, 4], 1, 3, 1/3, None),
    ([g.POS, g.NEG], [g.NEG, g.POS], [1, 2], 0, 2, 0.0, None),
    ([g.NEG], [g.NEG], [1], 0, 0, None, "EMPTY_POSITIVE_UNION"),
    ([g.POS], [g.UNKNOWN], [], 0, 0, None, "NO_COMMON_DECIDABLE_SCOPE"),
])
def test_existing_pair_algorithm_three_states(left, right, common, n, d, value, reason):
    result = m.compare_pair(synthetic_analysis("native", left),
                            synthetic_analysis("reference", right), 4.0, set())
    assert (result["common_coverage"], result["intersection_size"], result["union_size"],
            result["jaccard"], result["reason"]) == (common, n, d, value, reason)


def menu(scope, *, receipt=None, **kwargs):
    receipt = receipt or {"receipt_id": "local-read", "task_id": "same-job", "operation_id": "same-op"}
    return contract.permitted_actions(scope, agent_run_id="same-agent-run", objective_version="v1",
                                      source_receipt=receipt, **kwargs)


def inputs(rid="study"):
    pose = {"id": "native", "prediction_signature": digest("spec"), "artifacts": {"coordinates": digest("cif")}}
    key = preflight.contact_key(jobs.METHOD_VERSION, rid, pose, m.DISTANCE)
    scope = contract.ContactScope(rid, digest("before"), "native-run", "native", "reference", key, digest("exp"))
    observed = {"research_id": rid, "pose_id": "native", "method": m.DISTANCE,
                "qualification": "QUALIFIED", "idempotency_key_sha256": key}
    return scope, observed


@pytest.mark.parametrize("state,ledger,thresholds,grant,expected", [
    ("NOT_STARTED", "CLEAR", (), True, "REQUEST_ONE_NATIVE_DISTANCE"),
    ("NOT_STARTED", "CLEAR", (), False, "AWAIT_AUTHORIZATION"),
    ("NOT_STARTED", "VERIFIED_PRESTART", (), True, "RECOVER_ORIGINAL_TASK"),
    ("NOT_STARTED", "UNKNOWN", (), True, "RECONCILE"),
    ("NOT_STARTED", "IN_FLIGHT", (), True, "RECONCILE"),
    ("START_WITHOUT_RESULT", "CLEAR", (), True, "RECONCILE"),
    ("CACHED", "ACCOUNTED", g.THRESHOLDS, False, "READ_EXISTING_COMPARISON"),
    ("CACHED", "ACCOUNTED", (4.0,), False, "AWAIT_AUTHORIZATION"),
    ("CACHED", "ACCOUNTED", (4.0,), True, "COMPLETE_PAIR_FROM_SAVED_RESULTS"),
    ("CACHED", "VERIFIED_PRESTART", g.THRESHOLDS, True, "RECONCILE"),
    ("NOT_STARTED", "CLEAR", (4.0,), True, "RECONCILE"),
])
def test_planning_reads_scope_and_separates_cache_from_new_work(state, ledger, thresholds, grant, expected):
    scope, observed = inputs()
    observed["execution_status"] = state
    if state == "CACHED":
        observed.update(evidence_id="existing-result", result_artifact_sha256=digest("result"))
    assert menu(scope, observed_scope=scope, preflight=observed, saved_thresholds=frozenset(thresholds),
                            reference_verified=True, ledger_state=ledger, granted=grant).method_status == expected


@pytest.mark.parametrize("changed,value", [
    ("research_id", "other"), ("dataset_version", digest("after")), ("run_id", "other-run"),
    ("native_pose_id", "other-pose"), ("reference_pose_id", "other-reference"),
    ("native_method_key", digest("other-spec")), ("reference_result_sha256", digest("other-result")),
])
def test_scope_binding_rejects_foreign_cache(changed, value):
    scope, observed = inputs()
    other = replace(scope, **{changed: value})
    assert menu(scope, observed_scope=other, preflight=observed,
                            saved_thresholds=frozenset(), reference_verified=True,
                            ledger_state="CLEAR", granted=True).method_status == "BLOCK_SCOPE"


def test_missing_reference_or_unqualified_pose_never_requests_second_compute():
    scope, observed = inputs()
    args = dict(observed_scope=scope, preflight=observed, saved_thresholds=frozenset(),
                ledger_state="CLEAR", granted=True)
    assert menu(scope, reference_verified=False, **args).method_status == "BLOCK_QUALIFICATION"
    observed["qualification"] = "UNKNOWN"
    assert menu(scope, reference_verified=True, **args).method_status == "BLOCK_QUALIFICATION"


def test_two_concurrent_native_claims_share_one_start_and_one_reservation(monkeypatch):
    # Model just the PG transaction lock in memory. Application claim/START logic is real.
    gate, ready, starts, reservations = Lock(), Barrier(2), {}, []
    monkeypatch.setattr(jobs, "profile_name", lambda: "product")
    monkeypatch.setattr(jobs.fresh, "active", lambda: None)
    monkeypatch.setattr(jobs, "cached", lambda c, rid, kind, key: starts.get((kind, key)))
    monkeypatch.setattr(validation, "reserve", lambda c, rid, operation, key, units, **kw:
                        reservations.append((key, units, kw["durable"])))
    monkeypatch.setattr(jobs, "ticket", lambda c, rid, kind, key, payload: starts.setdefault((kind, key), payload))

    def try_claim():
        c = Mock()
        def on_sql(statement, parameters):
            assert "pg_advisory_xact_lock" in statement and parameters == ("m2:quota/"+m.DISTANCE,)
            assert gate.acquire(timeout=4)
        c.execute.side_effect = on_sql
        ready.wait(timeout=4)
        try:
            jobs.claim(c, "study", {"id": "same-job"}, {"id": "native"}, m.DISTANCE, "same-key")
            return "ACCEPTED"
        except ValueError as exc:
            return str(exc)
        finally:
            gate.release()

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(lambda _: try_claim(), range(2)))
    assert sorted(results) == ["ACCEPTED", "START_WITHOUT_QUALIFIED_RESULT"]
    assert reservations == [("same-key", {"distance": 1}, True)]
    assert len(starts) == 1


def test_existing_native_job_reuses_experiment_and_pair_outputs(monkeypatch):
    db = SimpleNamespace(transaction=lambda: nullcontext(None))
    left = synthetic_analysis("native", [g.POS, g.POS, g.UNKNOWN])
    right = synthetic_analysis("reference", [g.POS, g.NEG, g.POS])
    consumed, saved = [], {}
    job = {"id": "job", "methods": [m.DISTANCE], "reference_pose_id": "reference"}
    coord_service = Mock(side_effect=[(left, False), (left, True)])
    reference = Mock(return_value=right)
    monkeypatch.setattr(jobs, "analysis", coord_service)
    monkeypatch.setattr(native, "experimental_result", reference)
    monkeypatch.setattr(jobs.fresh, "active", lambda: None)
    monkeypatch.setattr(jobs, "cancelled", lambda *a: False)
    monkeypatch.setattr(jobs, "check_scope_budget", lambda *a: None)
    monkeypatch.setattr(jobs, "cached", lambda c, rid, kind, key: saved.get(key))
    monkeypatch.setattr(validation, "reserve", lambda c, rid, op, key, units, **kw:
                        consumed.append((op, units, tuple(kw["pair"]))))
    def store(c, rid, kind, key, result, **metadata):
        assert kind == jobs.PAIR and metadata["job_id"] == job["id"]
        saved[key] = {"id": "pair-" + str(metadata["threshold"]), "doc": result}
        return saved[key]
    monkeypatch.setattr(jobs, "store_json", store)

    original = native.execute(db, "study", job, [{"id": "native"}], set())
    reopened = native.execute(db, "study", job, [{"id": "native"}], set())
    assert original[-1]["pairs"] == reopened[-1]["pairs"] == ["pair-" + str(t) for t in g.THRESHOLDS]
    assert reopened[0]["status"] == "CACHE_HIT"
    assert all(x.args[3]["id"] == "native" for x in coord_service.call_args_list)
    assert all(x.args[2] == "reference" for x in reference.call_args_list)
    assert len(consumed) == 4 and len(saved) == 4
    assert all(op == "contact-comparison" and units == {"threshold": 1} and pair == ("native", "reference")
               for op, units, pair in consumed)


@pytest.mark.parametrize("left,right,expected_reading,expected_choice", [
    ([g.POS, g.POS], [g.POS, g.NEG], "0.5000", "STOP"),
    ([g.POS, g.NEG], [g.NEG, g.POS], "0.0000", "STOP"),
    ([g.UNKNOWN], [g.POS], "未定义", "ASK_RESEARCHER"),
])
def test_after_observation_is_bound_to_executor_output_and_a_new_decision_budget(
        monkeypatch, left, right, expected_reading, expected_choice):
    rid = "00000000-0000-4000-8000-000000000001"
    sample = m.compare_pair(synthetic_analysis("native", left),
                            synthetic_analysis("reference", right), 4.0, set())
    sample["research_id"] = rid
    payload = canonical_json(sample).encode()
    sha = sha256(payload).hexdigest()
    c = Mock()
    c.execute.return_value.fetchone.return_value = None
    c.execute.return_value.fetchall.return_value = []
    store = {"runs": [], "results": [], "pairs": [], "frames": []}
    monkeypatch.setattr(evidence.old, "rows", lambda conn, research, kind: (store[kind], False))
    focus = {"pose_id": "native", "reference_pose_id": "reference"}
    before, _ = evidence.pair_observations(c, rid, focus, {sha: payload}.__getitem__)
    assert any(row["label"] == "距离比较缺口" for row in before)

    calls, budget_c = [], Mock()
    monkeypatch.setattr(runtime, "rows_for_budget", lambda *a: dict(calls=len(calls), tokens=0, money=0, unsettled=0))
    monkeypatch.setattr(runtime, "save", lambda conn, state, kind, info: calls.append(info))
    state = {"campaign": "unit", "id": "synthetic-agent-run", "call_count": 0}
    scope, pre = inputs(rid)
    pre.update(execution_status="NOT_STARTED")
    args = dict(observed_scope=scope, reference_verified=True, granted=True)
    gap = next(row for row in before if row["label"] == "距离比较缺口")
    initial = menu(scope, receipt={"receipt_id": gap["id"]}, preflight=pre,
                   saved_thresholds=frozenset(), ledger_state="CLEAR", **args)
    def fixture_planner(question, choices, observed_entry):
        assert question == "What binding evidence supports this candidate, and what is missing?"
        if observed_entry["label"] == "距离比较缺口":
            action = "REQUEST_ONE_NATIVE_DISTANCE"
        elif "未定义" in observed_entry["text"]:
            action = "ASK_RESEARCHER"
        else:
            action = "STOP"
        return {"action": action, "observation_id": choices.observation_id}

    question = "What binding evidence supports this candidate, and what is missing?"
    first = runtime.reserve(budget_c, state, {"max_tokens": 20, "observation": initial.observation_id})
    assert contract.validate_choice(initial, fixture_planner(question, initial, gap)) == "REQUEST_ONE_NATIVE_DISTANCE"
    assert {"READ_SCOPED_EVIDENCE", "ASK_RESEARCHER", "STOP"} <= set(initial.actions)
    store["pairs"].append({"left_pose": "native", "right_pose": "reference", "id": "new-pair",
                           "job_id": "same-job", "method": m.DISTANCE, "threshold": 4.0, "artifact_hash": sha})
    after, _ = evidence.pair_observations(c, rid, focus, {sha: payload}.__getitem__)
    observed = next(row for row in after if row.get("threshold") == 4.0)
    assert expected_reading in observed["text"] and "same-job" in observed["href"]
    assert all(row["id"] != observed["id"] for row in before)
    post_receipt = {"receipt_id": observed["id"], "task_id": "same-job",
                    "operation_id": "same-op", "terminal_id": "end", "artifact_sha256": sha}
    post_state = {**pre, "execution_status": "CACHED", "evidence_id": "native-result",
                  "result_artifact_sha256": digest("native-result")}
    final_menu = menu(scope, receipt=post_receipt, preflight=post_state,
                      saved_thresholds=frozenset({4.0}), ledger_state="ACCOUNTED", **args)
    assert "COMPLETE_PAIR_FROM_SAVED_RESULTS" in final_menu.actions
    second = runtime.reserve(budget_c, state, {"max_tokens": 20, "observation": final_menu.observation_id})
    assert contract.validate_choice(final_menu, fixture_planner(question, final_menu, observed)) == expected_choice
    assert "REQUEST_ONE_NATIVE_DISTANCE" not in final_menu.actions
    assert final_menu.observation_id != initial.observation_id
    with pytest.raises(ValueError, match="STALE"):
        contract.validate_choice(final_menu, fixture_planner(question, initial, gap))
    with pytest.raises(ValueError, match="ACTION_NOT_OFFERED"):
        contract.validate_choice(final_menu, {"observation_id": final_menu.observation_id,
                                              "action": "REQUEST_ONE_NATIVE_DISTANCE"})
    assert state["call_count"] == 2 and first != second
    assert [row["ordinal"] for row in calls] == [1, 2]
    assert calls[0]["request_sha256"] != calls[1]["request_sha256"]
    assert budget_c.execute.call_count == 2


def test_plain_resume_cannot_clear_unknown_scientific_state():
    with pytest.raises(HTTPException) as err:
        jobs.check_resume({"phase": "ANALYSIS_ONLY"}, jobs.RESUME)
    assert err.value.detail == "FRESH_ENGINEERING_RECOVERY_EVIDENCE_REQUIRED"


def test_recovery_with_no_stable_original_identity_only_offers_reconciliation():
    scope, observed = inputs()
    choices = menu(scope, receipt={"receipt_id": "prestart-proof-without-job"},
                   observed_scope=scope, preflight={**observed, "execution_status": "NOT_STARTED"},
                   saved_thresholds=frozenset(), reference_verified=True, ledger_state="VERIFIED_PRESTART",
                   granted=True)
    assert choices.method_status == "RECONCILE" and "RECOVER_ORIGINAL_TASK" not in choices.actions
    assert "RECONCILE_EXISTING_OPERATION" in choices.actions


def test_question_can_stop_or_request_human_help_even_when_method_is_available():
    scope, observed = inputs()
    choices = menu(scope, observed_scope=scope, preflight={**observed, "execution_status": "NOT_STARTED"},
                   saved_thresholds=frozenset(), reference_verified=True, ledger_state="CLEAR", granted=True)
    for action in ("STOP", "ASK_RESEARCHER", "READ_SCOPED_EVIDENCE"):
        assert contract.validate_choice(choices, {"observation_id": choices.observation_id, "action": action}) == action


@pytest.mark.parametrize("field", ["evidence_id", "result_artifact_sha256", "task_id"])
def test_partial_registration_is_not_a_new_science_opportunity(field):
    scope, state = inputs()
    choices = menu(scope, observed_scope=scope, preflight={**state, "execution_status": "NOT_STARTED",
                   field: "partial-read"}, saved_thresholds=frozenset(), reference_verified=True,
                   ledger_state="CLEAR", granted=True)
    assert choices.method_status == "RECONCILE"
    assert "REQUEST_ONE_NATIVE_DISTANCE" not in choices.actions
