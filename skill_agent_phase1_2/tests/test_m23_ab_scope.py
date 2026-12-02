"""Fixed candidate grants and data versions; the transport is never invoked."""
from copy import deepcopy
from datetime import datetime, timezone, timedelta
import hashlib
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from skill_agent_phase1_2.backend import m23_ab_scope as sc

@pytest.fixture
def authority(monkeypatch):
    seeds={"ror1":"10000000-0000-4000-8000-000000000001","p2y14r":"10000000-0000-4000-8000-000000000002"}
    versions={"before":"1"*64,"after":"2"*64};now=datetime.now(timezone.utc);start=now-timedelta(minutes=5)
    quote={"sha256":"3"*64,"verified_at":start.isoformat()};objective=hashlib.sha256(sc.TARGET.encode()).hexdigest()
    sites={k:dict(origin=f"http://127.0.0.1:{w}",api_host=f"127.0.0.1:{a}",science_pg_port=p,release_sha="a"*40,
                  web_build_id=k+"TestFixture") for k,(w,a,p) in sc.SITES.items()}
    cases=[{"track":t,"study":s,"view":v,"dataset_version":versions["after" if v in ("B1","after") else "before"],
            "objective_sha256":objective} for t,s,v in sc.FIXED_SEATS]
    grant={"version":"assign.m23.ab-grant.v4","family":sc.FAMILY,"mode":"candidate","revision":1,
           "campaign":sc.name(1),"track_sites":sites,"studies":seeds,"dataset_versions":versions,"cases":cases,
           "objective_sha256":objective,"approved_at":start.isoformat(),"expires_at":(start+timedelta(days=7)).isoformat(),
           "currency":"CNY","family_micro_cny":sc.CEILING_MICRO,"max_concurrency":1,"limits":deepcopy(sc.LIMITS),
           "historical":{"outside_v1_micro":171666,"reviewed_floor_micro":127656,"receipt_sha256":"4"*64,
                         "main_grant_sha256":"5"*64,"remedy_grant_sha256":"6"*64},
           "provider":"DeepSeek Official API","endpoint":sc.policy.official.ENDPOINT,"model":sc.policy.official.MODEL_ID,
           "credential_reference":"session-vault","price_verified_at":quote["verified_at"],"price_evidence_sha256":quote["sha256"],
           "inputs":{"archive_a_sha256":"7"*64,"scope_b_sha256":"8"*64},"repairs":[]}
    appro={"version":"assign.m23.ab-activation.v4","family":sc.FAMILY,"decision":"APPROVED",
           "campaign":sc.name(1),"mode":"candidate","grant_sha256":"b"*64}
    docs={"ASSIGN_M23_AB_GRANT":(grant,"b"*64),"ASSIGN_M23_AB_OPERATOR_APPROVAL":(appro,"c"*64)}
    monkeypatch.setattr(sc.scope,"read_pinned",lambda name:docs[name])
    monkeypatch.setattr(sc.scope,"_registry",lambda settings:({"studies":seeds,"views":{v:{"dataset_version":k} for v,k in versions.items()}},"7"*64))
    monkeypatch.setattr(sc.policy,"read_price_evidence",lambda file:quote)
    monkeypatch.setenv("ASSIGN_RELEASE_SHA","a"*40)
    monkeypatch.setenv("ASSIGN_M23_B_SCOPE_SHA256","8"*64)
    def check(track,view):
        site=sites[track]
        monkeypatch.setenv("ASSIGN_M23_AB_WEB_BUILD_ID",site["web_build_id"])
        settings=SimpleNamespace(origin=site["origin"],api_host=site["api_host"],instance_mode="local-review",
            dsn="postgresql://127.0.0.1:"+str(site["science_pg_port"])+"/synthetic")
        return sc.authorized(settings,track,seeds["p2y14r"],view)
    return grant,appro,docs,quote,check

def test_both_sites_and_independent_price_refresh(authority,monkeypatch):
    g,_,docs,quote,check=authority
    assert check("A","before")[0]["campaign"]==check("B","B2")[0]["campaign"]
    g["price_verified_at"]=(datetime.now(timezone.utc)-timedelta(days=3)).isoformat()
    with pytest.raises(HTTPException):check("B","B2")
    now=datetime.now(timezone.utc).isoformat()
    quote.update(sha256="d"*64,verified_at=now)
    docs["ASSIGN_M23_AB_PRICE_REFRESH"]=({"version":"assign.m23.ab-price-refresh.v1","grant_sha256":"b"*64,
           "quote_sha256":quote["sha256"],"verified_at":now,"model":g["model"],"currency":"CNY"},"e"*64)
    monkeypatch.setenv("ASSIGN_M23_AB_PRICE_REFRESH_FILE","synthetic")
    assert check("A","after")[1]=="b"*64

@pytest.mark.parametrize("alter",[
    lambda g,a: a.update(grant_sha256="0"*64),
    lambda g,a: g.update(family_micro_cny=100000001),
    lambda g,a: g["cases"].pop(),
    lambda g,a: g["cases"][1].update(dataset_version="0"*64),
    lambda g,a: g["inputs"].update(scope_b_sha256="6"*64),
    lambda g,a: g.update(model="other"),
    lambda g,a: g.update(expires_at=(datetime.now(timezone.utc)-timedelta(seconds=1)).isoformat())])
def test_reject_wrong_budget_source_model_and_window(authority,alter):
    g,a,_,_,check=authority
    alter(g,a)
    with pytest.raises(HTTPException):check("B","B2")
