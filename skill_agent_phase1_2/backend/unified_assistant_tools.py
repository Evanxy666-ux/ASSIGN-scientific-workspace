"""Study-scoped observations and binding catalogs for the local scientific assistant."""
import re
import os
import json
from uuid import UUID
from urllib.parse import urlencode, urlsplit, parse_qs

from fastapi import HTTPException

from . import m21_study_views as overview, unified_assistant_evidence as evidence
from . import research_management
from .cpu_references import records
from .cpu_storage import get_blob
from . import m2_analysis_jobs as jobs, m22_native_analysis as native
from . import m2_prediction_results as predictions
from ..scientific.contracts import digest

from . import scientific_playbook as playbook

M3_TOOLS = {
    **playbook.TOOLS,
    "inspect_cloud_servers": "Check verified cloud readiness without connecting or exposing server addresses.",
    "propose_construct_window": "Read registered construct ranges and explicitly matched molecule options for a draft.",
    "create_cloud_boltz_plan_card": "Save a draft from a cloud option already observed. Never dispatch a job.",
    "inspect_cloud_boltz_plan": "Read this study's saved cloud plan and job statuses without starting work.",
}


READ_TOOLS = {
    "inspect_study_progress": "Read registered study stages and counts; missing data alone does not establish a failure.",
    "inspect_jobs_and_registrations": "Read actual jobs, verified registrations, and candidates for recovery.",
    "read_study_candidates_and_screens": "Read registered molecules, screening versions and parent selections.",
    "read_binding_predictions": "Read model predictions, their Run or multi-Seed scope, units and limitations.",
    "read_contact_comparisons": "Read specific pose pairs, available thresholds, raw distances, PLIP and receptor fits.",
    "read_admet_and_syncraft": "Read registered developability and chemical editing results without calculating.",
    "read_saved_reports": "Read frozen binding-prediction report snapshots and verified document sources.",
}


def study_page(rid, page, **params):
    return "/"+page+"?"+urlencode({"study": str(rid), **params})


def fact(label, text, href, source):
    entry=evidence.fact(label, text, href, source)
    return {**entry, "statements":[text]}


def preload(c, rid):
    row=research_management.lookup(c,rid)
    _,counts=evidence.inventory(c,rid)
    return {"origin":"preload","citable":False,"name":row.get("display_name") or row.get("name"),
            "target":row["target_accession"],"species":row.get("species"),"counts":counts,
            "m3_cloud":os.environ.get("ASSIGN_ENABLE_M3_CLOUD") == "1"}


