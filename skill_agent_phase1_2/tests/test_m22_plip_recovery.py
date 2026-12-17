"""Explicit pre-model PLIP recovery. No scientific calculation or live grant is used."""
from copy import deepcopy
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException

from skill_agent_phase1_2.backend import m2_analysis_jobs as jobs, m2_plip as plip, m22_plip_recovery as r


JOB = {"id":"job", "research_id":"study", "workflow_version":jobs.native.VERSION,
       "methods":[jobs.science.PLIP], "pose_ids":["pose"], "run_ids":["run"], "reference_pose_id":None}
GRANT = {"phase":"ANALYSIS_ONLY", "environment":"candidate", "campaign":"campaign", "sha256":"grant",
         "research_id":"study", "methods":["plip"], "analysis_binding":{"pose_id":"pose","run_id":"run"}}
END = {"id":"end", "job_id":"job", "attempt_id":"job", "status":"PARTIAL", "stages":[{
    "method":"NEW_PLIP", "status":"RESTRICTED", "started":False, "execution_verified":False,
    "reason":"M2_PLIP_MEMORY_LOW", "input_reviews":[{"pose":"pose","source_selected_pose_id":"pose",
        "layer":"STRUCTURE_STAGE","reason":"M2_PLIP_MEMORY_LOW","started":False}]}]}
POSE = {"id":"pose", "source_type":"M2_STANDARD_BOLTZ", "layer":"STRUCTURE_STAGE", "prediction_signature":"sig",
        "artifacts":{"ligand":"lig"}, "identity_hash":"id", "sequence_sha256":"seq","mapping":[{"aa":"A"}]}


def test_precise_initial_terminal_only():
    r.prestart_receipt(JOB, END, "pose")


@pytest.mark.parametrize("delta", [
    {"status":"COMPLETED"},{"attempt_id":"other"},{"job_id":"other"},{"stages":[]},
    {"stage":{"started":True}},{"stage":{"reason":"NO_INTERACTIONS"}},{"stage":{"execution_verified":True}},
    {"stage":{"result":"result"}},{"stage":{"input_reviews":[]}},
    {"review":{"pose":"other"}},{"review":{"source_selected_pose_id":"other"}},{"review":{"started":True}},
])
def test_reject_ineligible_terminal(delta):
    event = deepcopy(END)
    if "stage" in delta:
        event["stages"][0].update(delta["stage"])
    elif "review" in delta:
        event["stages"][0]["input_reviews"][0].update(delta["review"])
    else:
        event.update(delta)
    with pytest.raises(HTTPException):
        r.prestart_receipt(JOB, event, "pose")


def setup_evidence(monkeypatch):
    c = MagicMock()
    monkeypatch.setattr(r.fresh, "current", lambda *args, **kw: GRANT)
    monkeypatch.setattr(r.fresh, "method_scope", lambda *args: None)
    monkeypatch.setattr(jobs.predictions, "pose", lambda *args: POSE)
    monkeypatch.setattr(jobs, "latest_event", lambda *args: {"kind":jobs.END, "metadata":END})
    c.execute.return_value.fetchone.return_value = None
    return c


def test_stable_original_operation_and_start_ambiguity(monkeypatch):
    c = setup_evidence(monkeypatch)
    before = [plip.VERSION,"study","pose","sig",{"ligand":"lig"},"id","seq",[{"aa":"A"}],"NEW_PLIP"]
    assert plip.operation_key("study",POSE) == r.digest(before)
    assert plip.operation_key("study",POSE,"level") == r.digest([*before,plip.stage.VERSION,"level"])
    c.execute.return_value.fetchone.side_effect = [{"body_sha256":"original"}, None]
    proof = r.evidence(c,"study",JOB,GRANT)
    assert proof["operation_id"] == r.digest(["candidate","study","contact-analysis",r.digest(before)])
    assert proof["source_receipt_sha256"] == r.digest(END)
    c.execute.return_value.fetchone.side_effect = [{"body_sha256":"original"}, {"conflict":1}]
    with pytest.raises(HTTPException, match="FRESH_PLIP_EXECUTION_RECONCILIATION_REQUIRED"):
        r.evidence(c,"study",JOB,GRANT)


