"""Freeze study-owned inputs and derive the illustrated manuscript from those bytes."""
import base64
from collections import Counter
import html
import io
import json
import re
from uuid import UUID
from typing import Literal
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

from fastapi import APIRouter, HTTPException, Request, Response
from . import cpu_nominations as nominations, cpu_molecule_library as library
from . import cpu_contact_analyses as contact, m2_alignment, m2_analysis_jobs as jobs
from .comparison_graphics import render_png
from .cpu_references import records
from .cpu_research import owned, ticket
from .cpu_storage import get_blob, put_blob, sha
from .models import StrictModel
from .research_management import lookup
from ..scientific.geometry_contacts import atom_rows

KIND="CPU_MANUSCRIPT_REPORT"
SCHEMA="assign.manuscript.v1"
MARK="Workflow Validation Fixture · Not Live Off-Target Evidence"


class ReportRequest(StrictModel):
    locale:Literal["zh","en"]
    nomination_id:UUID|None=None


def snapshot(c,rid,nomination_id):
    study=lookup(c,rid)
    matrix=nominations.workspace(c,rid)
    nomination=owned(c,rid,nomination_id,nominations.KIND) if nomination_id else None
    locked=json.loads(get_blob(nomination["nomination_sha256"])) if nomination else None
    by_id={m["id"]:m for m in matrix["molecules"]}
    if locked:
        # Preserve every measured field and digest the researcher actually nominated.
        for r in locked["rows"]:
            by_id[r["id"]]=r
    molecules=list(by_id.values())
    drawing_needed={m["smiles"] for m in molecules if not m["svg"] and m["smiles"]}
    if drawing_needed:
        batch=library.worker({"op":"inspect","smiles":sorted(drawing_needed)},45)["profiles"]
        for m in molecules:
            if m["smiles"] in drawing_needed:
                profile=batch[m["smiles"]]
                if profile["identity"]["full_inchikey"]!=m["full_inchikey"]:
                    raise HTTPException(409,"MANUSCRIPT_STRUCTURE_IDENTITY_MISMATCH")
                m.update(svg=profile["svg"],properties=profile["descriptors"])
    originals=set()
    for r in molecules:
        for name,h in r["evidence_sha256"].items():
            if name in {"screen_source","admet","fishing"} and h:originals.add(h)
        for v in r["contacts"].values():
            originals.update(v[k] for k in ("reference_pair_sha256","parent_pair_sha256") if v.get(k))
    screens=records(c,rid,"CPU_SCREEN")
    screening=[{k:v.get(k) for k in ("id","source_id","threshold","input_hash","row_count","hit_count","unique_count","error_count","rows")} for v in screens]
    for screen in screens:
        originals.add(screen["input_hash"])
        originals.update(m["artifact_hash"] for m in screen["candidates"] if m.get("artifact_hash"))
    for edit in records(c,rid,"CPU_EDIT")+records(c,rid,"CPU_AI_EDIT"):
        if edit.get("artifact_hash"):
            originals.add(edit["artifact_hash"])
    from .cpu_reference_library import source_documents
    documents=source_documents(c,rid)
    for document in documents:
        if document.get("artifact_hash"):originals.add(document["artifact_hash"])
        originals.update(ref["response_sha256"] for ref in document.get("references",[]) if ref.get("response_sha256"))
    returns=records(c,rid,"CPU_FISHING_RETURN")
    query=[]
    for h in c.execute("SELECT id,manifest,manifest_sha256 FROM external_handoffs WHERE research_id=%s ORDER BY id",(rid,)):
        meta=h["manifest"]
        query.append({k:meta.get(k) for k in ("mol_id","identity_hash","full_inchikey","sdf_sha256","version_id")} | {"id":str(h["id"])})
        originals.update(h for h in (h["manifest_sha256"],meta.get("sdf_sha256")) if h)
    for r in returns:originals.add(r["source_sha256"])
    poses=records(c,rid,contact.POSE)
    formats={p["id"]:p for p in poses}
    rows=[]
    for rec in records(c,rid,jobs.RESULT)+records(c,rid,contact.ANALYSIS):
        if rec.get("method")!="HEAVY_ATOM_DISTANCE":continue
        h=rec.get("artifact_hash") or rec.get("result_sha256")
        if not h:continue
        doc=json.loads(get_blob(h))
        if doc.get("status")!="COMPUTED":continue
        originals.add(h)
        pos=rec.get("pose_id")
        if pos not in formats or any(a["pose_id"]==pos for a in rows):continue
        rows.append({"pose_id":pos,"label":formats[pos].get("label"),"states":{str(row["canonical_position"]):row["states"].get("4.0") for row in doc.get("rows",[])}})
    captures=records(c,rid,"M2_ALIGNMENT_FIGURE")
    parent_keys={m["full_inchikey"] for m in molecules if m["role"]=="PARENT"}
    parent_poses={p["id"] for p in poses if p.get("ligand_inchikey") in parent_keys and p.get("source_type")=="M2_STANDARD_BOLTZ"}
    ref_poses={p["id"] for p in poses if p.get("source_type")=="EXPERIMENTAL_COMPLEX"}
    related=[c for c in captures if set(c.get("pose_ids",[]))&parent_poses and set(c.get("pose_ids",[]))<=parent_poses|ref_poses]
    capture=related[0]["png_sha256"] if related else None
    capture_kind = "ALIGNMENT" if capture else None
    if not capture:
        for image in records(c, rid, "CPU_NATIVE_POSE_FIGURE"):
            pose_id = image.get("pose_id")
            coordinate = image.get("coordinate_sha256")
            if (pose_id in parent_poses and coordinate and image.get("png_sha256")
                    and formats[pose_id].get("artifacts", {}).get("coordinates") == coordinate):
                capture = image["png_sha256"]
                capture_kind = "NATIVE_POSE"
                originals.add(coordinate)
                break
    projection=None
    if capture:originals.add(capture)
    else:
        for p in sorted(poses,key=lambda p:p["id"] not in parent_poses):
            if p["id"] not in parent_poses|ref_poses:continue
            if p.get("geometry_qualification")!="QUALIFIED" and not p.get("artifacts",{}).get("public_method_input"):continue
            frame=m2_alignment.source(c,rid,p["id"],study)
            art=p["artifacts"]; source=art.get("coordinates") or art.get("structure")
            raw=get_blob(source);originals.add(source)
            li=frame["ligand"];ligand=[];protein=[]
            for model,group,chain,num,ins,res,atom in atom_rows(raw,frame["format"]):
                if model!=frame["model"] or atom.occupancy<=0 or atom.element in {"H","D","T"}:continue
                if (chain,num,ins,res)==(li["chain"],li["auth_seq_id"],li.get("insertion_code",""),li["resname"]):
                    ligand.append(list(atom.xyz))
                elif chain==frame["receptor_chain"] and group=="ATOM" and atom.name=="CA":
                    protein.append(list(atom.xyz))
            if ligand and protein:
                nearby=[v for v in protein if min(sum((v[i]-w[i])**2 for i in range(3)) for w in ligand)<=144]
                if not nearby:continue
                projection={"label":p["label"],"source_sha256":source,"ligand":ligand,"receptor_ca":nearby}
                break
    focus=parent_poses|ref_poses
    qualified=[r for r in returns if r.get("binding_status") in {"MATCHED_USER_SUPPLIED","WORKFLOW_FIXTURE_BOUND"}]
    first_handoffs={q["id"] for q in query if q.get("full_inchikey") in parent_keys}
    selected_fishing=next((r for r in qualified if r["handoff_id"] in first_handoffs),None) if parent_keys else next(iter(qualified),None)
    if nomination:originals.add(nomination["nomination_sha256"])
    for run in records(c,rid,"M2_PREDICTION_RUN"):
        for h in run.get("artifacts",{}).values():
            if isinstance(h,str) and re.fullmatch(r"[a-f0-9]{64}",h):originals.add(h)
    sources={r["id"]:r for r in records(c,rid,"CPU_SOURCE")}
    selections=records(c,rid,"CPU_SELECTION")
    for screen, item in zip(screens,screening):
        source=sources.get(screen["source_id"])
        item["filename"]=source["filename"] if source and source["sha256"]==screen["input_hash"] else None
        eligible={v["identity_hash"] for v in screen["candidates"]}
        from decimal import Decimal
        hits=[r for r in screen["rows"] if r.get("identity_hash") in eligible and r.get("status") not in {"INVALID","EXCLUDED"} and
              r.get("vina") is not None and (screen["threshold"] is None or Decimal(str(r["vina"]))<Decimal(str(screen["threshold"])))]
        ordered=sorted(hits,key=lambda r:(Decimal(str(r["vina"])),r["ordinal"]))
        item["top_hits"]=[]
        seen=set()
        for hit in ordered:
            if hit["identity_hash"] not in seen:
                item["top_hits"].append({k:hit.get(k) for k in ("mol_id","vina","drugclip")})
                seen.add(hit["identity_hash"])
            if len(item["top_hits"])==3:break
    literature=[]
    for doc in documents:
        literature.append({"source_sha256":doc.get("artifact_hash"),
            "leads":[{k:r.get(k) for k in ("name","id","source_id")} for r in doc.get("references",[])],
            "papers":[{k:p.get(k) for k in ("pmid","doi","title")} for p in doc.get("papers",[])]})
    experimental=[{k:p.get(k) for k in ("id","pdb_entry","label","experimental_method","resolution","instance")}
                  for p in poses if p.get("source_type")=="EXPERIMENTAL_COMPLEX"]
    from . import m2_historical_assets, m3_msa_vault
    constructs={p["id"]:p for p in records(c,rid,m2_historical_assets.CONSTRUCT)}
    alignments={a["msa_sha256"]:a for a in records(c,rid,m3_msa_vault.KIND)}
    registered_runs={r["id"]:r for r in records(c,rid,"M2_PREDICTION_RUN")}
    for mol in molecules:
        selection=next((s for s in selections if (s.get("version_id"),s.get("identity_hash"))==
                       (mol.get("version_id"),mol.get("identity_hash"))),None)
        if mol["role"]=="PARENT" and selection:mol["selection_reason"]=selection.get("reason")
        prediction=mol.get("prediction")
        if not prediction:continue
        run=registered_runs.get(prediction["run_id"])
        if not run or run.get("molecule_id")!=mol["id"] or run.get("full_inchikey")!=mol["full_inchikey"]:continue
        construct=constructs.get(run.get("construct_id"))
        prediction.update(sequence_sha256=run.get("sequence_sha256"),protocol=run.get("comparison_protocol"),
                          comparison=(run.get("qualifications") or {}).get("comparison"))
        if construct and construct.get("sequence_sha256")==prediction["sequence_sha256"]:
            positions=[p for p in construct.get("canonical_positions",[]) if p is not None]
            prediction["construct"]={"id":construct["id"],"length":len(construct.get("sequence") or ""),
                                     "mapped_positions":len(set(positions)),"first":min(positions) if positions else None,
                                     "last":max(positions) if positions else None}
        custody=run.get("m3_output_custody") or {}
        if custody.get("job_id"):
            plan=c.execute("""SELECT p.frozen_msa_sha256 FROM m3_cloud_boltz_job j JOIN m3_cloud_boltz_plan p
                              ON p.id=j.plan_id AND p.study_id=j.study_id WHERE j.id=%s AND j.study_id=%s
                              AND j.molecule_id=%s AND p.construct_id=%s AND p.plan_sha256=%s""",
                           (custody["job_id"],rid,mol["id"],run.get("construct_id"),custody.get("approved_plan_sha256"))).fetchone()
            msa=alignments.get(plan["frozen_msa_sha256"]) if plan else None
            if msa and msa.get("construct_sequence_sha256")==prediction["sequence_sha256"]:
                blob=get_blob(msa["msa_sha256"])
                prediction["msa_sha256"]=msa["msa_sha256"]
                if str(msa.get("format","")).lower().strip(".")=="a3m":
                    prediction["msa_rows"]=sum(line.startswith(b">") for line in blob.splitlines())
                originals.add(msa["msa_sha256"])
    return {"schema":SCHEMA,"render_revision":2,"literature":literature,"experimental_references":experimental,"research_id":str(rid),"target":study["target_accession"],"species":study.get("species"),
        "title":study.get("name") or study["target_accession"],"molecules":molecules,"screens":screening,"contacts":rows,
        "capture":capture,"capture_kind":capture_kind,"projection":projection,"queries":query,"fishing":returns,"figure_fishing":selected_fishing,
        "first_round_poses":sorted(focus),
        "nomination":nomination,"original_sha256":sorted(originals)}


