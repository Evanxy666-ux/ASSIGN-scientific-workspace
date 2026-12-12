"""v0.6 frozen evidence, factual boundaries, chronology and deterministic exports."""
from copy import deepcopy
import json
import re
from xml.etree import ElementTree as ET
from uuid import uuid4

import pytest
from fastapi import HTTPException
from skill_agent_phase1_2.backend import cpu_manuscript_report as report, manuscript_figures
from skill_agent_phase1_2.backend.cpu_storage import sha
from skill_agent_phase1_2.backend.cpu_nominations import canonical


def example():
    m=dict(id="a",name="Example-A",role="PARENT",identity_hash="a",full_inchikey="SYNTHETIC",
           edit_origin=None,properties={"QED":.34},svg=None,admet={},vina=-5.1,drugclip=.6,
           contacts={"HEAVY_ATOM_DISTANCE":{"reference_jaccard":.375,"reference_pose_id":"e"}},
           prediction={"seed":17,"predicted_ic50_like_nm":42.5,"binder_probability":.42,"msa_sha256":"a"*64})
    d={**m,"name":"Example-B","role":"DERIVATIVE","parent_id":"a","id":"b","edit_origin":"LOCAL_RULE"}
    fishing={"source_kind":"WORKFLOW_FIXTURE","binding_status":"WORKFLOW_FIXTURE_BOUND","records":[]}
    plip=report.plip_summary({"contacts":[dict(interaction_type=kind,canonical_position=position)
        for kind,position in [("hydrogen_bond",12),("hydrogen_bond",12),("hydrophobic_interaction",19)]]})
    return dict(molecules=[m,d],screens=[dict(row_count=1,hit_count=1,unique_count=1,threshold=-5,rows=[m])],
                target="TEST",species="Synthetic",fishing=[fishing],figure_fishing=fishing,contacts=[],queries=[],
                first_round_poses=["p"],capture=None,projection=None,original_sha256=["a"*64],
                plip={"p":dict(plip,label="Pose A",json_sha256="b"*64,xml_sha256="c"*64)},
                experimental_references=[{"id":"e","pdb_entry":"DEMO"}],
                nomination=dict(id="test",nominated_molecule_ids=["b"],primary_lead_id="b",rationale="test",nomination_sha256="d"*64))


@pytest.mark.parametrize("locale",["zh","en"])
def test_frozen_manuscript(locale):
    s=example()
    raw=canonical(s)
    article=report.narrative(s,locale)
    assert article==report.narrative(s,locale) and canonical(s)==raw
    assert report.verify_polished_narrative(s,article,locale)
    assert len(article["sections"])==6 and len(article["highlights"])==3
    assert len(article["provenance_appendix"])==6
    assert s["plip"]["p"]["residues"]["hydrogen_bond"]==[12]
    assert s["plip"]["p"]["counts"]["hydrogen_bond"]==2
    text=" ".join(v["text"] for v in article["sections"])
    assert "PLIP" in text and "12" in text and "19" in text and report.MARK in text and "Example-B" in text
    assert not re.search(r"[0-9a-f]{64}|LOCAL_RULE|AI_PROPOSAL",text)
    assert "InChIKey" not in article["table"]["columns"]
    assert len(article["table"]["columns"])==18
    assert article["table"]["rows"][0][4:7]==["42.5","0.42","0.375"]
    if locale=="zh":assert article["table"]["columns"][8]=="PLIP 相互作用数"
    figures=[]
    for i in range(1,5):
        cap,svg=manuscript_figures.figure(s,i,locale,sha(raw))
        root=ET.fromstring(svg)
        assert root.get("viewBox")=="0 0 1400 960"
        assert "(a)" in svg.decode() and "(b)" in svg.decode()
        figures.append((cap,b"mock"))
    html=report.document_html(article,figures,locale,sha(raw)).decode()
    assert html.count('src="data:image/png;base64,')==4 and "https://" not in html
    for i in range(2,6):
        assert html.index(f'id="s{i}"')<html.index(f"Figure {i-1}.")<html.index(f'id="s{i+1}"')
    assert html.index("<table>")<html.index('id="s6"')<html.index("S1")
    assert "a"*64 not in html.split('id="s6"')[0]
    wire=report.polish_request(s,article,locale)
    assert "a"*64 not in json.dumps(wire)
    assert report.ReportRequest(locale=locale).narrative_mode=="deterministic"


@pytest.mark.parametrize("claim",["validated inhibitor","confirmed binder","confirmed off-target toxicity",
    "experimentally confirmed potency","已证实抑制剂","实验确证结合","已确证脱靶毒性","99.888 nM","９９９９",""])
def test_reject_unlocked_text(claim):
    s=example()
    article=report.narrative(s,"zh")
    if claim:article["abstract"]=claim+" "+article["abstract"]
    else:
        p=article["sections"][3]
        p["paragraphs"]=[v.replace(report.MARK,"") for v in p["paragraphs"]]
        p["text"]="\n\n".join(p["paragraphs"])
    with pytest.raises(HTTPException) as exc:report.verify_polished_narrative(s,article,"zh")
    assert exc.value.detail=="MANUSCRIPT_FACT_LOCK_REJECTED"


