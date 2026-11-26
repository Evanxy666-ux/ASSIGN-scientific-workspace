"""Freeze per-study report data and independently address every localized artifact."""
import csv
import hashlib
import html
import io
import json
from uuid import UUID
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from fastapi import APIRouter, HTTPException, Request, Response

from ..scientific.contracts import canonical_json, digest
from .cpu_research import Report, owned, ticket, workspace
from .cpu_storage import get_blob, put_blob
from .db import json_value, serializable
from .research_management import lookup
from .report_pdf import report_pdf


def csv_cell(value):
    if value is None:
        return ""
    if isinstance(value,str) and (value.startswith(("\t","\r","\n")) or value.lstrip().startswith(("=", "+","-","@"))):
        return "'" + value
    return value


def report_summary(snapshot):
    """Display only evidence captured in the immutable report payload."""
    if not snapshot:
        return None
    screening = snapshot["screening"]
    admet = snapshot.get("admet_results", [])
    returns = [r for handoff in snapshot.get("target_fishing", []) for r in handoff["returns"]]
    records = [*admet, *returns, *snapshot.get("contacts", []), *snapshot.get("derivatives", [])]
    ai_edits=snapshot.get("ai_derivatives",[])
    if snapshot.get("demo"):
        records.append(snapshot["demo"])
    sources = {item["provenance"] for item in records if item.get("provenance")}
    sources.update(x[k] for x in ai_edits for k in ("proposal_provenance","provenance"))
    sources.update(c["provenance"] for c in screening["candidates"] if c.get("provenance"))
    evidence = snapshot.get("scientific_evidence") or {}
    sources_section = evidence.get("references", {})
    poses = evidence.get("structures", {}).get("poses", [])
    sources.update(p["source"] for p in sources_section.get("papers", []) if p.get("source"))
    if sources_section.get("references"):
        sources.add("ChEMBL")
    sources.update(p["provenance"] for p in poses if p.get("provenance"))
    if any(p.get("source_type") == "EXPERIMENTAL_COMPLEX" for p in poses):
        sources.add("RCSB PDB")
    return {
        "papers":len(sources_section.get("papers", [])), "references":len(sources_section.get("references", [])),
        "poses":len(poses), "integrated":bool(evidence),
        "study_name": snapshot["study"]["name"], "source_filename": snapshot["source"]["filename"],
        "threshold": screening["threshold"], "row_count": screening["row_count"],
        "qualified": screening["unique_count"], "parents": len(snapshot.get("selections", [])),
        "derivatives": len({x["child_identity_hash"] for x in [*snapshot.get("derivatives", []),*ai_edits]}), "admet": len(admet),
        "structures": len(snapshot.get("contacts", [])), "fishing_returns": len(returns),
        "provenance": sorted(sources)
    }


