"""Synthetic operator grants. These checks generate no molecule, pose or external job."""
from contextlib import nullcontext
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import UUID

import pytest
from fastapi import HTTPException

from skill_agent_phase1_2.backend import m22_fresh_grant as fresh, m22_validation as budget

RID = str(UUID(int=101))
ANCHOR = str(UUID(int=102))
POSE = str(UUID(int=103))
RUN = str(UUID(int=104))
ZIP = "e"*64
RECEIPT = "f"*64
SEQ = "a"*64
MSA = b"synthetic testing input"
PROOF = {"package_sha256":ZIP,"input_yaml_sha256":"b"*64,"receipt_sha256":RECEIPT,
         "attempt_id":"attempt-A","run_id":"external-run-A"}


def grant(phase="INPUT_ONLY"):
    return {"schema":"assign.m22.fresh-grant.v1","campaign":fresh.CAMPAIGN,"environment":"candidate",
            "phase":phase,"expires_at":(datetime.now(timezone.utc)+timedelta(days=1)).isoformat(),
            "research_id":RID,"molecule_id":"screen:original:exact","full_inchikey":"A"*14+"-"+"B"*10+"-N",
            "target":"test","species":"human","length":3,"seed":17,"sequence_sha256":SEQ,
            "msa_sha256":sha256(MSA).hexdigest(),"anchor_id":ANCHOR,
            "previous_grant_sha256":None if phase=="INPUT_ONLY" else "1"*64,
            "methods":[] if phase=="INPUT_ONLY" else ["distance","comparison","report","global","pocket"],
            "execution":None if phase=="INPUT_ONLY" else PROOF.copy(),
            **({"result_members_sha256":"8"*64,"result_transfer_sha256":"9"*64} if phase=="REVIEWED_RESULT" else {})}


def native(g):
    return {"id":RUN,"research_id":RID,"adapter":"BOLTZ_NATIVE_V1","result_binding":"VERIFIED_EXECUTION",
            "molecule_id":g["molecule_id"],"full_inchikey":g["full_inchikey"],"role":"PARENT","accession":"test",
            "species":"human","sequence_sha256":SEQ,"canonical_positions":[1,2,3],"construct_id":"construct",
            "seed":17,"poses":[{"pose_id":POSE}],"execution_evidence":{**PROOF,"status":"INDEPENDENTLY_REVIEWED",
                    "executed_seed":17,"verified_result_seed":17},
            "registered_specification":{"construct_id":"construct","molecule_id":g["molecule_id"],
                    "package_sha256":ZIP,"requested_seed":17}}


def env(monkeypatch,tmp_path,g):
    raw=json.dumps(g).encode()
    path=tmp_path/"release.json"
    path.write_bytes(raw)
    pin=sha256(raw).hexdigest()
    for k,v in {"ASSIGN_M22_FRESH_GRANT_FILE":str(path),"ASSIGN_M22_FRESH_GRANT_SHA256":pin,
                "ASSIGN_M22_ACCEPTANCE":"candidate","ASSIGN_M2_VALIDATION_PROFILE":"candidate",
                "ASSIGN_DISCOVERY_RECOVER_ON_START":"0"}.items():
        monkeypatch.setenv(k,v)
    return pin


def test_pin_expiry_scope_and_no_legacy_write(monkeypatch,tmp_path):
    g=grant()
    env(monkeypatch,tmp_path,g)
    path=f"/api/v1/researches/{RID}/cpu/"
    fresh.http_write(path+"binding-predictions/packages","POST")
    fresh.http_write(path+"binding-predictions/uploads","POST")
    fresh.http_write(path+"binding-predictions/imports/"+POSE+"/validate","POST")
    for suffix in ["binding-predictions/imports/"+POSE+"/commit","binding-predictions/analysis-jobs","contact-comparisons",
                   "evidence/discoveries","admet-predictions","syncraft/generations"]:
        with pytest.raises(HTTPException):
            fresh.http_write(path+suffix,"POST")
    with pytest.raises(HTTPException):
        fresh.http_write(path.replace(RID,ANCHOR)+"binding-predictions/packages","POST")
    # Revocation or on-disk damage is visible even before the process restarts.
    (tmp_path/"release.json").write_bytes(b"{}")
    with pytest.raises(HTTPException,match="DIGEST"):fresh.active()
    env(monkeypatch,tmp_path,g)
    monkeypatch.setenv("ASSIGN_M22_FRESH_GRANT_SHA256","a"*64)
    with pytest.raises(HTTPException,match="DIGEST"):
        fresh.active()
    g["expires_at"]="2020-01-01T00:00:00+00:00"
    env(monkeypatch,tmp_path,g)
    with pytest.raises(HTTPException,match="EXPIRED"):
        fresh.http_write(path+"binding-predictions/packages","POST")
    monkeypatch.setenv("ASSIGN_M22_ACCEPTANCE","formal")
    with pytest.raises(HTTPException,match="ENVIRONMENT"):
        fresh.active()


