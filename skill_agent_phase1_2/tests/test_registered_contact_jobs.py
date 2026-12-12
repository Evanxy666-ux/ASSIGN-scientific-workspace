from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from threading import Barrier, Lock
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import HTTPException
from skill_agent_phase1_2.backend import m22_native_analysis as native, m22_validation as validation, m2_analysis_jobs as jobs
from skill_agent_phase1_2.scientific import geometry_contacts as g, m2_contact_methods as m
from skill_agent_phase1_2.tests.unified_fixtures import synthetic_analysis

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


def test_plain_resume_cannot_clear_unknown_scientific_state():
    with pytest.raises(HTTPException) as err:
        jobs.check_resume({"phase": "ANALYSIS_ONLY"}, jobs.RESUME)
    assert err.value.detail == "FRESH_ENGINEERING_RECOVERY_EVIDENCE_REQUIRED"