def cloud_observation(db, rid, aid, name, state, args):
    from . import m2_packages, m3_msa_vault
    from .m3_cloud_jobs import PlanInput, create_plan, evidence_targets, existing_run
    from . import unified_assistant_decision

    href = study_page(rid, "research-agent")
    targets = []
    with db.transaction() as conn:
        servers = conn.execute("""SELECT id,name FROM m3_cloud_server_profile
            WHERE host_key_fingerprint IS NOT NULL AND last_probe_json->>'status'='READY'
            ORDER BY is_default DESC,created_at,id LIMIT 3""").fetchall()
        if name == "advise_construct_window":
            acc = re.search(r"\b(?:[OPQ][0-9][A-Z0-9]{3}[0-9]|[A-NR-Z][0-9][A-Z][A-Z0-9]{2}[0-9])\b",state["objective"].upper())
            advice = playbook.dispatch(conn,rid,name,playbook.Action(target_accession=acc[0] if acc else None))
            line = f"{advice['accession']} · {advice['start']}–{advice['end']} · {advice['basis']}。请在助手卡片核对并登记。"
        elif name == "recommend_syncraft_cloud_shortlist":
            shortlist=playbook.recommendation(conn,rid)
            line = "本地启发式建议，待实验验证。"+"、".join(r["name"] for r in shortlist["recommendations"])
        elif name == "preflight_and_draft_d2_cloud_plan":
            line = "请在助手预检卡片指定分子及构建体，核验 9 份原件并保存草案。计算仍需逐案批准。"
        elif name == "inspect_cloud_servers":
            line = "当前无已固定指纹并通过环境检查的云服务器。" if not servers else f"当前有 {len(servers)} 台已检验云服务器可用于方案草拟。"
        elif name == "propose_construct_window":
            identities = evidence_targets(conn, rid)
            objective = state["objective"].casefold()
            molecules = [row for row in identities["molecules"]
                         if row["id"].casefold() in objective or (row.get("name") and row["name"].casefold() in objective)]
            windows = [c for c in identities["constructs"] if c["positions"]]
            requested = re.search(r"(\d+)\s*(?:[-–—]|\.\.|至)\s*(\d+)", objective)
            if requested:
                start, end = map(int, requested.groups())
                windows = [c for c in windows if c["positions"][0] == start and c["positions"][-1] == end]
            seed_text = re.search(r"\bseeds?\s*[:：=]?\s*(\d+(?:\s*[,，、]\s*\d+)*)", objective)
            seeds = [int(value) for value in re.findall(r"\d+", seed_text.group(1))] if seed_text else [17]
            if len(seeds) > 12 or len(set(seeds)) != len(seeds) or any(seed >= 2**31 for seed in seeds):
                line = "请给出最多 12 个不同的有效 Seed。"
            elif len(molecules) != 1 or len(windows) != 1:
                line = "请先明确唯一分子和已登记的构建体窗口。"
            else:
                window = windows[0]
                molecule = molecules[0]
                found = existing_run(conn, rid, [molecule["id"]], window["id"], seeds, "STANDARD")
                if {row["requested_seed"] for row in found} == set(seeds):
                    line = "当前分子、构建体和 Seed 已有经过核验的 Standard Boltz-2 预测，可直接复用。"
                    href = study_page(rid, "binding-predictions")
                elif not servers:
                    line = "没有已固定指纹且通过环境检查的服务器，已停止草拟。"
                else:
                    targets = [{"cloud_profile": str(servers[0]["id"]), "cloud_molecule": molecule["id"],
                                "cloud_construct": str(window["id"]), "seeds": seeds,
                                "label": f"{identities['target_accession']} {window['positions'][0]}–{window['positions'][-1]} / {molecule['name']}"}]
                    line = "已登记的构建体与分子可以生成待审批方案。"
        elif name == "create_cloud_boltz_plan_card":
            selected = unified_assistant_decision.targets(state).get(args.get("target"), {})
            if not {"cloud_profile", "cloud_molecule", "cloud_construct"} <= set(selected):
                line = "没有已观察且可唯一绑定的分子、窗口和服务器，已停止草拟。"
            else:
                study, _, registered = m2_packages.available(conn, rid)
                construct = next((item for item in registered if str(item["id"]) == selected["cloud_construct"]), None)
                if not construct:
                    raise HTTPException(409, "M3_REGISTERED_INPUT_REQUIRED")
                frozen = m3_msa_vault.frozen_record(conn, rid, study["target_accession"], construct["sequence"])
                plan = create_plan(conn, rid, PlanInput(profile_id=selected["cloud_profile"],
                    construct_id=selected["cloud_construct"], molecule_ids=[selected["cloud_molecule"]],
                    seeds=selected["seeds"], msa_mode="FROZEN_REUSE" if frozen else "STAGE0_FREEZE_EXTERNAL"),
                    assistant_run_id=aid)
                line = ("已找到满足当前输入的登记结果。" if plan["status"] == "REUSED"
                        else "已保存待人工审批的云端方案，尚未提交计算。")
        else:
            plans = conn.execute("SELECT status,count(*) AS n FROM m3_cloud_boltz_plan WHERE study_id=%s GROUP BY status",
                                 (rid,)).fetchall()
            line = "未找到本研究已登记云端方案。" if not plans else "本研究方案状态 " + " / ".join(f"{row['status']} {row['n']}" for row in plans)
    return {"tool":name,"origin":"model","targets":targets,"evidence":[fact("云端 Boltz-2",line,href,{"study":str(rid),"tool":name})]}


def pose_catalog(c, rid):
    runs=records(c,rid,predictions.RUN)
    raw=records(c,rid,"CPU_POSE_EVIDENCE")
    native_runs={}
    for run in runs:
        if run.get("adapter")!="BOLTZ_NATIVE_V1":
            continue
        for pose in run.get("poses",[]):
            if pose.get("pose_id"):
                native_runs.setdefault(pose["pose_id"],set()).add(run["id"])
    out={}
    for item in raw:
        pid=item["id"]
        if pid in native_runs and len(native_runs[pid])==1 and item.get("geometry_qualification")=="QUALIFIED":
            out[pid]={"role":"native","run":next(iter(native_runs[pid])),"label":item.get("label") or item.get("ligand_name") or "Native",
                      "accession":item.get("accession")}
        elif item.get("source_type")=="EXPERIMENTAL_COMPLEX":
            out[pid]={"role":"reference","label":item.get("label") or item.get("ligand_name") or "实验参考","accession":item.get("accession")}
    return out


def pair_targets(c,rid):
    from itertools import combinations
    cat=pose_catalog(c,rid)
    return [{"left_pose_id":left,"right_pose_id":right,"left":a["label"],"right":b["label"]}
            for (left,a),(right,b) in combinations(sorted(cat.items()),2)
            if a["accession"] and a["accession"]==b["accession"] and (a["role"]=="native" or b["role"]=="native")]


