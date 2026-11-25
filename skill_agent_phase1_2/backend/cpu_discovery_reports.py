"""Study-scoped, content-addressed bilingual reports from one immutable evidence snapshot."""
import hashlib
import html
import io
import json
from uuid import UUID
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from fastapi import APIRouter, HTTPException, Response

from . import research_management
from .cpu_discoveries import latest_evidence, ROLE
from .cpu_references import records
from .cpu_research import ticket
from .cpu_storage import get_blob, put_blob
from .report_pdf import report_pdf
from ..scientific.contracts import digest

KIND = "CPU_DISCOVERY_REPORT"


def snapshot(c,rid):
    from . import cpu_molecule_library, cpu_public_structures, cpu_evidence_report
    study=research_management.lookup(c,rid)
    evidence=latest_evidence(c,rid)
    molecules=cpu_molecule_library.report_evidence(c,rid)
    structures=cpu_public_structures.report_evidence(c,rid)
    snapshots={k:records(c,rid,k) for k in ["CPU_SCREEN","CPU_SELECTION","CPU_AI_EDIT","CPU_EDIT","CPU_ADMET_RESULT",
                                          "CPU_CONTACTS","CPU_CONTACT_COMPARE",ROLE]}
    historical = {v["id"]:cpu_evidence_report.freeze(c,rid,v["id"]) for v in snapshots["CPU_SCREEN"]}
    if not any((evidence, any(molecules.values()), any(structures.values()), any(snapshots.values()))):
        raise HTTPException(409,"RESEARCH_EVIDENCE_REQUIRED")
    return {"schema":"ResearchEvidenceReport.v1","study":{k:str(study.get(k) or "") for k in
             ("id","name","target_accession","objective","species")},"discovery":evidence,
            "molecules":molecules,"structures":structures,"research_records":snapshots,"screening_evidence":historical}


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
          [tr("检索目标","Discovery objective"),source.get("objective","")],
          [tr("已登记文献 / 参考身份","Publications / references"),f"{len(papers)} / {len(refs)}"]]),
        ([tr("核心文献","Key publications"),"PMID / DOI",tr("证据层级","Evidence level")],
         [[p["title"],p.get("pmid") or p.get("doi"),p.get("evidence_level")] for p in papers[:10]]),
        ([tr("参考物","Reference"),"InChIKey",tr("机制","Mechanism"),tr("实验依据","Assay evidence")],
         [[r["name"],r["identity"]["full_inchikey"],r.get("mechanism"),"; ".join(
            f"{a.get('endpoint','')} {a.get('relation','')} {a.get('value','')} {a.get('units','')} ({a.get('assay_id','')})"
            for a in r.get("assays",[])[:3])] for r in refs]),
        ([tr("筛选","Screen"),tr("原始行","Rows"),tr("命中","Hits"),tr("唯一身份","Identities")],
         [[v.get("threshold"),v.get("row_count"),v.get("hit_count"),v.get("unique_count")] for v in rows["CPU_SCREEN"]]),
        ([tr("科研记录","Research records"),tr("数量","Count")],
         [[k,len(v)] for k,v in {**doc["molecules"],**doc["structures"],**rows}.items() if isinstance(v,list)]),
    ]
    comparison_rows = doc["molecules"].get("molecular_comparisons", [])
    names = {m.get("id"):m.get("original_name") for m in doc["molecules"].get("library_identities",[])}
    for reference in refs:
        names[reference["id"]] = reference["name"]
    if comparison_rows:
        tables.append(([tr("分子对","Molecule pair"),"Morgan Tanimoto",tr("骨架一致","Scaffold match")],
                       [[str(names.get(row.get("left_id")) or row.get("left_id")) + " / " +
                         str(names.get(row.get("right_id")) or row.get("right_id")),
                         row.get("similarity"),row.get("scaffold_match")] for row in comparison_rows[:8]]))
    for pair in comparison_rows[:1]:
        tables.append(([tr("分子性质","Descriptor"),tr("左侧","Left"),tr("右侧","Right"),tr("变化","Delta"),tr("单位","Unit")],
                       [[prop.get(k) for k in ("label","left","right","delta","unit")] for prop in pair.get("properties",[])]))
    observed_poses=doc["structures"].get("poses",[])
    if observed_poses:
        tables.append((["PDB",tr("受体链","Receptor chain"),tr("配体实例","Ligand instance"),tr("证据","Evidence")],
                       [[p.get("pdb_entry"),p.get("receptor_chain"),(p.get("instance") or {}).get("ccd"),p.get("scientific_status")] for p in observed_poses]))
    tables.append(([tr("后续操作","Next steps")],[[tr("按原始测定查看参考物；有结构资格时复核受体和配体实例。","Review the experimental assays for each reference and check receptor and ligand identity for eligible structures.")]]))
    for section in (doc["structures"],doc["molecules"]):
        for key, items in section.items():
            if not isinstance(items,list) or not items: continue
            selected=[]
            for item in items[:8]:
                if not isinstance(item,dict):continue
                facts=[(k,item[k]) for k in ("name","mol_id","pdb_id","ligand_id","qualification","similarity","scaffold_match","method","role","filename","status") if isinstance(item.get(k),(str,float,int,bool))]
                if facts:selected.append([key,", ".join(f"{k}={v}" for k,v in facts)])
            if selected:tables.append(([tr("科研项目","Analysis"),tr("结果","Result")],selected))
    limits=source.get("limitations",[])
    if limits:tables.append(([tr("覆盖与限制","Coverage and limitations")],[[str(v)] for v in limits]))
    note=tr("实验药理保留原始测定；结构相似与计算性质不能证明实验活性。","Experimental activities retain their assay context. Structural similarity and computed properties do not establish activity.")
    page=["<!doctype html><html lang='"+lang+"'><meta charset='utf-8'><title>"+html.escape(title)+"</title><main><h1>"+html.escape(title)+"</h1>"]
    for head,body in tables:
        if not body:continue
        page.append("<table><thead><tr>"+"".join("<th>"+html.escape(str(h))+"</th>" for h in head)+"</tr></thead><tbody>")
        for row in body:page.append("<tr>"+"".join("<td>"+html.escape(str(x if x is not None else "—"))+"</td>" for x in row)+"</tr>")
        page.append("</tbody></table>")
    page.append("<p>"+html.escape(note)+"</p><footer>"+sid+"</footer></main></html>")
    return "".join(page).encode(),report_pdf(title,note,[(h,b) for h,b in tables if b],lang,sid)


def freeze(c,rid):
    doc=snapshot(c,rid)
    sid=digest(doc)
    previous=next((r for r in records(c,rid,KIND) if r["snapshot_id"]==sid),None)
    if previous:return previous
    raw=json.dumps(doc,ensure_ascii=False,allow_nan=False,sort_keys=True,indent=2).encode()
    archive_sources={}
    for row in doc["discovery"].get("sources",[]):
        sha=row.get("sha256")
        if sha and sha not in archive_sources:
            archive_sources[sha]=get_blob(sha)
    files={}
    for lang in ("en","zh"):
        page,pdf=render(doc,sid,lang)
        out=io.BytesIO()
        with ZipFile(out,"w") as z:
            for name,data in [("summary.html",page),("summary.pdf",pdf),("evidence.json",raw),
                              *((f"sources/{sha}",b) for sha,b in archive_sources.items())]:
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
