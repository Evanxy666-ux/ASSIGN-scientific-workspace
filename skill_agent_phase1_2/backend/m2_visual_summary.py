"""Read a frozen native/experimental evidence package for the Chinese layout preview."""

import hashlib
import io
import json
import math
from zipfile import ZipFile

from PIL import Image, ImageChops

from ..scientific.selected_pose import bound_structure_confidence


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _read(package, name, expected_hash=None):
    # Read only named members, never extract paths from an archive onto disk.
    if callable(package):
        data = package(name)
        _require(len(data) <= 64 * 1024 ** 2, f"Unexpected member size: {name}")
    else:
        info = package.getinfo(name)
        _require(info.file_size <= 64 * 1024 ** 2, f"Unexpected member size: {name}")
        data = package.read(info)
    if expected_hash:
        _require(_sha(data) == expected_hash, f"Frozen member hash mismatch: {name}")
    return data


def _only(values, label):
    if len(values) != 1:
        raise ValueError(f"Single-pair summary requires exactly one {label}")
    return values[0]


def _display_png(raw, figure, mode):
    with Image.open(io.BytesIO(raw)) as im:
        _require(im.format == "PNG" and im.size == (figure["width"], figure["height"]),
                 "Mol* PNG size or format mismatch")
        _require(im.width * im.height <= 24_000_000, "Unsupported capture dimensions")
        # Read visible ink against the white report background, including faint outlines.
        rgba = im.convert("RGBA")
        paper = Image.new("RGB", im.size, "white")
        paper.paste(rgba, mask=rgba.getchannel("A"))
        bounds = ImageChops.difference(paper, Image.new("RGB", im.size, "white")).getbbox()
        _require(bounds is not None, "Empty structural capture")
        left, top, right, bottom = bounds
        if mode == "GLOBAL":
            dx = math.ceil((right - left) * 0.05)
            dy = math.ceil((bottom - top) * 0.05)
            crop = (max(0, left - dx), max(0, top - dy),
                    min(im.width, right + dx), min(im.height, bottom + dy))
        else:
            crop = (0, 0, im.width, im.height)
        display = raw
        if crop != (0, 0, im.width, im.height):
            buf = io.BytesIO()
            im.crop(crop).save(buf, format="PNG")
            display = buf.getvalue()
        return display, {"original_size": list(im.size), "ink_bbox": list(bounds),
                         "crop_rect": list(crop), "source_png_sha256": _sha(raw),
                         "display_png_sha256": _sha(display)}


def _frames(package, snapshot, manifest, run, native, reference):
    _require(snapshot["figure_version"] == "assign.m2.figures.v1", "Unreviewed structural figure contract")
    members = {native["pose_id"], reference["pose_id"]}
    frames = {}
    images = {}
    evidence = {}
    for mode, view in (("GLOBAL", "whole"), ("POCKET", "pocket")):
        frame = _only([item for item in snapshot["alignments"] if item["mode"] == mode], mode)
        figure = snapshot["molstar"][view]
        hashes = manifest["figures"]["molstar-" + view]["hashes"]
        figure_meta = json.loads(_read(package, f"figures/molstar-{view}.json", hashes["json"]))
        _require(figure == figure_meta and figure["png_sha256"] == hashes["png"]
                 and figure["source"] == "CHROME_MOLSTAR_CAPTURE" and figure["view"] == view
                 and figure["renderer"] == "Mol* 5.13.1"
                 and figure["research_id"] == frame["research_id"] == snapshot["research_id"]
                 and figure["frame_id"] == frame["id"] and figure["coordinates"] == frame["coordinates"]
                 and figure["metrics_sha256"] == frame["metrics_sha256"]
                 and set(figure["pose_ids"]) == set(frame["inputs"]) == members,
                 "Capture is not bound to this pair and coordinate frame")
        n, r = frame["inputs"][native["pose_id"]], frame["inputs"][reference["pose_id"]]
        _require(r["role"] == "REFERENCE" and n["role"] == "PARENT"
                 and n["ligand_inchikey"] == run["full_inchikey"]
                 and r["ligand_inchikey"] == reference["ligand_inchikey"]
                 and r["id"] == frame["anchor_id"] and frame["status"] == "COMPLETED",
                 "Frame roles or identities do not match")
        _require(figure["visibility"] == {
            r["id"]: {"ligand": True, "protein": True, "surface": False},
            n["id"]: {"ligand": True, "protein": False, "surface": False},
        }, "This figure needs a different visibility legend")
        metrics = json.loads(_read(package, f"evidence/alignments/{frame['id']}.json", frame["metrics_sha256"]))
        fit = frame["fit_summary"][n["id"]]
        member = metrics["members"][n["id"]]
        _require(metrics["inputs"] == frame["inputs"] and metrics["mode"] == mode
                 and metrics["coordinates"] == frame["coordinates"]
                 and member["fit_count"] == fit["fit_count"]
                 and member["rmsd_angstrom"] == fit["rmsd_angstrom"],
                 "Saved fit and figure do not agree")
        if mode == "POCKET":
            _require(metrics["region_source"] == reference["pose_id"] and metrics["pocket_region_angstrom"] == 6.0,
                     "Pocket definition does not match the reference-centred 6 Å template")
        raw = _read(package, f"figures/molstar-{view}.png", figure["png_sha256"])
        images[mode], evidence[mode] = _display_png(raw, figure, mode)
        frames[mode] = {"id": frame["id"], "figure_id": figure["id"], "ca": fit["fit_count"],
                        "rmsd": f"{fit['rmsd_angstrom']:.3f}", "source": figure["png_sha256"]}
        evidence[mode].update(frame_id=frame["id"], figure_id=figure["id"],
                              capture_renderer=figure["renderer"], metrics_sha256=frame["metrics_sha256"],
                              coordinates=frame["coordinates"], visibility=figure["visibility"])
    _require(frames["GLOBAL"]["id"] != frames["POCKET"]["id"], "Two independent frames required")
    return frames, images, evidence