@pytest.mark.parametrize("anchor",["DEMO","TEST","42.5","0.375","Example-B","WORKFLOW_FIXTURE"])
def test_anchor_mutation_fails(anchor):
    s=example()
    a=report.narrative(s,"en")
    for sec in a["sections"]:
        sec["paragraphs"]=[p.replace(anchor,"omitted") for p in sec["paragraphs"]]
        sec["text"]="\n\n".join(sec["paragraphs"])
    with pytest.raises(HTTPException):report.verify_polished_narrative(s,a,"en")


def test_polish_settled_before_validation(monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from skill_agent_phase1_2.backend import cny_ledger, unified_assistant
    trace=[]
    db=SimpleNamespace(transaction=lambda:nullcontext(object()))
    vault=SimpleNamespace(acquire=lambda session:object())
    monkeypatch.setattr(cny_ledger,"reserve",lambda c,**kwargs:trace.append(kwargs["purpose"]) or uuid4())
    monkeypatch.setattr(cny_ledger,"settle",lambda c,i,**kwargs:trace.append("settled") or {"state":"ACCOUNTED"})
    for valid in (True,False):
        leads=["Study rationale."]*10
        if not valid:leads[-1]="confirmed binder"
        answer={"model":"fixture","choices":[{"finish_reason":"stop","message":{"content":json.dumps({"leads":leads})}}]}
        monkeypatch.setattr(unified_assistant,"call_provider",lambda *args:answer)
        doc=example()
        article=report.narrative(doc,"en")
        args=(doc,article,"en",db,vault,None,uuid4(),sha(canonical(doc)))
        if valid:
            report.polish(*args)
            assert article["polish_metadata"]["fact_lock"]=="PASSED"
        else:
            with pytest.raises(HTTPException):report.polish(*args)
    assert trace==["RESEARCH_ASSISTANT","settled"]*2


def test_cache_identity(monkeypatch):
    s=example()
    monkeypatch.setattr(report,"snapshot",lambda *a:s)
    monkeypatch.setattr(report,"put_blob",sha)
    keys=[]
    class DB:
        def execute(self,query,args):
            if query.startswith("SELECT metadata"):keys.append(args[-1])
            return self
        def fetchone(self):return {"metadata":{"cached":True}}
    for locale,mode in (("zh","deterministic"),("zh","ai_polished"),("en","deterministic"),("zh","ai_polished")):
        assert report.generate(DB(),"test",report.ReportRequest(locale=locale,narrative_mode=mode))["cached"]
    assert len(set(keys))==3 and keys[1]==keys[3]


def test_pipeline_six_steps(monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from skill_agent_phase1_2.backend import cpu_research
    class DB:
        def execute(self,sql,args):
            if "GROUP BY kind" in sql:
                return [{"kind":"CPU_MANUSCRIPT_REPORT","n":3},{"kind":"CPU_REPORT","n":1}]
            return SimpleNamespace(fetchone=lambda:{"n":0})
    monkeypatch.setattr(cpu_research.research_management,"lookup",lambda *a:None)
    router=cpu_research.router(SimpleNamespace(transaction=lambda:nullcontext(DB())),None)
    result=next(r for r in router.routes if r.path.endswith("/pipeline")).endpoint(uuid4())
    assert list(result["steps"])==["screening","references","binding","fishing","design","reports"]
    assert result["reports"]==result["steps"]["reports"]==4


def test_pdf_sections_and_a4():
    import os
    from pathlib import Path
    from io import BytesIO
    from PIL import Image
    from skill_agent_phase1_2.backend.report_pdf import manuscript_pdf
    if os.name!="nt" and not os.environ.get("ASSIGN_REPORT_CJK_FONT"):
        pytest.skip("configured CJK font required")
    s=example()
    art=report.narrative(s,"zh")
    assert art["render_revision"]==3
    png=BytesIO()
    Image.new("RGB",(1400,960),"white").save(png,"PNG")
    data=manuscript_pdf(art,[(f"Figure {n}",png.getvalue()) for n in range(1,5)],"zh",sha(canonical(s)))
    assert data.startswith(b"%PDF-") and b"595.27" in data and b"841.88" in data


@pytest.mark.parametrize("method",["NEW_PLIP","PLIP_CHEMICAL"])
def test_registered_plip_lineage_and_xml(monkeypatch,method):
    seen=set()
    monkeypatch.setattr(report,"get_blob",lambda h:seen.add(h))
    pose={"id":"p","label":"Pose","ligand_inchikey":"fixture"}
    meta={"id":"analysis","method":method,"pose_id":"p"}
    doc={"method":method,"pose_id":"p","artifacts":{"report.xml":"x","plip-evidence.json":"e"},
         "contacts":[{"canonical_position":41,"interaction_type":"hydrogen_bond"}]}
    if method=="NEW_PLIP":doc["xml_sha256"]="x"
    originals=set()
    result=report.registered_plip(meta,doc,pose,"j",originals)
    assert result["total"]==1 and result["residues"]=={"hydrogen_bond":[41]}
    assert originals=={"j","x","e"} and seen=={"x","e"}
    assert report.registered_plip(meta,doc,dict(pose,id="foreign"),"j",set()) is None
    with pytest.raises(HTTPException):report.registered_plip(meta,dict(doc,xml_sha256="changed"),pose,"j",set())
