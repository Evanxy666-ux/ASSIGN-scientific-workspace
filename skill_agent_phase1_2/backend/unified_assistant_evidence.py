"""Bounded scientific observations shared by the unified research assistant."""
import hashlib
import json
from urllib.parse import urlencode
from uuid import UUID

from fastapi import HTTPException

from . import m21_study_views as views, m2_prediction_results, research_management
from ..scientific.contracts import digest
from ..scientific.geometry_contacts import THRESHOLDS

KINDS = {"runs":"M2_PREDICTION_RUN", "pairs":"M2_CONTACT_PAIR", "frames":"M2_ALIGNMENT_FRAME",
         "results":"M2_CONTACT_RESULT", "reports":"M2_OUTPUT_SNAPSHOT"}


LIMIT = 24


def href(rid, tab, **args):
    return "/binding-predictions?" + urlencode({"study":str(UUID(str(rid))), "bpTab":tab,
                                                **{k:v for k,v in args.items() if v is not None}})


def study_rows(c, rid, key):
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


def observation(label, link, source, domain, statements):
    """Each atom is one independently supportable proposition, not a paragraph."""
    statements = list(dict.fromkeys(s for s in statements if s))
    entry = fact(label, " ".join(statements), link, source)
    return {**entry, "domain": domain, "statements": statements}


def artifact(loader, key, rid):
    raw = loader(key)
    if hashlib.sha256(raw).hexdigest() != key:
        raise HTTPException(409, "AGENT_ARTIFACT_HASH_MISMATCH")
    blob = json.loads(raw)
    if str(blob.get("research_id")) != str(rid):
        raise HTTPException(409, "AGENT_ARTIFACT_RESEARCH_MISMATCH")
    return blob


def run_observations(c, rid, tool, focus):
    rows, cut = study_rows(c, rid, "runs")
    if focus:
        rows = [r for r in rows if r["id"] == focus["run_id"] and
                any(p.get("pose_id") == focus["pose_id"] for p in r.get("poses", []))]
        if not rows:
            raise HTTPException(409, "AGENT_BOUND_RUN_UNAVAILABLE")
    runs = [m2_prediction_results.qualified_read(r) for r in rows]
    entries = []
    if tool == "seed_comparison":
        # Incomplete cohorts cannot establish an across-seed distribution.
        if cut and not focus:
            return [], True
        summaries = views.overview_summaries(runs)
        identities = {r.get("full_inchikey") for r in runs}
        if runs and None not in identities and len(identities)==len(summaries):
            names = {r["id"]:r["ligand_name"] for r in runs}
            sample = [s["valid_seed_count"] for s in summaries]
            if all(s["valid_seed_count"] >= 2 and not s.get("ambiguous_seeds") and
                   len(s["run_ids"])==len(s["seeds"]) for s in summaries):
                stats = [f"本研究有 {len(identities)} 个分子、{len(runs)} 个已登记预测 Run。"]
                if len(set(sample)) == 1:
                    stats.append(f"这 {len(identities)} 个分子各有 {sample[0]} 个不同且可比的已知 Seed。")
                else:
                    stats += [f"{names[s['run_ids'][0]]} 有 {s['valid_seed_count']} 个不同且可比的已知 Seed。"
                              for s in summaries]
                entries.append(observation("跨分子预测概况",href(rid,"overview"),
                                           {"summaries":summaries,"run_ids":[r["id"] for r in runs]},
                                           "cohort",stats))
        for s in summaries:
            row = next(r for r in runs if r["id"] in s["run_ids"])
            name = row["ligand_name"]
            n = s["valid_seed_count"]
            note = [f"{name} 有 {n} 个可比的已知 Seed。"]
            if n >= 2:
                seeds = "、".join(map(str, s["seeds"]))
                note.extend([f"{name} 的可比 Seed 为 {seeds}。",
                             f"{name} 的跨 Seed 模型预测 IC50-like 中位数为 {s['median_ic50_like_nm']:.4g} nM。",
                             f"{name} 的跨 Seed 模型预测 IC50-like 范围为 {s['minimum_ic50_like_nm']:.4g}–{s['maximum_ic50_like_nm']:.4g} nM。"])
            else:
                note.append(f"{name} 的登记结果无法评估跨 Seed 波动。")
            entries.append(observation(name, href(rid, "overview", bpMolecule=row["molecule_id"]),
                                       s, "seeds", note))
    else:
        for row in runs:
            card = views.run_card(row)
            name, seed = card["ligand_name"], card.get("seed")
            prefix = f"{name}（Seed {seed if seed is not None else '未知'}）"
            val = card.get("concentration")
            if val is None or row.get("qualifications", {}).get("affinity") != "QUALIFIED":
                notes = [f"{prefix} 无可报告的已核单位浓度。"]
            else:
                scale = "Run 级" if card.get("adapter") == "BOLTZ_NATIVE_V1" else ""
                notes = [f"{prefix} 的{scale}模型预测 IC50-like 为 {val:.4g} nM。",
                         f"{prefix} 的模型预测无法单独证实实验活性。"]
            pid = card.get("pose_id")
            if focus:
                pid = focus["pose_id"]
            if pid and pid not in {p["pose_id"] for p in card["poses"]}:
                raise HTTPException(409, "AGENT_POSE_ASSOCIATION_MISMATCH")
            link = href(rid, "structure", bpLeftPose=pid, bpPose=pid, bpMode="separate",
                            bpSeed=seed, bpMolecule=card["molecule_id"]) if pid else href(
                                rid, "overview", bpMolecule=card["molecule_id"], bpSeed=seed)
            entries.append(observation(name, link, card, "affinity", notes))
        if runs and not cut and len({r.get("seed") for r in runs}) == 1 and runs[0].get("seed") is not None:
            name = runs[0]["ligand_name"] if focus else "本研究"
            entries.append(observation(name, href(rid, "overview", bpMolecule=runs[0]["molecule_id"] if focus else None),
                                       [r["id"] for r in runs], "seeds",
                                       [f"{name} 的已登记预测只有 1 个已知 Seed，无法评估跨 Seed 波动。"]))
    return entries, cut


