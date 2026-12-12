"""Study-scoped, content-addressed bilingual reports from one immutable evidence snapshot."""
import base64
import hashlib
import time
import html
import io
import json
import re
from uuid import UUID
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from fastapi import APIRouter, HTTPException, Response

from . import cpu_reference_library, research_management
from .cpu_discoveries import ROLE
from .cpu_references import records
from .cpu_research import ticket
from .cpu_storage import get_blob, put_blob
from .report_pdf import report_pdf
from ..scientific.contracts import digest

KIND = "CPU_DISCOVERY_REPORT"
PRESENTATION_VERSION = "RESEARCH_SUMMARY_PRESENTATION_V3"


def snapshot(c,rid,objective=None,snapshot_id=None):
    from . import cpu_molecule_library, cpu_public_structures, cpu_evidence_report
    study=research_management.lookup(c,rid)
    view=cpu_reference_library.library_view(c,rid,scope="snapshot" if snapshot_id else "current",
                                           objective=objective,snapshot_id=snapshot_id)
    if view["objective_version"] is None and view["objectives"] and not snapshot_id:
        raise HTTPException(409,"REFERENCE_OBJECTIVE_SELECTION_REQUIRED")
    if snapshot_id and objective and view["objective_version"]!=objective:
        raise HTTPException(409,"REPORT_REFERENCE_OBJECTIVE_MISMATCH")
    docs=[d for d in cpu_reference_library.source_documents(c,rid) if d["artifact_hash"] in view["source_hashes"]]
    evidence=next((d for d in docs if d["job_id"]==view["latest_job"]),{})
    # Archive the exact source receipts for the selected view, including earlier positive evidence.
    sources=cpu_reference_library.distinct_values(s for d in docs for s in d.get("sources",[]))
    if evidence or view["references"]:
        evidence={**evidence,"sources":sources,"references":view["references"],"pending_references":view["pending_references"],
                  "conflicting_evidence":view["conflicting_evidence"]}
    molecules=cpu_molecule_library.report_evidence(c,rid)
    structures=cpu_public_structures.report_evidence(c,rid)
    snapshots={k:records(c,rid,k) for k in ["CPU_SCREEN","CPU_SELECTION","CPU_AI_EDIT","CPU_EDIT","CPU_ADMET_RESULT",
                                          "CPU_CONTACTS","CPU_CONTACT_COMPARE",ROLE]}
    historical = {v["id"]:cpu_evidence_report.freeze(c,rid,v["id"]) for v in snapshots["CPU_SCREEN"]}
    if not any((evidence, any(molecules.values()), any(structures.values()), any(snapshots.values()))):
        raise HTTPException(409,"RESEARCH_EVIDENCE_REQUIRED")
    return {"schema":"ResearchEvidenceReport.v3","reference_library":{k:v for k,v in view.items() if k not in {"default_objective_version","default_intent","objectives","snapshots"}},"summary_presentation":PRESENTATION_VERSION,"study":{k:str(study.get(k) or "") for k in
             ("id","name","target_accession","objective","species")},"discovery":evidence,
            "molecules":molecules,"structures":structures,"research_records":snapshots,"screening_evidence":historical}


def capture_figures(c,rid,doc,pair_id,batch_id,reverse):
    from . import cpu_molecule_library as library
    from . import comparison_graphics as graphics
    from .cpu_research import owned
    pairs=doc["molecules"]["molecular_comparisons"]
    matrices=doc["molecules"]["comparison_batches"]
    pair=(library.unpack(owned(c,rid,pair_id,library.PAIR)) if pair_id else
          next((p for p in pairs if graphics.state(p)=="COMPUTED"),None))
    matrix=(library.unpack(owned(c,rid,batch_id,library.MATRIX)) if batch_id else
            (matrices[0] if matrices and not pair_id else None))
    if pair_id and batch_id:
        same=any(r["id"]==str(pair_id) and
                 (r["left_id"],r["right_id"])==((pair["right_id"],pair["left_id"]) if reverse else
                                               (pair["left_id"],pair["right_id"])) for r in matrix["rows"])
        if not same: raise HTTPException(409,"REPORT_PAIR_NOT_IN_SELECTED_MATRIX")
    if pair_id and graphics.state(pair)!="COMPUTED":
        raise HTTPException(409,"COMPARISON_NOT_COMPUTED")
    frozen=[]
    for rec,views,is_matrix in [(pair,("structures","properties"),False),(matrix,("heatmap",),True)]:
        if not rec:continue
        spec,subjects=library.figure_inputs(c,rid,rec,is_matrix,reverse and not is_matrix)
        for view in views:
            started=time.monotonic()
            svg=library.comparison_svg(spec,subjects,view)
            remaining=30-(time.monotonic()-started)
            if remaining<=0: raise HTTPException(409,"FIGURE_RENDER_TIMEOUT")
            png=graphics.render_png(svg,remaining)
            frozen.append({"view":view,"spec":spec,"svg_sha256":put_blob(svg),"png_sha256":put_blob(png)})
    return frozen


