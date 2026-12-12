"""CPU bootstrap checks use no database, external transport, or model."""
import asyncio
import sys

from unittest.mock import patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

from skill_agent_phase1_2.backend.cpu_app import BodyLimit, create_app
from skill_agent_phase1_2.backend.config import Settings


def test_routes_and_local_session():
    settings = Settings.environment()
    app = create_app(settings)
    with TestClient(app, base_url=settings.origin, client=("127.0.0.1", 10000)) as client:
        assert client.get("/api/v1/researches").status_code == 401
        response = client.get("/api/v1/session")
        assert response.status_code == 200
        csrf = response.json()["csrf"]
        compare_path = "/api/v1/researches/00000000-0000-4000-8000-000000000001/cpu/contact-comparisons"
        assert client.post(compare_path, json={}).json()["detail"] == "CSRF_TOKEN_REQUIRED"
        # An admitted POST reaches FastAPI body validation, without opening a database.
        assert client.post(compare_path, json={}, headers={"x-csrf-token": csrf}).status_code == 422
        assert client.post(compare_path+"/other", json={}, headers={"x-csrf-token": csrf}).status_code == 403
        for path in ("/api/v1/runs/preflight", "/api/v1/imports/drugclip",
                     "/api/v1/researches/00000000-0000-4000-8000-000000000001/prospective-protocols"):
            denied = client.post(path, json={}, headers={"x-csrf-token": csrf})
            assert denied.status_code == 403
            assert denied.json()["detail"] == "LOCAL_CPU_REVIEW_ACTION_UNAVAILABLE"
        # Only the exact same-snapshot presentation route proceeds to the Fresh grant and body checks.
        outputs = compare_path.rsplit("/", 1)[0] + "/binding-predictions/outputs"
        source_id = "00000000-0000-4000-8000-000000000002"
        recovery = f"{outputs}/{source_id}/render-recovery"
        assert client.post(recovery, json={}).json()["detail"] == "CSRF_TOKEN_REQUIRED"
        assert client.post(recovery, json={}, headers={"x-csrf-token": csrf}).status_code == 422
        with patch("skill_agent_phase1_2.backend.m22_fresh_grant.http_write",
                   side_effect=HTTPException(403, "FRESH_ROUTE_NOT_AUTHORIZED")) as guard:
            response_denied = client.post(recovery, json={"reason": "LAYOUT"}, headers={"x-csrf-token": csrf})
            assert response_denied.status_code == 403 and response_denied.json()["detail"] == "FRESH_ROUTE_NOT_AUTHORIZED"
            guard.assert_called_once_with(recovery, "POST")
        for bad_path in (outputs + "/render-recovery", outputs + "/invalid/render-recovery", recovery + "/other"):
            assert client.post(bad_path, json={}, headers={"x-csrf-token": csrf}).json()["detail"] == "LOCAL_CPU_REVIEW_ACTION_UNAVAILABLE"
        assert response.cookies and "HttpOnly" in response.headers["set-cookie"]
        assert client.get("/api/v1/capabilities").json()["mode"] == "local-review"
        assert client.post("/api/v1/researches", json={}).status_code == 403
        assert client.get("/api/v1/session", headers={"origin":"https://foreign.invalid"}).status_code == 403
    paths = {r.path for r in app.routes if hasattr(r,"path")}
    assert "/api/v1/researches" in paths and "/api/v1/health/live" in paths
    assert "/api/v1/runs" not in paths
    assert "skill_agent_phase1_2.scientific.cloud_boltz" not in sys.modules


def test_chunked_limit_rejects_before_dispatch():
    sent = []
    stream = iter(({"type":"http.request","body":b"abcd","more_body":True},
                   {"type":"http.request","body":b"ef","more_body":False}))

    async def reject_dispatch(*args):
        raise AssertionError("An oversized upload reached the application")

    async def receive():
        return next(stream)

    async def send(msg):
        sent.append(msg)

    scope = {"type":"http","headers":[],"method":"POST"}
    asyncio.run(BodyLimit(reject_dispatch,limit=5)(scope,receive,send))
    assert sent[0]["status"] == 413
