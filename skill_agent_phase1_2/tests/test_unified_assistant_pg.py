"""End-to-end with a new transient PG, fixture-only artifacts and an in-process provider."""
from contextlib import contextmanager
import json
from types import SimpleNamespace
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb
import pytest

from skill_agent_phase1_2.backend import unified_assistant as agent, unified_assistant_actions as actions
from skill_agent_phase1_2.backend import cpu_storage, m2_analysis_jobs as jobs
from skill_agent_phase1_2.backend.m22_native_preflight import contact_key
from skill_agent_phase1_2.tests.test_unified_cny_ledger import isolated
from skill_agent_phase1_2.tests.test_m23_research_agent import cluster
from skill_agent_phase1_2.scientific.contracts import digest


@pytest.fixture
def service(isolated,tmp_path,monkeypatch):
    connect,study=isolated
    monkeypatch.setattr(cpu_storage,"PLATFORM_ROOT",tmp_path)
    with connect() as c:
        c.execute("ALTER TABLE researches ADD name text DEFAULT '工程研究',ADD target_accession text DEFAULT 'QA-FIXTURE',ADD created_at timestamptz DEFAULT now()")
        c.execute("CREATE TABLE research_metadata(research_id uuid,display_name text,species text,target_name text,objective text,description text,archived boolean,revision integer,updated_at timestamptz)")
        c.execute("ALTER TABLE input_batches ADD status text DEFAULT 'REGISTERED'")
    @contextmanager
    def transaction():
        with connect() as c:yield c
    return SimpleNamespace(transaction=transaction),study


class LocalProvider:
    def __init__(self,steps):
        self.steps=iter(steps);self.wires=[]

    def __call__(self,body,invocation):
        self.wires.append(body)
        payload=json.loads(body["messages"][-1]["content"])
        fn=next(self.steps)
        args={"reason":"核对已读取的研究记录"}
        if fn=="recover_interrupted_registration":
            args["target"]=next(iter(payload["targets"]))
        if fn=="finish":
            item=next((x for x in payload["observations"] if "Å" in x["statements"][0]["text"]),payload["observations"][0])
            args.update(claims=[item["statements"][0]["id"]],limitations=[],next_step="核对已登记的原始结果。")
        return {"model":body["model"],"usage":{"prompt_tokens":30,"completion_tokens":15,"total_tokens":45},
                "choices":[{"finish_reason":"tool_calls","message":{"tool_calls":[{"function":{
                    "name":agent.decision.SELECTOR,"arguments":json.dumps({"action":fn,**args},ensure_ascii=False)}}]}}]}


def api_client(db,provider):
    vault=SimpleNamespace(status=lambda sid:{"configured":True},acquire=lambda sid:"LOCAL-FIXTURE")
    runner=agent.Runner(db,vault,provider)
    # The production scheduler owns a thread; drive synchronously only to make this HTTP test deterministic.
    runner.schedule=runner.drive
    app=FastAPI();app.include_router(agent.router(db,runner))
    return TestClient(app),runner


