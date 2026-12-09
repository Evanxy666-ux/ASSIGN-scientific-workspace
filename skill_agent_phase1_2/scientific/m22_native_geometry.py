"""Bind the atoms in a standard Boltz coordinate file to its input chains and construct."""
from collections import Counter
import math
import re

from .geometry_contacts import AA, ELEMENTS
from .m2_prediction_results import require, sha


def element_inventory(formula):
    if not isinstance(formula, str):
        return None
    body = re.sub(r"[+-][0-9]*$", "", formula)
    parts = re.findall(r"([A-Z][a-z]?)([0-9]*)", body)
    if "".join(element + count for element, count in parts) != body:
        return None
    return {element.upper(): int(count or 1) for element, count in parts if element not in {"H", "D", "T"}}


def capture(atoms, yaml):
    """Observe model/label/author identities; missing evidence limits analysis only."""
    if not yaml:
        return {"restriction": "NATIVE_INPUT_CHAINS_UNVERIFIED"}
    local, reverse, instances, ligand, receptors = {}, {}, set(), {}, set()
    sequence = yaml["sequence"]
    for atom in atoms:
        chain = atom.get("label_asym_id")
        record = atom.get("group_pdb")
        if (chain, record) not in {(yaml["protein_chain"], "ATOM"), (yaml["ligand_chain"], "HETATM")}:
            continue
        model = int(atom.get("pdbx_pdb_model_num") or 1)
        author = atom.get("auth_asym_id")
        number = atom.get("auth_seq_id")
        require(author and number, "NATIVE_AUTHOR_MAPPING_MISSING")
        site = (model, author, int(number), atom.get("pdbx_pdb_ins_code", ""))
        occupancy = float(atom.get("occupancy", "nan"))
        require(math.isfinite(occupancy) and 0 <= occupancy <= 1, "INVALID_ATOM_OCCUPANCY")
        if not occupancy:
            continue
        if record == "ATOM":
            pos = int(atom["label_seq_id"])
            aa = AA.get(atom["label_comp_id"])
            require(0 < pos <= len(sequence) and sequence[pos - 1] == aa, "NATIVE_COORDINATE_SEQUENCE_MISMATCH")
            require(local.setdefault(pos, site) == site and reverse.setdefault(site, pos) == pos,
                    "NATIVE_AUTHOR_MAPPING_AMBIGUOUS")
            receptors.add((model, author))
        else:
            instances.add((*site, atom["label_comp_id"]))
            element = atom["type_symbol"].upper()
            if element in {"H", "D", "T"}:
                continue
            name = atom["label_atom_id"]
            require(element in ELEMENTS and name and name not in ligand, "NATIVE_LIGAND_ATOM_IDENTITY_AMBIGUOUS")
            ligand[name] = element
    require(len(receptors) == len(instances) == 1 and ligand, "NATIVE_BINDER_INSTANCE_MISMATCH")
    model, chain, num, ins, comp = next(iter(instances))
    receptor_model, protein = next(iter(receptors))
    require(model == receptor_model, "NATIVE_MULTIPLE_MODELS_UNSUPPORTED")
    return {"label_protein_chain": yaml["protein_chain"], "label_ligand_chain": yaml["ligand_chain"],
            "receptor_chain": protein, "residues": {str(pos): [site[2], site[3]] for pos, site in local.items()},
            "ligand_instance": {"model": model, "chain": chain, "resseq": num, "insertion_code": ins, "resname": comp},
            "ligand_elements": dict(Counter(ligand.values())), "ligand_names": sorted(ligand)}


def fields(run, item):
    observed = item.get("coordinate_binding") or {}
    reason = observed.get("restriction")
    points = run.get("canonical_positions") or []
    mapping = []
    if not reason:
        if (run.get("provenance") != "ORIGINAL_INPUT_VERIFIED"
                and run.get("execution_evidence", {}).get("status") != "INDEPENDENTLY_REVIEWED"
                and run.get("result_binding") != "M3_CLOUD_TRANSPORT_BOUND_OUTPUT"):
            reason = "NATIVE_INPUT_OUTPUT_PROVENANCE_REQUIRED"
        elif not run.get("construct_id") or not points or len(points) != len(run.get("sequence") or ""):
            reason = "NATIVE_CANONICAL_MAPPING_UNVERIFIED"
        elif not all(type(i) is int and i > 0 for i in points) or len(set(points)) != len(points):
            reason = "NATIVE_CANONICAL_MAPPING_AMBIGUOUS"
        elif not run.get("molecule_id") or not run.get("identity_hash") or not run.get("full_inchikey"):
            reason = "NATIVE_LIGAND_IDENTITY_UNVERIFIED"
        elif not observed.get("ligand_elements") or element_inventory(run.get("ligand_formula")) != observed["ligand_elements"]:
            reason = "NATIVE_LIGAND_INVENTORY_UNVERIFIED"
    if not reason:
        for index, (pos, aa) in enumerate(zip(points, run["sequence"]), 1):
            author, ins = observed["residues"].get(str(index), [None, ""])
            mapping.append({"canonical_position": pos, "aa": aa, "auth_seq_id": author,
                            "chain": observed["receptor_chain"], "insertion_code": ins})
    geometry = reason or "QUALIFIED"
    return {"native_review_version": "assign.native-input-instance.v1",
            "geometry_qualification": geometry, "mapping": mapping,
            "coverage": [m["canonical_position"] for m in mapping if m["auth_seq_id"] is not None],
            "protein_chain": observed.get("receptor_chain"), "ligand_instance": observed.get("ligand_instance"),
            "qualifications": {"pose": "STRUCTURE_STAGE_ONLY", "distance": geometry, "global": reason or "REQUIRES_PAIR_CORRESPONDENCE",
                               "pocket": reason or "REQUIRES_ANCHOR_REGION", "comparison": reason or "REQUIRES_METHOD_RESULTS",
                               "plip": reason or ("REQUIRES_STRICT_REVIEW" if item.get("ligand_sdf_sha256") else "POSED_SDF_REQUIRED")}}


def bound_sdfs(files, context, models):
    bindings = context.get("native_pose_ligands", [])
    require(isinstance(bindings, list) and len(bindings) <= len(models), "INVALID_NATIVE_POSE_LIGAND_BINDINGS")
    for binding in bindings:
        require(isinstance(binding, dict), "INVALID_NATIVE_POSE_LIGAND_BINDINGS")
        index, member = binding.get("sample_index"), binding.get("member")
        require(type(index) is int and index in models and isinstance(member, str) and member.lower().endswith(".sdf")
                and member in files and len(files[member]) <= 1_000_000, "NATIVE_POSED_SDF_NOT_BOUND")
        item = models[index]
        require("ligand_sdf_sha256" not in item and item["coordinates_sha256"] == binding.get("coordinates_sha256")
                and sha(files[member]) == binding.get("sha256"), "NATIVE_POSED_SDF_NOT_BOUND")
        item["ligand_sdf_sha256"] = binding["sha256"]