def fmt(value):
    if value is None:return "—"
    if isinstance(value,float):return f"{value:.4g}"
    return str(value)


def table(s):
    nom=s["nomination"] or {}
    ids=nom.get("nominated_molecule_ids",[])
    selected=[m for m in s["molecules"] if m["role"] in {"PARENT","REFERENCE"} or m["id"] in ids]
    header=["Molecule","InChIKey","Origin","Vina","DrugCLIP","Predicted IC50-like (nM)","4.0 Å Jaccard","Parent retention (%)",
            "QED","MW","cLogP","Solubility","HIA_Hou","hERG","DILI","CYP3A4_Veith","Priority"]
    values=[]
    for m in selected:
        co=m["contacts"].get("HEAVY_ATOM_DISTANCE",{});props=m["properties"];ad=m["admet"]
        row=[m["name"],m["full_inchikey"],m["edit_origin"] or m["role"],m["vina"],m["drugclip"],(m["prediction"] or {}).get("predicted_ic50_like_nm"),
             co.get("reference_jaccard"),100*co["parent_retention"] if co.get("parent_retention") is not None else None,
             props.get("QED"),props.get("MW"),props.get("cLogP"),
             *[ad.get(k,{}).get("value") for k in ("Solubility_AqSolDB","HIA_Hou","hERG","DILI","CYP3A4_Veith")],
             "Primary" if m["id"]==nom.get("primary_lead_id") else "Nominated" if m["id"] in ids else m["role"]]
        values.append([fmt(v) for v in row])
    return {"columns":header,"rows":values}


