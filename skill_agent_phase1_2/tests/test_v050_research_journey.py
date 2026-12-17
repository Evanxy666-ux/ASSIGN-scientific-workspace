"""Regression contracts for the study-scoped v0.5 journey."""
import io
import json
from unittest.mock import patch
from uuid import uuid4
from zipfile import ZipFile
from xml.etree import ElementTree as ET
import pytest
from fastapi import HTTPException
from skill_agent_phase1_2.backend import cpu_manuscript_report as report, cpu_nominations as nominations
from skill_agent_phase1_2.backend import m22_fresh_grant as fresh, m3_cloud_jobs, manuscript_figures
from skill_agent_phase1_2.backend.cpu_storage import sha


def test_isolated_grant_and_benchmark(monkeypatch):
    rid, other = map(str,(uuid4(),uuid4()))
    monkeypatch.setenv("ASSIGN_MULTI_STUDY","1")
    def deployed(*,check_time=True):
        if check_time:raise HTTPException(403,"FRESH_AUTHORIZATION_EXPIRED")
        return {"research_id":rid}
    with patch.object(fresh,"active",side_effect=deployed):
        fresh.http_write("/api/v1/researches","POST")
        assert fresh.for_study(other) is None
        with pytest.raises(HTTPException):fresh.for_study(rid)
        monkeypatch.setenv("ASSIGN_ENFORCE_M2_BENCHMARK_QUOTA","1")
        with pytest.raises(HTTPException):fresh.for_study(other)


def test_sequence_and_window_mapping():
    study={"target_accession":"Q15391","species":"Homo sapiens"}
    fasta=">sp|Q15391|TEST\nACD\n"
    with patch.object(m3_cloud_jobs,"put_blob",side_effect=sha):
        record=m3_cloud_jobs.full_length_record(study,fasta)
        assert record["canonical_positions"]==[1,2,3]
        assert record["fasta_sha256"]==sha(fasta.encode())
        assert record["sequence_sha256"]==sha(b"ACD")
        for bad in (">other\nACD",">Q15391\nACX",">Q15391\nACD\n>Q15391\nACD"):
            with pytest.raises(HTTPException):m3_cloud_jobs.full_length_record(study,bad)


def test_nomination_binds_selection_and_rejects_controls():
    rid=uuid4()
    rows=[{"id":"a","readonly":False,"full_inchikey":"A","evidence_sha256":{"admet":"a"*64}},
          {"id":"control","readonly":True}]
    data={}
    def save(raw):
        key=sha(raw);data[key]=json.loads(raw);return key
    with patch.object(nominations,"workspace",return_value={"molecules":rows}),patch.object(nominations,"put_blob",side_effect=save),patch.object(nominations,"ticket",side_effect=lambda c,r,k,key,p:(p,True)):
        def nominate(ids,primary=None):
            return nominations.nominate(None,rid,nominations.Nomination(nominated_molecule_ids=ids,primary_lead_id=primary,rationale="Independent validation"))
        result=nominate(["a"],"a");raw=data[result["nomination_sha256"]]
        assert raw["rows"]==rows[:1] and result["scientific_status"]==nominations.STATUS
        for ids,primary in ((["a","a"],None),(["a"],"other"),(["control"],None),(["outside"],None)):
            with pytest.raises(HTTPException):nominate(ids,primary)


def test_bilingual_figures_archive_and_missing_data():
    parent={"id":"a","full_inchikey":"SYNTHETIC","name":"Mock parent","role":"PARENT","identity_hash":"a",
            "edit_origin":None,"svg":None,"properties":{},"prediction":None,"admet":{},"contacts":{},"vina":None,"drugclip":None}
    fishing={"source_kind":"WORKFLOW_FIXTURE","binding_status":"WORKFLOW_FIXTURE_BOUND","records":[{"model_pocket_identifier":"MOCK","score":.5,"accession_status":"UNVERIFIED_HINT"}],"handoff_id":"h"}
    snap={"molecules":[parent],"screens":[],"target":"TEST","species":"Synthetic","nomination":None,"fishing":[fishing],"figure_fishing":fishing,
          "queries":[],"contacts":[],"first_round_poses":[],"capture":None,"projection":None}
    raw=nominations.canonical(snap);sid=sha(raw)
    for locale in ("zh","en"):
        article=report.narrative(snap,locale)
        assert len(article["sections"])==6 and article["table"]["rows"][0][4:7]==["—"]*3
        assert article["narrative_mode"]=="deterministic" and all(len(sec["paragraphs"])>=2 for sec in article["sections"])
        files={"snapshot.json":raw}
        for n in range(1,5):
            caption,svg=manuscript_figures.figure(snap,n,locale,sid)
            assert f"Figure {n}" in caption and json.loads(ET.fromstring(svg).findtext("{http://www.w3.org/2000/svg}metadata"))["snapshot_sha256"]==sid
            if n==3:assert manuscript_figures.MARK.encode() in svg
            files[f"figures/figure-{n}.svg"]=svg
        package=report.package(files,sid)
        assert package==report.package(files,sid)
        with ZipFile(io.BytesIO(package)) as z:
            manifest=json.loads(z.read("manifest.json"))
            assert all(sha(z.read(p))==h for p,h in manifest["files"].items())