def published_documents(files, loader):
    """Enumerate logical export slots and hash their bytes one at a time."""
    verified = {}
    for lang in ("zh","en"):
        for kind in ("summary","archive"):
            for fmt in ("html","pdf"):
                group = ((files or {}).get(lang) or {}).get(kind) or {}
                key = group.get(fmt)
                if key is None:
                    continue
                raw = loader(key)
                if hashlib.sha256(raw).hexdigest() != key:
                    raise HTTPException(409,"AGENT_REPORT_DOCUMENT_HASH_MISMATCH")
                verified[f"{lang}/{kind}/{fmt}"] = key
    return verified


def report_observations(c, rid, focus, load):
    rows, cut = study_rows(c, rid, "reports")
    out = []
    for row in rows:
        snap = artifact(load, row["snapshot_sha256"], rid)
        runs, frames = snap["runs"], snap.get("alignments", [])
        if focus:
            poses = {focus["pose_id"], focus["reference_pose_id"]}
            if ([r["id"] for r in runs] != [focus["run_id"]] or
                [r["pose_id"] for r in snap.get("experimental_references", [])] != [focus["reference_pose_id"]] or
                not any(set(f.get("coordinates", {})) == poses for f in frames)):
                continue
        link = href(rid, "outputs", bpSnapshot=row["id"])
        src = {"id": row["id"], "snapshot_sha256": row["snapshot_sha256"]}
        name = "本配对" if focus else "本研究"
        notes = [f"{name}已保存的科研报告包含 {len(runs)} 个 Run 和 {row['figure_count']} 项图件。"]
        methods = sorted({f["mode"] for f in frames if f.get("mode") in {"GLOBAL", "POCKET"}})
        if methods:
            notes.append(f"{name}的已保存报告收录了 {'、'.join(methods)} 受体拟合。")
        files = row.get("reports")
        if isinstance(files,dict):
            verified = published_documents(files,load)
            src["documents"] = verified
            if verified:
                notes.append(f"{name}的科研报告有 {len(verified)} 份可核对的导出文件。")
            if len(verified)==8:
                notes.append(f"{name}的科研摘要与证据档案均有中英文 HTML 和 PDF。")
        out.append(observation("已保存的科研报告", link, src, "report", notes))
    if not out and not cut:
        out.append(observation("报告缺口", href(rid, "outputs"), [str(rid), focus, "reports"],
                               "report", [("该配对" if focus else "本研究")+"尚未登记结合预测科研报告快照。"]))
    return out, cut