def synthetic_distance_outputs(db,study,*,create_job=True,raw_count=2,thresholds=None):
    pids=[str(uuid4()),str(uuid4())];jid=str(uuid4());rawhashes=[]
    def record(c,kind,doc,key=None):
        c.execute("INSERT INTO input_batches(id,research_id,kind,metadata,content_sha256) VALUES(%s,%s,%s,%s,%s)",
                  (doc["id"],study,kind,Jsonb(doc),key or digest(doc)))
    with db.transaction() as c:
        for n,pid in enumerate(pids):
            pose={"id":pid,"source_type":"M2_STANDARD_BOLTZ","geometry_qualification":"QUALIFIED","accession":"QA-FIXTURE",
                  "label":f"合成构象{n}","prediction_signature":f"fixture-{n}","artifacts":{"coordinates":cpu_storage.put_blob(b"fixture"+bytes([n]))}}
            record(c,"CPU_POSE_EVIDENCE",pose)
            record(c,"M2_PREDICTION_RUN",{"id":str(uuid4()),"adapter":"BOLTZ_NATIVE_V1","poses":[{"pose_id":pid}]})
            if n>=raw_count:
                continue
            from skill_agent_phase1_2.tests.test_m23b_contact_contract import synthetic_analysis
            doc=synthetic_analysis(pid,[jobs.geometry.POS,jobs.geometry.NEG])
            doc.update(research_id=str(study),pose_id=pid,input_hashes=pose["artifacts"],method=jobs.science.DISTANCE,
                       source_type=pose["source_type"],accession=pose["accession"])
            sha=cpu_storage.put_blob(json.dumps(doc).encode());rawhashes.append(sha)
            record(c,jobs.RESULT,{"id":str(uuid4()),"pose_id":pid,"job_id":jid,"method":jobs.science.DISTANCE,"artifact_hash":sha},
                   contact_key(jobs.METHOD_VERSION,study,pose,jobs.science.DISTANCE))
        if create_job:
            record(c,actions.native.KIND,{"id":jid,"methods":[jobs.science.DISTANCE],"pose_ids":pids,
                                         "workflow_version":actions.native.VERSION})
        for threshold in jobs.geometry.THRESHOLDS if thresholds is None else thresholds:
            data={"research_id":str(study),"threshold":threshold,"method":jobs.science.DISTANCE,"left":{"pose_id":pids[0]},
                  "right":{"pose_id":pids[1]},"input_hashes":rawhashes,"intersection_size":1,"union_size":2,"common_coverage":[1,2],"jaccard":0.5}
            sha=cpu_storage.put_blob(json.dumps(data).encode())
            record(c,jobs.PAIR,{"id":str(uuid4()),"job_id":jid,"method":jobs.science.DISTANCE,"left_pose":pids[0],
                                "right_pose":pids[1],"threshold":threshold,"artifact_hash":sha})
    return jid


def test_real_database_recovery_model_readback_and_history(service):
    db,rid=service;jid=synthetic_distance_outputs(db,rid)
    provider=LocalProvider(["inspect_jobs_and_registrations","recover_interrupted_registration","finish"])
    client,runner=api_client(db,provider)
    try:
        root=f"/api/v1/researches/{rid}/cpu/assistant/runs"
        params={"objective":"请核对并恢复已经计算完的原任务登记。","allow_local_action":True}
        headers={"Idempotency-Key":"fixture-command-01"}
        created=client.post(root,json=params,headers=headers);assert created.status_code==200,created.text
        aid=created.json()["id"]
        answer=client.get(root+"/"+aid).json()
        assert answer["status"]=="COMPLETE",answer.get("reason")
        assert answer["side_effects_used"]==1 and answer["action_audit"]["job_id"]==jid and answer["action_audit"]["readback_verified"]
        assert answer["actual_observations"][-1]["tool"]=="readback" and answer["actual_observations"][-1]["job_id"]==jid
        assert answer["platform_preload"]["citable"] is False and len(answer["model_selected_tools"])==3
        assert answer["final_judgment"]["claims"][0]["refs"][0].startswith("E2.")
        source=answer["actual_observations"][-1]["evidence"][0]["href"]
        result=client.get(source,follow_redirects=False)
        assert result.status_code==303 and "fromAssistantRun="+aid in result.headers["location"] and jid in result.headers["location"]
        visual=client.get(source+"?view=comparison").json()
        assert visual["study_id"]==str(rid) and visual["ticket"]["job_id"]==jid and visual["document"]["jaccard"]==0.5 and not visual["archived"]
        assert client.get(root.replace(str(rid),str(uuid4()))+"/"+aid).status_code==404
        assert client.post(root,json=params,headers=headers).json()["submission_kind"]=="reused"
        assert client.get(root+"/"+aid).json()["status"]=="COMPLETE" and len(provider.wires)==3
        with db.transaction() as c:
            assert len(c.execute("SELECT id FROM input_batches WHERE research_id=%s AND kind=%s",(rid,jobs.END)).fetchall())==1
            assert not c.execute("SELECT id FROM input_batches WHERE research_id=%s AND kind=%s",(rid,jobs.START)).fetchall()
    finally:
        runner.shutdown()