def job_rows(c,rid):
    out=[]
    for j in records(c,rid,native.KIND)+records(c,rid,jobs.JOB):
        jid=j["id"]
        event=jobs.latest_event(c,rid,j,(jobs.END,jobs.STOP,jobs.RESUME,"M22_LOCAL_BUSY"))
        status=event.get("metadata",{}).get("status","NO_TERMINAL_RECEIPT")
        out.append({"job_id":jid,"status":status,"methods":j.get("methods",[]),
                    "poses":j.get("pose_ids",[]),"reference_pose_id":j.get("reference_pose_id")})
    return out


def observed(db,rid,tool):
    with db.transaction() as c:
        c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        research_management.lookup(c,rid)
        ev=[];targets=[];cut=False;inspection={}
        if tool=="inspect_study_progress":
            counts=overview.overview(c,rid)["counts"]
            labels={"sources":"已登记输入","screenings":"筛选版本","selections":"母体选择","runs":"预测 Run","poses":"预测构象","distances":"距离结果","pairs":"阈值比较"}
            progress = "；".join(f"{label} {counts[key]}" for key, label in labels.items())
            reports = counts["report_sources"]
            report_counts = (
                f"研究报告合计 {counts['reports']}，其中平台科研报告 {reports['CPU_REPORT']}、"
                f"证据发现报告 {reports['CPU_DISCOVERY_REPORT']}、结合预测科研报告快照 {reports['M2_OUTPUT_SNAPSHOT']}。"
            )
            ev = [fact("当前研究已登记进度", progress + "；" + report_counts, study_page(rid, "workflow"),
                       {**{key: counts[key] for key in labels}, "report_sources": reports})]
        elif tool=="read_study_candidates_and_screens":
            view=overview.overview(c,rid);counts=view["counts"]
            ev=[fact("候选筛选与母体",f"本研究登记 {counts['molecules']} 个分子、{counts['screenings']} 个筛选版本、{counts['selections']} 条母体选择记录。",study_page(rid,"candidates"),counts)]
            for kind in ("CPU_SCREEN","CPU_SELECTION"):
                rows=records(c,rid,kind)
                for item in rows[:8]:
                    name=item.get("name") or item.get("label")
                    if isinstance(name,str) and name:
                        ev.append(fact("候选筛选记录",name,study_page(rid,"candidates"),item["id"]))
        elif tool=="inspect_jobs_and_registrations":
            from .discovery_activity import discovery_jobs
            from .unified_assistant_actions import recoverable_jobs,registration_health
            items=job_rows(c,rid)
            eligible=recoverable_jobs(c,rid)
            inspection["registration_status"]=registration_health(c,rid,items,eligible)
            if inspection["registration_status"]=="VERIFIED_HEALTHY":
                ev.append(fact("分析结果登记","已核对当前分析任务的完成回执与持久化产物，无需恢复。",study_page(rid,"tasks"),items))
            for item in items:
                text="分析任务状态："+item["status"]+"。"
                if item["job_id"] in eligible:
                    text+="原始距离与配对产物已经核验，终态登记尚缺。"
                    targets.append({"job_id":item["job_id"],"label":"登记待恢复的距离任务"})
                ev.append(fact("分析任务登记",text,study_page(rid,"binding-predictions",bpTab="tasks",bpContactJob=item["job_id"]),item))
            discoveries=discovery_jobs(c,rid)
            for item in discoveries[:16]:
                ev.append(fact("证据发现任务","证据发现任务当前状态："+str(item["status"])+"。",study_page(rid,"tasks"),[str(item["id"]),item["status"]]))
            if not ev:
                ev=[fact("任务登记清单","本研究没有已登记的分析或证据发现任务。",study_page(rid,"tasks"),[str(rid),"no_registered_jobs"])]
        elif tool=="read_binding_predictions":
            for name in ("run_sources","seed_comparison"):
                entries,more=evidence.run_observations(c,rid,name,None)
                ev.extend(entries);cut|=more
            if not ev:
                ev=[fact("预测结果清单","该研究尚无可读取的已登记模型预测。",evidence.href(rid,"overview"),[str(rid),"runs"])]
        elif tool=="read_contact_comparisons":
            targets=pair_targets(c,rid)
            cat=pose_catalog(c,rid)
            focused=[]
            for p in targets[:8]:
                n=cat[p["left_pose_id"]];r=cat[p["right_pose_id"]]
                if n["role"]==r["role"]:
                    continue
                nid,ref=(p["left_pose_id"],p["right_pose_id"]) if n["role"]=="native" else (p["right_pose_id"],p["left_pose_id"])
                focused.append({"run_id":cat[nid]["run"],"pose_id":nid,"reference_pose_id":ref})
            for focus in focused or [None]:
                entries,more=evidence.pair_observations(c,rid,focus,get_blob)
                ev.extend(entries);cut|=more
            raw=records(c,rid,jobs.RESULT)
            native_distance={r["pose_id"]:r for r in raw if r.get("method")=="HEAVY_ATOM_DISTANCE"}
            for p in targets:
                p["registered_raw_distance"]=[k for k in (p["left_pose_id"],p["right_pose_id"]) if k in native_distance]
            if not ev:
                ev=[fact("接触结果清单","当前研究未见可报告的配对接触结果。",evidence.href(rid,"residues"),[str(rid),"contacts"])]
        elif tool=="read_saved_reports":
            ev,cut=evidence.report_observations(c,rid,None,get_blob)
        elif tool=="read_admet_and_syncraft":
            for kind,label,page in (("CPU_ADMET_RESULT","ADMET 结果","admet"),("CPU_EDIT","化学编辑记录","syncraft"),("CPU_AI_FINAL","AI 辅助编辑回执","syncraft")):
                rows=records(c,rid,kind)
                ev.append(fact(label,f"当前研究有 {len(rows)} 条已登记的{label}。",study_page(rid,page),[r["id"] for r in rows]))
        else:
            raise HTTPException(403,"ASSISTANT_TOOL_NOT_AVAILABLE")
        for e in ev:
            if tool=="read_contact_comparisons" and e.get("domain")=="contacts" and e.get("threshold") is not None:
                row=live_pair(c,rid,parse_qs(urlsplit(e["href"]).query))
                if not row or digest(row)!=e["source_sha256"]:
                    raise HTTPException(409,"ASSISTANT_COMPARISON_SOURCE_DRIFT")
                e["comparison_ticket"]=pair_ticket(row)
                e["kind"]="comparison"
        unique={e["id"]:e for e in ev}
        return {**inspection,"tool":tool,"origin":"model","evidence":list(unique.values())[:48],"targets":targets[:24],
                "limited":cut or len(unique)>48 or len(targets)>24}