def test_request_idempotency_is_grant_scoped(monkeypatch):
    original = "POST:/api/v1/mutation"
    monkeypatch.setattr(fresh,"active",lambda:None)
    assert fresh.idempotency_endpoint("POST","/api/v1/mutation")==original
    for pin in (SEQ,ZIP):
        monkeypatch.setattr(fresh,"active",lambda:{"sha256":pin})
        assert fresh.idempotency_endpoint("POST","/api/v1/mutation")==original+"@fresh/"+pin


def test_exact_parent_construct_and_original_zip(monkeypatch):
    g=grant()
    c=MagicMock()
    monkeypatch.setattr(fresh,"current",lambda *a,**kw:g)
    m={"id":g["molecule_id"],"full_inchikey":g["full_inchikey"],"role":"PARENT"}
    construct={"accession":"test","species":"human","type":"full length","sequence_sha256":SEQ,"canonical_positions":[1,2,3]}
    options={"protocol":"STANDARD","guidance":"UNCONSTRAINED","seed":17,"recycling":3,"sampling":200,"samples":1,
             "affinity_sampling":200,"affinity_samples":3,"potentials":False,"mw_correction":False,
             "force":False,"template_data":None,"template_chain":"","processed_msa_data":None,"canonical_contacts":[]}
    fresh.input_package(c,RID,m,construct,SimpleNamespace(**options),MSA)
    for mm,cc,opts,msa in [({**m,"role":"CANDIDATE"},construct,options,MSA),({**m,"id":"alias"},construct,options,MSA),
                           (m,{**construct,"canonical_positions":[3,2,1]},options,MSA),
                           (m,construct,{**options,"mw_correction":True},MSA),(m,construct,options,MSA+b"x")]:
        with pytest.raises(HTTPException):fresh.input_package(c,RID,mm,cc,SimpleNamespace(**opts),msa)
    c.execute.return_value.fetchone.return_value={"metadata":{"package_sha256":ZIP}}
    fresh.upload(c,RID,"boltz_native",[{"name":"input.zip","sha256":ZIP}])
    for kind,files in [("historical_d2",[{"name":"input.zip","sha256":ZIP}]),("boltz_native",[{"name":"x.zip","sha256":RECEIPT}]),
                       ("boltz_native",[{"name":"input.yaml","sha256":ZIP}])]:
        with pytest.raises(HTTPException):fresh.upload(c,RID,kind,files)


def test_execution_requires_real_bound_attempt_and_qualified_method(monkeypatch):
    g=grant("REVIEWED_RESULT")
    r=native(g)
    fresh.method_scope(None,g,RID,"native_registration",r)
    for mutation in [{"id":"alias","molecule_id":"other"},{"role":"USER_PROVIDED"},{"seed":None},
                     {"sequence_sha256":"d"*64},{"execution_evidence":{**r["execution_evidence"],"attempt_id":"retry"}},
                     {"execution_evidence":{**r["execution_evidence"],"status":"DECLARED"}},
                     {"registered_specification":{**r["registered_specification"],"package_sha256":"c"*64}}]:
        assert not fresh.verified_run(g,{**r,**mutation})
    monkeypatch.setattr(fresh,"bound_pose",lambda c,scope:(RUN,POSE))
    frame={"method":"pocket","poses":[POSE,ANCHOR],"anchor":ANCHOR,"region":ANCHOR,"spatial":False}
    fresh.method_scope(None,g,RID,"alignment",frame)
    for change in [{"anchor":POSE},{"poses":[POSE,RID]},{"region":POSE},{"spatial":True},{"method":"domain"}]:
        with pytest.raises(HTTPException):fresh.method_scope(None,g,RID,"alignment",{**frame,**change})
    fresh.method_scope(None,g,RID,"contact-analysis",{"method":"distance","pose_id":POSE})
    for pid,method in [(ANCHOR,"distance"),(POSE,"plip")]:
        with pytest.raises(HTTPException):fresh.method_scope(None,g,RID,"contact-analysis",{"method":method,"pose_id":pid})
    fresh.method_scope(None,g,RID,"report",{"method":"report","runs":[RUN],"references":[ANCHOR],"frames":[[POSE,ANCHOR]]})
    with pytest.raises(HTTPException):fresh.method_scope(None,g,RID,"report",{"method":"report","runs":[RUN],"references":[],"frames":[[POSE]]})
    with pytest.raises(HTTPException):fresh.check_units("contact-comparison",{"threshold":1},{"poses":[POSE,ANCHOR]},[POSE,RID])