def narrative(s,locale):
    en=locale=="en"
    def t(z,e):return e if en else z
    n=len(s["molecules"]);runs=sum((r["prediction"] or {}).get("predicted_ic50_like_nm") is not None for r in s["molecules"])
    nom=s["nomination"] or {};chosen=nom.get("nominated_molecule_ids",[]);fixture=any(r["source_kind"]=="WORKFLOW_FIXTURE" for r in s["fishing"])
    target=s["target"]
    title=t(f"{target} 分子筛选、结构预测与实验候选提名",f"Molecular screening, structural prediction and experimental nomination for {target}")
    abstract=t(f"本研究以 {s['species']} {target} 为靶点。冻结的研究记录包含 {n} 个分子条目、{runs} 份与分子身份匹配的标准结构预测和 {len(chosen)} 个实验候选。",f"This study examines {target} in {s['species']}. The frozen evidence includes {n} molecular entries, {runs} identity-matched standard prediction results and {len(chosen)} experimental nominees.")
    abstract+=" "+t("模型预测结果未经实验验证。","These predictions have not been experimentally validated.")
    absent=t("本快照尚未登记","not yet recorded in this snapshot")
    def v(x):
        if x is None or x=="":return absent
        return f"{x:.7g}" if isinstance(x,float) else str(x)
    by_id={m["id"]:m for m in s["molecules"]}
    parents=[m for m in s["molecules"] if m["role"]=="PARENT"]
    refs={p["id"]:p for p in s.get("experimental_references",[])}
    leads=[m["name"] for m in s["molecules"] if m["role"]=="REFERENCE"]
    papers=[]
    for doc in s.get("literature",[]):
        for lead in doc["leads"]:
            ids=[str(x) for x in (lead.get("name"),lead.get("id") or lead.get("source_id")) if x]
            if ids:leads.append(" ".join(dict.fromkeys(ids)))
        for paper in doc["papers"]:
            terms=[paper.get("title"),"PMID "+str(paper["pmid"]) if paper.get("pmid") else None,
                   "DOI "+str(paper["doi"]) if paper.get("doi") else None]
            if any(terms):papers.append(" · ".join(str(x) for x in terms if x))
    sources=[t("已登记文献先导物","Registered literature leads")+" — "+(", ".join(dict.fromkeys(leads)) or absent)+".",
             t("研究层文献","Study literature")+" — "+(" / ".join(list(dict.fromkeys(papers))[:5]) or absent)+"."]
    if not refs:sources.append(t("实验复合物","Experimental structure")+" — "+absent+".")
    for ref in refs.values():
        sources.append(f"PDB {v(ref.get('pdb_entry'))} ({v(ref.get('experimental_method'))}), "+
                       t("分辨率","resolution")+f" {v(ref.get('resolution'))} Å, "+
                       t("沉积配体","deposited ligand")+f" {v((ref.get('instance') or {}).get('ccd'))}.")
    screening=[]
    for screen in s["screens"][:1]:
        rule=f"Vina < {screen['threshold']}" if screen["threshold"] is not None else t("无 Vina 阈值","no Vina threshold")
        screening.append(t(f"输入 {v(screen.get('filename'))} 共 {screen['row_count']} 行。按 {rule} 筛选后，{screen['hit_count']} 行命中，{screen['unique_count']} 个化学身份符合条件。",
                           f"{v(screen.get('filename'))} contained {screen['row_count']} rows. Applying {rule} yielded {screen['hit_count']} hits and {screen['unique_count']} eligible chemical identities."))
        hits=[f"{h['mol_id']} (Vina {v(h.get('vina'))}, DrugCLIP {v(h.get('drugclip'))})" for h in screen.get("top_hits",[])]
        screening.append(t("按 Vina 从低到高排序的合格分子","Eligible hits ranked by ascending Vina")+" — "+(", ".join(hits) or absent)+".")
    first=[]
    for m in parents:
        p=m.get("prediction") or {}; co=m["contacts"].get("HEAVY_ATOM_DISTANCE") or {}; c=p.get("construct") or {}
        first.append(f"{m['name']} · Predicted IC50-like {v(p.get('predicted_ic50_like_nm'))} nM, P(binder) {v(p.get('binder_probability'))}, Seed {v(p.get('seed'))}.")
        first.append(t("构建体长度","Construct length")+f" {v(c.get('length'))} aa, "+t("标准序列映射","canonical mapping")+
                     f" {v(c.get('mapped_positions'))} ({v(c.get('first'))}–{v(c.get('last'))}), MSA SHA-256 {v(p.get('msa_sha256'))}, "+
                     t("比对行数","alignment rows")+f" {v(p.get('msa_rows'))}.")
        ref=refs.get(co.get("reference_pose_id"),{})
        first.append(t("与实验结构的 4.0 Å 接触 Jaccard","Experimental-reference 4.0 Å contact Jaccard")+
                     f" {v(co.get('reference_jaccard'))} (PDB {v(ref.get('pdb_entry'))}).")
    if not parents:first.append(absent+".")
    first.append(t("模型给出结构和 IC50-like 的预测值。缺失坐标在接触分析中记为未知。",
                   "The model predicts structures and IC50-like values. Missing coordinates remain unknown in contact analysis."))
    returned=s.get("figure_fishing") or {}
    query=next((q for q in s.get("queries",[]) if q.get("id")==returned.get("handoff_id")),{})
    fishing=[t("查询分子","Query molecule")+f" {v(query.get('mol_id'))}, InChIKey {v(query.get('full_inchikey'))}, SDF SHA-256 {v(query.get('sdf_sha256'))}."]
    pockets=sorted((r for r in returned.get("records",[]) if r.get("score") is not None),
                   key=lambda r:(-float(r["score"]),r.get("ordinal",0)))[:3]
    fishing.append(t("按得分排序的前三个口袋","Three highest-scoring returned pockets")+" — "+
                   (", ".join(f"{r['model_pocket_identifier']} ({v(r['score'])})" for r in pockets) or absent)+".")
    fishing.append(f"{v(returned.get('row_count'))} "+t("行返回记录","returned rows")+". TARGET_HYPOTHESES_ONLY"+
                   (" · WORKFLOW_FIXTURE · "+MARK if fixture else "")+".")
    edits=[]
    for parent in parents:
        edits.append(t("选定母体","Selected parent")+f" {parent['name']}. "+t("选择依据","Selection rationale")+
                     f" — {v(parent.get('selection_reason'))}.")
        children=[m for m in s["molecules"] if m.get("parent_id")==parent["id"] and m["role"]=="DERIVATIVE"]
        if not children:edits.append(t("经身份核验的衍生物","Identity-verified derivatives")+" — "+absent+".")
        for m in children:
            name=m["name"]
            edits.append(f"{parent['name']} → {name} ({v(m.get('edit_origin'))}). "+t("登记操作","Registered edit")+f" — {v(m.get('edit_summary'))}.")
            pr=parent.get("prediction") or {}; ch=m.get("prediction") or {}; co=m["contacts"].get("HEAVY_ATOM_DISTANCE") or {}
            edits.append(f"Predicted IC50-like {v(pr.get('predicted_ic50_like_nm'))} → {v(ch.get('predicted_ic50_like_nm'))} nM. "+
                         f"P(binder) {v(pr.get('binder_probability'))} → {v(ch.get('binder_probability'))}.")
            ref=refs.get(co.get("reference_pose_id"),{}); retention=co.get("parent_retention")
            edits.append(f"{name} · PDB {v(ref.get('pdb_entry'))}, 4.0 Å Jaccard {v(co.get('reference_jaccard'))}, "+
                         t("母体接触保留率","parent contact retention")+f" {v(None if retention is None else retention*100)}%.")
            for prop in ("QED","MW","cLogP"):
                pv,cv=parent["properties"].get(prop),m["properties"].get(prop)
                edits.append(f"{prop} {v(pv)} → {v(cv)}"+(f" (Δ {v(cv-pv)})." if isinstance(pv,(float,int)) and isinstance(cv,(float,int)) else "."))
            for endpoint in sorted(nominations.ENDPOINTS):
                a=parent["admet"].get(endpoint,{}); d=m["admet"].get(endpoint,{})
                av,dv=a.get("value"),d.get("value")
                comparable=isinstance(av,(float,int)) and isinstance(dv,(float,int)) and a.get("units")==d.get("units")
                edits.append(f"{endpoint} {v(av)} → {v(dv)} {d.get('units') or ''}"+(f" (Δ {v(dv-av)})." if comparable else "."))
    named=[by_id[i]["name"] for i in chosen if i in by_id]
    selected=t("实验候选","Experimental nominees")+" — "+(", ".join(named) or absent)+". "
    selected+=t("优先验证候选","Primary experimental nominee")+" — "+v(by_id.get(nom.get("primary_lead_id"),{}).get("name"))+". "
    selected+=t("提名依据","Nomination rationale")+" — "+v(nom.get("rationale"))+". SHA-256 "+v(nom.get("nomination_sha256"))+". "
    selected+=t("这些分子仍需实验验证。","These candidates require experimental validation.")
    sections=[
        (t("研究问题与证据来源","Research question and sources")," ".join(sources)),
        (t("虚拟筛选与化学身份","Screening and chemical identity")," ".join(screening) or absent),
        (t("标准结构预测与实验参考","Structural prediction and experimental reference")," ".join(first)),
        (t("靶点反钓与选择性假设","Target fishing and selectivity hypotheses")," ".join(fishing)),
        (t("母体改构、二轮预测与 ADMET","Chemical editing, second-round prediction and ADMET")," ".join(edits) or absent),
        (t("实验提名、局限与复现","Experimental nominations, limitations and reproducibility"),selected)]
    return {"title":title,"abstract":abstract,"sections":[{"title":a,"text":b} for a,b in sections],"table":table(s),
            "boundary":"Predicted IC50-like · TARGET_HYPOTHESES_ONLY · NOMINATED_FOR_EXPERIMENTAL_VALIDATION_ONLY"}

