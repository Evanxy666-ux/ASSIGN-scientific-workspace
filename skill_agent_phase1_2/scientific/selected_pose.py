"""Select by registered iPTM and export only one bound affinity complex."""
import math
from pathlib import Path
from .contracts import ScientificError, digest, file_hash, is_sha256
from .residue_mapping import structure_key, validate_mapping


def bound_structure_confidence(run, *, preview=False):
    """Return only the native confidence record matching the bound structure sample."""
    if run.get("confidence_scope") != "STRUCTURE_STAGE_SAMPLE":
        return {}
    poses = run.get("poses") or []
    pose_id = run.get("pose_id")
    if pose_id:
        matches = [pose for pose in poses if pose.get("pose_id") == pose_id]
    elif preview and len(poses) == 1 and not poses[0].get("pose_id"):
        # Import previews have an output sample, but no registered pose ID yet.
        matches = poses
    else:
        return {}
    if len(matches) != 1 or matches[0].get("layer") != "STRUCTURE_STAGE":
        return {}
    index = matches[0].get("sample_index")
    if type(index) is not int or index < 0:
        return {}
    return (run.get("confidence") or {}).get(str(index)) or {}


def bound_iptm(run, *, preview=False):
    """Read the confidence of the bound sample without choosing a new pose."""
    if run.get("confidence_scope") == "STRUCTURE_STAGE_SAMPLE":
        return bound_structure_confidence(run, preview=preview).get("iptm")
    return (run.get("confidence") or {}).get("selected_iptm")


def select_sample(samples, best_idx, *, expected_count=5):
    if len(samples) != expected_count or type(best_idx) is not int or not 0 <= best_idx < len(samples):
        raise ScientificError("AFFINITY_OUTPUT_INVALID", "Incomplete ensemble or invalid best_idx")
    scores = [s.get("iptm") for s in samples]
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in scores):
        raise ScientificError("AFFINITY_OUTPUT_INVALID", "Missing/nonfinite iPTM")
    expected = max(range(len(scores)), key=lambda i: scores[i])
    if best_idx != expected:
        raise ScientificError("PROTOCOL_MISMATCH", "Selected sample is not frozen iPTM best_idx", expected=expected, actual=best_idx)
    # Never replace a scientifically failed selected sample with a better QC sample.
    return {"index": best_idx, "iptm": scores[best_idx], "sample": samples[best_idx], "method": "IPTM_BEST_IDX", "posthoc_reselection": False}


def bind_selected_pose(*, job_id, attempt_id, ligand_identity, construct_sha256, protocol_sha256, seed, selected_index,
                       selected_coordinate_sha256, protein_coordinate_sha256, ligand_coordinate_sha256,
                       head_coordinate_sha256, mapping_sha256, scientific_status):
    hashes = [construct_sha256, protocol_sha256, selected_coordinate_sha256, protein_coordinate_sha256, ligand_coordinate_sha256, mapping_sha256]
    if any(not is_sha256(h) for h in hashes) or not job_id or not attempt_id or not ligand_identity:
        raise ScientificError("STRUCTURE_QC_FAILURE", "Selected pose provenance incomplete")
    if protein_coordinate_sha256 != selected_coordinate_sha256 or ligand_coordinate_sha256 != selected_coordinate_sha256:
        raise ScientificError("STRUCTURE_QC_FAILURE", "Protein and ligand must originate from the same selected complex")
    if len(head_coordinate_sha256) != 2 or any(h != selected_coordinate_sha256 for h in head_coordinate_sha256):
        raise ScientificError("AFFINITY_OUTPUT_INVALID", "Head inputs differ from selected coordinates")
    if scientific_status != "ELIGIBLE":
        raise ScientificError("STRUCTURE_QC_FAILURE", "Selected pose not qualified for contact analysis")
    return {"job_id": job_id, "attempt_id": attempt_id, "ligand_identity": ligand_identity, "construct_sha256": construct_sha256,
            "protocol_sha256": protocol_sha256, "seed": seed, "selected_index": selected_index, "pose_layer": "AFFINITY_SELECTED",
            "coordinate_source_sha256": selected_coordinate_sha256, "mapping_sha256": mapping_sha256, "scientific_status": scientific_status}


