"""Default bilingual binding-prediction reports built from authenticated snapshot artifacts."""
import hashlib
import json

from .m2_visual_html import render_visual_summary_html
from .m2_visual_layout import figures, html_report, paragraph, pdf_report, section, table
from .m2_visual_pdf import render_visual_summary_pdf
from .m2_visual_summary import single_pair_summary
from ..scientific.selected_pose import bound_structure_confidence, bound_iptm

TEMPLATE_VERSION = "assign.m22.binding-report.visual.v1"


def _encode(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def _value(value, lang):
    if value is None:
        return "未记录" if lang == "zh" else "Not recorded"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(", ", ": "))
    return str(value)


def _format(value, lang, pattern=".4g"):
    return format(value, pattern) if isinstance(value,(int,float)) else _value(value,lang)


def _positions(values):
    """Inclusive runs of adjacent canonical positions; preserves every position."""
    if not values:
        return "∅"
    if not all(type(v) is int for v in values):
        return json.dumps(values, ensure_ascii=False)
    ranges = []
    for v in sorted(set(values)):
        if ranges and v == ranges[-1][1]+1:
            ranges[-1][1] = v
        else:
            ranges.append([v,v])
    return ", ".join(str(a) if a==b else f"{a}–{b}" for a,b in ranges)


def _name_index(snap):
    names = {p["pose_id"]: r["ligand_name"] for r in snap["runs"] for p in r.get("poses", [])}
    names.update({r["pose_id"]:r["label"] for r in snap.get("experimental_references", [])})
    return names


def _single_pair_shape(s):
    runs, refs = s["runs"], s.get("experimental_references", [])
    if (s["version"] != "assign.m2.2.mixed-outputs.v2" or len(runs)!=1 or len(refs)!=1
            or len(s.get("native_pose_sources",[]))!=1 or len(s["summaries"])!=1 or len(runs[0].get("poses",[]))!=1
            or {f["mode"] for f in s["alignments"]}!={"GLOBAL","POCKET"} or len(s["alignments"])!=2
            or set(s.get("molstar",{}))!={"whole","pocket"} or s.get("plip_status",{}).get("experimental",{}).get("status")!="BLOCKED"
            or len([x for x in s["results"] if x["method"]=="NEW_PLIP"])!=1
            or sorted(x["threshold"] for x in s["pairs"] if x["method"]=="HEAVY_ATOM_DISTANCE")!=[3.5,4.,4.5,5.] or len(s["pairs"])!=4):
        return False
    run, ref = runs[0], refs[0]
    native_id, reference_id = run["pose_id"], ref["pose_id"]
    expected_visibility={native_id:{"ligand":True,"protein":False,"surface":False},
                         reference_id:{"ligand":True,"protein":True,"surface":False}}
    conf=bound_structure_confidence(run) or {}
    affinity=run.get("affinity") or {}
    return (type(run.get("verified_result_seed")) is int and s["summaries"][0]["valid_seed_count"]==1
            and run.get("role")=="PARENT" and affinity.get("units")=="PREDICTED_IC50_LIKE"
            and affinity.get("ic50_like_nm") is not None and (affinity.get("raw") or {}).get("affinity_probability_binary") is not None
            and all(conf.get(field) is not None for field in ("confidence_score","ligand_iptm"))
            and all(fig.get("visibility")==expected_visibility and fig.get("renderer")=="Mol* 5.13.1" for fig in s["molstar"].values())
            and all(f["anchor_id"]==reference_id for f in s["alignments"])
            and all(f.get("pocket_region_angstrom")==6.0 for f in s["alignments"] if f["mode"]=="POCKET"))


def _pair_reader(snap, key, stored, read_blob):
    members = {}
    for group, field in (("alignments","metrics_sha256"),("pairs","artifact_hash"),("results","artifact_hash")):
        for item in snap[group]:
            members[f"evidence/{group}/{item['id']}.json"] = item[field]
    for name, item in stored.items():
        for ext, digest in item["hashes"].items():
            members[f"figures/{name}.{ext}"]=digest
    headers={"evidence/snapshot.json":_encode(snap),"FIGURE_MANIFEST.json":_encode({
        "research_id":snap["research_id"],"snapshot_sha256":key,"figures":stored})}
    return lambda name: headers[name] if name in headers else read_blob(members[name])


