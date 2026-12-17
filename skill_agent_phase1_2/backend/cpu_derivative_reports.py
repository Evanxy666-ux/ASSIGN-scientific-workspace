"""Freeze reproducible edit, chemistry and CPU ADMET evidence into study reports."""
from uuid import UUID

from fastapi import HTTPException, Request

from .cpu_admet_comparison import comparison, PROPOSAL
from .cpu_research import Report
from .models import StrictModel


class SaveReport(StrictModel):
    pass


def freeze_evidence(conn, rid, edits):
    from .cpu_derivative_detail import checked_bundle, detail
    analyses = []
    for edit in edits:
        gid, pid = edit["generation_id"], edit["proposal_id"]
        bundle = checked_bundle(conn,rid,gid,pid)
        view = detail(rid,bundle,None)
        admet = comparison(conn,rid,gid,pid)
        for side in ("parent","child"):
            result = admet[side]
            if result:
                admet[side] = {k:result.get(k) for k in ("full_inchikey","source_sha256","contract_sha256",
                    "model","model_version","weights_sha256","applicability","execution_origin","provenance")}
        analyses.append({"binding":admet["binding"],"properties":view["properties"],"validation":view["validation"],
                         "interpretation":view["interpretation"],"evidence":view["evidence"],
                         "operations":edit["operations"],"admet":admet})
    return analyses


def history(conn,rid,version_id,selected_gid=None):
    from .cpu_syncraft_generation import stage, FINAL
    entries=[]
    rows=conn.execute("SELECT metadata FROM input_batches WHERE research_id=%s AND kind='CPU_AI_GENERATION' "
                      "AND metadata->>'version_id'=%s ORDER BY created_at,id",(rid,version_id))
    for row in rows:
        gid=row["metadata"]["id"]
        if selected_gid is not None and gid!=str(selected_gid):
            continue
        final=stage(conn,rid,gid,FINAL)
        if final is None:
            entries.append({"generation_id":gid,"status":"NO_FINAL_RECEIPT","items":[]})
            continue
        entries.append({"generation_id":gid,"status":final["status"],"usage":final.get("usage"),
                        "items":[{k:p.get(k) for k in ("proposal_id","status","reason","proposal_sha256")} for p in final.get("proposals",[])]})
    return entries


def append_tables(tables, facts, snapshot, tr):
    for analysis in snapshot.get("proposal_analyses",[]):
        b=analysis["binding"]
        facts.extend([[tr("已登记衍生物","Registered derivative"),b["child_identity"]],
                      [tr("生成与提案","Generation and proposal"),b["generation_id"]+" / "+b["proposal_id"]],
                      [tr("编辑原件 SHA-256","Edit source SHA-256"),b["edit_sha256"]]])
        tables.append(([tr("性质","Property"),tr("单位","Unit"),tr("母体","Parent"),tr("衍生物","Derivative"),tr("差值","Delta")],
            [[r["label"],r["unit"],r["parent"],r["derivative"],r["delta"]] for r in analysis["properties"]]))
        tables.append(([tr("化学核验","Chemical check"),tr("状态","Status"),tr("证据类型","Evidence source")],
            [[r["check"],r["status"],r["source"]] for r in analysis["validation"]]))
        comp=analysis["admet"]
        tables.append(([tr("ADMET 分组 / 端点","ADMET group / endpoint"),tr("单位","Unit"),tr("母体","Parent"),
                        tr("衍生物","Derivative"),tr("变化 / 单位","Delta / unit"),tr("资格","Qualification")],
             [[r["group"]+" / "+r["endpoint_id"],r["units"],r["parent_value"],r["child_value"],
               str(round(r["delta"],6))+" "+r["delta_units"] if r["delta"] is not None else "NOT_AVAILABLE",r["status"]] for r in comp["rows"]]))
        facts.append([tr("适用域","Applicability domain"),"NOT_ESTABLISHED"])
    rows=[]
    for generation in snapshot.get("generation_history",[]):
        for proposal in generation["items"]:
            reason=proposal["reason"] or ""
            stage = tr("提案格式检验；未运行 RDKit","Proposal format validation; RDKit was not run") if reason=="INVALID_PROPOSAL_RATIONALE" else ""
            rows.append([generation["generation_id"],proposal["status"],reason,stage])
    if rows:
        tables.append(([tr("生成记录","Generation"),tr("提案状态","Proposal status"),tr("原因","Reason"),tr("说明","Interpretation")],rows))


def mount(api, db, mutate, freeze):
    from .cpu_derivative_detail import resolve_proposal

    @api.post(PROPOSAL+"/reports")
    async def save(rid:UUID,gid:UUID,pid:UUID,body:SaveReport,request:Request):
        def execute(conn):
            item=resolve_proposal(conn,rid,gid,pid)
            return freeze(conn,rid,Report(version_id=item["version_id"]),proposal_id=str(pid))
        return await mutate(request,execute)

    @api.get(PROPOSAL+"/reports")
    def listing(rid:UUID,gid:UUID,pid:UUID):
        with db.transaction() as conn:
            _=resolve_proposal(conn,rid,gid,pid)
            rows=conn.execute("SELECT metadata,created_at FROM input_batches WHERE research_id=%s AND kind='CPU_REPORT' "
                              "AND metadata->>'proposal_id'=%s ORDER BY created_at DESC,id DESC",(rid,str(pid)))
            return {"items":[{**r["metadata"],"created_at":r["created_at"].isoformat()} for r in rows]}
