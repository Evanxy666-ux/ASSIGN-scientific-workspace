"""External-source grants must bind original scientific bytes and a unique local object."""
from unittest.mock import patch
import pytest
from fastapi import HTTPException
from skill_agent_phase1_2.backend import m22_external_source as source, m22_fresh_grant as fresh
from skill_agent_phase1_2.tests.test_m22_fresh_grant import grant


def source_grant(phase="INPUT_ONLY"):
    data = grant(phase)
    data.update(schema=fresh.SOURCE_SCHEMA, environment="formal-rehearsal", methods=[])
    b = {k:"a" * 64 for k in fresh.SOURCE_KEYS if k.endswith("sha256")}
    b.update(release_sha="1" * 40, external_research_id=data["research_id"], attempt_id="attempt-A")
    if phase == "REVIEWED_RESULT":
        b["package_sha256"] = data["execution"]["package_sha256"]
        data["execution"]["specification_sha256"] = b["specification_sha256"]
    data["external_source"] = b
    return data


@pytest.mark.parametrize("phase", ["INPUT_ONLY", "REVIEWED_RESULT"])
def test_separately_pinned_phases(phase):
    data = source_grant(phase)
    assert fresh.validate(data, "formal-rehearsal") == data
    for wrong in ("candidate", "formal"):
        with pytest.raises(HTTPException):
            fresh.validate(data, wrong)
    with pytest.raises(HTTPException):
        fresh.validate(grant(), "formal-rehearsal")
    with pytest.raises(HTTPException):
        fresh.validate({**data, "methods":["plip"]}, "formal-rehearsal")


def test_result_pin_does_not_follow_replaced_source():
    data = source_grant("REVIEWED_RESULT")
    data["execution"]["specification_sha256"] = "2" * 64
    with pytest.raises(HTTPException, match="FRESH_EXTERNAL_EXECUTION_SCOPE"):
        fresh.validate(data, "formal-rehearsal")


def test_no_caller_controlled_archive_or_package_generation():
    data = source_grant()
    path = f"/api/v1/researches/{data['research_id']}/cpu/binding-predictions/"
    with patch.object(fresh, "active", return_value=data):
        assert fresh.http_write(path+"reviewed-source", "POST") is None
        with pytest.raises(HTTPException):
            fresh.http_write(path+"packages", "POST")
        with pytest.raises(HTTPException):
            fresh.http_write(path+"analysis-jobs", "POST")


def test_separate_local_object_ids_and_ambiguous_matches():
    g=source_grant()
    study={"target_accession":g["target"], "species":g["species"]}
    ligand={"id":"external_parent","role":"PARENT","identity_hash":"complete","full_inchikey":g["full_inchikey"],"smiles":"test"}
    m={"molecule":ligand}
    parent={**ligand,"id":g["molecule_id"],"grade":"A"}
    ct={"type":"full length","sequence_sha256":"s","accession":g["target"],"species":g["species"],
        "sequence":"ABC","canonical_positions":[1,2,3]}
    c={**ct, "id":"local-only-construct"}
    args=(study,{parent["id"]:parent})
    assert source.resolve_local(*args,[],g,m,ct) == (parent,None)
    assert source.resolve_local(*args,[c],g,m,ct) == (parent,c)
    with pytest.raises(HTTPException):
        source.resolve_local(study,{parent["id"]:parent,"other":{**parent,"id":"other"}},[],g,m,ct)
    for wrong in ([c,{**c,"id":"other"}],[{**c,"canonical_positions":[1,2,9]}]):
        with pytest.raises(HTTPException):
            source.resolve_local(*args,wrong,g,m,ct)
    with pytest.raises(HTTPException):
        source.resolve_local(study,{parent["id"]:{**parent,"smiles":"other stereochemistry"}},[],g,m,ct)



def test_local_browser_boundary_passes_only_the_exact_reviewed_source_action():
    from types import SimpleNamespace
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from skill_agent_phase1_2.backend import security

    g=source_grant()
    app=FastAPI()
    app.state.settings=SimpleNamespace(instance_mode="local-review",origin="http://127.0.0.1:39270",api_host="127.0.0.1:39271")
    app.state.sessions=security.Sessions()
    app.add_middleware(security.LocalBoundary)
    route=f"/api/v1/researches/{g['research_id']}/cpu/binding-predictions/reviewed-source"
    @app.post(route)
    def fixture():
        return {"reached":True}
    session,csrf=app.state.sessions.issue()
    with TestClient(app,base_url=app.state.settings.origin,client=("127.0.0.1",10001)) as client:
        client.cookies.set(security.COOKIE,session)
        with patch.object(fresh,"active",return_value=g):
            assert client.post(route).json()["detail"]=="CSRF_TOKEN_REQUIRED"
            assert client.post(route,headers={"x-csrf-token":csrf}).json()=={"reached":True}
            assert client.post(route+"-other",headers={"x-csrf-token":csrf}).status_code==403
        with patch.object(fresh,"active",return_value=grant()):
            assert client.post(route,headers={"x-csrf-token":csrf}).status_code==403


@pytest.mark.parametrize("expired,registered,expected", [(False,False,"INPUT_ONLY"),(True,False,"EXPIRED"),
                                                         (False,True,"SOURCE_REGISTERED"),(True,True,"EXPIRED")])
def test_package_page_discloses_source_phase_without_showing_an_expired_action(monkeypatch,expired,registered,expected):
    from contextlib import nullcontext
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from skill_agent_phase1_2.backend import m2_packages

    g=source_grant()
    g["expires_at"]=(datetime.now(timezone.utc)+timedelta(hours=-1 if expired else 1)).isoformat()
    monkeypatch.setenv("ASSIGN_M22_ACCEPTANCE","formal-rehearsal")
    monkeypatch.setattr(fresh,"active",lambda **kw:g)
    monkeypatch.setattr(m2_packages,"available",lambda c,rid:({}, {}, []))
    records=[{"package_sha256":g["external_source"]["package_sha256"],"external_origin":{"operator_source":g["external_source"]}}] if registered else []
    monkeypatch.setattr(m2_packages,"package_summaries",lambda c,rid:records)
    app=FastAPI()
    app.include_router(m2_packages.router(SimpleNamespace(transaction=lambda:nullcontext(None)),None))
    with TestClient(app) as client:
        response=client.get(f"/api/v1/researches/{g['research_id']}/cpu/binding-predictions/package-inputs")
        assert response.status_code==200 and response.json()["external_source_phase"]==expected
        assert response.json()["packages"]==records


def test_renewal_preserves_first_source_and_refuses_a_changed_origin():
    origin={"research_id":"external-study","operator_source":source_grant()["external_source"]}
    first="1"*64
    stored={"external_origin":{**origin,"source_grant_sha256":first}}
    assert source.original_registration(origin,stored)==first
    with pytest.raises(HTTPException, match="FRESH_SOURCE_REGISTRATION_CONFLICT"):
        source.original_registration({**origin,"research_id":"wrong"},stored)
    assert stored["external_origin"]["source_grant_sha256"]==first