def _mixed_english(d, images, s):
    title = f"{d['target']} · {d['candidate']} versus experimental reference {d['reference']}"
    g,p=d["frames"]["GLOBAL"],d["frames"]["POCKET"]
    primary=next(row for row in d["thresholds"] if row["cutoff"]=="4.0")
    experimental=s["plip_status"]["experimental"]
    findings=section("S1","Affinity and structural confidence",
        paragraph(f"{d['accession']} · {s['study']['species']} · {d['construct_length']} aa · candidate {d['candidate']} · reference {d['reference']}"),
        ("hero", f"{d['ic50']} nM   ·   Seed {d['seed']}"),
        paragraph("Run-level model-predicted IC50-like. One valid Seed is available; between-Seed variability cannot be assessed."),
        paragraph(f"At 4.0 Å, {primary['intersection']} of {primary['union']} contact positions were shared across {primary['domain']} mutually decidable receptor positions (Jaccard {primary['jaccard']})."),
        table(["Measure","Value","Source"],[["Binding probability",d["probability"],"Run-level affinity"],
              ["Structure confidence",d["confidence"],"Structure-stage pose"],
              ["Ligand iPTM",d["ligand_iptm"],"Structure-stage pose"]],[4,2,4]),
        paragraph("See Evidence archive E1–E2 for identities, raw precision and model provenance."))
    structure=section("S2","Receptor alignment",figures([
        (f"A · GLOBAL   |   {g['ca']} Cα   |   {g['rmsd']} Å", images["GLOBAL"]),
        (f"B · POCKET   |   {p['ca']} Cα   |   {p['rmsd']} Å", images["POCKET"])]),
        paragraph(f"Figure 1. {d['candidate']} and {d['reference_ligand']} in the {d['reference_name']} receptor frame. A uses a global receptor fit. B uses receptor residues within 6 Å of {d['reference_ligand']} in the original reference. The gold cartoon represents the experimental receptor. Gold carbons identify the reference ligand and teal-blue carbons identify the candidate. Other ligand atoms are coloured by element. Both ligands appear as ball-and-stick; the saved view hides the predicted receptor."),
        paragraph("Both RMSDs measure the receptor Cα fit. Evidence archive E3 identifies the independent coordinate frames and original images."))
    residues=section("S3","Residue contacts",("hero",f"4.0 Å   ·   {primary['intersection']}/{primary['union']}   ·   Jaccard {primary['jaccard']}"),
        paragraph(f"{primary['domain']} positions were mutually decidable. {d['native_only']} contacts were unique to the predicted pose and {d['reference_only']} to the reference at 4.0 Å."),
        table(["Cutoff (Å)","Decidable","Shared","Union","Jaccard"],
              [[r["cutoff"],r["domain"],r["intersection"],r["union"],"Undefined" if r["union"]==0 else r["jaccard"]] for r in d["thresholds"]]),
        paragraph("Table 1. Heavy-atom distance contacts restricted to the mutually decidable receptor domain. These counts are distinct from the chemical interactions identified by PLIP."),
        paragraph(f"Native PLIP recorded {d['plip_count']} interactions. Experimental reference limitation: {experimental['reason']}. Paired PLIP Jaccard is unavailable."),
        paragraph("See E4 for the exact residue sets and E5 for the original XML index."))
    return title,[findings,structure,residues]