def _distance(package, snapshot, native_id, reference_id):
    thresholds = []
    selected = None
    for pair in sorted(snapshot["pairs"], key=lambda item: item["threshold"]):
        result = json.loads(_read(package, f"evidence/pairs/{pair['id']}.json", pair["artifact_hash"]))
        _require(result["research_id"] == snapshot["research_id"]
                 and result["status"] == "COMPUTED" and result["method"] == pair["method"] == "HEAVY_ATOM_DISTANCE"
                 and result["threshold"] == pair["threshold"]
                 and result["left"]["pose_id"] == pair["left_pose"] and result["right"]["pose_id"] == pair["right_pose"]
                 and {pair["left_pose"], pair["right_pose"]} == {native_id, reference_id},
                 "Distance comparison does not describe this pair")
        shared, union, domain = result["intersection_size"], result["union_size"], len(result["common_coverage"])
        jac = result["jaccard"]
        _require(shared == len(result["shared"]) and union == len(result["union"]) and shared <= union <= domain,
                 "Stored distance sets and sizes do not agree")
        _require((union == 0 and jac is None) or (union > 0 and math.isclose(jac, shared / union)),
                 "Stored Jaccard and frozen counts do not agree")
        row = {"cutoff": f"{result['threshold']:.1f}", "domain": domain, "intersection": shared,
               "union": union, "jaccard": "未定义" if jac is None else f"{jac:.4f}"}
        thresholds.append(row)
        if result["threshold"] == 4.0:
            sides = {side["pose_id"]: side for side in (result["left"], result["right"])}
            selected = (row, len(sides[native_id]["only"]), len(sides[reference_id]["only"]))
    _require([row["cutoff"] for row in thresholds] == ["3.5", "4.0", "4.5", "5.0"],
             "Expected four separately registered reference thresholds")
    return thresholds, selected


def _plip(package, snapshot, native):
    state = snapshot["plip_status"]
    index = _only([row for row in snapshot["results"] if row["method"] == "NEW_PLIP"], "Native PLIP result")
    result = json.loads(_read(package, f"evidence/results/{index['id']}.json", index["artifact_hash"]))
    _require(result["pose_id"] == index["pose_id"] == native["pose_id"] and result["source_run_id"] == native["run_id"]
             and result["research_id"] == snapshot["research_id"] and result["ligand_instance"] == native["ligand_instance"]
             and result["status"] == "COMPUTED" and result["method"] == "NEW_PLIP"
             and index["artifact_hash"] == state["native"]["result_sha256"]
             and state["native"]["xml_sha256"] == result["xml_sha256"] == result["artifacts"]["report.xml"]
             and state["native"]["contacts"] == len(result["contacts"]), "PLIP source/instance mismatch")
    experimental = state["experimental"]
    _require(experimental["status"] == "BLOCKED" and state["paired_jaccard"] is None,
             "Only independently qualified Native PLIP with limited reference is supported by this preview")
    reason = experimental["reason"]
    if "phosphate stereo" in reason and "partial sidechains" in reason:
        reason = "实验参考的磷酸基立体表示存在冲突，部分侧链不完整；双边 PLIP Jaccard 无可报告数值。"
    return len(result["contacts"]), reason, {"result_id": index["id"], "result_sha256": index["artifact_hash"],
                                            "xml_sha256": result["xml_sha256"]}


def build_visual_summary(package_path, *, expected_snapshot_sha256=None):
    """Build the single-seed, two-frame presentation from a local frozen package; performs no registration."""
    with ZipFile(package_path) as package:
        _require(len(package.namelist()) == len(set(package.namelist())), "Duplicate ZIP member")
        return single_pair_summary(package, expected_snapshot_sha256)


