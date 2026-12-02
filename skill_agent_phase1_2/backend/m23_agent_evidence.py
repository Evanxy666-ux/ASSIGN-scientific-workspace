"""Bounded, read-only projection of registered research records. No background work."""
import json
from urllib.parse import urlencode
from uuid import UUID

from fastapi import HTTPException

from . import m21_study_views, m2_prediction_results, research_management
from .cpu_storage import get_blob
from ..scientific.contracts import digest

KINDS = {"runs":"M2_PREDICTION_RUN", "pairs":"M2_CONTACT_PAIR", "frames":"M2_ALIGNMENT_FRAME",
         "results":"M2_CONTACT_RESULT", "reports":"M2_OUTPUT_SNAPSHOT"}
TOOLS = {"run_sources":"核对已登记预测的模型值、Seed、构象及来源",
         "seed_comparison":"核对各化学对象的可比 Seed、中位数和范围",
         "pair_evidence":"核对已保存的接触、实验对照、拟合框架和来源",
         "report_sources":"核对已冻结科研报告及其来源"}
LIMIT = 24


def href(rid, tab, **args):
    return "/binding-predictions?" + urlencode({"study":str(UUID(str(rid))), "bpTab":tab,
                                                **{k:v for k,v in args.items() if v is not None}})


def rows(c, rid, key):
    result = c.execute("SELECT id,metadata FROM input_batches WHERE research_id=%s AND kind=%s "
                       "ORDER BY created_at DESC,id DESC LIMIT %s", (rid, KINDS[key], LIMIT+1)).fetchall()
    return [{**r["metadata"],"id":str(r["id"])} for r in result[:LIMIT]], len(result)>LIMIT


def fact(label, text, link, source):
    return {"id":"e"+digest([source, link, text])[:12], "label":label, "text":text,
            "href":link, "source_sha256":digest(source)}


def inventory(c, rid):
    study = research_management.lookup(c,rid)
    counts = {r["kind"]:r["n"] for r in c.execute(
        "SELECT kind,count(*) AS n FROM input_batches WHERE research_id=%s AND kind=ANY(%s) GROUP BY kind",
        (rid,list(KINDS.values())))}
    seeds=c.execute("SELECT count(DISTINCT metadata->>'seed') AS n FROM input_batches WHERE research_id=%s AND kind=%s",
                    (rid,KINDS["runs"])).fetchone()["n"]
    obs = {k:int(counts.get(v,0)) for k,v in KINDS.items()}
    obs["known_seeds"]=int(seeds)
    return str(study["target_accession"]),obs


def run_facts(c,rid,tool,focus):
    raw,more=rows(c,rid,"runs")
    if focus:
        raw=[r for r in raw if r["id"]==focus["run_id"] and any(p.get("pose_id")==focus["pose_id"] for p in r.get("poses",[]))]
        if not raw:raise HTTPException(409,"AGENT_BOUND_RUN_UNAVAILABLE")
    data=[m2_prediction_results.qualified_read(r) for r in raw]
    out=[]
    if tool=="seed_comparison" and not more:
        for summary in m21_study_views.overview_summaries(data):
            head=next(r for r in data if r["id"] in summary["run_ids"])
            name=head["ligand_name"]
            n=summary["valid_seed_count"]
            if n>=2:
                text=(f"{name} 有 {n} 个可比的已知 Seed（{', '.join(map(str,summary['seeds']))}）。"
                      f"模型预测 IC50-like 中位数 {summary['median_ic50_like_nm']:.4g} nM，"
                      f"范围 {summary['minimum_ic50_like_nm']:.4g}–{summary['maximum_ic50_like_nm']:.4g} nM。")
            else:
                text=f"{name} 有 {n} 个可比的已知 Seed，无法评估跨 Seed 波动。"
            out.append(fact(name,text,href(rid,"overview",bpMolecule=head["molecule_id"]),summary))
    else:
        for row in data:
            card=m21_study_views.run_card(row)
            name=card["ligand_name"];seed=card.get("seed")
            val=card.get("concentration");pid=next((p["pose_id"] for p in card["poses"] if p.get("pose_id")),None)
            seed_text=str(seed) if seed is not None else "未知"
            qualified=val is not None and row.get("qualifications",{}).get("affinity")=="QUALIFIED"
            source=(f"{name} · Seed {seed_text} 的 Run 级模型预测 IC50-like 为 {val:.4g} nM。"
                    if qualified and card.get("adapter")=="BOLTZ_NATIVE_V1"
                    else f"{name} · Seed {seed_text} 的模型预测 IC50-like 为 {val:.4g} nM。" if qualified
                    else f"{name} · Seed {seed_text}，当前无可报告的已核单位浓度。")
            out.append(fact(name,source,href(rid,"structure",bpPose=pid,bpLeftPose=pid,bpMode="separate",
                            bpMolecule=card.get("molecule_id"),bpSeed=seed) if pid else href(rid,"overview"),card))
        if not more and data and len({r.get("seed") for r in data})==1 and data[0].get("seed") is not None:
            out.append(fact("Seed 依据","当前登记预测只有一个已知 Seed，无法评估跨 Seed 波动。",
                            href(rid,"overview"),[r["id"] for r in data]))
    return out,more