def document_html(article,figures,locale,sid):
    e=html.escape
    out=[f'<!DOCTYPE html><html lang="{locale}"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">',
         '<title>'+e(article["title"])+'</title><style>body{max-width:65rem;margin:3rem auto;padding:0 1.5rem;font:17px/1.6 Georgia,serif;color:#233b43}h1,h2{color:#174d57}img{width:100%;height:auto}figure{margin:2rem 0}figcaption{font-size:.9rem}table{border-collapse:collapse;font:13px/1.4 sans-serif}th,td{text-align:left;border-bottom:1px solid #c5d5d2;padding:.4rem}.table{overflow-x:auto}aside{padding:1rem;background:#edf4f2}</style><main><h1>'+e(article["title"])+'</h1>',
         '<h2>'+('Abstract' if locale=='en' else '摘要')+'</h2><p>'+e(article["abstract"])+'</p><nav><ol>']
    for i,s in enumerate(article["sections"],1):out.append(f'<li><a href="#s{i}">'+e(s["title"])+'</a></li>')
    out.append('</ol></nav>')
    for i,s in enumerate(article["sections"],1):
        out.append(f'<section id="s{i}"><h2>{i}. '+e(s["title"])+'</h2><p>'+e(s["text"])+'</p></section>')
        fig_no={2:0,3:1,4:2,5:3}.get(i)
        if fig_no is not None:
            caption,png=figures[fig_no]
            out.append('<figure><img alt="'+e(caption,quote=True)+'" src="data:image/png;base64,'+base64.b64encode(png).decode()+'"><figcaption>'+e(caption)+'</figcaption></figure>')
    out.append('<h2>Table 1</h2><div class="table"><table><thead><tr>'+''.join('<th>'+e(h)+'</th>' for h in article["table"]["columns"])+'</tr></thead><tbody>')
    for row in article["table"]["rows"]:out.append('<tr>'+''.join('<td>'+e(v)+'</td>' for v in row)+'</tr>')
    out.append('</tbody></table></div><aside>'+e(article["boundary"])+'</aside><footer>Snapshot SHA-256 '+sid+'</footer></main></html>')
    return ''.join(out).encode()