def test_scoped_optimization_http(monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from skill_agent_phase1_2.backend import cpu_research, m21_study_views as views
    rid=uuid4()
    def mol(mid,name,role):
        return dict(id=mid,name=name,role=role,full_inchikey=mid,identity_hash=mid,version_id="v",
                    parent_id=None if role=="PARENT" else "p",svg="<svg/>",properties={"QED":0.5},
                    edit_origin="AI_PROPOSAL" if mid=="ai" else "LOCAL_RULE",evidence_sha256={"identity":"hash-"+mid})
    def edit(mid):
        return dict(id="edit-"+mid,registered_child_id=mid,version_id="v",parent_identity_hash="p",artifact_hash="hash-"+mid)
    def run(mid,key,nm,prob):
        return dict(id="run-"+mid,molecule_id=mid,full_inchikey=key,adapter="BOLTZ_NATIVE_V1",version_evidence="SOURCE_RUNTIME_RECEIPT",
                    seed=17,sequence_sha256="seq",comparison_protocol="standard",qualifications={"comparison":"DIRECTLY_COMPARABLE"},
                    pose_id=mid+"-pose",poses=[{"pose_id":mid+"-pose","layer":"STRUCTURE_STAGE"}],
                    affinity={"ic50_like_nm":nm,"raw":{"affinity_probability_binary":prob}})
    def pair(key,left,right):
        return dict(id=key,left_pose=left,right_pose=right,method="HEAVY_ATOM_DISTANCE",threshold=4.0,artifact_hash=key)
    change=dict(parent="p-pose",derivative="r-pose",ratio=0.75,lost=[5],shared=[2,3,4],gained=[])
    blobs={"pc":dict(scope_kind="PAIRWISE",jaccard=0.6,parent_change=change),"rc":dict(scope_kind="PAIRWISE",jaccard=0.2)}
    docs={"CPU_EDIT":[edit("r")],"CPU_AI_EDIT":[edit("ai")],"CPU_POSE_EVIDENCE":[dict(id="ref",source_type="EXPERIMENTAL_COMPLEX")],
          "M2_CONTACT_PAIR":[pair("pc","p-pose","r-pose"),pair("rc","ref","r-pose")],
          "CPU_ADMET_RESULT":[dict(id="ad",version_id="v",identity_hash="r",full_inchikey="r",provenance="REAL_COMPUTED",execution_origin="LOCAL_CPU_INFERENCE",
                                   source_sha256="source",endpoints=[dict(endpoint_id="hERG",value=0.0,units="probability",status="OK")])]}
    def records(_,study,kind):
        assert study==rid
        return docs.get(kind,[])
    monkeypatch.setattr(views,"records",records)
    monkeypatch.setattr(views,"lookup",lambda _,study:{"id":study})
    monkeypatch.setattr(nominations,"workspace",lambda *a:{"molecules":[mol("p","Lead","PARENT"),mol("r","Lead-R1","DERIVATIVE"),mol("ai","Lead-SC1","DERIVATIVE")]})
    monkeypatch.setattr(views,"get_blob",lambda key:json.dumps(blobs[key]).encode())
    monkeypatch.setattr(views.history,"project",lambda *a:dict(lineage=[],molecules=[],evidence=[]))
    monkeypatch.setattr(views.predictions,"project",lambda *a:dict(runs=[run("p","p",18,0),run("r","r",12,0.7),run("r","other",2,0.99)],summaries=[]))
    app=FastAPI()
    app.include_router(cpu_research.router(SimpleNamespace(transaction=lambda:nullcontext(None)),None))
    response=TestClient(app).get(f"/api/v1/researches/{rid}/cpu/binding-predictions/optimization")
    assert response.status_code==200
    out=response.json()
    assert {e["child"] for e in out["edges"]}=={"Lead-R1","Lead-SC1"} and all(e["parent"]=="Lead" for e in out["edges"])
    assert [(r["concentration"],r["probability"]) for r in out["runs"]]==[(18,0),(12,0.7)]
    assert out["pairs"][0]["parent_change"]==change and out["pairs"][0]["jaccard"]==0.6
    assert out["reference_pairs"][0]["reference_pose_id"]=="ref" and out["reference_pairs"][0]["jaccard"]==0.2
    assert out["evidence"][0]["endpoints"][0]["value"]==0.0
