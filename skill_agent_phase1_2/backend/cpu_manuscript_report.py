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
    for document in source_documents(c,rid):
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
    return {"schema":SCHEMA,"research_id":str(rid),"target":study["target_accession"],"species":study.get("species"),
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
    sections=[
      (t("研究问题与证据来源","Research question and sources"),t("结合初筛分子、已登记的文献先导物和来源可核查的结构，以排序后续实验。文献参考物与实际沉积配体分别登记。","Screened molecules, registered literature leads and deposited structures inform prioritization. Literature controls and deposited ligands are recorded separately.")),
      (t("虚拟筛选与化学身份","Screening and chemical identity"),t(f"研究保存了 {len(s['screens'])} 个筛选版本。按版本保留输入、严格 Vina 阈值、立体化学状态和原件哈希。图 1 展示最近版本的输入与分布。",f"{len(s['screens'])} screening versions retain the input digest, strict Vina threshold and stereochemical QC. Figure 1 summarizes the latest version.")),
      (t("标准结构预测与实验参考","Structural prediction and experimental reference"),t("Boltz-2 结果按化学身份、运行及样本登记。Predicted IC50-like 是模型推断量。Jaccard 仅比较共同可观测位置；缺失坐标按未知处理。","Boltz-2 results are registered by chemical identity, run and sample. Predicted IC50-like is model-derived. Jaccard uses jointly observable positions. Missing coordinates remain unknown.")),
      (t("靶点反钓与选择性假设","Target fishing and selectivity hypotheses"),t(f"研究中登记了 {len(s['queries'])} 次查询交接和 {len(s['fishing'])} 份返回。口袋命中及 UniProt 提示用作待验证的靶点假设。",f"The study records {len(s['queries'])} query handoffs and {len(s['fishing'])} returns. Pocket matches and UniProt hints provide target hypotheses for follow-up.")+(" WORKFLOW_FIXTURE · "+MARK if fixture else " TARGET_HYPOTHESES_ONLY")),
      (t("母体改构、二轮预测与 ADMET","Chemical editing, second-round prediction and ADMET"),t("逐分子对照可读谱系、模型预测和 ADMET-AI 端点。母体接触保留率按共同可观测范围中的母体接触数归一化。","Readable lineage links each derivative to its prediction and ADMET-AI endpoints. Parent retention uses the number of parental contacts within jointly observable coverage.")),
      (t("实验提名、局限与复现","Experimental nominations, limitations and reproducibility"),(nom.get("rationale") or t("本快照尚无保存的实验提名。","No experimental nomination is registered in this snapshot."))+" "+t("实验优先级供后续验证。原件和导出哈希保存在证据包中。","Nominations prioritize experimental validation. Source and export digests are recorded in the evidence archive."))]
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