def package(files,sid):
    output=io.BytesIO()
    indexed={**files,"manifest.json":nominations.canonical({"snapshot_sha256":sid,"files":{p:sha(raw) for p,raw in sorted(files.items())}})}
    with ZipFile(output,"w") as z:
        for name,raw in sorted(indexed.items()):
            item=ZipInfo(name,(1980,1,1,0,0,0));item.compress_type=ZIP_DEFLATED;item.external_attr=0o100644<<16
            z.writestr(item,raw)
    return output.getvalue()


def generate(c,rid,body):
    from .manuscript_figures import figure
    from .report_pdf import manuscript_pdf
    doc=snapshot(c,rid,body.nomination_id)
    raw=nominations.canonical(doc);sid=put_blob(raw);key=sha(nominations.canonical([SCHEMA,sid,body.locale]))
    c.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",(str(rid)+"/manuscript/"+key,))
    saved=c.execute("SELECT metadata FROM input_batches WHERE research_id=%s AND kind=%s AND content_sha256=%s",(rid,KIND,key)).fetchone()
    if saved:return saved["metadata"]
    article=narrative(doc,body.locale);assets={"snapshot.json":raw};images=[];figure_list=[]
    for n in range(1,5):
        caption,svg=figure(doc,n,body.locale,sid);png=render_png(svg,timeout=90)
        assets[f"figures/figure-{n}.svg"]=svg;assets[f"figures/figure-{n}.png"]=png
        images.append((caption,png));figure_list.append({"number":n,"caption":caption,"svg_sha256":put_blob(svg),"png_sha256":put_blob(png)})
    article.update(snapshot_sha256=sid,figures=figure_list)
    assets["chapters.json"]=nominations.canonical(article)
    assets["report.html"]=document_html(article,images,body.locale,sid)
    assets["report.pdf"]=manuscript_pdf(article,images,body.locale,sid)
    for h in doc["original_sha256"]:assets["evidence/"+h]=get_blob(h)
    exports={fmt:put_blob(assets["report."+fmt]) for fmt in ("html","pdf")}
    exports["zip"]=put_blob(package(assets,sid))
    return ticket(c,rid,KIND,key,{"research_id":str(rid),"locale":body.locale,"snapshot_sha256":sid,"article":article,"exports":exports})[0]