class Rows:
    def __init__(self,rows): self.rows=rows
    def fetchone(self): return self.rows[0] if self.rows else None
    def fetchall(self): return self.rows


class FakeDB:
    def __init__(self):
        self.records=[]
        self.port=35872
        self.settings=SimpleNamespace(dsn="postgresql://localhost:35872/engineering",origin="http://localhost:35770",api_host="127.0.0.1:35771")
    def transaction(self):return nullcontext(self)
    def execute(self,q,params=()):
        if "inet_server_port" in q:return Rows([{"port":self.port}])
        if "try_advisory" in q:return Rows([{"idle":True}])
        if "advisory" in q:return Rows([])
        rows=[{"metadata":d} for k,d in self.records if params and k in params]
        if "ORDER BY created_at DESC" in q: rows.reverse()
        return Rows(rows)
    def ticket(self,c,rid,kind,key,d):
        self.records.append((kind,deepcopy(d)))
        return d,True


def test_startup_reconcile_and_durable_limits(monkeypatch,tmp_path):
    db=FakeDB()
    for mod in (budget,fresh):monkeypatch.setattr(mod,"ticket",db.ticket)
    g=grant()
    first=env(monkeypatch,tmp_path,g)
    fresh.activate(db)
    fresh.activate(db)
    assert len(db.records)==1
    monkeypatch.delenv("ASSIGN_M22_FRESH_GRANT_FILE")
    monkeypatch.delenv("ASSIGN_M22_FRESH_GRANT_SHA256")
    with pytest.raises(HTTPException,match="PINNED_DEPLOYMENT"):fresh.activate(db)
    env(monkeypatch,tmp_path,g)
    for k in ("ASSIGN_M2_VALIDATION_PROFILE","ASSIGN_DISCOVERY_RECOVER_ON_START"):
        with monkeypatch.context() as mp:
            mp.setenv(k,"product" if "PROFILE" in k else "1")
            with pytest.raises(HTTPException):fresh.activate(db)
    db.port=20872
    with pytest.raises(HTTPException,match="ENVIRONMENT"):fresh.activate(db)
    db.port=35872
    budget._reserve(db,RID,"candidate","prediction_input_construct","c",{"construct":1},None,False,{"sequence_sha256":SEQ})
    g2=grant("REVIEWED_RESULT")
    g2["previous_grant_sha256"]=first
    env(monkeypatch,tmp_path,g2)
    with pytest.raises(HTTPException,match="ORIGINAL_PACKAGE_REQUIRED"):fresh.activate(db)
    db.records.append((fresh.PACKAGE,{"package_sha256":ZIP}))
    fresh.activate(db)
    with pytest.raises(HTTPException,match="REPLACEMENT"):
        env(monkeypatch,tmp_path,{**g2,"methods":sorted(fresh.METHODS)})
        fresh.activate(db)
    env(monkeypatch,tmp_path,g2)
    db.records.append((budget.KIND,{"units":{"distance":2},"operation_id":"old","environment":"candidate"}))
    monkeypatch.setattr(fresh,"bound_pose",lambda c,g:(RUN,POSE))
    args=(db,RID,"candidate","contact-analysis","d",{"distance":1},None,True,{"method":"distance","pose_id":POSE})
    budget._reserve(*args)
    with pytest.raises(HTTPException,match="RECONCILIATION"):budget._reserve(*args)
    with pytest.raises(HTTPException,match="EXHAUSTED"):
        budget._reserve(*args[:4],"d2",*args[5:])
    for index,threshold in enumerate((3.5,4.0,4.5,5.0)):
        budget._reserve(db,RID,"candidate","contact-comparison",str(index),{"threshold":1},[POSE,ANCHOR],True,
                        {"method":"comparison","threshold":threshold,"poses":[POSE,ANCHOR]})
    ledger=[d for k,d in db.records if k==fresh.LEDGER]
    assert sum(r["units"].get("pair",0) for r in ledger)==1
    assert sum(r["units"].get("threshold",0) for r in ledger)==4
    assert all(r["attempt_id"]=="attempt-A" for r in ledger if r["phase"]=="REVIEWED_RESULT")


