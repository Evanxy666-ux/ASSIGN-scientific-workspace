"""Research and screening scoped, immutable source and structural evidence for study exports."""
from . import cpu_pose_evidence, cpu_references


def freeze(conn, rid, version_id):
    collected = {
        "references": cpu_references.report_evidence(conn, rid, version_id),
        "structures": cpu_pose_evidence.report_evidence(conn, rid, version_id),
    }
    return {key: value for key, value in collected.items() if value}


def append_tables(tables, snap, tr):
    evidence = snap.get("scientific_evidence", {})
    references = evidence.get("references", {})
    structures = evidence.get("structures", {})

    def table(columns, rows):
        if rows:
            tables.append((columns, rows))

    table(["PMID", "DOI", tr("题名", "Title"), tr("证据层级", "Evidence level")],
          [[p.get("pmid"), p.get("doi"), p.get("title"), p.get("evidence_level")]
           for p in references.get("papers", [])])
    table([tr("文献报告的化合物", "Literature-only compound"), tr("端点", "Endpoint"),
           tr("摘要报告值", "Abstract-reported value"), tr("单位", "Unit"), "PMID", tr("结构资格", "Identity status")],
          [[r["name"], r["reported_endpoint"], r["reported_value"], r["units"], r["pmid"], r["identity_status"]]
           for r in references.get("provisional_evidence", [])])
    table([tr("机制对照", "Mechanism control"), tr("药理机制", "Mechanism"), tr("比较资格", "Comparison eligibility")],
          [[r["name"], r["mechanism"], r["qualification"]] for r in references.get("mechanism_controls", [])])
    assays = []
    identities = []
    for ref in references.get("references", []):
        name = ref["name"]
        identities.append([name, ref.get("mechanism"), ref.get("role"),
                           ref.get("identity", {}).get("full_inchikey")])
        for row in ref.get("assays", []):
            assays.append([name, row.get("endpoint"), row.get("relation"), row.get("value"),
                           row.get("units", row.get("unit")), row.get("system"), row.get("source_url")])
    table([tr("参考物", "Reference"), tr("机制", "Mechanism"), tr("角色", "Role"), "InChIKey"], identities)
    table([tr("受试化合物", "Test compound"), tr("端点", "Endpoint"), tr("关系", "Relation"),
           tr("值", "Value"), tr("单位", "Unit"), tr("测定体系", "Assay"), tr("来源", "Source")], assays)
    table([tr("参考物", "Reference"), tr("比较分子", "Comparison molecule"), "Morgan Tanimoto"],
          [[r.get("reference_id"), r.get("identity_hash"), r.get("similarity")]
           for r in references.get("comparisons", [])])
    props, endpoints = [], []
    for pair in references.get("comparisons", []):
        names = [pair.get("reference_name") or pair.get("reference_id"),
                 pair.get("subject_name") or pair.get("identity_hash")]
        for prop in pair.get("properties", []):
            props.append([*names, prop.get("label"), prop.get("unit"), prop.get("reference"),
                          prop.get("subject"), prop.get("delta")])
    for ref in references.get("references", []):
        result = ref.get("admet") or {}
        for row in result.get("endpoints", []):
            endpoints.append([ref["name"], row.get("endpoint_id"), row.get("value"), row.get("units"),
                              row.get("status"), result.get("model_version")])
    table([tr("参考物", "Reference compound"), tr("候选", "Subject"), tr("性质", "Descriptor"),
           tr("单位", "Unit"), tr("参考值", "Reference value"), tr("候选值", "Subject value"),
           tr("候选减参考", "Subject minus reference")], props)
    table([tr("参考物", "Reference"), "ADMET", tr("原值", "Raw prediction"), tr("单位", "Unit"),
           tr("资格", "Qualification"), tr("模型版本", "Model version")], endpoints)
    poses = structures.get("poses", [])
    table([tr("构象", "Pose"), tr("配体", "Ligand"), tr("结构来源", "Structure origin"),
           tr("科研资格", "Qualification"), tr("证据来源", "Provenance")],
          [[p.get("label"), p.get("ligand_name"), p.get("source_type"), p.get("scientific_status"),
            p.get("provenance")] for p in poses])
    pose_keys = {p.get("ligand_inchikey") for p in poses}
    for_pair = [[m.get("name"), m.get("identity", {}).get("full_inchikey"),
                 tr("有归属的结构", "Linked structure") if m.get("identity", {}).get("full_inchikey") in pose_keys
                 else tr("尚无归属明确的复合物", "No qualified complex for this molecule")]
                for m in references.get("subjects", [])]
    table([tr("研究分子", "Study molecule"), "InChIKey", tr("复合物证据", "Complex evidence")], for_pair)
    contact_rows = []
    for pose in poses:
        for row in pose.get("contacts", []):
            contact_rows.append([pose.get("label"), row.get("chain", row.get("chain_id")),
                                 row.get("canonical_position"), row.get("aa"), row.get("interaction_type")])
    table([tr("构象", "Pose"), tr("链", "Chain"), tr("序列位置", "Canonical position"),
           tr("残基", "Residue"), tr("接触类型", "Contact type")], contact_rows)
    table([tr("配对", "Pair"), tr("交集", "Intersection"), tr("并集", "Union"), "Jaccard"],
          [[str(c.get("input_ids")), c.get("intersection_size"), c.get("union_size"), c.get("j_res")]
           for c in structures.get("comparisons", [])])
    table([tr("证据来源", "Source database"), "URL", "SHA-256"],
          [[s.get("source"), s.get("url"), s.get("sha256")] for s in references.get("sources", [])])
    notes = []
    for section in (references, structures):
        for item in section.get("limitations", []):
            if isinstance(item, str):
                notes.append(item)
            elif isinstance(item, dict):
                label = item.get("label") or item.get("source_id") or ""
                details = item.get("limitations") or [item.get("scientific_status") or ""]
                if isinstance(details, str):
                    details = [details]
                notes.extend(f"{label} · {text}" for text in details if text)
    if evidence:
        notes.append(tr("结构相似性和接触重叠不能证明活性或药理机制。仅同条件实验值可比较。",
                        "Similarity and contact overlap do not establish activity or mechanism. Compare assay values under matched conditions."))
    table([tr("科研限制", "Scientific limitations")], [[text] for text in notes])
