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
        assert len(article["sections"])==6 and article["table"]["rows"][0][5:8]==["—"]*3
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