def test_return_to_product_requires_pinned_close_and_reviewed_quiescence(monkeypatch,tmp_path):
    db=FakeDB()
    monkeypatch.setattr(fresh,"ticket",db.ticket)
    g=grant()
    pin=env(monkeypatch,tmp_path,g)
    fresh.activate(db)
    renew={**g,"previous_grant_sha256":pin,"expires_at":(datetime.now(timezone.utc)+timedelta(days=2)).isoformat()}
    env(monkeypatch,tmp_path,renew)
    with pytest.raises(HTTPException,match="REPLACEMENT"):fresh.activate(db)
    db.records[0][1]["expires_at"]="2020-01-01T00:00:00+00:00"  # simulate expiration of an issued grant
    fresh.activate(db)
    pin=fresh.active()["sha256"]
    receipt={"schema":"assign.m22.fresh-close.v1","decision":"RETURN_TO_PRODUCT","environment":"candidate",
             "campaign":fresh.CAMPAIGN,"research_id":RID,"previous_grant_sha256":pin,"active_local":[],
             "claimed":[],"unknown_external":[],"unsettled_cost":[],"operator_review_id":"synthetic-review",
             "task_watermark_sha256":"a"*64,"outbound_watermark_sha256":"b"*64,"data_reconciliation_sha256":"c"*64}
    f=tmp_path/"close.json"
    monkeypatch.setenv("ASSIGN_M22_FRESH_CLOSE_RECEIPT_FILE",str(f))
    for outstanding in (["unknown"],[]):
        raw=json.dumps({**receipt,"unknown_external":outstanding}).encode()
        f.write_bytes(raw)
        closed={**g,"phase":"CLOSED","previous_grant_sha256":pin,"reconciliation_sha256":sha256(raw).hexdigest()}
        env(monkeypatch,tmp_path,closed)
        if outstanding:
            with pytest.raises(HTTPException,match="QUIESCENCE"):fresh.activate(db)
            monkeypatch.setenv("ASSIGN_RELEASE_QUIESCENT","1")
            with pytest.raises(HTTPException,match="RECONCILIATION"):fresh.activate(db)
        else:
            fresh.activate(db)
    assert db.records[-1][1]["phase"]=="CLOSED" and len(db.records)==3
    monkeypatch.delenv("ASSIGN_M22_FRESH_GRANT_FILE")
    monkeypatch.delenv("ASSIGN_M22_FRESH_GRANT_SHA256")
    fresh.activate(db)
    assert len(db.records)==3
    env(monkeypatch,tmp_path,g)
    with pytest.raises(HTTPException,match="REPLACEMENT"):fresh.activate(db)


def test_contact_cache_precedes_worker_and_new_validation_charge(monkeypatch):
    from skill_agent_phase1_2.backend import m2_analysis_jobs as jobs, m22_native_preflight as pre
    db=FakeDB()
    pose={"id":POSE,"artifacts":{"coordinates":"d"*64}}
    monkeypatch.setattr(pre,"contact_key",lambda *a:"synthetic-key")
    monkeypatch.setattr(jobs,"cached",lambda *a:{"id":"existing","artifact_hash":ZIP})
    monkeypatch.setattr(jobs,"get_blob",lambda h:b'{"pose_id":"cached-scientific-object"}')
    monkeypatch.setattr(jobs,"claim",lambda *a,**k:pytest.fail("cache charged"))
    result,hit=jobs.analysis(db,RID,{},pose,jobs.science.DISTANCE)
    assert hit and result["id"]=="existing" and result["result_sha256"]==ZIP
    monkeypatch.setattr(jobs,"get_blob",lambda h: (_ for _ in ()).throw(ValueError("HASH_MISMATCH")))
    with pytest.raises(ValueError,match="HASH_MISMATCH"):
        jobs.analysis(db,RID,{},pose,jobs.science.DISTANCE)
    assert not db.records


def test_fresh_plip_requires_bound_sdf_and_same_attempt(monkeypatch):
    g=grant("REVIEWED_RESULT")
    g["methods"].append("plip")
    monkeypatch.setattr(fresh,"bound_pose",lambda c,g:(RUN,POSE))
    doc={"method":"plip","pose_id":POSE,"ligand_sha256":"d"*64,"chemistry":{
        "status":"REVIEWED_INPUT_GRAPH_AND_POSE_BINDING","posed_sdf_sha256":"d"*64,"runtime_receipt_sha256":RECEIPT}}
    fresh.method_scope(None,g,RID,"contact-analysis",doc)
    for patch in [{"chemistry":{}},{"ligand_sha256":ZIP},
                  {"chemistry":{**doc["chemistry"],"runtime_receipt_sha256":ZIP}}]:
        with pytest.raises(HTTPException,match="CHEMISTRY"):fresh.method_scope(None,g,RID,"contact-analysis",{**doc,**patch})