def pair_observations(c, rid, focus, load):
    poses = {focus["pose_id"], focus["reference_pose_id"]} if focus else None
    registered_seeds = {}
    run_rows, run_cut = study_rows(c, rid, "runs")
    for run in run_rows:
        for pid in [run.get("pose_id"), *(p.get("pose_id") for p in run.get("poses", []))]:
            if pid:
                registered_seeds.setdefault(pid, set()).add(run.get("seed"))
    out, done, found = [], set(), set()
    truncated = False
    for kind in ("pairs", "results", "frames"):
        rows, cut = study_rows(c, rid, kind)
        truncated |= cut
        for row in rows:
            if kind == "pairs":
                left, right = row["left_pose"], row["right_pose"]
                if poses and {left, right} != poses:
                    continue
                blob = artifact(load, row["artifact_hash"], rid)
                sides = [blob.get(k) or {} for k in ("left", "right")]
                if {s.get("pose_id") for s in sides} != {left, right}:
                    raise HTTPException(409, "AGENT_PAIR_BINDING_MISMATCH")
                labels = [s.get("label") or s.get("pose_label") for s in sides]
                if not all(labels):
                    # Some legacy comparison records carry labels on registered poses only.
                    records = c.execute("SELECT id,metadata FROM input_batches WHERE research_id=%s AND "
                                        "id=ANY(%s::uuid[]) AND kind='CPU_POSE_EVIDENCE'", (rid,[left, right])).fetchall()
                    names = {str(r["id"]): r["metadata"].get("label") for r in records}
                    labels = [lab or names.get(s["pose_id"]) for s,lab in zip(sides, labels)]
                if not all(labels):
                    truncated = True
                    continue
                name = " 与 ".join(labels)
                threshold, method = row.get("threshold"), row["method"]
                j = blob.get("jaccard")
                descriptor = f"{threshold:g} Å 重原子距离" if threshold is not None else "PLIP"
                if threshold is not None:
                    found.add(threshold)
                prefix = f"{name}的{descriptor}"
                statements = [f"{prefix}接触交集/并集为 {blob['intersection_size']}/{blob['union_size']}。",
                              f"{prefix}共同可判定位点为 {len(blob['common_coverage'])} 个。",
                              f"{prefix} Jaccard " + ("未定义。" if j is None else f"为 {j:.4f}。")]
                seeds = registered_seeds.get(left,set()) | registered_seeds.get(right,set())
                if not focus and (run_cut or len(seeds)!=1 or None in seeds or
                                  not registered_seeds.get(left) or not registered_seeds.get(right)):
                    # The real historical residue view cannot select this evidence without a unique Seed.
                    truncated = True
                    continue
                link = href(rid, "residues", bpContactJob=row.get("job_id"), bpMethod=method,
                                bpThreshold=f"{threshold:g}" if threshold is not None else None,
                                bpPair=left+"|"+right, bpSeed=next(iter(seeds)) if len(seeds)==1 else None)
                entry = observation(descriptor, link, row, "contacts", statements)
                entry["threshold"] = threshold
            elif kind == "results":
                if row.get("method") != "NEW_PLIP" or (focus and row.get("pose_id") != focus["pose_id"]):
                    continue
                blob = artifact(load, row["artifact_hash"], rid)
                if blob.get("pose_id") != row.get("pose_id") or not isinstance(blob.get("contacts"), list):
                    raise HTTPException(409, "AGENT_PLIP_BINDING_MISMATCH")
                label = blob.get("pose_label") or "已登记构象"
                note = f"{label}的 PLIP 实际计算记录 {len(blob['contacts'])} 项相互作用。"
                link = f"/api/v1/researches/{rid}/cpu/binding-predictions/analysis-jobs/analyses/{row['id']}/interaction-xml"
                entry = observation(label, link, row, "plip", [note])
                done.add("PLIP")
            else:
                coords, anchor = row.get("coordinates", {}), row.get("anchor_id")
                if row.get("status") != "COMPLETED" or (focus and (set(coords) != poses or anchor != focus["reference_pose_id"])):
                    continue
                mode, notes = row["mode"], []
                for pid, fit in row.get("fit_summary", {}).items():
                    if pid == anchor or pid not in coords or not isinstance(fit.get("rmsd_angstrom"), (int, float)):
                        continue
                    label = (row.get("inputs", {}).get(pid) or {}).get("label") or ""
                    anchor_name = (row.get("inputs", {}).get(anchor) or {}).get("label")
                    prefix = f"{label} 与 {anchor_name} 的 " if label and anchor_name else (f"{label} 的 " if label else "")
                    notes.append(f"{prefix}{mode} 受体拟合使用 {fit['fit_count']} 个 Cα，RMSD 为 {fit['rmsd_angstrom']:.3f} Å。")
                if not notes:
                    continue
                notes.append(f"{mode} 受体拟合的 RMSD 无法单独证实配体结合模式。")
                entry = observation(mode, href(rid, "structure", bpFrame=row["id"], bpFrameMode=mode,
                                                   bpMode="overlay"), row, "fit", notes)
                done.add(mode)
            out.append(entry)
    if focus:
        # The reference measurement lives in the experimental methods ledger, outside the
        # Native comparison jobs. Resolve it against the frozen view's own blob loader.
        pid = focus["reference_pose_id"]
        records = c.execute(
            "WITH review AS (SELECT id,metadata FROM input_batches WHERE research_id=%s "
            "AND kind='CPU_POSE_METHOD_REVIEW' AND metadata->>'pose_id'=%s "
            "AND metadata->>'method'='HEAVY_ATOM_DISTANCE' ORDER BY created_at DESC,id DESC LIMIT 1) "
            "SELECT a.metadata AS result FROM input_batches a JOIN review r "
            "ON a.metadata->>'review_id'=r.id::text AND a.metadata->>'manifest_sha256'=r.metadata->>'manifest_sha256' "
            "WHERE a.kind='CPU_POSE_METHOD_RESULT' AND a.research_id=%s AND a.metadata->>'pose_id'=%s "
            "AND a.metadata->>'method'='HEAVY_ATOM_DISTANCE' AND a.metadata->>'status'='COMPUTED' "
            "AND a.metadata->>'source_type'='EXPERIMENTAL_COMPLEX' AND r.metadata->>'status'='QUALIFIED' LIMIT 2",
            (rid, pid, rid, pid)).fetchall()
        if len(records) == 1:
            result = records[0]["result"]
            stored = artifact(load, result["result_sha256"], rid)
            if stored != {k:v for k,v in result.items() if k not in {"id","result_sha256"}}:
                raise HTTPException(409, "METHOD_RESULT_ARTIFACT_DRIFT")
            label = result["pose_label"]
            out.append(observation(label, f"/api/v1/researches/{rid}/cpu/poses/{pid}/analyses",
                                   [result["id"], result["review_id"], result["manifest_sha256"], result["result_sha256"]],
                                   "reference_distance", [f"{label}实验侧已有通过方法审查的重原子距离结果。"]))
        reviews = c.execute("SELECT r.metadata AS review,p.metadata->>'label' AS label FROM input_batches r "
                            "JOIN input_batches p ON p.research_id=r.research_id AND p.kind='CPU_POSE_EVIDENCE' "
                            "AND p.id::text=r.metadata->>'pose_id' WHERE r.research_id=%s "
                            "AND p.id=%s AND r.kind='CPU_POSE_METHOD_REVIEW' "
                            "AND r.metadata->>'method'='PLIP_CHEMICAL' ORDER BY r.created_at DESC,r.id DESC LIMIT 1",
                            (rid,focus["reference_pose_id"])).fetchone()
        if reviews and reviews["review"].get("status") == "BLOCKED":
            label = reviews["label"] or "实验参考"
            out.append(observation(label, f"/api/v1/researches/{rid}/cpu/poses/{focus['reference_pose_id']}/analyses",
                                   reviews["review"], "plip_limit", [f"{label}实验侧 PLIP 资格受限，双边 PLIP Jaccard 无可报告数值。"]))
        if not truncated:
            missing = sorted(set(THRESHOLDS) - found)
            if missing:
                out.append(observation("距离比较缺口", href(rid,"residues"), [str(rid),focus,missing], "contacts",
                                       [f"该配对尚缺 {','.join(f'{t:g}' for t in missing)} Å 重原子距离阈值结果。"]))
            for method,domain in (("PLIP","plip"), ("GLOBAL","fit"), ("POCKET","fit")):
                if method not in done:
                    out.append(observation(method+"缺口", href(rid,"residues" if domain=="plip" else "structure"),
                                           [str(rid),focus,method],domain,[f"该配对的 {method} 正式结果尚未登记。"]))
    # Retain scarce structure/method records and a breadth of observed distances before the source cap.
    priority=[e for e in out if e["domain"] in {"plip_limit","fit","plip"}]
    comparisons={}
    for e in out:
        if e["domain"] not in {"plip_limit","fit","plip"}:
            comparisons.setdefault(e.get("threshold"),[]).append(e)
    out=priority+[bucket[i] for i in range(max(map(len,comparisons.values()),default=0))
                  for bucket in comparisons.values() if i<len(bucket)]
    return out, truncated