def test_healthy_registration_requires_terminal_and_matching_stored_outputs(service):
    db,study=service
    with db.transaction() as c:
        assert actions.registration_health(c,study,[],[])=="NO_ANALYSIS_JOB"
    jid=synthetic_distance_outputs(db,study)
    with db.transaction() as c:
        items=actions.tools.job_rows(c,study)
        assert actions.registration_health(c,study,items,[])=="REVIEW_REQUIRED"
        assert actions.registration_health(c,study,items,[jid])=="RECOVERABLE_REGISTRATION"
        actions.recover(c,study,jid)
    with db.transaction() as c:
        assert actions.registration_health(c,study,actions.tools.job_rows(c,study),[])=="VERIFIED_HEALTHY"


def test_reuse_existing_pair_requires_no_scientific_or_registration_write(service):
    db,study=service
    jid=synthetic_distance_outputs(db,study)
    with db.transaction() as c:
        binding=actions.tools.pair_targets(c,study)[0]
        before=c.execute("SELECT count(*) AS n FROM input_batches").fetchone()
        out=actions.ensure(c,study,binding,4.0,False)
        assert out["effect"]=="REUSED" and not out["needs_worker"] and out["job_id"]==jid
        assert c.execute("SELECT count(*) AS n FROM input_batches").fetchone()==before


def test_derive_only_requested_threshold_from_two_immutable_raw_artifacts(service):
    db,study=service
    synthetic_distance_outputs(db,study,create_job=False,thresholds=())
    with db.transaction() as c:
        binding=actions.tools.pair_targets(c,study)[0]
        with pytest.raises(agent.HTTPException,match="NOT_AUTHORIZED"):
            actions.ensure(c,study,binding,4.0,False)
        out=actions.ensure(c,study,binding,4.0,True)
        assert out["effect"]=="DERIVED_FROM_RAW" and not out["needs_worker"]
        evidence=actions.readback(c,study,out)
        assert len(evidence)==1 and evidence[0]["comparison_ticket"]["job_id"]==out["job_id"]
        assert evidence[0]["comparison_ticket"]["threshold"]==4.0
        assert not actions.tools.records(c,study,jobs.START)
        assert len(actions.tools.records(c,study,jobs.PAIR))==1


def test_one_missing_raw_issues_single_exact_job_and_refuses_double_dispatch(service,monkeypatch):
    from skill_agent_phase1_2.backend import m2_alignment
    db,study=service
    synthetic_distance_outputs(db,study,create_job=False,raw_count=1,thresholds=())
    monkeypatch.setattr(m2_alignment,"preflight",lambda:None)
    with db.transaction() as c:
        binding=actions.tools.pair_targets(c,study)[0]
        out=actions.ensure(c,study,binding,4.0,True)
        assert out["effect"]=="NATIVE_DISTANCE_JOB" and out["needs_worker"]
        job=jobs.owned_job(c,study,out["job_id"])
        assert set(job["pose_ids"])=={binding["left_pose_id"],binding["right_pose_id"]}
        with pytest.raises(agent.HTTPException,match="RECONCILIATION_REQUIRED"):
            actions.ensure(c,study,binding,4.0,True)
        assert len(actions.tools.records(c,study,actions.native.KIND))==1
        assert not actions.tools.records(c,study,jobs.START)


def test_unknown_is_sealed_no_redispatch_or_read_side_effects(service):
    db,rid=service;sent=[]
    def timeout(body,i):
        sent.append(i);raise TimeoutError()
    client,runner=api_client(db,timeout)
    root=f"/api/v1/researches/{rid}/cpu/assistant/runs"
    args={"objective":"核对当前研究记录。","allow_local_action":False}
    try:
        start=client.post(root,json=args,headers={"Idempotency-Key":"unknown-test-1"});assert start.status_code==200,start.text
        result=client.get(root+"/"+start.json()["id"]).json()
        assert result["status"]=="RECONCILE" and result["accounting"]["charged_or_reserved_micro_cny"]>0
        second=client.post(root,json=args,headers={"Idempotency-Key":"unknown-test-2"})
        assert second.status_code==409 and second.json()["detail"]=="UNKNOWN_CALL_FENCED_NO_RESEND"
        assert len(sent)==1
    finally:
        runner.shutdown()