def _summary(s, pairs, stored, lang, read_blob):
    t=lambda zh,en:zh if lang=="zh" else en
    names=_name_index(s)
    title=f"{s['study']['display_name']} · "+t("结合预测科研摘要","Binding prediction summary")
    lookup={(r["full_inchikey"],r.get("comparison_protocol"),r.get("sequence_sha256")):r["ligand_name"] for r in s["runs"]}
    rows=[]
    for item in s["summaries"]:
        label=lookup.get((item["full_inchikey"],item.get("comparison_protocol"),item.get("sequence_sha256")),item["full_inchikey"])
        seeds=item.get("seeds",[])
        count=item["valid_seed_count"]
        shown=(item.get("median_ic50_like_nm") if count>=2 else item.get("minimum_ic50_like_nm") if count==1 else None)
        spread=(f"{_format(item.get('minimum_ic50_like_nm'),lang)}–{_format(item.get('maximum_ic50_like_nm'),lang)}" if count>=2 else "—")
        rows.append([label,', '.join(map(str,seeds)) or t("未知","Unknown"),str(count),_format(shown,lang),spread])
    blocks=[paragraph(f"{s['study']['target_accession']} · {s['study']['species']}"),
            ("hero",t(f"{len(rows)} 个分子与可比协议组 · {len(s['runs'])} 个预测 Run",f"{len(rows)} molecule/protocol groups · {len(s['runs'])} prediction runs")),
            paragraph(t("预测 IC50-like 按完整化学身份、序列及协议分组。至少两个可比有效 Seed 时显示中位数与范围，一个有效 Seed 时显示该次预测值。","Model-predicted IC50-like is grouped by full chemical identity, sequence and protocol. Two or more comparable Seeds give a median and range; a single valid Seed gives its individual prediction.")),
            table([t("分子","Molecule"),"Seed",t("有效数","Valid count"),t("预测值或中位数 / nM","Value or median / nM"),t("范围 / nM","Range / nM")],rows,[3,2,1.4,2.5,2.2])]
    if not rows:
        blocks.append(paragraph(t("快照未登记可比较的预测值。","No comparable predictions are registered in this snapshot.")))
    if any(r.get("seed") is None for r in s["runs"]):
        blocks.append(paragraph(t("未知 Seed 的 Run 保留在证据档案，跨 Seed 统计只纳入可比已知 Seed。","Runs with unknown Seed are listed in the archive. Between-Seed summaries use comparable known Seeds only.")))
    if "affinity-seeds" in stored and len(rows)>1:
        fig=stored["affinity-seeds"]
        blocks.append(figures([(t("各 Seed 的预测 IC50-like（nM）","Predicted IC50-like by Seed (nM)"),read_blob(fig["hashes"]["png"]))]))
    blocks.append(paragraph(t("按 Run 的原始值、构象层级及完整精度见证据档案 E1–E2。","See E1–E2 for run-level values, pose association and full stored precision.")))
    sections=[section("S1",t("预测结果","Prediction results"),*blocks)]
    if s["alignments"]:
        panels=[]
        for view in ("whole","pocket"):
            chart=s["molstar"].get(view)
            fig=stored.get("molstar-"+view)
            if chart and fig:
                frame=next((f for f in s["alignments"] if f["id"]==chart["frame_id"]),None)
                if frame:
                    panels.append((frame["mode"]+" · "+t("全景" if view=="whole" else "口袋视图","Overview" if view=="whole" else "Pocket view"),read_blob(fig["hashes"]["png"])))
        fitrows=[[f["mode"], names.get(i,i), x.get("fit_count"),_format(x.get("rmsd_angstrom"),lang,".3f")] for f in s["alignments"]
                 for i,x in f.get("fit_summary",{}).items() if i !=f.get("anchor_id")]
        blocks=[figures(panels)] if panels else []
        blocks+= [table([t("框架","Frame"),t("构象","Pose"),"Cα","RMSD / Å"],fitrows),
                  paragraph(t("RMSD 衡量各成员受体相对于框架锚点的拟合。拟合范围、锚点和成员坐标索引见 E3。","RMSD measures each member receptor's fit to its frame anchor. See E3 for fit scope, anchor and member coordinate index."))]
        sections.append(section("S2",t("结构比较","Structural comparison"),*blocks))
    if pairs:
        qualified=[(r,v) for r,v in pairs if r["method"]=="HEAVY_ATOM_DISTANCE" and r.get("threshold")==4.0]
        if s["version"]=="assign.m2.2.mixed-outputs.v2" or not qualified:
            qualified=pairs[:]
        rows=[[names.get(r['left_pose'],r['left_pose']),names.get(r['right_pose'],r['right_pose']),r["method"],
               _value(r.get("threshold"),lang),f"{v.get('intersection_size')}/{v.get('union_size')}" if v.get('intersection_size') is not None else '—',
               _format(v.get("jaccard"),lang,".4f") if v.get("jaccard") is not None else (t("未定义","Undefined") if v.get("union_size")==0 else t("不可用","Unavailable"))+" · "+_value(v.get("reason"),lang)] for r,v in qualified]
        sections.append(section("S3",t("残基比较","Residue comparison"),
          table([t("左侧","Left"),t("右侧","Right"),t("方法","Method"),"Å",t("交/并","I/U"),"Jaccard"],rows,[2,2,2.2,1,1.2,1.7]),
          paragraph(t("比较使用共同可判定域。完整阈值、逐侧接触及不可用原因见 E4，PLIP 来源见 E5。","Comparisons use the mutually decidable domain. E4 lists all thresholds, contacts and limitations; E5 identifies PLIP sources."))))
    status=s.get("plip_status",{})
    plip_rows=[]
    for row in s["results"]:
        if "PLIP" in row["method"]:
            res=json.loads(read_blob(row["artifact_hash"]))
            contacts=res.get("contacts")
            plip_rows.append([names.get(row["pose_id"],row["pose_id"]),row["method"],res.get("status"),
                              _value(len(contacts) if isinstance(contacts,list) else None,lang)])
    if status or plip_rows:
        plip_blocks=[]
        if plip_rows:
            plip_blocks.append(table([t("构象","Pose"),t("方法","Method"),t("执行状态","Execution status"),t("记录数","Records")],plip_rows))
        native=status.get("native") or {}
        experiment=status.get("experimental") or {}
        if native and not any(row["method"]=="NEW_PLIP" for row in s["results"]):
            plip_blocks.append(paragraph(t("Native 方法状态","Native method status")+" · "+str(native.get("state") or native.get("status") or _value(None,lang))))
            if native.get("reason"):
                plip_blocks.append(paragraph(str(native["reason"])))
        if experiment.get("reason"):
            plip_blocks.append(paragraph(t("实验参考","Experimental reference")+" · "+experiment["reason"]))
        if status and status.get("paired_jaccard") is None:
            plip_blocks.append(paragraph(t("双边 PLIP Jaccard 无可报告数值。","No paired PLIP Jaccard is reportable.")))
        sections.append(section("S4",t("化学相互作用及方法限制","Chemical interactions and method limitations"),*plip_blocks))
    return title,sections


