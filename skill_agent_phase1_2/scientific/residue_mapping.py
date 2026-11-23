"""Explicit residue identities at each stage; sequence coordinates are 1-based."""
from copy import deepcopy
from dataclasses import replace
from .contracts import ResidueMappingManifest, ScientificError, digest, is_sha256, sequence_hash

AA3 = dict(zip(("ALA ARG ASN ASP CYS GLN GLU GLY HIS ILE LEU LYS MET PHE PRO SER THR TRP TYR VAL").split(), "ARNDCQEGHILKMFPSTWYV"))


def one_letter(value):
    value = str(value).upper()
    value = AA3.get(value, value)
    if len(value) != 1 or value not in "ACDEFGHIKLMNPQRSTVWYXBZUO":
        raise ScientificError("RESIDUE_MAPPING_FAILURE", "Unknown residue identity", residue=value)
    return value


def structure_key(residue):
    """PDB insertion codes and author chains are part of identity, not offsets."""
    return (str(residue.get("model_id", 1)), residue["auth_asym_id"], str(residue["auth_seq_id"]), residue.get("insertion_code", ""))


def validate_mapping(manifest):
    seen_canonical, seen_local, seen_structure = set(), set(), set()
    for row in manifest.rows:
        pos, local, aa = row["canonical_position"], row["construct_position"], one_letter(row["aa"])
        if pos is not None:
            if type(pos) is not int or pos < 1 or pos in seen_canonical:
                raise ScientificError("RESIDUE_MAPPING_FAILURE", "Duplicate or invalid canonical coordinate", position=pos)
            seen_canonical.add(pos)
        if local in seen_local or type(local) is not int or local < 1:
            raise ScientificError("RESIDUE_MAPPING_FAILURE", "Duplicate or invalid construct position")
        seen_local.add(local)
        boltz = row["boltz"]
        if boltz["position_1based"] != local or boltz["token_index_0based"] != local-1 or boltz["aa"] != aa or not boltz["chain"]:
            raise ScientificError("RESIDUE_MAPPING_FAILURE", "Boltz input identity disagrees with construct")
        for stage in ("structure", "selected", "plip"):
            residue = row.get(stage)
            if isinstance(residue, dict):
                required = {"aa", "label_asym_id", "auth_asym_id", "label_seq_id", "auth_seq_id", "insertion_code", "model_id"}
                if not required <= residue.keys() or type(residue["label_seq_id"]) is not int or residue["label_seq_id"] < 1 or residue["model_id"] is None:
                    raise ScientificError("RESIDUE_MAPPING_FAILURE", "Incomplete explicit structure coordinate identity", stage=stage)
                if one_letter(residue["aa"]) != aa or not residue["label_asym_id"] or not residue["auth_asym_id"]:
                    raise ScientificError("RESIDUE_MAPPING_FAILURE", "Amino acid or chain missing at mapping stage", stage=stage, position=pos)
                key = (stage, *structure_key(residue))
                if key in seen_structure:
                    raise ScientificError("RESIDUE_MAPPING_FAILURE", "Duplicate chain/number/insertion/model identity", key=key)
                seen_structure.add(key)
    ordered = sorted(manifest.rows, key=lambda r: r["construct_position"])
    if [r["construct_position"] for r in ordered] != list(range(1, len(ordered)+1)):
        raise ScientificError("RESIDUE_MAPPING_FAILURE", "Construct numbering is not continuous")
    if sequence_hash("".join(r["aa"] for r in ordered)) != manifest.construct_sequence_sha256:
        raise ScientificError("RESIDUE_MAPPING_FAILURE", "Mapping sequence hash differs from construct")
    return True