def assay_text(a,lang):
    raw=" ".join(str(x) for x in [a.get("raw_endpoint"),a.get("raw_relation"),a.get("raw_value"),a.get("raw_units")] if x is not None)
    standard=" ".join(str(x) for x in [a.get("endpoint"),a.get("relation"),a.get("value"),a.get("units")] if x is not None)
    publication=a.get("primary_publication") or {}
    source=" · ".join(str(x) for x in (a.get("assay_id"),a.get("document_id"),
                            "PMID "+str(publication["pmid"]) if publication.get("pmid") else None) if x)
    measure=(raw+" → "+standard) if raw and raw!=standard else standard
    return measure+" · "+source+(" · "+a["system"] if a.get("system") else "")


def summary_limits(notes,lang):
    """Summarize coverage in the reader's language. The archive retains each source note."""
    zh=lang=="zh"
    stereo=set()
    limited=set()
    other=[]
    sources={"europepmc":"Europe PMC","pubmed":"PubMed","ncbi":"NCBI","chembl":"ChEMBL",
             "uniprot":"UniProt","iuphar":"IUPHAR","rcsb":"RCSB","pubchem":"PubChem","pdbe":"PDBe"}
    for note in dict.fromkeys(str(n) for n in notes):
        match=re.fullmatch(r"([^:]+): chemical identity QC \(UNDEFINED_STEREO\)",note)
        if match:
            stereo.add(match[1])
            continue
        source,_,reason=note.partition(": ")
        if reason=="REQUEST_BUDGET_EXHAUSTED" and source.lower() in sources:
            limited.add(sources[source.lower()])
        else:
            other.append(note)
    out=[]
    if stereo:
        n=len(stereo)
        out.append(f"{n} 个公开化合物记录缺少完整立体身份。" if zh else
                   f"{n} public compound records have unresolved stereochemistry.")
    if limited:
        names=", ".join(sorted(limited))
        out.append(f"{names} 已达到本次任务的请求额度，检索覆盖有限。" if zh else
                   f"{names} reached the request allowance for this task, limiting search coverage.")
    if other:
        out.append(f"证据档案另列 {len(other)} 项来源或资格限制。" if zh else
                   f"The evidence archive lists {len(other)} additional source or qualification limitations.")
    return out


def report_term(term,lang):
    labels={"ANTAGONIST_INVERSE_AGONIST":("拮抗与反向激动","Antagonism and inverse agonism"),
            "ENZYME_INHIBITION_SELECTIVITY":("酶抑制与选择性","Enzyme inhibition and selectivity"),
            "ANTAGONIST":("拮抗剂","Antagonist"),"INVERSE_AGONIST":("反向激动剂","Inverse agonist"),
            "AGONIST":("激动剂","Agonist"),"PARTIAL_AGONIST":("部分激动剂","Partial agonist"),
            "ENZYME_INHIBITION":("酶抑制","Enzyme inhibition"),"GENERAL":("一般药理","General pharmacology"),
            "OBSERVED_COORDINATES":("已观测坐标","Observed coordinates"),
            "MECHANISM_UNRESOLVED":("机制待核验","Mechanism unresolved"),
            "ABSTRACT":("摘要","Abstract"),"METADATA":("题录","Bibliographic record"),"FULL_TEXT":("全文","Full text")}
    return labels[term][0 if lang=="zh" else 1] if term in labels else term