def _archive(s, key, pairs, stored, lang, read_blob):
    t=lambda zh,en: zh if lang=="zh" else en
    val=lambda value:_value(value,lang)
    names=_name_index(s)
    title = s["study"]["display_name"]+" · "+t("结合预测证据档案","Binding prediction evidence archive")
    headers=[t("字段","Field"),t("已冻结值或索引","Frozen value or index")]
    def record(items):
        return table(headers,[(key,val(value)) for key,value in items],[3,7])
    def label(text):
        return ("label",text)
    identity=[record([("Research ID",s["research_id"]),("UniProt",s["study"]["target_accession"]),
                      (t("物种","Species"),s["study"]["species"]),(t("研究目标","Objective"),s["study"].get("objective"))])]
    values=[]
    inputs=[]
    for r in s["runs"]:
        head=f"{r['ligand_name']} · Seed {val(r.get('seed'))}"
        identity.extend([label(head),record([("Run ID",r["id"]),("Molecule ID",r.get("molecule_id")),
           ("InChIKey",r["full_inchikey"]),("Construct ID",r.get("construct_id")),
           (t("序列 SHA-256","Sequence SHA-256"),r.get("sequence_sha256")),
           (t("协议 SHA-256","Comparison protocol SHA-256"),r.get("comparison_protocol")),
           (t("执行来源","Execution source"),r.get("adapter")),
           (t("模型版本","Model version"),r.get("model_version")),
           ("Attempt", (r.get("execution_evidence") or {}).get("attempt_id", r.get("external_job_id"))),
           (t("结果来源","Result provenance"),r.get("result_provenance",r.get("provenance")))] )])
        execution=r.get("execution_evidence") or {}
        if execution:
            identity.append(record([("Requested Seed",r.get("requested_seed")),("Executed Seed",r.get("executed_seed")),
                ("Verified result Seed",r.get("verified_result_seed")),("Execution receipt SHA-256",execution.get("receipt_sha256")),
                ("Checkpoint SHA-256",execution.get("checkpoint_sha256"))]))
        for pose in r.get("poses",[]):
            identity.append(record([("Pose ID",pose.get("pose_id")),("Layer",pose.get("layer")),
              ("Sample",pose.get("sample_index")),("Affinity association",pose.get("affinity_association")),
              ("Coordinates SHA-256",pose.get("coordinates_sha256",pose.get("structure_sha256")))]))
        affinity=r.get("affinity") or {}
        conf=bound_structure_confidence(r)
        metric=[("Seed",r.get("seed")),("Model-predicted IC50-like / nM",affinity.get("ic50_like_nm")),
           ("Model-predicted IC50-like / µM",affinity.get("ic50_like_um")),("pIC50-like",affinity.get("pic50_like")),
           ("Affinity units",affinity.get("units")),("Confidence scope",r.get("confidence_scope")),
           ("Selected iPTM",bound_iptm(r)),("Structure confidence",conf.get("confidence_score")),
           ("Ligand iPTM",conf.get("ligand_iptm"))]
        metric.extend((f"Affinity · {k}",v) for k,v in (affinity.get("raw") or {}).items())
        values.extend([label(head),record(metric)])
        if r.get("limitations"):
            values.append(paragraph(t("适用限制","Limitations")+" · "+" / ".join(r["limitations"])))
        for slot,sha in r.get("artifacts",{}).items():
            if isinstance(sha,str):
                inputs.append([r['ligand_name']+" · "+str(r.get('seed')),slot,sha])
    for ref in s.get("experimental_references",[]):
        identity.extend([label(ref["label"]),record([("Pose ID",ref["pose_id"]),("InChIKey",ref.get("ligand_inchikey")),
             ("Structure SHA-256",ref.get("source_sha256")),("Ligand SHA-256",ref.get("ligand_sha256")),
             ("Canonical mapping",ref.get("mapping_evidence"))])])
    for edge in s.get("lineage",[]):
        identity.extend([label(t("已登记母子关系","Registered molecular lineage")),
                         record([("Parent",edge.get("parent")),("Parent ID",edge.get("parent_id")),
                                 ("Child",edge.get("child")),("Child ID",edge.get("child_id")),
                                 ("Edit SHA-256",edge.get("edit_sha256")),("Source SHA-256",edge.get("source_sha256"))])])
    if s.get("summaries"):
        values.append(label(t("可比 Seed 分组","Comparable Seed groups")))
        for summary in s["summaries"]:
            count=summary.get("valid_seed_count",0)
            rows=[("InChIKey",summary["full_inchikey"]),("Protocol",summary.get("comparison_protocol")),
                  ("Valid Seeds",summary.get("seeds")),("Count",count),
                  ("Ambiguous Seeds",summary.get("ambiguous_seeds")),("Missing Seeds",summary.get("missing_registered_seeds"))]
            if count>=2:
                rows.extend((title,summary.get(k)) for title,k in [("Median / nM","median_ic50_like_nm"),("Minimum / nM","minimum_ic50_like_nm"),("Maximum / nM","maximum_ic50_like_nm")])
            values.append(record(rows))
    align=[]
    for f in s["alignments"]:
        align.extend([label(f["mode"]+" · "+f["id"]),record([("Method",f.get("method_version")),
            ("Anchor",f.get("anchor_id")),("Region source",f.get("region_source")),
            ("Pocket radius / Å",f.get("pocket_region_angstrom")),("Metrics SHA-256",f.get("metrics_sha256")),
            ("Metrics file",f"evidence/alignments/{f['id']}.json"),("Transform convention",f.get("convention"))])])
        for pose,fit in f.get("fit_summary",{}).items():
            align.append(record([("Pose",names.get(pose,pose)),("Pose ID",pose),("Cα count",fit.get("fit_count")),
                ("Coverage",fit.get("coverage")),("RMSD / Å",fit.get("rmsd_angstrom")),
                ("Coordinates SHA-256",f.get("coordinates",{}).get(pose)),("Canonical mapping",f.get("mapping_evidence",{}).get(pose))]))
        if f.get("spatial_metrics"):
            align.append(label(t("锚点框架中的配体几何","Ligand geometry in the anchor frame")))
            for comparison in f["spatial_metrics"]:
                align.append(record([("Left Pose ID",comparison.get("left")),("Right Pose ID",comparison.get("right")),
                      ("Centroid distance / Å",comparison.get("centroid_distance_angstrom")),
                      ("Mapped ligand RMSD / Å",comparison.get("mapped_rmsd_angstrom")),
                      ("Mapping status",comparison.get("mapping_status")),
                      ("Occupancy overlap · 0.5 Å",comparison.get("occupancy",{}).get("0.5",{}).get("value"))]))
    compare=[]
    for row,v in pairs:
        left,right=v.get("left") or {},v.get("right") or {}
        union=v.get("union_size")
        jac=v.get("jaccard")
        jtext=val(jac) if jac is not None else (t("未定义（空并集）","Undefined (empty union)") if union==0 and v.get('status')=='COMPUTED' else t("不可用","Unavailable"))
        cutoff = (str(row['threshold'])+" Å") if row.get("threshold") is not None else row["method"]
        compare.extend([label(f"{names.get(row['left_pose'],row['left_pose'])} / {names.get(row['right_pose'],row['right_pose'])} · {cutoff}"),
         record([("Pair ID",row["id"]),("Method",row["method"]),("Status",v.get("status")),("Reason",v.get("reason")),
                 ("Left Pose ID",row["left_pose"]),("Right Pose ID",row["right_pose"]),
                 ("Common decidable domain",_positions(v["common_coverage"]) if v.get("common_coverage") is not None else None),
                 ("Cutoff / Å",row.get("threshold")),("Intersection",v.get("intersection_size")),("Union",union),("Jaccard",jtext),
                 ("Union positions",_positions(v["union"]) if v.get("union") is not None else None),
                 ("Shared",_positions(v["shared"]) if v.get("shared") is not None else None),
                 ("Left only",_positions(left["only"]) if left.get("only") is not None else None),
                 ("Right only",_positions(right["only"]) if right.get("only") is not None else None),
                 ("Artifact SHA-256",row["artifact_hash"]),("Evidence file",f"evidence/pairs/{row['id']}.json")])])
    for g in s.get("groups",[]):
        compare.append(record([("Group ID",g.get("id")),("Method",g.get("method")),("Pose IDs",g.get("pose_ids")),
            ("Artifact SHA-256",g.get("artifact_hash")),("Evidence file",f"evidence/groups/{g['id']}.json")]))
    plip=[]
    for row in s["results"]:
        if "PLIP" not in row["method"]:
            continue
        result=json.loads(read_blob(row["artifact_hash"]))
        if result.get("pose_id")!=row["pose_id"] or result.get("research_id")!=s["research_id"]:
            raise ValueError("PLIP artifact does not match the frozen pose and study")
        xml=result.get("xml_sha256")
        raw_url=f"/api/v1/researches/{s['research_id']}/cpu/binding-predictions/analysis-jobs/analyses/{row['id']}/interaction-xml" if row["method"]=="NEW_PLIP" and xml else None
        plip.extend([label(names.get(row["pose_id"],row["pose_id"])),record([("Result ID",row["id"]),("Pose ID",row["pose_id"]),
                       ("Method",row["method"]),("Status",result.get("status")),("Provenance",row.get("provenance")),
                       ("Instance",result.get("ligand_instance")),("Contact records",len(result["contacts"]) if "contacts" in result else None),
                       ("XML SHA-256",xml),("Native XML download path",raw_url),("Result SHA-256",row["artifact_hash"]),
                       ("Evidence file",f"evidence/results/{row['id']}.json")])])
    state=s.get("plip_status",{})
    if state:
        exp=state.get("experimental") or {}
        plip.append(record([("Experimental status",exp.get("status")),("Experimental limitation",exp.get("reason")),
             ("Experimental manifest SHA-256",exp.get("manifest_sha256")),
             ("Paired PLIP Jaccard",state.get("paired_jaccard") if state.get("paired_jaccard") is not None else t("无可报告数值","No reportable value"))]))
    sources=[record([("Snapshot SHA-256",key),("Snapshot schema",s["version"]),("Source build",s.get("runtime_commit")),
                     ("Figure version",s.get("figure_version")),("Report template",TEMPLATE_VERSION),
                     ("Snapshot","evidence/snapshot.json"),("Manifest","FIGURE_MANIFEST.json")])]
    for e in s.get("evidence",[]):
        sources.extend([label(str(e.get("molecule", ""))+" · "+str(e.get("kind",""))),record([
            ("Source ID",e.get("id")),("Status",e.get("status")),("Model",e.get("model")),
            ("Source SHA-256",e.get("source_sha256")),("Validity SHA-256",e.get("validity_sha256"))])])
        if e.get("status")=="HISTORICAL_SOURCE_VERIFIED":
            if e.get("values"):
                sources.append(record(e["values"].items()))
            if e.get("endpoints"):
                sources.append(table([t("端点","Endpoint"),t("值","Value"),t("单位","Unit"),t("适用性","Applicability")],
                    [[v.get("endpoint"),val(v.get("value")),val(v.get("unit")),val(v.get("applicability"))] for v in e["endpoints"]],[2.5,2,2,3.5]))
    if stored:
        fig_rows=[[name,ext,sha] for name,fig in stored.items() for ext,sha in fig["hashes"].items()]
        sources.extend([label(t("图件与素材包索引","Figures and materials index")),
              table([t("图名（figures/）","Name (figures/)"),t("格式","Format"),"SHA-256"],fig_rows,[2.5,1,6.5])])
    if inputs:
        sources.extend([label(t("各 Run 的原件索引","Original run artifact index")),table(["Run","Slot","SHA-256"],inputs,[2,2,6])])
    missing=paragraph(t("快照未收录此类结果。","The snapshot contains no result of this type."))
    return title, [section("E1",t("E1　研究对象与来源","E1   Study objects and provenance"),*identity),
        section("E2",t("E2　预测值与模型层级","E2   Predictions and model scope"),*(values or [missing])),
        section("E3",t("E3　坐标框架与拟合","E3   Coordinate frames and receptor fits"),*(align or [missing])),
        section("E4",t("E4　接触、阈值与可判定域","E4   Contacts, thresholds and decidable domain"),*(compare or [missing])),
        section("E5",t("E5　PLIP、原始 XML 与限制","E5   PLIP, original XML and limitations"),*(plip or [missing])),
        section("E6",t("E6　版本、文件与哈希","E6   Versions, files and hashes"),*sources)]