def build_mapping(annotation, plan, chain="A"):
    if not chain or annotation.sequence_sha256 != sequence_hash(annotation.sequence) or plan.canonical_sequence_sha256 != annotation.sequence_sha256:
        raise ScientificError("RESIDUE_MAPPING_FAILURE", "Canonical identity or chain binding mismatch")
    positions = [i for s, e in plan.segments for i in range(s, e+1)]
    sequence = "".join(annotation.sequence[i-1] for i in positions)
    if sequence != plan.sequence or sequence_hash(sequence) != plan.sequence_sha256:
        raise ScientificError("RESIDUE_MAPPING_FAILURE", "Construct is not the claimed canonical slice")
    rows = tuple({"canonical_position": p, "submitted_position": p, "construct_position": i,
                  "aa": annotation.sequence[p-1], "status": "EXACT",
                  "boltz": {"chain": chain, "position_1based": i, "token_index_0based": i-1, "aa": annotation.sequence[p-1]},
                  "structure": "NOT_YET_GENERATED", "selected": "NOT_YET_GENERATED", "plip": "NOT_YET_GENERATED"}
                 for i, p in enumerate(positions, 1))
    result = ResidueMappingManifest(annotation.accession, annotation.isoform, annotation.sequence_sha256, plan.sha256,
                                    plan.sequence_sha256, "PRE_SUBMISSION", rows, "EXACT_CANONICAL_SEGMENTS", annotation.source_sha256,
                                    unsupported=("NONCONTIGUOUS_EXTERNAL_INPUT",) if len(plan.segments) != 1 else ())
    validate_mapping(result)
    return result


def verify_isoform_mapping(canonical_sequence, isoform_sequence, correspondence, evidence_sha256, *, ambiguous=False):
    """Validate an authoritative explicit alignment. Insertions retain canonical=None.

    This gate deliberately does not invent an alignment when a database mapping
    or a version-pinned aligner is unavailable. Substitutions are represented.
    """
    if ambiguous or not is_sha256(evidence_sha256):
        raise ScientificError("RESIDUE_MAPPING_FAILURE", "Ambiguous or unbound isoform correspondence")
    rows, seen = [], set()
    if len(correspondence) != len(isoform_sequence):
        raise ScientificError("RESIDUE_MAPPING_FAILURE", "Incomplete isoform mapping")
    for iso_pos, canonical_pos in enumerate(correspondence, 1):
        aa = one_letter(isoform_sequence[iso_pos-1])
        if canonical_pos is None:
            rows.append({"canonical_position": None, "isoform_position": iso_pos, "aa": aa, "status": "INSERTION"})
            continue
        if type(canonical_pos) is not int or canonical_pos in seen or not 1 <= canonical_pos <= len(canonical_sequence):
            raise ScientificError("RESIDUE_MAPPING_FAILURE", "Invalid or duplicate isoform correspondence")
        seen.add(canonical_pos)
        source = canonical_sequence[canonical_pos-1]
        rows.append({"canonical_position": canonical_pos, "isoform_position": iso_pos, "canonical_aa": source, "aa": aa,
                     "status": "EXACT" if aa == source else "ALIGNED_SUBSTITUTION"})
    ordered = [r["canonical_position"] for r in rows if r["canonical_position"] is not None]
    if ordered != sorted(ordered):
        raise ScientificError("RESIDUE_MAPPING_FAILURE", "Non-monotonic isoform alignment")
    return {"rows": rows, "canonical_sha256": sequence_hash(canonical_sequence), "isoform_sha256": sequence_hash(isoform_sequence), "evidence_sha256": evidence_sha256, "method": "VERIFIED_EXPLICIT_CORRESPONDENCE"}