def render(doc, sid, lang):
    def tr(zh,en): return zh if lang=="zh" else en
    study=doc["study"]
    source=doc["discovery"]
    papers=source.get("papers",[])
    refs=source.get("references",[])
    rows=doc["research_records"]
    title=study["name"]+" — "+tr("科研摘要","Scientific summary")
    tables=[
        ([tr("研究","Study"),tr("证据","Evidence")],[[tr("靶点","Target"),study["target_accession"]],
          [tr("物种","Species"),study["species"]],[tr("研究目标","Objective"),study["objective"]],
          [tr("检索目标","Discovery objective"),report_term(source.get("objective",""),lang)],
          [tr("已登记文献 / 参考身份","Publications / references"),f"{len(papers)} / {len(refs)}"]]),
        ([tr("核心文献","Key publications"),"PMID / DOI",tr("证据层级","Evidence level")],
         [[p["title"],p.get("pmid") or p.get("doi"),report_term(p.get("evidence_level"),lang)] for p in papers[:10]]),
        ([tr("参考物","Reference"),"InChIKey",tr("机制","Mechanism"),tr("实验依据","Assay evidence")],
         [[r["name"],r["identity"]["full_inchikey"],report_term(r.get("mechanism"),lang),"; ".join(
            assay_text(a,lang)
            for a in r.get("assays",[])[:3])] for r in refs]),
        ([tr("筛选","Screen"),tr("原始行","Rows"),tr("命中","Hits"),tr("唯一身份","Identities")],
         [[v.get("threshold"),v.get("row_count"),v.get("hit_count"),v.get("unique_count")] for v in rows["CPU_SCREEN"]]),
        ([tr("科研记录","Research records"),tr("数量","Count")],
         [[label,len(items)] for label,items in [
             (tr("分子比较","Molecular comparisons"),doc["molecules"].get("molecular_comparisons",[])),
             (tr("批量矩阵","Comparison matrices"),doc["molecules"].get("comparison_batches",[])),
             (tr("恢复身份","Recovered identities"),doc["molecules"].get("identity_recoveries",[])),
             (tr("已导入构象","Imported poses"),doc["structures"].get("poses",[])),
             (tr("已有 ADMET 结果","Existing ADMET predictions"),rows.get("CPU_ADMET_RESULT",[]))] if items]),
    ]
    figures=doc.get("figures",[])
    pair=next((v["spec"] for v in figures if v["spec"]["kind"]=="pair"),None)
    if pair:
        names=[pair["subjects"][pair[k][0]]["name"] for k in ("left","right")]
        tables.append(([tr("方法","Method"),"Morgan Tanimoto",tr("左侧","Left"),tr("右侧","Right")],
                       [[pair["method"],pair["cells"][0]["similarity"],*names]]))
        tables.append(([tr("分子性质","Descriptor"),*names,tr("右减左","Right − left"),tr("单位","Unit")],
                      [[r.get(k) for k in ("label","left","right","delta","unit")] for r in pair["properties"]]))
    observed_poses=doc["structures"].get("poses",[])
    if observed_poses:
        tables.append((["PDB",tr("受体链","Receptor chain"),tr("配体实例","Ligand instance"),tr("证据","Evidence")],
                       [[p.get("pdb_entry"),p.get("receptor_chain"),
                         " ".join(str(x) for x in (ins.get("ccd"),ins.get("auth_chain"),ins.get("auth_seq_id"),ins.get("insertion_code")) if x is not None and str(x).strip()),
                         report_term(p.get("scientific_status"),lang)] for p in observed_poses for ins in [p.get("instance") or {}]]))
    tables.append(([tr("后续操作","Next steps")],[[tr("按原始测定查看参考物；有结构资格时复核受体和配体实例。","Review the experimental assays for each reference and check receptor and ligand identity for eligible structures.")]]))
    pending=source.get("pending_references") or source.get("provisional_evidence") or []
    if isinstance(pending,list) and pending:
        tables.append(([tr("待核验药理记录","Pharmacology records pending qualification")],[[len(pending)]]))
    limits=summary_limits(source.get("limitations",[]),lang)
    if limits:tables.append(([tr("覆盖与限制","Coverage and limitations")],[[str(v)] for v in limits]))
    note=tr("实验药理保留原始测定；结构相似与计算性质不能证明实验活性。","Experimental activities retain their assay context. Structural similarity and computed properties do not establish activity.")
    style="body{font:16px/1.5 Arial,'Microsoft YaHei',sans-serif;color:#17383d;margin:2rem auto;max-width:64rem;padding:0 1rem}table{border-collapse:collapse;width:100%;margin:1.5rem 0}th,td{text-align:left;vertical-align:top;border-bottom:1px solid #d7dfdf;padding:.45rem;overflow-wrap:anywhere}th{background:#e5f0ee}figure{margin:1.5rem 0;break-inside:avoid}figure img{width:100%;height:auto}footer{font:12px monospace;overflow-wrap:anywhere}"
    page=["<!doctype html><html lang='"+lang+"'><meta charset='utf-8'><title>"+html.escape(title)+"</title><style>"+style+"</style><main><h1>"+html.escape(title)+"</h1>"]
    for head,body in tables:
        if not body:continue
        page.append("<table><thead><tr>"+"".join("<th>"+html.escape(str(h))+"</th>" for h in head)+"</tr></thead><tbody>")
        for row in body:page.append("<tr>"+"".join("<td>"+html.escape(str(x if x is not None else "—"))+"</td>" for x in row)+"</tr>")
        page.append("</tbody></table>")
    pdf_figures=[]
    captions={"structures":tr("分子结构","Molecular structures"),"properties":tr("理化性质","Physicochemical properties"),
              "heatmap":tr("分子相似性矩阵","Molecular similarity matrix")}
    for fig in figures:
        caption=captions[fig["view"]]
        raw=get_blob(fig["svg_sha256"])
        page.append('<figure><figcaption>'+html.escape(caption)+'</figcaption><img alt="'+html.escape(caption)+
                    '" src="data:image/svg+xml;base64,'+base64.b64encode(raw).decode()+'"></figure>')
        pdf_figures.append((caption,get_blob(fig["png_sha256"])))
    page.append("<p>"+html.escape(note)+"</p><footer>"+sid+"</footer></main></html>")
    return "".join(page).encode(),report_pdf(title,note,[(h,b) for h,b in tables if b],lang,sid,pdf_figures)