def single_pair_summary(package, expected_snapshot_sha256):
    manifest = json.loads(_read(package, "FIGURE_MANIFEST.json"))
    key = manifest["snapshot_sha256"]
    _require(expected_snapshot_sha256 is None or key == expected_snapshot_sha256, "Unexpected approved snapshot")
    snapshot = json.loads(_read(package, "evidence/snapshot.json", key))
    _require(snapshot["version"] == "assign.m2.2.mixed-outputs.v2" and manifest["research_id"] == snapshot["research_id"],
             "Expected a frozen mixed-source report")
    run = _only(snapshot["runs"], "Run")
    summary = _only(snapshot["summaries"], "molecular summary")
    native = _only(snapshot["native_pose_sources"], "Native pose source")
    ref = _only(snapshot["experimental_references"], "experimental reference")
    pose = _only(run["poses"], "Run pose")
    construct = _only([x for x in snapshot["constructs"] if x["id"] == run["construct_id"]], "construct")
    seed = run["verified_result_seed"]
    _require(type(seed) is int and run["seed"] == seed and summary["seeds"] == [seed]
             and summary["valid_seed_count"] == 1 and summary["full_inchikey"] == run["full_inchikey"]
             and run["research_id"] == snapshot["research_id"] and run["id"] == native["run_id"]
             and run["pose_id"] == pose["pose_id"] == native["pose_id"] and pose["affinity_association"] == "RUN_ONLY"
             and ref["accession"] == run["accession"] == snapshot["study"]["target_accession"]
             and run["affinity"]["units"] == "PREDICTED_IC50_LIKE"
             and run["sequence_sha256"] == construct["sequence_sha256"], "Run or single-seed qualification mismatch")
    confidence = bound_structure_confidence(run)
    frames, images, figure_evidence = _frames(package, snapshot, manifest, run, native, ref)
    thresholds, (primary, native_only, reference_only) = _distance(package, snapshot, native["pose_id"], ref["pose_id"])
    plip_count, limit, plip_evidence = _plip(package, snapshot, native)

    candidate = run["ligand_name"]
    reference = ref["label"].replace(" · ", "·")
    ref_input = next(f for f in snapshot["alignments"] if f["mode"] == "GLOBAL")["inputs"][ref["pose_id"]]
    ref_ligand = ref_input["ligand"]["resname"]
    reference_name = ref["label"].split(" · ")[0]
    target = snapshot["study"]["display_name"]
    ic50 = f"{run['affinity']['ic50_like_nm']:.1f}"
    global_fit, pocket_fit = frames["GLOBAL"], frames["POCKET"]
    caption = (f"图 1｜{candidate} 与 {ref_ligand} 在 {target} 参考坐标系中的位置。"
               f"A 为以 {reference_name} 为锚点的全局受体拟合，使用 {global_fit['ca']} 个对应 Cα，RMSD 为 {global_fit['rmsd']} Å。"
               f"B 为口袋受体拟合，口袋按原始 {reference_name} 中距 {ref_ligand} 6 Å 内的受体残基预先定义，"
               f"使用 {pocket_fit['ca']} 个对应 Cα，RMSD 为 {pocket_fit['rmsd']} Å。"
               f"两图均以金色 Cartoon 显示 {reference_name} 实验受体；{ref_ligand} 的碳原子为金色，{candidate} 的碳原子为蓝青色，"
               "其余配体原子按元素着色。两种配体均以球棍表示，预测受体在已保存视图中隐藏。两项 RMSD 均衡量受体拟合。")
    findings = [
        f"对候选分子 {candidate}，Boltz-2 在 Seed {seed} 给出的 Run 级模型预测 IC50-like 为 {ic50} nM；"
        "本案只有 1 个有效 Seed，无法评估跨 Seed 波动。",
        f"与 {reference} 比较，在双方都可判定的 {primary['domain']} 个受体位点中，"
        f"4.0 Å 阈值下共有 {primary['intersection']} 个接触位点，两者合计涉及 {primary['union']} 个，Jaccard 为 {primary['jaccard']}。",
    ]
    length = len(construct["sequence"])
    doc = {
        "title": f"{target} 候选分子 {candidate} 与实验参考 {reference} 的结构与接触比较",
        "target": target, "accession": run["accession"], "species": "人源" if run["species"] == "Homo sapiens" else run["species"],
        "construct_length": length, "construct_label": f"全长 {length} aa" if construct["type"] == "full length" else f"构建体 {length} aa",
        "candidate": candidate, "reference": reference, "reference_name": reference_name, "reference_ligand": ref_ligand,
        "seed": seed, "seed_count": summary["valid_seed_count"], "findings": findings, "ic50": ic50,
        "probability": f"{run['affinity']['raw']['affinity_probability_binary']:.5f}",
        "confidence": f"{confidence['confidence_score']:.5f}", "ligand_iptm": f"{confidence['ligand_iptm']:.5f}",
        "frames": frames, "caption": caption, "thresholds": thresholds, "plip_count": plip_count, "plip_limit": limit,
        "native_only": native_only, "reference_only": reference_only, "snapshot_sha256": key,
    }
    evidence = {"snapshot_sha256": key, "source_commit": snapshot["runtime_commit"], "research_id": snapshot["research_id"],
                "run_id": run["id"], "native_pose_id": native["pose_id"], "reference_pose_id": ref["pose_id"],
                "figure_contract": snapshot["figure_version"],
                "role_palette": {"REFERENCE": "#C78526", "PARENT": "#236A88"},
                "figure_provenance": figure_evidence, "plip_provenance": plip_evidence}
    return doc, images, evidence
