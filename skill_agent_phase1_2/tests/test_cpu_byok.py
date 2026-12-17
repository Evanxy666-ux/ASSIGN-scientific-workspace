"""No network. The optional database journey refuses every database except the M1.6 QA instance."""
import base64
from concurrent.futures import ThreadPoolExecutor
import threading
import json
import os
from pathlib import Path
import re
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from skill_agent_phase1_2.backend.config import Settings
from skill_agent_phase1_2.backend.cpu_app import create_app
from skill_agent_phase1_2.backend.cpu_byok import SessionVault
from skill_agent_phase1_2.backend.security import Sessions
from skill_agent_phase1_2.providers import deepseek_byok as provider

FIXTURE_SECRET = "sk-" + "synthetic-test-value-1"


def synthetic_response(request):
    # This deterministic transport has no real credentials or model. It can be reused by QA only.
    assert request.method == "POST" and str(request.url)==provider.ENDPOINT
    wire=json.loads(request.content)
    data=json.loads(wire["messages"][1]["content"])
    if data["objective"] == "timeout":
        raise httpx.ReadTimeout("transport unavailable")
    if data["objective"] == "rate":
        return httpx.Response(429)
    mapped=re.search(r"\[OH?[^\]]*?:(\d+)\]",data["mapped_smiles"])
    site=int(mapped[1]) if mapped else data["allowed_map_ids"][0]
    proposals=[]
    for idx in range(data["candidate_count"]):
        op={"op":"MUTATE_ATOM","map_id":site if idx==0 else 9000,"element":"F"}
        proposals.append({"operations":[op,{"op":"STOP"}],"brief_rationale":"Synthetic QA edit."})
    args=proposals[0] if len(proposals)==1 else {"candidates":proposals}
    return httpx.Response(200,json={"model":wire["model"],"choices":[{"finish_reason":"tool_calls",
        "message":{"role":"assistant","tool_calls":[{"type":"function","function":{"name":"submit_edit_proposal",
                 "arguments":json.dumps(args)}}]}}],"usage":{"prompt_tokens":13,"completion_tokens":8,"total_tokens":21}})


def test_expiring_session_key_and_independent_sessions():
    sessions=Sessions()
    a,_=sessions.issue()
    b,_=sessions.issue()
    vault=SessionVault(sessions)
    vault.replace(a,FIXTURE_SECRET)
    assert vault.status(a)["configured"] and not vault.status(b)["configured"]
    try:
        assert vault.acquire(a)==FIXTURE_SECRET
    finally:
        vault.entries[a].expiry=0
    assert not vault.status(a)["configured"]
    vault.replace(a,FIXTURE_SECRET)
    sessions.entries.clear()
    assert not vault.status(a)["configured"]


def test_loopback_configuration_no_network_redaction_and_csrf():
    settings=Settings.environment()
    with TestClient(create_app(settings),base_url=settings.origin,client=("127.0.0.1",10000)) as client:
        p="/api/v1/providers/deepseek"
        assert client.get(p+"/status").status_code==401
        csrf=client.get("/api/v1/session").json()["csrf"]
        headers={"x-csrf-token":csrf}
        assert client.post(p+"/configure",json={"key":FIXTURE_SECRET}).status_code==403
        assert client.post(p+"/configure",headers={**headers,"Origin":"https://other.invalid"},json={"key":FIXTURE_SECRET}).status_code==403
        for body in ({"filepath":"not-supported"},{"key":[FIXTURE_SECRET]},{"key":FIXTURE_SECRET,"base_url":"wrong"}):
            reply=client.post(p+"/configure",json=body,headers=headers)
            assert reply.status_code==422 and FIXTURE_SECRET not in reply.text
        result=client.post(p+"/configure",headers=headers,json={"key":FIXTURE_SECRET})
        assert result.status_code==200 and result.json()["configured"] and FIXTURE_SECRET not in result.text
        invalid_wire=client.post("/api/v1/researches/00000000-0000-4000-8000-000000000001/cpu/syncraft/generations",
                                 headers=headers,json={"key":FIXTURE_SECRET})
        assert invalid_wire.status_code==422 and FIXTURE_SECRET not in invalid_wire.text
        assert not client.post(p+"/clear",headers=headers,json={}).json()["configured"]