def test_result_grant_covers_outer_transfer_and_all_expanded_members(monkeypatch):
    g=grant("REVIEWED_RESULT")
    files={"trace.json":b"trace","sample.cif":b"structure"}
    hashes={n:sha256(b).hexdigest() for n,b in files.items()}
    g["result_members_sha256"]=fresh.digest(hashes)
    transfer=[{"name":"returned.zip","size":73,"sha256":"2"*64}]
    g["result_transfer_sha256"]=fresh.digest({"returned.zip":{"size":73,"sha256":"2"*64}})
    c=MagicMock()
    monkeypatch.setattr(fresh,"current",lambda *a,**k:g)
    monkeypatch.setattr(fresh,"original_zip",lambda *a:False)
    fresh.upload(c,RID,"boltz_native",transfer)
    with pytest.raises(HTTPException,match="TRANSFER"):fresh.upload(c,RID,"boltz_native",[{**transfer[0],"sha256":"3"*64}])
    fresh.result_members(g,files)
    for altered in ({"sample.cif":b"structure"}, {**files,"extra.json":b"{}"}, {**files,"sample.cif":b"wrong"}):
        with pytest.raises(HTTPException,match="MEMBERS"):fresh.result_members(g,altered)
    summary={"kind":"boltz_native","research_id":RID,"run_count":1,"source_hashes":hashes,"runs":[native(g)]}
    fresh.reviewed_summary(c,RID,g,summary)
    for change in ({"research_id":ANCHOR},{"run_count":2},{"source_hashes":{"trace.json":ZIP}}):
        with pytest.raises(HTTPException):fresh.reviewed_summary(c,RID,g,{**summary,**change})


@pytest.mark.parametrize("entry",["preview","confirm"])
@pytest.mark.parametrize("mismatch",["members","attempt","run","research","signed_hash"])
def test_denied_intake_saves_neither_preview_nor_original(monkeypatch,entry,mismatch):
    from skill_agent_phase1_2.backend import m2_intake as intake, m22_input_preflight
    c=MagicMock()
    g=grant("REVIEWED_RESULT")
    material={"model.cif":b"test","receipt.json":b"{}"}
    hashes={k:sha256(v).hexdigest() for k,v in material.items()}
    g["result_members_sha256"]=fresh.digest(hashes) if mismatch!="members" else "9"*64
    source=native(g)
    if mismatch in {"attempt","run"}:
        source["execution_evidence"][mismatch+"_id"]="wrong"
    preview={"runs":[source], "research_id":RID if mismatch!="research" else ANCHOR,"run_count":1,
             "source_hashes":hashes if mismatch!="signed_hash" else {}, "kind":"boltz_native"}
    raw=MagicMock(side_effect=AssertionError("unapproved archive reached artifact storage"))
    save=MagicMock(side_effect=AssertionError("unapproved result persisted"))
    monkeypatch.setattr(intake,"ticket",save)
    monkeypatch.setattr(intake,"put_blob",raw)
    monkeypatch.setattr(intake,"originals",lambda *a:pytest.fail("unapproved originals persisted"))
    monkeypatch.setattr(intake,"by_session",lambda *a:None)
    monkeypatch.setattr(intake,"get_session",lambda *a:{"kind":"boltz_native","files":[]})
    monkeypatch.setattr(intake,"owned",lambda *a:{"preview":preview,"preview_sha256":ZIP,"session_id":POSE})
    monkeypatch.setattr(intake,"members",lambda *a:material)
    monkeypatch.setattr(m22_input_preflight,"input_preview",lambda *a:None)
    monkeypatch.setattr(intake,"inspect",lambda *a:preview)
    monkeypatch.setattr(fresh,"current",lambda *a,**kw:g)
    monkeypatch.setattr(fresh,"original_zip",lambda *a:False)
    with pytest.raises(HTTPException):
        if entry=="preview": intake.preview(c,RID,POSE)
        else: intake.confirm(c,RID,POSE,SimpleNamespace(preview_id=RUN,preview_sha256=ZIP))
    save.assert_not_called()
    raw.assert_not_called()