def report_facts(c,rid,focus=None,*,blob_loader=None):
    load=blob_loader if blob_loader is not None else get_blob
    data,more=rows(c,rid,"reports")
    out=[]
    for row in data:
        raw=load(row["snapshot_sha256"])
        snap=json.loads(raw)
        if str(snap.get("research_id"))!=str(rid): raise HTTPException(409,"SNAPSHOT_RESEARCH_MISMATCH")
        if focus and ([r["id"] for r in snap["runs"]]!=[focus["run_id"]] or
                      [p["pose_id"] for p in snap.get("experimental_references",[])]!=[focus["reference_pose_id"]] or
                      not any(focus["pose_id"] in f.get("coordinates",{}) for f in snap.get("alignments",[]))):continue
        out.append(fact("已保存的科研报告",f"此科研快照包含 {row['run_count']} 个 Run 和 {row['figure_count']} 项图件。",
                        href(rid,"outputs",bpSnapshot=row["id"]),{"id":row["id"],"sha256":row["snapshot_sha256"]}))
    if not out and not more:
        out.append(fact("已保存报告","该配对尚未登记结合预测科研报告快照。" if focus else "本研究尚未登记结合预测科研报告快照。",href(rid,"outputs"),[str(rid),"no reports"]))
    return out,more


def pair_facts(c,rid,focus,*,blob_loader=None):
    load=blob_loader if blob_loader is not None else get_blob
    run_rows,more=rows(c,rid,"runs")
    native_poses={p["pose_id"] for r in run_rows if r.get("adapter")=="BOLTZ_NATIVE_V1"
                  for p in r.get("poses",[]) if p.get("pose_id")}
    out=[]
    counts={}
    thresholds=set()
    if focus:
        if focus["pose_id"] not in native_poses:raise HTTPException(409,"AGENT_BOUND_POSE_UNAVAILABLE")
        native_poses={focus["pose_id"]}
        members={focus["pose_id"],focus["reference_pose_id"]}
    for kind in ("pairs","results","frames"):
        batch,cut=rows(c,rid,kind)
        more=more or cut
        targets=set()
        for row in batch:
            if kind=="pairs":
                ids={row.get("left_pose"),row.get("right_pose")}
                if focus and ids!=members:continue
                if native_poses and not ids & native_poses: continue
                blob=json.loads(load(row["artifact_hash"]))
                if str(blob.get("research_id"))!=str(rid): raise HTTPException(409,"PAIR_RESEARCH_MISMATCH")
                t=row.get("threshold");j=blob.get("jaccard")
                if t is None: continue
                txt=(f"{t:g} Å 重原子距离，交集/并集 {blob['intersection_size']}/{blob['union_size']}，"
                     f"共同可判定位点 {len(blob['common_coverage'])}，Jaccard "+(f"{j:.4f}。" if j is not None else "未定义。"))
                url=href(rid,"residues",bpContactJob=row.get("job_id"),bpThreshold=f"{t:g}",bpMethod=row["method"],
                         bpPair=row["left_pose"]+"|"+row["right_pose"])
                thresholds.add(t)
                if thresholds>={3.5,4.0,4.5,5.0}:targets.add("四档距离比较")
            elif kind=="results":
                if native_poses and row.get("pose_id") not in native_poses: continue
                if row.get("method")!="NEW_PLIP": continue
                blob=json.loads(load(row["artifact_hash"]))
                if str(blob.get("research_id"))!=str(rid) or blob.get("pose_id")!=row.get("pose_id"):
                    raise HTTPException(409,"PLIP_RESEARCH_MISMATCH")
                txt=f"已保存 PLIP 实际计算和原始 XML，记录 {len(blob['contacts'])} 项相互作用。"
                url=f"/api/v1/researches/{rid}/cpu/binding-predictions/analysis-jobs/analyses/{row['id']}/interaction-xml"
                targets.add("Native PLIP")
            else:
                coords=row.get("coordinates",{})
                if focus and (set(coords)!=members or row.get("anchor_id")!=focus["reference_pose_id"]):continue
                if native_poses and (len(coords)!=2 or not set(coords) & native_poses): continue
                if row.get("status")!="COMPLETED":continue
                fits=[v for k,v in row.get("fit_summary",{}).items() if k!=row.get("anchor_id")]
                if not fits:continue
                mode=row["mode"];txt=mode+" 受体拟合："+"、".join(
                    f"{v['fit_count']} 个 Cα / {v['rmsd_angstrom']:.3f} Å" for v in fits)+"。"
                url=href(rid,"structure",bpFrame=row["id"],bpFrameMode=mode,bpMode="overlay")
                targets.add(mode)
            out.append(fact(row.get("mode") or row.get("method","已登记结果"),txt,url,{"id":row["id"],"object":row}))
        counts[kind]=targets
    if native_poses:
        refs=c.execute("SELECT r.metadata AS review,p.metadata->>'label' AS label FROM input_batches r "
                       "JOIN input_batches p ON p.research_id=r.research_id AND p.kind='CPU_POSE_EVIDENCE' "
                       "AND p.id::text=r.metadata->>'pose_id' WHERE r.research_id=%s AND r.kind='CPU_POSE_METHOD_REVIEW' "
                       "AND p.metadata->>'source_type'='EXPERIMENTAL_COMPLEX' AND r.metadata->>'method'='PLIP_CHEMICAL' "
                       "AND r.metadata->>'status'='BLOCKED' ORDER BY r.created_at DESC LIMIT %s",(rid,LIMIT+1)).fetchall()
        more=more or len(refs)>LIMIT
        for ref in refs[:LIMIT]:
            item=ref["review"]
            if focus and item["pose_id"]!=focus["reference_pose_id"]:continue
            pid=str(UUID(item["pose_id"]));label=ref["label"] or "实验结构"
            out.append(fact("实验 PLIP 资格",f"{label} 实验侧 PLIP 资格受限，无法报告与该参考的双边 PLIP Jaccard。",
                            f"/api/v1/researches/{rid}/cpu/poses/{pid}/analyses",item))
    if native_poses and not more:
        for expectation in ("四档距离比较","Native PLIP","GLOBAL","POCKET"):
            if not any(expectation in names for names in counts.values()):
                note=(f"距离比较缺少 {', '.join(f'{t:g}' for t in sorted({3.5,4.0,4.5,5.0}-thresholds))} Å 阈值结果。"
                      if expectation=="四档距离比较" else f"与已登记 Native Pose 对应的 {expectation} 结果尚未登记。")
                out.append(fact("正式证据缺口",note,
                                href(rid,"structure" if expectation in {"GLOBAL","POCKET"} else "residues"),
                                [str(rid),sorted(native_poses),expectation]))
    return out,more


def read_tool(db,rid,tool,focus=None,*,blob_loader=None):
    with db.transaction() as c:
        c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        research_management.lookup(c,rid)
        if tool=="inventory":return inventory(c,rid)
        if tool in ("run_sources","seed_comparison"):values,cut=run_facts(c,rid,tool,focus)
        elif tool=="report_sources":values,cut=report_facts(c,rid,focus,blob_loader=blob_loader)
        elif tool=="pair_evidence":
            values,cut=pair_facts(c,rid,focus,blob_loader=blob_loader)
            reports,rcut=report_facts(c,rid,focus,blob_loader=blob_loader)
            values.extend(reports[:1]);cut=cut or rcut or len(reports)>1
        else:raise HTTPException(403,"AGENT_TOOL_NOT_AUTHORIZED")
        return values[:16],cut or len(values)>16