def decode_artifact(row, rid):
    doc=json.loads(get_blob(row["artifact_hash"]))
    if doc.get("research_id")!=str(rid):
        raise HTTPException(409,"ASSISTANT_ARTIFACT_STUDY_DRIFT")
    return doc


def compare_link(rid,row):
    return evidence.href(rid,"residues",bpScope="pair",bpMethod="HEAVY_ATOM_DISTANCE",
                         bpContactJob=row["job_id"],bpPair=row["left_pose"]+"|"+row["right_pose"],bpThreshold=f"{row['threshold']:g}")

def live_pair(c,rid,params):
    def one(key):
        vals=params.get(key,[])
        if len(vals)!=1:raise ValueError("missing unique field")
        return vals[0]
    try:
        jid=str(UUID(one("bpContactJob")));threshold=float(one("bpThreshold"))
        ids=one("bpPair").split("|")
        left,right=sorted(str(UUID(pid)) for pid in ids)
    except (ValueError, TypeError):
        return None
    rows=c.execute("SELECT id::text,metadata FROM input_batches WHERE research_id=%s AND kind=%s AND metadata->>'job_id'=%s "
                   "AND metadata->>'method'=%s AND (metadata->>'threshold')::numeric=%s AND "
                   "((metadata->>'left_pose'=%s AND metadata->>'right_pose'=%s) OR (metadata->>'left_pose'=%s AND metadata->>'right_pose'=%s)) LIMIT 2",
                   (rid,jobs.PAIR,jid,jobs.science.DISTANCE,threshold,left,right,right,left)).fetchall()
    if len(rows)!=1:return None
    return {**rows[0]["metadata"],"id":rows[0]["id"]}


def pair_ticket(row):
    return {"id":row["id"],"artifact_hash":row["artifact_hash"],"job_id":row["job_id"],
            "method":row["method"],"threshold":row["threshold"],"left_pose_id":row["left_pose"],"right_pose_id":row["right_pose"]}


def validate_pair_identity(doc,row):
    if doc.get("method")!=row["method"] or doc.get("threshold")!=row["threshold"] or {doc.get("left",{}).get("pose_id"),
            doc.get("right",{}).get("pose_id")}!={row["left_pose"],row["right_pose"]}:
        raise HTTPException(409,"ASSISTANT_PAIR_SOURCE_DRIFT")