def test_capture_requires_concrete_matching_frame_and_attempt(monkeypatch):
    g=grant("REVIEWED_RESULT")
    g["methods"].append("capture")
    frame={"id":"frame","research_id":RID,"status":"COMPLETED","key":"frame-key","mode":"GLOBAL","region_source":None,
           "scope":"ANCHOR_BASED_SHARED_FRAME","anchor_id":ANCHOR,"coordinates":{POSE:SEQ,ANCHOR:ZIP}}
    ctx={"method":"capture","view":"whole","frame_id":"frame","coordinates":frame["coordinates"],"frame":frame}
    monkeypatch.setattr(fresh,"bound_pose",lambda *a:(RUN,POSE))
    monkeypatch.setattr(fresh,"paid_action",lambda *a:{"units":{"global":1}})
    fresh.method_scope(None,g,RID,"capture",ctx)
    for wrong in [{"frame_id":"other"},{"view":"experimental"},{"coordinates":{POSE:SEQ}},
                  {"frame":{**frame,"anchor_id":POSE}},{"frame":{**frame,"research_id":ANCHOR}}]:
        with pytest.raises(HTTPException):fresh.method_scope(None,g,RID,"capture",{**ctx,**wrong})
    with pytest.raises(HTTPException):
        fresh.method_scope(None,{**g,"methods":["global"]},RID,"capture",ctx)
    monkeypatch.setattr(fresh,"paid_action",lambda *a:None)
    with pytest.raises(HTTPException,match="ATTEMPT"):fresh.method_scope(None,g,RID,"capture",ctx)


def test_capture_repeated_save_and_report_reuse_share_figure_budget(monkeypatch):
    import base64
    import struct
    import zlib
    from skill_agent_phase1_2.backend import m2_alignment as align
    def chunk(tag,raw):
        return struct.pack(">I",len(raw))+tag+raw+struct.pack(">I",zlib.crc32(tag+raw))
    # Synthetic container header for the same PNG transport contract that the browser uses.
    png=b"\x89PNG\r\n\x1a\n"+chunk(b"IHDR",struct.pack(">IIBBBBB",3200,2500,8,2,0,0,0))+chunk(b"IDAT",b"x")+chunk(b"IEND",b"")
    h=sha256(png).hexdigest()
    frame_id=str(UUID(int=106))
    frame={"id":frame_id,"research_id":RID,"status":"COMPLETED","key":"frame-key","mode":"GLOBAL","region_source":None,
           "metrics_sha256":ZIP,"scope":"ANCHOR_BASED_SHARED_FRAME","anchor_id":ANCHOR,"coordinates":{POSE:SEQ,ANCHOR:ZIP}}
    req=align.Capture(view="whole",png_base64=base64.b64encode(png).decode(),png_sha256=h,coordinates=frame["coordinates"],
                      renderer="Mol* 5.13.1",camera={k:[0,1,2] for k in ("position","target","up")},
                      visibility={k:{"protein":True,"ligand":True,"surface":False} for k in (POSE,ANCHOR)})
    g=grant("REVIEWED_RESULT")
    g["methods"].append("capture")
    captures={}
    monkeypatch.setattr(fresh,"current",lambda *a,**kw:g)
    monkeypatch.setattr(fresh,"bound_pose",lambda *a:(RUN,POSE))
    charged={}
    monkeypatch.setattr(fresh,"paid_action",lambda c,g,op,key:{"units":{"global":1}} if op=="alignment" else charged.get(key))
    monkeypatch.setattr(align,"owned",lambda *a:frame)
    monkeypatch.setattr(align,"cached",lambda c,rid,kind,k:captures.get(k))
    monkeypatch.setattr(align,"put_blob",lambda b:h)
    def charge(c,rid,op,k,amount,**kwargs):charged[k]={"units":amount}
    def write(c,rid,kind,k,doc):
        captures[k]=doc
        return doc,True
    monkeypatch.setattr(budget,"reserve",charge)
    monkeypatch.setattr(align,"ticket",write)
    c=MagicMock()
    c.execute.return_value.fetchone.return_value={"n":0}
    first=align.save_capture(c,RID,frame_id,req)
    assert align.save_capture(c,RID,frame_id,req)==first
    assert len(captures)==len(charged)==1
    assert fresh.prepaid_captures(c,g,{"whole":first})==1
    assert fresh.prepaid_captures(c,g,{"whole":{"png_sha256":h}})==0
    budget.check_limits({"figures":1},{"figures":9},fresh.LIMITS)
    with pytest.raises(HTTPException):budget.check_limits({"figures":1},{"figures":10},fresh.LIMITS)