def test_repeat_format_error_stops_after_one_corrective_call(service):
    db,rid=service
    received=[]
    def rejected(body,invocation):
        received.append(json.loads(body["messages"][-1]["content"]))
        bad={"function":{"name":agent.decision.SELECTOR,"arguments":"{}"}}
        return {"model":body["model"],"usage":{"prompt_tokens":20,"completion_tokens":5,"total_tokens":25},
                "choices":[{"finish_reason":"tool_calls","message":{"tool_calls":[bad,bad]}}]}
    client,runner=api_client(db,rejected)
    try:
        root=f"/api/v1/researches/{rid}/cpu/assistant/runs"
        submitted=client.post(root,json={"objective":"核对登记进展。"},headers={"Idempotency-Key":"format-stop-case"})
        assert submitted.status_code==200,submitted.text
        done=client.get(root+"/"+submitted.json()["id"]).json()
        assert done["status"]=="BLOCKED" and done["checkpoint"]==len(received)==2
        assert received[1]["feedback"]==done["reason"]=="ASSISTANT_MODEL_DECISION_INVALID_SINGLE_TOOL_REQUIRED"
        assert not done["model_selected_tools"] and not done["actual_observations"]
        receipts=done["action_audit"]["response_receipts"]
        assert all(r["tool_calls"]==2 and r["rejection"]==done["reason"] for r in receipts)
        assert len(receipts)==len(done["accounting"]["calls"])==2
    finally:runner.shutdown()


def test_truncated_response_keeps_receipt_reservation_and_existing_run(service):
    db,rid=service;seen=[]
    def cut(body,invocation):
        seen.append(invocation)
        return {"model":body["model"],"usage":{"prompt_tokens":30,"completion_tokens":2000,"total_tokens":2030},
                "choices":[{"finish_reason":"length","message":{"tool_calls":[{"function":{
                    "name":agent.decision.SELECTOR,"arguments":'{"action":"unfinished'}}]}}]}
    client,runner=api_client(db,cut)
    try:
        root=f"/api/v1/researches/{rid}/cpu/assistant/runs";payload={"objective":"给出本研究已登记依据。"}
        h={"Idempotency-Key":"truncated-local-step"}
        first=client.post(root,json=payload,headers=h);assert first.status_code==200
        run=client.get(root+"/"+first.json()["id"]).json()
        assert (run["status"],run["reason"])==("RECONCILE","ASSISTANT_RESPONSE_TRUNCATED")
        assert run["action_audit"]["response_receipts"][0]["finish_reason"]=="length"
        assert run["accounting"]["charged_or_reserved_micro_cny"]>0 and not run["model_selected_tools"]
        assert client.post(root,json=payload,headers=h).json()["id"]==run["id"]
        other=client.post(root,json=payload,headers={"Idempotency-Key":"new-key-same-scope"})
        assert other.status_code==409 and other.json()["detail"]=="UNKNOWN_CALL_FENCED_NO_RESEND"
        assert len(seen)==1
    finally:runner.shutdown()


def test_invalid_selection_then_corrected_from_same_run_persists_counts_only(service):
    db,rid=service
    oracle=LocalProvider(["inspect_jobs_and_registrations","finish","finish"])
    def respond(body,invocation):
        answer=oracle(body,invocation)
        if len(oracle.wires)==2:
            function=answer["choices"][0]["message"]["tool_calls"][0]["function"]
            args=json.loads(function["arguments"])
            args["claims"].append("unused-diagnostic-sentinel")
            function["arguments"]=json.dumps(args)
        return answer
    client,runner=api_client(db,respond)
    try:
        root=f"/api/v1/researches/{rid}/cpu/assistant/runs"
        created=client.post(root,json={"objective":"检查研究中的任务。"},headers={"Idempotency-Key":"enum-correction"})
        assert created.status_code==200
        result=client.get(root+"/"+created.json()["id"]).json()
        assert result["status"]=="COMPLETE" and result["checkpoint"]==3
        rejected,accepted=result["action_audit"]["response_receipts"][-2:]
        assert rejected["rejection"]=="ASSISTANT_SELECTION_UNKNOWN"
        assert rejected["selection_counts"]["submitted"]==2 and rejected["selection_counts"]["recognized"]==1
        assert accepted["selection_counts"]["submitted"]==accepted["selection_counts"]["recognized"]==1
        assert "unused-diagnostic-sentinel" not in json.dumps(result)
        assert len(result["accounting"]["calls"])==3 and len(oracle.wires)==3
    finally:
        runner.shutdown()