def render(snapshot,sid,lang):
    en=lang=="en"
    def tr(zh,eng): return eng if en else zh
    study=snapshot["study"]
    v=snapshot["screening"]
    header=[tr("字段","Field"),tr("值","Value")]
    facts=[
        [tr("研究","Study"),study["name"]],[tr("研究编号","Research ID"),study["id"]],
        [tr("靶点","Target"),study["target_accession"]],[tr("来源","Source"),snapshot["source"]["filename"]],
        ["SHA-256",v["input_hash"]],[tr("阈值（严格小于）","Threshold (strictly below)"),v["threshold"]],
        [tr("原始记录","Source rows"),v["row_count"]],[tr("命中行","Matching rows"),v["hit_count"]],
        [tr("合格身份","Qualified identities"),v["unique_count"]],[tr("异常行","Invalid rows"),v["error_count"]]]
    fields=[tr("分子编号","Molecule ID"),tr("分子式","Formula"),"MW (Da)","cLogP","InChIKey",tr("来源","Origin")]
    candidates=[[c["mol_id"],c["descriptors"].get("Formula"),c["descriptors"].get("MW"),
                 c["descriptors"].get("cLogP"),c["identity"]["full_inchikey"],c["provenance"]] for c in v["candidates"]]
    selections=[[s["identity_hash"],s["reason"]] for s in snapshot["selections"]]
    evidence=[[tr("真实描述符","Computed descriptors"),"REAL_COMPUTED",f"RDKit {v['rdkit_version']}"],
              [tr("新亲和力预测","New affinity prediction"),"NOT_AVAILABLE",""]]
    demo=snapshot.get("demo")
    if demo:
        evidence.append([tr("独立合成示例","Separate synthetic example"),"SIMULATED",
                         f"{demo['predicted_ic50_like_nm']} nM; P={demo['binder_probability']}"])
    for result in snapshot["derivatives"]:
        evidence.append([tr("衍生物","Derivative"),result["provenance"],result["child_identity_hash"]])
    for item in snapshot.get("ai_derivatives",[]):
        evidence.append([tr("AI 改构提案","AI edit proposal"),item["proposal_provenance"],
                         f"{item['requested_model']} · {item['response_model']} · {item['proposal_id']}"])
        evidence.append([tr("本地 RDKit 重构","Local RDKit reconstruction"),item["provenance"],
                         f"{item['child_identity_hash']} · {item['registration_status']} · {item['goal_status']}"])
    for item in snapshot.get("admet_results",[]):
        for endpoint in item["endpoints"]:
            raw = endpoint.get("value")
            if endpoint["status"] != "SOURCE_RANGE_VALID":
                value = "NOT_AVAILABLE" if raw is None else tr("原始异常值 ","Flagged raw value ") + str(raw)
            else:
                value = str(raw)+" "+endpoint["units"]
            evidence.append([item["mol_id"]+" · "+endpoint["endpoint_id"],item["provenance"],
                             " · ".join([value,endpoint["status"],item["model"]+" "+item["model_version"],
                                         item["applicability"],item["source_sha256"]])])
    for result in snapshot["contacts"]:
        evidence.append([tr("研究级 PLIP · 上传构象","Study-level PLIP · uploaded pose"),result["provenance"],result.get("xml_sha256","")])
    tables=[(header,facts),(fields,candidates),([tr("所选身份","Selected identity"),tr("理由","Reason")],selections),
            ([tr("证据","Evidence"),tr("来源","Origin"),tr("说明","Details")],evidence)]
    for result in snapshot["contacts"]:
        contact_rows = [[row["canonical_position"],row["aa"],row["interaction_type"]] for row in result["contacts"]]
        tables.append((["PLIP · "+result["xml_sha256"][:12],tr("残基","Residue"),tr("相互作用","Interaction")],contact_rows))
    for item in snapshot.get("contact_comparisons", []):
        value = item["jaccard"]
        tables.append(([tr("共有残基","Shared positions"),tr("并集","Union"),"Jaccard"],
                       [[str(item["shared"]),str(item["union"]),value if value is not None else "NOT_AVAILABLE"]]))
    for handoff in snapshot.get("target_fishing", []):
        facts.append([tr("交接分子与查询 SDF", "Handoff molecule and query SDF"),
                      handoff["mol_id"] + " · " + handoff["sdf_sha256"]])
        for returned in handoff["returns"]:
            evidence.append([tr("靶标反查回传", "Target fishing return"), returned["provenance"],
                             returned["binding_status"] + " · " + returned["source_sha256"]])
            rows = [[row.get("source_rank"), row["source_ordinal"], row["model_pocket_identifier"], row.get("score"),
                     row.get("target_accession_hint"), row.get("accession_status")]
                    for row in returned["records"]]
            tables.append(([tr("来源排名", "Source rank"), tr("原始顺序", "Source order"), tr("口袋标识", "Pocket identifier"),
                            tr("原始分数", "Source score"), tr("候选蛋白", "Target hint"),
                            tr("身份核验状态", "Identity status")], rows))
    if snapshot.get("target_fishing"):
        evidence.append([tr("靶标反查", "Target fishing"), tr("解释范围", "Interpretation"),
                         tr("回传条目仅作为候选靶点假设。", "Returned entries are target hypotheses.")])
    from .cpu_derivative_reports import append_tables
    append_tables(tables,facts,snapshot,tr)
    if snapshot.get("scientific_evidence"):
        from .cpu_evidence_report import append_tables as append_study_evidence
        append_study_evidence(tables, snapshot, tr)
    title=tr("研究报告","Study report")+" · "+study["name"]
    note=tr("本地描述符和结构接触为计算结果。合成示例单独标记。","Local descriptors and structural contacts are computed results. Synthetic examples are labeled separately.")
    parts=[f'<!DOCTYPE html><html lang="{lang}"><meta charset="utf-8"><title>{html.escape(title)}</title><h1>{html.escape(title)}</h1><p>{note}</p>']
    text=io.StringIO(newline="")
    writer=csv.writer(text)
    for keys,rows in tables:
        parts.append("<table>")
        for row in [keys,*rows]:
            parts.append("<tr>"+"".join("<td>"+html.escape("" if x is None else str(x))+"</td>" for x in row)+"</tr>")
            writer.writerow([csv_cell(x) for x in row])
        parts.append("</table>")
        writer.writerow([])
    parts.append("<p>SHA-256: "+sid+"</p></html>")
    writer.writerow(["snapshot_sha256",sid])
    files={"report.html":"".join(parts).encode(),"report.csv":text.getvalue().encode("utf-8-sig"),
           "report.pdf":report_pdf(title,note,tables,lang,sid),"snapshot.json":canonical_json(snapshot).encode()}
    files["manifest.json"]=canonical_json({"snapshot_id":sid,"language":lang,"files":{k:hashlib.sha256(x).hexdigest() for k,x in files.items()}}).encode()
    buff=io.BytesIO()
    with ZipFile(buff,"w") as z:
        for k,x in sorted(files.items()):
            z.writestr(ZipInfo(k),x,compress_type=ZIP_DEFLATED)
    files["report.zip"]=buff.getvalue()
    return files