def test_stage58_candidate_analysis_is_non_registration(monkeypatch, tmp_path):
    prior = grant("REVIEWED_RESULT")
    prior.update(schema="assign.m22.fresh-grant.v2", methods=[], input_revision={
        "number": 1, "change": "STANDARD_STRUCTURE_POTENTIALS_OFF_TO_ON",
        "original_grant_sha256": "1"*64, "original_package_sha256": "2"*64,
        "original_specification_sha256": "3"*64, "construct_id": str(UUID(int=111))})
    prior["execution"]["specification_sha256"] = "5"*64
    def proof(variable, value):
        path = tmp_path / (variable + ".json")
        raw = json.dumps(value).encode()
        path.write_bytes(raw)
        monkeypatch.setenv(variable, str(path))
        return sha256(raw).hexdigest()
    old_hash = proof("ASSIGN_M22_FRESH_PREVIOUS_FILE", prior)
    pins = {"native": "c"*64, "p3_scientific_review": "d"*64, "stage5_independent_admission": "a"*64, "grant": old_hash}
    source = {k: prior[k] for k in ("research_id", "molecule_id", "full_inchikey", "execution", "seed")}
    source.update(schema="assign.stage5.source-and-review-pinset.v1", candidate_web=35770, status="PASS",
                  construct_id=prior["input_revision"]["construct_id"], hashes={k: {"sha256": v} for k,v in pins.items()})
    start = datetime.now(timezone.utc).isoformat()
    release = "e"*40
    user = {"schema": "assign.stage58.user-u1.v1", "decision": "AUTHOR_VERIFIED", "candidate_web": 35770,
            "research_id": RID, "run_id": RUN, "pose_id": POSE, "anchor_id": ANCHOR, "approved_at": start, "release_sha": release}
    monkeypatch.setenv("ASSIGN_RELEASE_SHA",release)
    g = {**prior, "schema": fresh.ANALYSIS_SCHEMA, "phase": fresh.ANALYSIS_PHASE, "methods": ["distance", "report"],
         "previous_grant_sha256": old_hash, "analysis_binding": {"run_id": RUN, "pose_id": POSE, "approved_at": start,
         "native_sha256": pins["native"], "p3_sha256": pins["p3_scientific_review"], "reviewer_sha256": pins["stage5_independent_admission"],
         "stage5_pinset_sha256": proof("ASSIGN_M22_STAGE5_PINSET_FILE", source), "u1_sha256": proof("ASSIGN_M22_STAGE58_U1_FILE", user)}}
    user["accepted_at"] = start
    binding = g["analysis_binding"]
    binding["u1_sha256"] = proof("ASSIGN_M22_STAGE58_U1_FILE", user)
    binding["approval_sha256"] = proof("ASSIGN_M22_STAGE58_APPROVAL_FILE", {
        "schema": "assign.stage58.implementation-window.v1", "research_id": RID, "candidate_web": 35770,
        "decision": "IMPLEMENT", "window_start": start, "expires_at": g["expires_at"]})
    binding["ui_review_sha256"] = proof("ASSIGN_M22_STAGE58_UI_REVIEW_FILE", {
        "schema": "assign.stage58.ui-compatibility.v1", "status": "PASS", "u1_sha256": binding["u1_sha256"],
        "candidate_web": 35770, "tested_commit": release, "deployed_commit": release,
        "disposition": "TESTED_SAME_BUILD", "source_comparison_sha256": "6"*64})
    env(monkeypatch,tmp_path,g)
    path = f"/api/v1/researches/{RID}/cpu/binding-predictions/"
    fresh.http_write(path + "analysis-jobs", "POST")
    fresh.http_write(path + "outputs/" + RUN + "/render-recovery", "POST")
    for suffix in ("packages", "uploads", "imports/"+RUN+"/commit", "alignments", "alignments/"+RUN+"/figures"):
        with pytest.raises(HTTPException):
            fresh.http_write(path + suffix, "POST")
    with pytest.raises(HTTPException):
        fresh.method_scope(None,g,RID,"native_registration",{})
    # The UI reads the same v3 scope without starting a task or changing the scientific ledger.
    from skill_agent_phase1_2.backend.m2_alignment import alignment_execution
    approved_alignment = {**g, "methods": ["global", "pocket"]}
    pin = env(monkeypatch, tmp_path, approved_alignment)
    c = MagicMock()
    c.execute.return_value.fetchone.return_value = {"metadata": {"grant_sha256": pin}}
    registered = native(g)
    registered["construct_id"] = g["input_revision"]["construct_id"]
    registered["registered_specification"].update(construct_id=registered["construct_id"],
                                                 specification_sha256=g["execution"]["specification_sha256"])
    registered["execution_evidence"].update(g["execution"], standard_witness_verified=True)
    c.execute.return_value.fetchall.return_value = [{"metadata": registered}]
    assert alignment_execution(c, RID) == {"state": "SCOPED", "modes": ["GLOBAL", "POCKET"], "pose_id": POSE,
                                          "anchor_id": ANCHOR, "expires_at": g["expires_at"]}
    assert all(call.args[0].startswith("SELECT ") for call in c.execute.call_args_list)
    env(monkeypatch, tmp_path, g)
    monkeypatch.setenv("ASSIGN_RELEASE_SHA","a"*40)
    with pytest.raises(HTTPException,match="U1"):
        fresh.active()
    monkeypatch.setenv("ASSIGN_RELEASE_SHA",release)
    for k, v in (("p3_sha256", "4"*64), ("u1_sha256","0"*64), ("pose_id", RID)):
        env(monkeypatch,tmp_path,{**g,"analysis_binding":{**g["analysis_binding"],k:v}})
        with pytest.raises(HTTPException):
            fresh.active()
    with pytest.raises(HTTPException):
        fresh.validate({**g,"expires_at":(datetime.now(timezone.utc)+timedelta(hours=49)).isoformat()},"candidate")
    with pytest.raises(HTTPException):
        fresh.validate(g,"formal")


