"""Scientific Summary and Evidence Archive use the same frozen M2 snapshot."""
import base64
import math
from html import escape

from ..scientific.selected_pose import bound_iptm, bound_structure_confidence


def fmt(value):
    if value is None:return "—"
    if isinstance(value,float):return format(value,".6g")
    return str(value)


def report(snapshot,pairs,lang,kind):
    def t(zh,en):return zh if lang=="zh" else en
    s=snapshot["study"];runs=snapshot["runs"];by_key={r["full_inchikey"]:r["ligand_name"] for r in runs}
    poses={p["pose_id"]:r["ligand_name"] for r in runs for p in r["poses"] if p.get("pose_id")}
    poses.update({p["pose_id"]:p["label"] for p in snapshot.get("experimental_references", [])})
    title=t("结合预测科研摘要","Binding prediction scientific summary") if kind=="summary" else t("结合预测证据档案","Binding prediction evidence archive")
    note=" · ".join(str(v) for v in [s["display_name"],s["target_accession"],s["species"],s["objective"]] if v)
    tables=[]
    def section(head,rows):
        if rows:tables.append((head,[[fmt(v) for v in row] for row in rows]))
    summaries = snapshot["summaries"]
    section([t("分子","Molecule"), "Seed", t("单 Seed 预测 IC50-like (nM)", "Single-seed predicted IC50-like (nM)")],
            [[by_key.get(v["full_inchikey"]), v["seeds"][0], v["median_ic50_like_nm"]]
             for v in summaries if v["valid_seed_count"] == 1])
    section([t("分子","Molecule"),t("有效种子数","Seeds with valid results"),"IC50-like (nM), "+t("中位数","median"),t("最小值","Min. (nM)"),t("最大值","Max. (nM)")],
            [[by_key.get(v["full_inchikey"]),v["valid_seed_count"],v["median_ic50_like_nm"],v["minimum_ic50_like_nm"],v["maximum_ic50_like_nm"]]
             for v in summaries if v["valid_seed_count"] >= 2])
    section([t("分子","Molecule"),"Seed",t("样本层级","Sample level"),t("选中索引","Selected index"),"IC50-like (nM)","iPTM",t("结合概率","Binder probability")],
            [[r["ligand_name"],r["seed"],r["confidence_scope"],r["selected_index"],r["affinity"]["ic50_like_nm"],bound_iptm(r),r["affinity"]["raw"].get("affinity_probability_binary")] for r in runs])
    section([t("实验参考结构","Experimental reference"),t("靶点","Target"),t("配体身份","Ligand identity"),t("坐标来源","Coordinate SHA-256")],
            [[p["label"],p["accession"],p["ligand_inchikey"],p["source_sha256"]] for p in snapshot.get("experimental_references",[])])
    if "plip_status" in snapshot:
        section([t("结构阶段构象","Structure-stage pose"), "confidence_score", "ligand iPTM", t("亲和力关联","Affinity association")],
                [[r["pose_id"], bound_structure_confidence(r).get("confidence_score"),
                  bound_structure_confidence(r).get("ligand_iptm"), t("Run 级预测","Run-level prediction")] for r in runs])
        state = snapshot["plip_status"]
        native, experiment = state["native"], state["experimental"]
        section([t("PLIP 对象","PLIP subject"), t("状态","Status"), t("相互作用数或限制","Interaction count or limitation")],
                [[t("原生构象","Native pose"), native["state"], native.get("contacts", native.get("reason"))],
                 [t("实验参考","Experimental reference"), experiment["status"], experiment["reason"]],
                 [t("双边 PLIP Jaccard","Paired PLIP Jaccard"), t("未计算","Not calculated"), None]])
    selected_controls=[row for row in snapshot.get('results',[]) if row.get('method')=='NEW_PLIP']
    if selected_controls:
        section([t('实际 PLIP 构象','PLIP input pose'),t('分析方法','Method'),t('输入层','Coordinate layer'),t('科研来源','Evidence')],
                [[r['pose_id'],'PLIP',r.get('layer','—'),r['artifact_hash']] for r in selected_controls])
    if pairs:
        rows=[]
        for m,d in pairs:
            if kind=="summary" and (d["method"]!="HEAVY_ATOM_DISTANCE" or d["threshold"]!=4):continue
            change=d.get("parent_change") or {}
            rows.append([poses[m["left_pose"]],poses[m["right_pose"]],d["method"],d["threshold"],len(d["common_coverage"]),
                         d["jaccard"],change.get("ratio")])
        section([t("左侧","Left"),t("右侧","Right"),t("方法","Method"),"Å",t("共同可判定位置","Decidable positions"),"Jaccard",t("母体接触保留率","Parent retention")],rows)
    if "plip_status" in snapshot:
        section(["Å", t("共同可判定数","Decidable positions"), t("交集","Intersection"), t("并集","Union"), "Jaccard", t("限制","Limitation")],
                [[d["threshold"], len(d["common_coverage"]), d["intersection_size"], d["union_size"], d["jaccard"], d["reason"]]
                 for _, d in sorted(pairs, key=lambda entry:entry[1]["threshold"])])
        if kind == "archive":
            sections = []
            for _, d in sorted(pairs, key=lambda entry:entry[1]["threshold"]):
                for label, positions in [(t("共同可判定","Decidable"),d["common_coverage"]),
                                         (t("共有","Shared"),d["shared"]), (t("并集","Union"),d["union"]),
                                         (poses[d["left"]["pose_id"]],d["left"]["only"]),
                                         (poses[d["right"]["pose_id"]],d["right"]["only"])]:
                    # Keep long tables splittable across PDF pages.
                    for start in range(0, max(1,len(positions)), 32):
                        sections.append([d["threshold"], label, ", ".join(map(str,positions[start:start+32])) or "∅"])
            section(["Å",t("接触范围","Contact scope"),t("Canonical 残基","Canonical positions")],sections)
            section([t("框架","Frame"),t("对齐类型","Fit"),t("指标来源","Metrics SHA-256")],
                    [[a["id"],a["mode"],a["metrics_sha256"]] for a in snapshot["alignments"]])
    frames=[]
    for a in snapshot["alignments"]:
        for pose,fit in a.get("fit_summary",{}).items():
            frames.append([a.get("mode"),poses.get(a["anchor_id"],a["anchor_id"]),poses.get(pose,pose),
                          fit.get("fit_count"),fit.get("coverage"),fit.get("rmsd_angstrom")])
    section([t("共同参考框架","Shared frame"),t("锚点","Anchor"),t("移动对象","Moving"),"Cα",t("覆盖","Coverage"),"RMSD (Å)"],frames)
    spatial=[]
    for a in snapshot["alignments"]:
        for p in a.get("spatial_metrics",[]):
            occ=p.get("occupancy",{}).get("0.5",{})
            spatial.append([a["mode"],poses.get(p["left"],p["left"]),poses.get(p["right"],p["right"]),p.get("centroid_distance_angstrom"),
                            occ.get("value"),p.get("mapped_rmsd_angstrom")])
    section([t("锚点框架","Anchor frame"),t("左侧","Left"),t("右侧","Right"),t("重原子中心距离 (Å)","Centroid (Å)"),t("占据重叠 (0.5 Å)","Occupancy overlap (0.5 Å)"),t("映射配体 RMSD (Å)","Mapped ligand RMSD (Å)")],spatial)
    findings=[]
    estimates={(r["full_inchikey"],r["sequence_sha256"],r["comparison_protocol"]):r for r in snapshot["summaries"] if r["valid_seed_count"]}
    for e in snapshot["lineage"]:
        for (key,seq,model),child in estimates.items():
            parent=estimates.get((e["parent_inchikey"],seq,model))
            if key!=e["child_inchikey"] or not parent or child["seeds"]!=parent["seeds"]:continue
            ratio=child["median_ic50_like_nm"]/parent["median_ic50_like_nm"]
            if not math.isfinite(ratio):continue
            comparison=t("较高","higher") if ratio>1 else t("较低","lower") if ratio<1 else t("相同","equal")
            findings.append([by_key[key]+" / "+by_key[e["parent_inchikey"]],t("匹配种子中位预测浓度比","Ratio of matched-seed median predicted concentrations"),f"{ratio:.4g}× ({comparison})"])
    for e in snapshot["evidence"]:
        if e.get("status")=="HISTORICAL_SOURCE_VERIFIED":
            for k,v in (e.get("values") or {}).items():
                if kind=="archive" or str(k).lower() in {"mw","qed","molecular_weight","molecularweight","logp"}:
                    findings.append([e["molecule"],str(k),v])
            if e.get("endpoints"):
                ends=e["endpoints"]
                if kind=="summary":
                    findings.append([e["molecule"],t("既有 ADMET 端点数","Archived ADMET endpoints"),str(len(ends))+" · "+str(e.get("model") or "")])
                else:
                    for end in ends:
                        findings.append([e["molecule"],end["endpoint"]," ".join(str(end.get(k,"")) for k in ("value","unit","applicability","review_use"))])
    section([t("对象","Subject"),t("指标或来源","Measure or source"),t("结果","Result")],findings)
    limits=[[t("证据类别","Evidence class"),t("预测浓度与种子间波动均来自模型。结构比较采用登记的具体构象。","Concentrations and between-seed variation describe model predictions. Structural results refer to specific registered poses.")]]
    for limitation in sorted({v for r in runs for v in r["limitations"]}):
        terms={"ABOVE_HISTORICAL_56_HEAVY_ATOMS":t("部分分子超过历史协议的 56 重原子适用范围。","Some molecules exceed the historical 56-heavy-atom applicability range."),
               "CROPPED_AFFINITY_POSE":t("亲和力阶段的裁剪限制可观测的受体范围。","Affinity-stage cropping limits observable receptor positions."),
               "GPU_EXECUTION_NOT_TESTED":t("本次核验使用已有运行文件。","This verification uses archived external run files."),
               "AFFINITY_POSE_BINDING_NOT_ESTABLISHED":t("亲和力仅可关联到任务。","Affinity has run-level association only.")}
        if limitation in terms:limits.append([t("科学限制","Limitation"),terms[limitation]])
    if any(r["provenance"]=="PARTIAL_RUN_PROVENANCE" for r in runs):
        limits.append([t("历史输入","Historical inputs"),t("部分任务缺少字节匹配的原始输入。","Some historical runs lack a byte-matched original input.")])
    reviewed = [r for r in runs if r.get("result_binding") == "VERIFIED_EXECUTION"
                and (r.get("execution_evidence") or {}).get("status") == "INDEPENDENTLY_REVIEWED"]
    if reviewed:
        section([t("外部任务","External run"),t("申请 Seed","Requested seed"),t("执行 Seed","Executed seed"),
                 t("结果 Seed","Verified result seed"),t("执行回执","Execution receipt SHA-256")],
                [[r["external_job_id"],r.get("requested_seed"),r.get("executed_seed"),r.get("verified_result_seed"),
                  r["execution_evidence"].get("receipt_sha256")] for r in reviewed])
    if not frames:limits.append([t("空间对齐","Alignment"),t("当前快照尚无合格的共同坐标系。","No qualified common frame is registered in this snapshot.")])
    section([t("适用范围","Scope"),t("解释","Interpretation")],limits)
    if kind=="archive":
        section([t("分子","Molecule"),t("完整化学身份","Full chemical identity"),t("任务","Run"),t("来源","Provenance"),t("模型","Model")],
                [[r["ligand_name"],r["full_inchikey"],r["external_job_id"],r["provenance"],r["model_version"]] for r in runs])
        section([t("任务","Run"),t("原始及派生资料","Input or result"),"SHA-256"],
                [[r["external_job_id"],key,value] for r in runs for key,value in sorted(r["artifacts"].items()) if value])
        section([t("方法","Method"),t("范围","Scope"),t("阈值层数","Threshold layers"),"SHA-256"],
                [[r["method"],"Group-common",r["layer_count"],r["artifact_hash"]] for r in snapshot["groups"]])
    return title,note,tables