def freeze(conn,rid,body,proposal_id=None):
    # All report and workflow writers take this research lock before registering their facts.
    study=lookup(conn,rid)
    version=owned(conn,rid,body.version_id,"CPU_SCREEN")
    source=owned(conn,rid,version["source_id"],"CPU_SOURCE")
    get_blob(source["sha256"])
    state=workspace(conn,rid)
    from .cpu_fishing import summary as fishing_summary
    fishing = fishing_summary(conn, rid, version_id=version["id"], verify_artifacts=True)
    snap=serializable({"schema":"UnifiedStudyReport.v3","target_fishing":fishing,"study":{k:study[k] for k in ("id","name","target_accession")},
                       "screening":version,"source":source,
                       "selections":[s for s in state["selections"] if s["version_id"]==version["id"]],
                       "derivatives":[s for s in state["derivatives"] if s["version_id"]==version["id"]],
                       "contacts":state["contacts"],"contact_comparisons":state["contact_comparisons"],
                       "admet_results":[x for x in state["admet_results"] if x["version_id"]==version["id"]],
                       "demo":state["demo"]})
    ai_edits=[s for s in state["ai_derivatives"] if s["version_id"]==version["id"]]
    if proposal_id is not None:
        ai_edits = [edit for edit in ai_edits if edit["proposal_id"] == proposal_id]
        if len(ai_edits) != 1:
            raise HTTPException(404,"REGISTERED_PROPOSAL_NOT_IN_SCREEN")
        ids = {ai_edits[0]["parent_identity_hash"], ai_edits[0]["child_identity_hash"]}
        snap["admet_results"] = [x for x in snap["admet_results"] if x["identity_hash"] in ids]
    if ai_edits:
        from .cpu_derivative_reports import freeze_evidence, history
        snap.update(schema="UnifiedStudyReport.v5",ai_derivatives=ai_edits,
                    proposal_analyses=freeze_evidence(conn,rid,ai_edits),
                    generation_history=history(conn,rid,version["id"],ai_edits[0]["generation_id"] if proposal_id else None))
        if proposal_id:
            snap["proposal_id"] = proposal_id
    if proposal_id is None:
        from .cpu_evidence_report import freeze as freeze_study_evidence
        evidence = freeze_study_evidence(conn, rid, version["id"])
        if evidence:
            snap.update(schema="UnifiedStudyReport.v6", scientific_evidence=evidence)
    sid=digest(snap)
    old=conn.execute("SELECT metadata FROM input_batches WHERE research_id=%s AND kind='CPU_REPORT' AND content_sha256=%s",(rid,sid)).fetchone()
    if old:
        for files in old["metadata"]["files"].values():
            for h in files.values(): get_blob(h)
        return old["metadata"]
    refs={}
    for lang in ("zh","en"):
        refs[lang]={name:put_blob(data) for name,data in render(snap,sid,lang).items()}
    conn.execute("INSERT INTO study_stage_reports(research_id,snapshot_id,payload) VALUES(%s,%s,%s) ON CONFLICT DO NOTHING",(rid,sid,json_value(snap)))
    return ticket(conn,rid,"CPU_REPORT",sid,{"snapshot_id":sid,"version_id":version["id"],"files":refs,**({"proposal_id":proposal_id} if proposal_id else {})})[0]