def test_alignment_read_projection_uses_live_grant_without_reserving(monkeypatch, tmp_path):
    from skill_agent_phase1_2.backend.m2_alignment import alignment_execution

    c = MagicMock()
    monkeypatch.delenv("ASSIGN_M22_FRESH_GRANT_FILE", raising=False)
    monkeypatch.delenv("ASSIGN_M22_FRESH_GRANT_SHA256", raising=False)
    assert alignment_execution(c, RID) == {"state": "STANDARD"}
    assert not c.execute.called

    g = grant("REVIEWED_RESULT")
    g["methods"] = []
    pin = env(monkeypatch, tmp_path, g)
    c.execute.return_value.fetchone.return_value = {"metadata": {"grant_sha256": pin}}
    c.execute.return_value.fetchall.return_value = [{"metadata": native(g)}]
    assert alignment_execution(c, RID) == {"state": "STAGE6_REQUIRED"}
    assert alignment_execution(c, ANCHOR) == {"state": "OUT_OF_SCOPE"}

    g["methods"] = ["global"]
    pin = env(monkeypatch, tmp_path, g)
    c.execute.return_value.fetchone.return_value = {"metadata": {"grant_sha256": pin}}
    c.execute.return_value.fetchall.return_value = [{"metadata": native(g)}]
    assert alignment_execution(c, RID) == {
        "state": "SCOPED", "modes": ["GLOBAL"], "pose_id": POSE,
        "anchor_id": ANCHOR, "expires_at": g["expires_at"]}
    c.execute.return_value.fetchone.return_value = {"metadata": {"grant_sha256": "0"*64}}
    assert alignment_execution(c, RID) == {"state": "PIN_MISMATCH"}

    g["expires_at"] = "2020-01-01T00:00:00+00:00"
    env(monkeypatch, tmp_path, g)
    assert alignment_execution(c, RID) == {"state": "EXPIRED"}
    assert all(call.args[0].startswith("SELECT ") for call in c.execute.call_args_list)


def test_expired_reviewed_registration_waits_for_stage6_without_restoring_writes(monkeypatch, tmp_path):
    from skill_agent_phase1_2.backend.m2_alignment import alignment_execution

    g = grant("REVIEWED_RESULT")
    g.update(methods=[], expires_at="2020-01-01T00:00:00+00:00")
    pin = env(monkeypatch, tmp_path, g)
    c = MagicMock()
    c.execute.return_value.fetchone.return_value = {"metadata": {"grant_sha256": pin}}
    c.execute.return_value.fetchall.return_value = [{"metadata": native(g)}]
    assert alignment_execution(c, RID) == {"state": "STAGE6_REQUIRED"}
    assert alignment_execution(c, ANCHOR) == {"state": "OUT_OF_SCOPE"}
    with pytest.raises(HTTPException, match="FRESH_AUTHORIZATION_EXPIRED"):
        fresh.current(c, RID, result=True)


def test_expired_registration_with_missing_pose_or_changed_pin_stays_unverified(monkeypatch, tmp_path):
    from skill_agent_phase1_2.backend.m2_alignment import alignment_execution

    g = grant("REVIEWED_RESULT")
    g.update(methods=[], expires_at="2020-01-01T00:00:00+00:00")
    pin = env(monkeypatch, tmp_path, g)
    c = MagicMock()
    c.execute.return_value.fetchone.return_value = {"metadata": {"grant_sha256": pin}}
    c.execute.return_value.fetchall.return_value = []
    assert alignment_execution(c, RID) == {"state": "MISSING_POSE_BINDING"}
    c.execute.return_value.fetchall.return_value = [{"metadata": native(g)}]
    c.execute.return_value.fetchone.return_value = {"metadata": {"grant_sha256": "0"*64}}
    assert alignment_execution(c, RID) == {"state": "PIN_MISMATCH"}
    assert all(call.args[0].startswith("SELECT ") for call in c.execute.call_args_list)