def html_doc(title,note,tables,figures,lang,snapshot_hash):
    def row(tag,values):
        return '<tr>'+''.join('<'+tag+'>'+escape(fmt(v))+'</'+tag+'>' for v in values)+'</tr>'
    contents=''.join('<table><thead>'+row("th",head)+'</thead><tbody>'+''.join(row("td",r) for r in rows)+'</tbody></table>' for head,rows in tables)
    visuals=''.join('<figure><img alt="'+escape(cap,quote=True)+'" src="data:image/png;base64,'+base64.b64encode(raw).decode()+'"><figcaption>'+escape(cap)+'</figcaption></figure>' for cap,raw in figures)
    return ('<!doctype html><html lang="'+lang+'"><meta charset="utf-8"><title>'+escape(title)+'</title><style>body{font:16px/1.5 system-ui,sans-serif;max-width:1060px;margin:40px auto;padding:0 1rem;color:#193846}table{border-collapse:collapse;margin:2em 0;width:100%;font-size:.9rem}th,td{border-bottom:1px solid #ccd7d8;text-align:left;padding:.45rem;overflow-wrap:anywhere}th{background:#edf3f2}img{max-width:100%}figure{margin:2.5rem 0}small{overflow-wrap:anywhere}</style><h1>'+escape(title)+'</h1><p>'+escape(note)+'</p>'+contents+visuals+'<small>Snapshot SHA-256 · '+snapshot_hash+'</small></html>').encode("utf-8")