def test_no_retry_or_credential_disclosure_on_external_errors():
    wire=provider.request_body({"mapped_smiles":"[CH3:1][OH:2]","allowed_map_ids":[2],"anchors":[1]},
                               "test",provider.DEFAULT_MODEL,1)
    for status in (401,429,500):
        calls=[]
        def handler(req):
            calls.append(req.url)
            return httpx.Response(status,text=FIXTURE_SECRET)
        with pytest.raises(provider.GenerationFailure) as err:
            provider.generate_once(FIXTURE_SECRET,wire,1,transport=httpx.MockTransport(handler))
        assert len(calls)==1 and FIXTURE_SECRET not in str(err.value) and err.value.unknown==(status==500)
    wire["messages"][1]["content"]=json.dumps({"mapped_smiles":"[CH3:1][OH:2]","allowed_map_ids":[2],"anchors":[1],"objective":"timeout","candidate_count":1})
    with pytest.raises(provider.GenerationFailure) as err:
        provider.generate_once(FIXTURE_SECRET,wire,1,transport=httpx.MockTransport(synthetic_response))
    assert err.value.unknown


def test_exact_model_and_redaction():
    wire=provider.request_body({"mapped_smiles":"[CH3:1][OH:2]","allowed_map_ids":[2],"anchors":[1]},
                               "test",provider.DEFAULT_MODEL,1)
    def verify(model,explanation):
        def handler(request):
            reply=synthetic_response(request).json();reply["model"]=model
            call=reply["choices"][0]["message"]["tool_calls"][0]["function"]
            args=json.loads(call["arguments"]);args["brief_rationale"]=explanation;call["arguments"]=json.dumps(args)
            return httpx.Response(200,json=reply)
        return provider.generate_once(FIXTURE_SECRET,wire,1,transport=httpx.MockTransport(handler))
    official="DeepSeek-V4.1-Flash-1017"
    assert verify(official,"Fixture")["response_model"]==official
    sample="Bearer "+"fixture-not-a-real-token"
    safe=verify(official,sample)
    assert safe["proposals"][0]["schema_rejection"]=="CREDENTIAL_LIKE_MODEL_RESPONSE" and sample not in json.dumps(safe)
    with pytest.raises(provider.GenerationFailure):
        verify("DeepSeek-V4-Pro-0813","Fixture")


