from unittest.mock import AsyncMock, patch
import httpx
import pytest
from fastapi.testclient import TestClient
from skill_agent_phase1_2.backend import m23_ux_readonly_gateway as gate

RUN="13bd3b80-0a4c-4e61-9823-f1a409e88590"
BASE=f"/api/v1/researches/{gate.P2}/cpu/project-agent"
def test_scientific_and_history_lineage():
    assert gate.upstream(f"/api/v1/researches/{gate.P2}/cpu/binding-predictions/workspace")==39775
    assert gate.upstream(BASE)==43771 and gate.upstream(BASE.replace("project-agent","research-agent/reviewed"))==39773
    assert not gate.checked_url("https://example.org/data")
    assert not gate.checked_url("http://127.0.0.1:20770/binding-predictions")
    assert gate.checked_url("http://127.0.0.1:43778/binding-predictions?study="+gate.P2)

@pytest.fixture
def client():
    with TestClient(gate.app,base_url="http://127.0.0.1:44770",client=("127.0.0.1",55000)) as c:yield c

def test_writes_never_reach_science(client):
    with patch.object(gate,"fetch",AsyncMock()) as fetch:
        r=client.post(BASE.replace("project-agent","binding-predictions/results/register"),json={})
        assert r.status_code==405
        fetch.assert_not_awaited()

def test_cross_origin_cannot_reuse(client):
    with patch.object(gate,"fetch",AsyncMock()) as fetch:
        r=client.post(BASE+"/runs",headers={"Origin":"http://example.org"},json={"objective":"known"})
        assert r.status_code==403
        fetch.assert_not_awaited()

@pytest.mark.parametrize("question,expected,reason",[("old",200,"reused"),("different",409,"PROJECT_AUTHORIZED_RUN_ALREADY_EXISTS")])
def test_completed_slot_feedback_is_read_only(client,question,expected,reason):
    original={"id":RUN,"study":gate.P2,"status":"COMPLETE","objective":"old"}
    index={"admission_status":"OCCUPIED","existing_run_id":RUN}
    reader=AsyncMock(side_effect=[httpx.Response(200,json=index),httpx.Response(200,json=original)])
    csrf=client.get("/api/v1/session").json()["csrf_token"]
    with patch.object(gate,"fetch",reader):
        out=client.post(BASE+"/runs",headers={"Origin":gate.CURRENT,"X-CSRF-Token":csrf},json={"objective":question})
    assert out.status_code==expected and out.json().get("detail",out.json().get("submission_kind"))==reason
    assert out.headers["x-assign-existing-run"]==RUN
    assert [call.args for call in reader.await_args_list]==[(43771,BASE,[]),(43771,BASE+"/runs/"+RUN,[])]

def test_archive_subject_mismatch_rejects(client):
    index={"admission_status":"OCCUPIED","existing_run_id":RUN}
    original={"id":RUN,"study":"different study","status":"COMPLETE","objective":"old"}
    csrf=client.get("/api/v1/session").json()["csrf_token"]
    with patch.object(gate,"fetch",AsyncMock(side_effect=[httpx.Response(200,json=index),httpx.Response(200,json=original)])):
        r=client.post(BASE+"/runs",headers={"Origin":gate.CURRENT,"X-CSRF-Token":csrf},json={"objective":"old"})
    assert r.status_code==409 and r.json()["detail"]=="UX_HISTORY_SCOPE_MISMATCH"