from typing import Literal
from .models import StrictModel

class ResearchReport(StrictModel):
    scope: Literal["RESEARCH"]
    figure_pair_id: UUID | None = None
    figure_batch_id: UUID | None = None
    figure_reversed: bool = False
    reference_objective_version: str | None = None
    reference_snapshot_id: UUID | None = None

def router(db,mutate):
    api=APIRouter(prefix="/api/v1/researches/{rid}/cpu")
    @api.post("/reports")
    async def save(rid:UUID,body:Report | ResearchReport,request:Request):
        if isinstance(body, ResearchReport):
            from .cpu_discovery_reports import freeze as freeze_study
            return await mutate(request,lambda conn:freeze_study(conn,rid,body.figure_pair_id,body.figure_batch_id,body.figure_reversed,
                                                              body.reference_objective_version,body.reference_snapshot_id))
        return await mutate(request,lambda conn:freeze(conn,rid,body))

    @api.get("/reports/{sid}/{lang}/{fmt}")
    def download(rid:UUID,sid:str,lang:str,fmt:str):
        types={"pdf":"application/pdf","html":"text/html","csv":"text/csv","zip":"application/zip"}
        if lang not in ("zh","en") or fmt not in types:
            raise HTTPException(404,"REPORT_FORMAT_UNKNOWN")
        with db.transaction() as conn:
            item=conn.execute("""SELECT b.metadata,s.payload FROM input_batches b JOIN study_stage_reports s
              ON s.research_id=b.research_id AND s.snapshot_id=b.content_sha256
              WHERE b.kind='CPU_REPORT' AND b.content_sha256=%s AND b.research_id=%s""",(sid,rid)).fetchone()
        if not item:
            raise HTTPException(404,"REPORT_NOT_IN_RESEARCH")
        if digest(item["payload"])!=sid:
            raise HTTPException(409,"REPORT_SNAPSHOT_HASH_DRIFT")
        h=item["metadata"]["files"][lang]["report."+fmt]
        return Response(get_blob(h),media_type=types[fmt],headers={"Content-Disposition":f'attachment; filename="study-{sid[:12]}-{lang}.{fmt}"',"X-Content-SHA256":h})
    from .cpu_derivative_reports import mount
    mount(api,db,mutate,freeze)
    return api
