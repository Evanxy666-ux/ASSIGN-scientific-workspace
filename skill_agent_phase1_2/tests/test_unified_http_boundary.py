"""Exercise the actual local boundary on a synthetic, network-free FastAPI app."""
from types import SimpleNamespace
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from skill_agent_phase1_2.backend.security import COOKIE, LocalBoundary, Sessions


@pytest.mark.parametrize("origin,host", [("127.0.0.1", "127.0.0.1"), ("localhost","localhost"), ("localhost","127.0.0.1")])
def test_science_and_assistant_commands_coexist_in_formal_mode(monkeypatch,origin,host):
    monkeypatch.delenv("ASSIGN_RELEASE_QUIESCENT",raising=False)
    monkeypatch.delenv("ASSIGN_M22_FRESH_GRANT_FILE",raising=False)
    monkeypatch.delenv("ASSIGN_M22_FRESH_GRANT_SHA256",raising=False)
    app = FastAPI()
    app.state.settings = SimpleNamespace(instance_mode="local-review",origin="http://127.0.0.1:20770",api_host="127.0.0.1:20771")
    app.state.sessions = Sessions()
    app.state.unified_assistant = True
    app.add_middleware(LocalBoundary)
    seen=[]
    @app.post("/api/v1/{path:path}")
    def accepted(path:str):
        seen.append(path)
        return {"accepted":True}
    study=str(uuid4())
    paths=["/api/v1/researches", "/api/v1/providers/deepseek/configure",
           f"/api/v1/researches/{study}/cpu/context",f"/api/v1/researches/{study}/cpu/assistant/runs",
           f"/api/v1/researches/{study}/cpu/assistant/runs/{uuid4()}/cancel"]
    with TestClient(app,base_url=f"http://{host}:20771",client=("127.0.0.1",10000)) as client:
        token,nonce=app.state.sessions.issue()
        client.cookies.set(COOKIE,token)
        hdr={"origin":f"http://{origin}:20770","x-csrf-token":nonce}
        for path in paths:
            assert client.post(path,headers=hdr).status_code==200
        assert client.post(paths[-1]+"/extra",headers=hdr).status_code==403
        assert client.post(paths[0],headers={**hdr,"origin":"http://localhost:20772"}).status_code==403
        assert client.post(paths[0],headers={**hdr,"host":"outside.invalid:20771"}).status_code==403
        assert client.post(paths[0],headers={**hdr,"x-csrf-token":""}).status_code==403
        for retired in ('research-agent','contact-agent','project-agent'):
            assert client.post(f"/api/v1/researches/{study}/cpu/{retired}/runs",headers=hdr).status_code==403
        for role in ('contact_agent','reviewed_agent','project_agent'):
            setattr(app.state,role,True)
            assert all(client.post(path, headers=hdr).status_code==403 for path in paths)
            setattr(app.state,role,False)
        assert len(seen)==len(paths)