def artifact(h,name,mime,inline=False):
    return Response(get_blob(h),media_type=mime,headers={"X-Content-SHA256":h,"X-Content-Type-Options":"nosniff",
        "Content-Disposition":("inline" if inline else "attachment")+f'; filename="{name}"',"Cache-Control":"private, no-store"})


def router(db,mutate):
    api=APIRouter(prefix="/api/v1/researches/{rid}/cpu/manuscript-reports")
    @api.get("")
    def index(rid:UUID):
        with db.transaction() as c:
            lookup(c,rid)
            return records(c,rid,KIND)
    @api.post("")
    async def create(rid:UUID,body:ReportRequest,request:Request):
        return await mutate(request,lambda c:generate(c,rid,body))
    @api.get("/{report_id}/figure/{n}.{fmt}")
    def image(rid:UUID,report_id:UUID,n:int,fmt:Literal["svg","png"]):
        if not 1<=n<=4:raise HTTPException(404,"FIGURE_NOT_FOUND")
        with db.transaction() as c:
            row=owned(c,rid,report_id,KIND)
            h=row["article"]["figures"][n-1][fmt+"_sha256"]
            return artifact(h,f"figure-{n}.{fmt}","image/svg+xml" if fmt=="svg" else "image/png",True)
    @api.get("/{report_id}/{fmt}")
    def export(rid:UUID,report_id:UUID,fmt:Literal["pdf","html","zip"]):
        with db.transaction() as c:
            row=owned(c,rid,report_id,KIND)
            mime={"pdf":"application/pdf","html":"text/html","zip":"application/zip"}[fmt]
            return artifact(row["exports"][fmt],f"ASSIGN-{row['locale']}-{row['snapshot_sha256'][:12]}.{fmt}",mime)
    return api
