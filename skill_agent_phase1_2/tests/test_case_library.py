import hashlib
import json
import shutil

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from skill_agent_phase1_2.backend import case_library as library


def pin(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture()
def api(monkeypatch):
    monkeypatch.delenv("ASSIGN_CASE_LIBRARY_ROOT", raising=False)
    monkeypatch.delenv("ASSIGN_CASE_LIBRARY_SHA256", raising=False)
    app = FastAPI()
    app.include_router(library.router())
    return TestClient(app)


@pytest.fixture()
def installed(tmp_path, monkeypatch, api):
    root = tmp_path / "installed"
    shutil.copytree(library.BUILTIN, root)
    monkeypatch.setenv("ASSIGN_CASE_LIBRARY_ROOT", str(root))
    monkeypatch.setenv("ASSIGN_CASE_LIBRARY_SHA256", pin(root/"catalog.json"))
    return api, root


def test_portable_demo_and_identity(api):
    assert [row["id"] for row in api.get("/api/v1/cases").json()["cases"]] == ["ror1-demo"]
    route = "/api/v1/cases/ror1-demo"
    obj = api.get(route).json()
    assert obj["summary"]["kind"] == "SYNTHETIC_DEMONSTRATION"
    for a in obj["assets"]:
        segment = "view" if a["permission"] == "VIEW" else "artifacts"
        resp = api.get(f"{route}/{segment}/{a['key']}")
        assert resp.status_code == 200
        assert hashlib.sha256(resp.content).hexdigest() == a["sha256"] == resp.headers["X-Content-SHA256"]
        assert a["distribution"] == "SYNTHETIC_EXAMPLE"


def test_read_only_and_separate_scope(api):
    prefix = "/api/v1/cases/ror1-demo"
    assert api.get(prefix+"/artifacts/demo-ethanol").status_code == 404
    assert api.get(prefix+"/view/input").status_code == 404
    assert api.get("/api/v1/cases/missing/artifacts/input").status_code == 404
    assert api.post(prefix).status_code == 405
    assert api.put(prefix).status_code == 405
    assert api.delete(prefix).status_code == 405


@pytest.mark.parametrize("damage",["manifest","wrong-asset","missing-asset","wrong-pin","missing-pin"])
def test_fail_closed(installed, monkeypatch, damage):
    api, root = installed
    route = "/api/v1/cases/ror1-demo"
    source = root/"ror1-demo"/"input.csv"
    if damage == "manifest":
        with (root/"ror1-demo"/"case.json").open("ab") as f:
            f.write(b" ")
    elif damage == "wrong-asset":
        source.write_bytes(source.read_bytes()+b"x")
        route += "/artifacts/input"
    elif damage == "missing-asset":
        source.unlink()
        route += "/artifacts/input"
    elif damage == "wrong-pin":
        monkeypatch.setenv("ASSIGN_CASE_LIBRARY_SHA256", "0"*64)
    else:
        monkeypatch.delenv("ASSIGN_CASE_LIBRARY_SHA256")
    assert api.get(route).status_code == 409


def test_private_package_cannot_enable_raw_download(installed,monkeypatch):
    api, root = installed
    case = root/"ror1-demo"/"case.json"
    body = json.loads(case.read_bytes())
    body["summary"]["access"] = "LOCAL_SHOWCASE_ONLY"
    body["summary"]["kind"] = "HISTORICAL_REPLAY"
    case.write_text(json.dumps(body), encoding="utf8")
    catalog = root/"catalog.json"
    index = json.loads(catalog.read_bytes())
    index["entries"][0] = dict(summary=body["summary"],sha256=pin(case))
    catalog.write_text(json.dumps(index),encoding="utf8")
    monkeypatch.setenv("ASSIGN_CASE_LIBRARY_SHA256",pin(catalog))
    assert api.get("/api/v1/cases/ror1-demo/artifacts/input").status_code == 409
