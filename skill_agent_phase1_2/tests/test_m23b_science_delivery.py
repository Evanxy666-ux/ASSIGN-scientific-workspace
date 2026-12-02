"""Offline tests for scope enforcement, stable readback and no duplicate scientific dispatch."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest
from fastapi import HTTPException

from skill_agent_phase1_2.backend import m23b_science as s, m23b_science_worker as worker


def test_b1_and_b3_cannot_reach_model_verification_or_worker():
    for case in ("B1","B3"):
        with patch.object(s,"_request") as worker_call, patch.object(s,"_grant") as grant, pytest.raises(HTTPException):
            s.submit(None,case,agent_run_id=str(uuid4()),decision_id=str(uuid4()),observation_id="obs")
        grant.assert_not_called()
        worker_call.assert_not_called()


def test_model_verification_failure_never_dispatches(monkeypatch):
    from skill_agent_phase1_2.backend import m23b_agent
    monkeypatch.setattr(s,"_grant",lambda *a: {"grant_sha256":"a"*64,"expires_at":"unused"})
    def deny(*a,**kw): raise HTTPException(403,"CONTACT_MODEL_DECISION_REQUIRED")
    monkeypatch.setattr(m23b_agent,"verify_decision",deny)
    with patch.object(s,"_request") as call,pytest.raises(HTTPException):
        s.submit(None,"B2",agent_run_id=str(uuid4()),decision_id=str(uuid4()),observation_id="obs")
    call.assert_not_called()


def test_request_start_links_to_verified_model_operation(monkeypatch):
    from skill_agent_phase1_2.backend import m23b_agent
    run, choice=str(uuid4()),str(uuid4())
    monkeypatch.setattr(s,"_grant",lambda *a: {"grant_sha256":"g","expires_at":"time"})
    model=Mock(return_value={"provider_invocation_id":"i"})
    monkeypatch.setattr(m23b_agent,"verify_decision",model)
    with patch.object(s,"_request",return_value={"task_id":"fixture"}) as call:
        reply=s.submit(None,"B2",agent_run_id=run,decision_id=choice,observation_id="observed")
    assert reply=={"task_id":"fixture"}
    model.assert_called_once_with(None,case_id="B2",agent_run_id=run,decision_id=choice,
                                  observation_id="observed",action="REQUEST_ONE_NATIVE_DISTANCE")
    assert call.call_args.args[2:]==("submit",{"grant_sha256":"g","expires_at":"time","agent_run_id":run,
                                              "decision_id":choice,"observation_id":"observed"})


def test_unknown_stale_or_repeated_request_never_enters_worker(monkeypatch):
    from contextlib import nullcontext
    agent, decision=str(uuid4()), str(uuid4())
    payload={"grant_sha256":"g","expires_at":datetime.now(timezone.utc).isoformat(),
             "agent_run_id":agent,"decision_id":decision,"observation_id":"pre"}
    c=Mock()
    db=SimpleNamespace(transaction=lambda:nullcontext(c))
    monkeypatch.setattr(worker,"registry",lambda case: ({"binding":{}},{}, "pin"))
    monkeypatch.setattr(worker,"Settings",SimpleNamespace(environment=lambda:None))
    monkeypatch.setattr(worker,"Database",lambda *a:db)
    work=Mock()
    monkeypatch.setattr(worker.jobs,"run",work)
    monkeypatch.setattr(worker,"observe",lambda *a,**kw:dict(observation_id="post",scientific_state="RECONCILE",
                                                             task_id="old",allowed_actions=["STOP"]))
    c.execute.return_value.fetchone.return_value=None
    with pytest.raises(HTTPException,match="B_STALE_MODEL_OBSERVATION"):worker.run("B2","submit",payload)
    c.execute.return_value.fetchone.return_value={"agent_run":agent,"decision":decision,"observation_id":"pre"}
    assert worker.run("B2","submit",payload)["task_id"]=="old"
    with pytest.raises(HTTPException,match="B_CPU_LIMIT_USED"):worker.run("B2","submit",{**payload,"decision_id":str(uuid4())})
    work.assert_not_called()


def test_pre_worker_expired_grant_stops_before_task(monkeypatch):
    from contextlib import nullcontext
    c=Mock();c.execute.return_value.fetchone.return_value=None
    monkeypatch.setattr(worker,"registry",lambda case: ({"binding":{}},{}, "pin"))
    monkeypatch.setattr(worker,"Settings",SimpleNamespace(environment=lambda:None))
    monkeypatch.setattr(worker,"Database",lambda *a:SimpleNamespace(transaction=lambda:nullcontext(c)))
    monkeypatch.setattr(worker,"observe",lambda *a,**kw:dict(observation_id="pre",scientific_state="QUALIFIED_MISSING",
                                                             task_id=None,allowed_actions=["REQUEST_ONE_NATIVE_DISTANCE"]))
    monkeypatch.setattr(worker.m2_alignment,"preflight",lambda:None)
    with patch.object(worker.native,"select") as select, patch.object(worker.jobs,"run") as work, pytest.raises(HTTPException,match="EXPIRED"):
        worker.run("B2","submit",{"grant_sha256":"g","expires_at":(datetime.now(timezone.utc)-timedelta(minutes=1)).isoformat(),
                   "agent_run_id":str(uuid4()),"decision_id":str(uuid4()),"observation_id":"pre"})
    select.assert_not_called()
    work.assert_not_called()


def test_b_links_never_borrow_other_clone_results():
    for case,(name,port) in s.CASES.items():
        origin=f"http://127.0.0.1:{port}"
        items=worker.links(case,{"reader_origin":origin},"owned-job","owned-result","owned-pair")
        assert all(entry["href"].startswith(origin+"/") for entry in items)
        assert any("bpContactJob=owned-job" in entry["href"] and "bpThreshold=4" in entry["href"] for entry in items)


@pytest.mark.parametrize("case", ["B1", "B2", "B3"])
def test_current_grant_is_bound_to_each_live_scientific_observation(monkeypatch, case):
    task = str(uuid4())
    authority = {"grant_sha256": "reviewed-successor", "expires_at": "fixed-window"}
    monkeypatch.setenv("ASSIGN_M23_AB_GRANT_FILE", "local-pinned-contract")
    grant = Mock(return_value=authority)
    monkeypatch.setattr(s, "_grant", grant)
    request = Mock(side_effect=lambda settings, case_id, action, body: (case_id, action, body))
    monkeypatch.setattr(s, "_request", request)
    assert s.inspect(None, case) == (case, "inspect", authority)
    for read in (s.status, s.read):
        case_id, action, body = read(None, case, task_id=task)
        assert case_id == case and action in ("status", "read")
        assert body == {**authority, "task_id": task}
    assert grant.call_count == 3
    if case != "B2":
        with pytest.raises(HTTPException, match="B_CASE_READ_ONLY"):
            s.submit(None, case, agent_run_id="unused", decision_id="unused", observation_id="unused")
        assert request.call_count == 3


def test_unauthorized_engineering_read_has_no_active_scientific_pin(monkeypatch):
    monkeypatch.delenv("ASSIGN_M23_AB_GRANT_FILE", raising=False)
    grant = Mock(side_effect=AssertionError("pregrant use"))
    monkeypatch.setattr(s, "_grant", grant)
    monkeypatch.setattr(s, "_request", lambda settings, case_id, action, body: body)
    assert s.inspect(None, "B2") == {}
    grant.assert_not_called()


@pytest.mark.parametrize("changed", ["case_id", "native_pose_id", "dataset_version", "native_result_sha256",
                                      "experimental_result_sha256", "threshold_records", "task_id"])
def test_historical_source_only_accepts_the_original_objects_hashes_and_job(monkeypatch, changed):
    from copy import deepcopy
    row = {"research_id":s.RID,"run_id":s.RUN,"native_pose_id":s.NATIVE,"reference_pose_id":s.REFERENCE,
           "dataset_version":"view","case_id":"B2","objects":{"native_parent_label":"fixture"},"task_id":"old",
           "evidence":{"native_input_sha256":"cif","native_result_id":"result","native_result_sha256":"native",
                       "experimental_result_id":"experiment","experimental_result_sha256":"ref",
                       "threshold_records":[{"id":"j4","sha256":"frozen"}]},
           "threshold_4":{"result_id":"j4","artifact_sha256":"frozen"}}
    run={"case_id":"B2","observation":row}
    new=deepcopy(row)
    call=Mock(return_value=new)
    monkeypatch.setattr(s,"_historical_grant",Mock())
    monkeypatch.setattr(s,"_request",call)
    assert s.historical_source(None,run)==row
    assert call.call_args.args[2:]==("read",{"task_id":"old"})
    if changed in new["evidence"]:
        new["evidence"][changed]=[] if changed=="threshold_records" else "changed"
    else:new[changed]="another"
    with pytest.raises(HTTPException):s.historical_source(None,run)


@pytest.mark.parametrize("fault", ["pin","case","activation","registered_hash","scope","objective"])
def test_historical_grant_archive_never_accepts_cross_scope_or_modified_source(monkeypatch,tmp_path,fault):
    import hashlib,json
    gp=tmp_path/"frozen-grant.json";ap=tmp_path/"frozen-activation.json"
    case="B2";scope_pin="registry";version="oldview"
    question=hashlib.sha256(s.OBJECTIVE.encode()).hexdigest()
    doc={"campaign":"old","mode":"candidate","inputs":{"scope_b_sha256":scope_pin},
         "studies":{"p":s.RID},"cases":[{"track":"B","view":case,"study":"p","dataset_version":version,"objective_sha256":question}]}
    if fault=="scope":doc["inputs"]["scope_b_sha256"]="foreign"
    if fault=="objective":doc["cases"][0]["objective_sha256"]="other"
    if fault=="case":doc["cases"][0]["view"]="B3"
    gp.write_text(json.dumps(doc),encoding="utf8");pin=hashlib.sha256(gp.read_bytes()).hexdigest()
    ap.write_text(json.dumps({"grant_sha256":pin,"decision":"APPROVED" if fault!="activation" else "REJECTED","mode":"candidate","campaign":"old"}),encoding="utf8")
    record={"grant":str(gp),"approval":str(ap),"approval_sha256":hashlib.sha256(ap.read_bytes()).hexdigest()}
    if fault=="registered_hash":record["approval_sha256"]="f"*64
    monkeypatch.setenv("ASSIGN_M23B_HISTORY_GRANTS",json.dumps({pin:record}))
    monkeypatch.delenv("ASSIGN_M23_AB_GRANT_SHA256",raising=False)
    monkeypatch.setattr(s,"registry",lambda _:({},{"dataset_version":version},scope_pin))
    run={"grant_sha":"a"*64 if fault=="pin" else pin,"case_id":"B2","objective":s.OBJECTIVE,"study":s.RID,"dataset_version":version}
    with pytest.raises(HTTPException):s._historical_grant("B2",run)