def freeze(c,rid,pair_id=None,batch_id=None,reverse=False,objective=None,snapshot_id=None):
    doc=snapshot(c,rid,objective,snapshot_id)
    doc["figures"]=capture_figures(c,rid,doc,pair_id,batch_id,reverse)
    sid=digest(doc)
    previous=next((r for r in records(c,rid,KIND) if r["snapshot_id"]==sid),None)
    if previous:return previous
    raw=json.dumps(doc,ensure_ascii=False,allow_nan=False,sort_keys=True,indent=2).encode()
    archive_sources={}
    for row in doc["discovery"].get("sources",[]):
        sha=row.get("sha256")
        if sha and sha not in archive_sources:
            archive_sources[sha]=get_blob(sha)
    for sha in doc["reference_library"]["source_hashes"]:
        if sha not in archive_sources:
            archive_sources[sha]=get_blob(sha)
    files={}
    for lang in ("en","zh"):
        page,pdf=render(doc,sid,lang)
        out=io.BytesIO()
        with ZipFile(out,"w") as z:
            for name,data in [("summary.html",page),("summary.pdf",pdf),("evidence.json",raw),
                              *((f"sources/{sha}",b) for sha,b in archive_sources.items()),
                              *((f"figures/{f['view']}.{ext}",get_blob(f[ext+"_sha256"])) for f in doc["figures"] for ext in ("svg","png"))]:
                info=ZipInfo(name,date_time=(2000,1,1,0,0,0))
                info.compress_type=ZIP_DEFLATED
                z.writestr(info,data)
        files[lang]={"summary.pdf":put_blob(pdf),"summary.html":put_blob(page),"archive.zip":put_blob(out.getvalue())}
    return ticket(c,rid,KIND,sid,{"snapshot_id":sid,"source_hash":put_blob(raw),"files":files,
                                  "created_from":doc["discovery"].get("artifact_hash")})[0]


def router(db):
    api=APIRouter(prefix="/api/v1/researches/{rid}/cpu")
    @api.get("/evidence/reports")
    def reports(rid:UUID):
        with db.transaction() as c:
            research_management.lookup(c,rid)
            return {"items":records(c,rid,KIND)}
    @api.get("/evidence/reports/{sid}/{lang}/{file}")
    def download(rid:UUID,sid:str,lang:str,file:str):
        types={"summary.pdf":"application/pdf","summary.html":"text/html","archive.zip":"application/zip"}
        if lang not in {"en","zh"} or file not in types:raise HTTPException(404,"UNKNOWN_REPORT_FORMAT")
        with db.transaction() as c:
            research_management.lookup(c,rid)
            report=next((r for r in records(c,rid,KIND) if r["snapshot_id"]==sid),None)
            if not report:raise HTTPException(404,"REPORT_NOT_IN_RESEARCH")
            sha=report["files"][lang][file]
            return Response(get_blob(sha),media_type=types[file],headers={"Content-Disposition":f'attachment; filename="assign-{sid[:12]}-{lang}-{file}"',"X-Content-SHA256":sha})
    return api