def test_isolated_database_rdkit_generation(monkeypatch):
    if os.getenv("ASSIGN_M16_DATABASE_QA")!="1":
        pytest.skip("Requires isolated database and local RDKit")
    assert os.environ["ASSIGN_DATABASE_URL"]=="postgresql://assign_unified_app@127.0.0.1:22872/assign_unified"
    assert str(Path(os.environ["ASSIGN_INSTANCE_DATA_ROOT"]).resolve()).casefold().startswith("d:\\assign\\qa\\m16\\")
    settings=Settings.environment()
    original=provider.generate_once
    count=[]
    pending=threading.Event()
    release=threading.Event()
    def offline(secret,wire,n):
        count.append(1)
        objective=json.loads(wire["messages"][1]["content"])["objective"]
        if objective=="concurrent":
            pending.set()
            assert release.wait(10)
        if objective=="simulate lost process":
            raise RuntimeError("SIMULATED_PROCESS_LOSS")
        return original(secret,wire,n,transport=httpx.MockTransport(synthetic_response))
    monkeypatch.setattr(provider,"generate_once",offline)
    with TestClient(create_app(settings),base_url=settings.origin,client=("127.0.0.1",10000)) as client:
        csrf=client.get("/api/v1/session").json()["csrf"]
        def post(path,data,key=None,status=200):
            response=client.post("/api/v1"+path,json=data,headers={"x-csrf-token":csrf,"Idempotency-Key":key or uuid4().hex})
            assert response.status_code==status,(response.status_code,response.text[:200])
            return response.json()
        rid=post("/researches",{"name":"BYOK synthetic QA "+uuid4().hex,"target_accession":"QA-CPU"})["id"]
        other=post("/researches",{"name":"BYOK isolated QA "+uuid4().hex,"target_accession":"QA-CPU"})["id"]
        root=f"/researches/{rid}/cpu"
        src=post(root+"/sources",{"filename":"ethanol.csv","kind":"CSV","content_base64":base64.b64encode(
            b"mol_id,smiles,vina_docking_score,drugclip_score\nDEMO,CCO,-5.1,1\n").decode()})
        v=post(root+"/screenings",{"source_id":src["id"],"threshold":"-5"})
        body={"version_id":v["id"],"identity_hash":v["candidates"][0]["identity_hash"],"objective":"synthetic","candidate_count":2}
        endpoint=root+"/syncraft/generations"
        assert post(endpoint,body,status=409)["detail"]=="BYOK_KEY_REQUIRED" and not count
        post("/providers/deepseek/configure",{"key":FIXTURE_SECRET})
        op=uuid4().hex
        response=post(endpoint,body,op)
        assert response["status"]=="COMPLETED",response
        assert response["proposal_provenance"]=="SIMULATED"
        assert [i["status"] for i in response["proposals"]]==["ACCEPTED","REJECTED"]
        assert response["proposals"][0]["receipt"]["child"]["identity"]["canonical_isomeric_smiles"]=="CCF"
        assert response["usage"]["total_tokens"]==21 and len(count)==1
        frozen=post(root+"/reports",{"version_id":v["id"]})
        html=client.get("/api/v1"+root+"/reports/"+frozen["snapshot_id"]+"/en/html").raise_for_status().text
        assert "AI edit proposal" in html and "SIMULATED" in html and "Local RDKit reconstruction" in html
        assert response["proposal_provenance"]=="SIMULATED" and response["requested_model"]==response["response_model"]
        duplicate=post(endpoint,body)
        assert duplicate["id"]==response["id"] and post(endpoint,body,op)["id"]==response["id"] and len(count)==1
        assert post(endpoint,{**body,"objective":"changed"},op,status=409)["detail"]=="IDEMPOTENCY_BODY_CONFLICT"
        post(endpoint.replace(rid,other),body,status=404)
        assert client.get("/api/v1"+endpoint.replace(rid,other)+"/"+response["id"]).status_code==404
        another=post(endpoint,{**body,"previous_generation_id":response["id"],"candidate_count":1})
        assert another["proposals"][0]["status"]=="DUPLICATE" and len(count)==2
        unknown=post(endpoint,{**body,"objective":"timeout"})
        assert unknown["status"]=="UNKNOWN" and len(count)==3
        assert post(endpoint,{**body,"objective":"timeout"})["id"]==unknown["id"] and len(count)==3
        assert post(endpoint,{**body,"objective":"timeout","previous_generation_id":unknown["id"]})["id"]!=unknown["id"] and len(count)==4
        with ThreadPoolExecutor(max_workers=2) as workers:
            first=workers.submit(post,endpoint,{**body,"objective":"concurrent"})
            assert pending.wait(10)
            try:
                in_flight=post(endpoint,{**body,"objective":"concurrent"})
                assert in_flight["status"]=="DISPATCHING" and len(count)==5
            finally:
                release.set()
            assert first.result()["id"]==in_flight["id"] and len(count)==5
        lost={**body,"objective":"simulate lost process"}
        with pytest.raises(RuntimeError,match="SIMULATED_PROCESS_LOSS"):
            post(endpoint,lost)
        assert len(count)==6
        with TestClient(create_app(settings),base_url=settings.origin,client=("127.0.0.1",10001)) as restart:
            nonce=restart.get("/api/v1/session").json()["csrf"]
            latest=restart.get("/api/v1"+endpoint).json()["items"][0]
            assert latest["status"]=="UNKNOWN"
            again=restart.post("/api/v1"+endpoint,json=lost,headers={"x-csrf-token":nonce,"Idempotency-Key":uuid4().hex})
            assert again.json()["id"]==latest["id"] and again.json()["status"]=="UNKNOWN" and len(count)==6
        post("/providers/deepseek/clear",{})
        assert post(endpoint+"/"+response["id"]+"/resume-local",{})["status"]=="COMPLETED" and len(count)==6
        assert post(endpoint+"/"+unknown["id"]+"/resume-local",{},status=409)["detail"]=="BYOK_NO_SAVED_RESPONSE"
        restored=client.get("/api/v1"+endpoint,params={"version_id":v["id"]}).json()
        assert response["id"] in {i["id"] for i in restored["items"]} and FIXTURE_SECRET not in json.dumps(restored)