@pytest.mark.parametrize("change", [{"methods":[jobs.science.DISTANCE]}, {"pose_ids":["other"]},
                                   {"run_ids":["other"]},{"reference_pose_id":"extra"}])
def test_other_scientific_scopes_closed(monkeypatch,change):
    with pytest.raises(HTTPException):
        r.evidence(setup_evidence(monkeypatch),"study",{**JOB,**change},GRANT)


def test_request_and_worker_single_budget_and_dispatch(monkeypatch):
    calls=[]
    def save(conn, rid, kind, key, payload):
        if any(k==kind and n==key for k,n in calls):return payload,False
        calls.append((kind,key))
        return {**payload,"id":kind},True
    monkeypatch.setattr(r,"ticket",save)
    conn=setup_evidence(monkeypatch)
    conn.execute.return_value.fetchone.side_effect = [{"body_sha256":"original"}, None]
    proof=r.evidence(conn,"study",JOB,GRANT)
    conn.execute.return_value.fetchone.side_effect = None
    monkeypatch.setattr(r,"evidence",lambda *args:proof)
    monkeypatch.setattr(r,"admit_resources",lambda:3*1024**3)
    conn.execute.return_value.fetchone.return_value={"ok":True}
    conn.execute.return_value.fetchall.return_value=[]
    event=r.request(conn,"study",JOB,GRANT)
    assert event["source_receipt_id"]=="end" and event["method_key"]==plip.operation_key("study",POSE)
    with pytest.raises(HTTPException):
        r.request(conn,"study",JOB,GRANT)
    with pytest.raises(HTTPException):
        r.dispatch(conn,"study",JOB,GRANT,{**event,"operation_id":"other"},event["id"])
    with pytest.raises(HTTPException):
        r.dispatch(conn,"study",JOB,GRANT,event,"wrong callback")
    assert r.dispatch(conn,"study",JOB,GRANT,event,event["id"])
    with pytest.raises(HTTPException):
        r.dispatch(conn,"study",JOB,GRANT,event,event["id"])
    assert [k for k,n in calls]==[jobs.RESUME,r.DISPATCH]


@pytest.mark.parametrize("used", [[{"method":"plip"}], [{"method":"anything"}]*4])
def test_scoped_recovery_caps(monkeypatch,used):
    c=setup_evidence(monkeypatch)
    monkeypatch.setattr(r,"evidence",lambda *args:{})
    c.execute.return_value.fetchone.return_value={"ok":True}
    c.execute.return_value.fetchall.return_value=used
    with patch.object(r,"ticket") as write,pytest.raises(HTTPException,match="EXHAUSTED"):
        r.request(c,"study",JOB,GRANT)
    write.assert_not_called()


def test_resources_low_never_starts_scientific_worker(monkeypatch):
    proof={"schema":r.SCHEMA,"operation_id":"op","source_receipt_id":"end","pose_id":"pose"}
    c=setup_evidence(monkeypatch); c.execute.return_value.fetchone.return_value={"ok":True}
    monkeypatch.setattr(r,"evidence",lambda *args:proof)
    monkeypatch.setattr(plip.strict,"resource_preflight",MagicMock(side_effect=ValueError(r.REASON)))
    with patch.object(r,"ticket",return_value=({},True)) as write:
        with pytest.raises(HTTPException,match=r.REASON):
            r.request(c,"study",JOB,GRANT)
        write.assert_not_called()
        assert r.dispatch(c,"study",JOB,GRANT,{**proof,"id":"event"},"event") is False
        assert [v.args[2] for v in write.call_args_list]==[r.DISPATCH,jobs.END]
        assert write.call_args.args[-1]["stages"][0]["started"] is False


def test_original_browser_grant_receipt_required(monkeypatch):
    c=setup_evidence(monkeypatch)
    with pytest.raises(HTTPException,match="ORIGINAL_JOB_GRANT_RECEIPT"):
        r.evidence(c,"study",JOB,GRANT)