def render_visual_documents(snap, key, pairs, stored, get_blob):
    """Read only frozen data and figure bytes. Never registers an object or runs an analysis."""
    if hashlib.sha256(_encode(snap)).hexdigest()!=key:
        raise ValueError("Snapshot hash mismatch")
    def verified_blob(digest):
        data=get_blob(digest)
        if hashlib.sha256(data).hexdigest()!=digest:
            raise ValueError("Frozen report artifact hash mismatch: "+str(digest))
        return data
    verified_pairs=[]
    for row in snap["pairs"]:
        payload=json.loads(verified_blob(row["artifact_hash"]))
        if (payload.get("research_id")!=snap["research_id"] or payload.get("method") != row["method"]
                or payload["left"].get("pose_id")!=row["left_pose"] or payload["right"].get("pose_id")!=row["right_pose"]):
            raise ValueError("Frozen comparison source mismatch")
        verified_pairs.append((row,payload))
    if list(pairs)!=verified_pairs:
        raise ValueError("Export comparison payload differs from frozen source")
    single=None
    if _single_pair_shape(snap):
        single=single_pair_summary(_pair_reader(snap,key,stored,verified_blob),key)
    documents={}
    for lang in ("zh","en"):
        documents[lang]={}
        if single and lang=="zh":
            data,images,_=single
            documents[lang]["summary"]={"html":render_visual_summary_html(data,images),"pdf":render_visual_summary_pdf(data,images)}
        else:
            title, sections=_mixed_english(single[0],single[1],snap) if single else _summary(snap,verified_pairs,stored,lang,verified_blob)
            documents[lang]["summary"]={"html":html_report(title,lang,sections,key,TEMPLATE_VERSION,False),
                "pdf":pdf_report(title,lang,sections,key,TEMPLATE_VERSION,False)}
        title,sections=_archive(snap,key,verified_pairs,stored,lang,verified_blob)
        documents[lang]["archive"]={"html":html_report(title,lang,sections,key,TEMPLATE_VERSION,True),
            "pdf":pdf_report(title,lang,sections,key,TEMPLATE_VERSION,True)}
    return documents