def map_structure(manifest, residues, evidence_sha256):
    validate_mapping(manifest)
    if manifest.stage != "PRE_SUBMISSION" or not is_sha256(evidence_sha256):
        raise ScientificError("RESIDUE_MAPPING_FAILURE", "Incorrect mapping stage or missing structure hash")
    by_input = {}
    for residue in residues:
        value = deepcopy(residue)
        position = value.pop("input_position")
        if position in by_input or not 1 <= position <= len(manifest.rows):
            raise ScientificError("RESIDUE_MAPPING_FAILURE", "Duplicate/out-of-range input residue")
        required = {"aa", "label_asym_id", "auth_asym_id", "label_seq_id", "auth_seq_id", "insertion_code", "model_id"}
        if not required <= value.keys():
            raise ScientificError("RESIDUE_MAPPING_FAILURE", "Structure residue lacks explicit coordinate identity")
        by_input[position] = value
    rows = deepcopy(manifest.rows)
    for row in rows:
        residue = by_input.get(row["construct_position"])
        if residue is None:
            row["structure"], row["status"] = None, "MISSING_IN_STRUCTURE"
        else:
            # Renamed chains require an explicit source chain binding.
            if residue.get("input_chain", residue["label_asym_id"]) != row["boltz"]["chain"]:
                raise ScientificError("RESIDUE_MAPPING_FAILURE", "Structure bound to wrong input chain")
            row["structure"] = residue
    result = replace(manifest, rows=rows, stage="POST_STRUCTURE", previous_sha256=manifest.sha256, evidence_sha256=evidence_sha256)
    validate_mapping(result)
    return result


def map_selected_crop(manifest, selected_residues, evidence_sha256):
    """Noncontiguous crop is represented without stitching missing coordinates."""
    validate_mapping(manifest)
    if manifest.stage != "POST_STRUCTURE" or not is_sha256(evidence_sha256):
        raise ScientificError("RESIDUE_MAPPING_FAILURE", "Selected crop requires bound structure stage")
    by_input = {}
    for residue in selected_residues:
        r = deepcopy(residue)
        pos = r.pop("input_position")
        if pos in by_input or not 1 <= pos <= len(manifest.rows):
            raise ScientificError("RESIDUE_MAPPING_FAILURE", "Duplicate/out-of-range crop source")
        by_input[pos] = r
    rows = deepcopy(manifest.rows)
    for row in rows:
        selected = by_input.get(row["construct_position"])
        if selected is not None and not isinstance(row["structure"], dict):
            raise ScientificError("RESIDUE_MAPPING_FAILURE", "Selected crop claims missing source residue")
        if selected is not None:
            source_key = tuple(selected.get("source_structure_key", structure_key(selected)))
            if source_key != structure_key(row["structure"]):
                raise ScientificError("RESIDUE_MAPPING_FAILURE", "Selected crop refers to a different source residue despite matching amino acid")
        row["selected"] = selected
        if selected is None and isinstance(row["structure"], dict):
            row["status"] = "DROPPED_BY_CROP"
    result = replace(manifest, rows=rows, stage="POST_AFFINITY", previous_sha256=manifest.sha256, evidence_sha256=evidence_sha256)
    validate_mapping(result)
    return result


def roundtrip(manifest, canonical_position, stage="boltz"):
    validate_mapping(manifest)
    hits = [r for r in manifest.rows if r["canonical_position"] == canonical_position]
    if len(hits) != 1:
        raise ScientificError("RESIDUE_MAPPING_FAILURE", "Canonical residue not uniquely covered", position=canonical_position)
    row = hits[0]
    destination = row.get(stage)
    if not isinstance(destination, dict):
        raise ScientificError("RESIDUE_MAPPING_FAILURE", "Residue unavailable at requested stage", stage=stage, position=canonical_position)
    key = (destination["chain"], destination["position_1based"]) if stage == "boltz" else structure_key(destination)
    reverse = []
    for r in manifest.rows:
        d = r.get(stage)
        if isinstance(d, dict) and ((d["chain"], d["position_1based"]) if stage == "boltz" else structure_key(d)) == key:
            reverse.append(r["canonical_position"])
    if reverse != [canonical_position] or one_letter(destination["aa"]) != row["aa"]:
        raise ScientificError("RESIDUE_MAPPING_FAILURE", "Residue roundtrip changed identity")
    return {"canonical_position": canonical_position, "construct_position": row["construct_position"], "aa": row["aa"], "stage": stage, "destination": destination, "reverse_canonical_position": reverse[0], "status": "PASS"}