def export_selected_pdb(atoms, mapping, pose_binding, output_path, *, artifact_root, ligand_chain="B", ligand_resname="LIG", ligand_resseq=1):
    """Export provided selected coordinates. No full-structure/ligand splicing."""
    validate_mapping(mapping)
    if mapping.stage != "POST_AFFINITY" or mapping.sha256 != pose_binding.get("mapping_sha256") or pose_binding.get("scientific_status") != "ELIGIBLE" or pose_binding.get("pose_layer") != "AFFINITY_SELECTED":
        raise ScientificError("STRUCTURE_QC_FAILURE", "Export requires matching qualified selected-pose mapping")
    root, target = Path(artifact_root).resolve(), Path(output_path).resolve()
    if not target.is_relative_to(root) or target.exists():
        raise ScientificError("INPUT_SCHEMA_ERROR", "Selected export must be a new artifact inside run directory")
    rows = {structure_key(r["selected"]): r for r in mapping.rows if isinstance(r.get("selected"), dict)}
    lines, seen, protein_seen, ligand_seen = [], set(), set(), False
    for serial, atom in enumerate(atoms, 1):
        if atom.get("coordinate_source_sha256") != pose_binding["coordinate_source_sha256"]:
            raise ScientificError("STRUCTURE_QC_FAILURE", "Atom comes from a different coordinate layer")
        chain, resseq, icode = atom["chain"], atom["resseq"], atom.get("insertion_code", "")
        if len(chain) != 1 or len(icode) > 1 or not -999 <= resseq <= 9999 or serial > 99999:
            raise ScientificError("STRUCTURE_QC_FAILURE", "PDB export cannot represent chain/residue identity losslessly")
        xyz = atom["xyz"]
        if len(xyz) != 3 or any(not math.isfinite(v) or abs(v) >= 10000 for v in xyz):
            raise ScientificError("STRUCTURE_QC_FAILURE", "Invalid or unrepresentable PDB coordinate")
        key = (str(atom.get("model_id", 1)), chain, str(resseq), icode)
        identity = (*key, atom["atom_name"])
        if identity in seen:
            raise ScientificError("STRUCTURE_QC_FAILURE", "Duplicate selected-pose atom")
        seen.add(identity)
        if chain == ligand_chain:
            if atom["resname"] != ligand_resname or resseq != ligand_resseq or icode:
                raise ScientificError("STRUCTURE_QC_FAILURE", "Wrong ligand residue identity")
            record, ligand_seen = "HETATM", True
        else:
            if key not in rows:
                raise ScientificError("RESIDUE_MAPPING_FAILURE", "Unmapped selected protein residue", key=key)
            from .residue_mapping import one_letter
            if one_letter(atom["resname"]) != rows[key]["aa"]:
                raise ScientificError("RESIDUE_MAPPING_FAILURE", "Export residue amino acid differs from mapping")
            protein_seen.add(key)
            record = "ATOM"
        name, element = atom["atom_name"], atom["element"]
        if len(name) > 4 or len(element) > 2 or len(atom["resname"]) > 3:
            raise ScientificError("STRUCTURE_QC_FAILURE", "PDB atom identity cannot be represented")
        lines.append(f"{record:<6}{serial:5d} {name:>4} {atom['resname']:>3} {chain}{resseq:4d}{icode:1}   {xyz[0]:8.3f}{xyz[1]:8.3f}{xyz[2]:8.3f}{1.0:6.2f}{0.0:6.2f}          {element:>2}")
    if not ligand_seen or protein_seen != set(rows):
        raise ScientificError("STRUCTURE_QC_FAILURE", "Selected export omits ligand or mapped protein residues")
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("x", encoding="ascii", newline="\n") as stream:
        stream.write("\n".join(lines) + "\nEND\n")
    return {**pose_binding, "export_path": str(target), "export_sha256": file_hash(target), "ligand_chain": ligand_chain,
            "ligand_resname": ligand_resname, "ligand_resseq": ligand_resseq, "atom_count": len(atoms),
            "coverage_canonical": sorted(r["canonical_position"] for r in rows.values() if r["canonical_position"] is not None),
            "export_coordinate_precision_angstrom": 0.001}
