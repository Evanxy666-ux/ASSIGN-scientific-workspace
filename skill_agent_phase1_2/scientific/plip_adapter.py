"""Offline PLIP XML parser, shared by parent/reference/derivative analysis."""
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
import re
import xml.etree.ElementTree as ET
from .contracts import ScientificError, file_hash
from .residue_mapping import one_letter, structure_key, validate_mapping


INTERACTIONS = {"hydrophobic_interaction", "hydrogen_bond", "water_bridge", "salt_bridge", "pi_stack", "pi_cation_interaction", "halogen_bond", "metal_complex"}


def parse_plip_xml(xml_path, mapping, pose_binding, *, expected_export_sha256=None, execution_receipt=None):
    validate_mapping(mapping)
    if mapping.stage != "POST_AFFINITY" or pose_binding.get("mapping_sha256") != mapping.sha256 or pose_binding.get("scientific_status") != "ELIGIBLE" or pose_binding.get("pose_layer") != "AFFINITY_SELECTED":
        raise ScientificError("RESIDUE_MAPPING_FAILURE", "PLIP requires qualified selected-pose mapping")
    expected_export_sha256 = expected_export_sha256 or pose_binding.get("export_sha256")
    export_path = pose_binding.get("export_path")
    if not export_path or file_hash(export_path) != expected_export_sha256 or pose_binding.get("export_sha256") != expected_export_sha256:
        raise ScientificError("RESIDUE_MAPPING_FAILURE", "PLIP export complex identity differs from registered pose")
    data = Path(xml_path).read_bytes()
    if len(data) > 50_000_000 or b"<!DOCTYPE" in data.upper() or b"<!ENTITY" in data.upper():
        raise ScientificError("INPUT_SCHEMA_ERROR", "Unsupported PLIP XML document")
    try:
        root = ET.fromstring(data)
    except ET.ParseError as error:
        raise ScientificError("INPUT_SCHEMA_ERROR", "Invalid PLIP XML") from error
    xml_sha256 = file_hash(xml_path)
    if execution_receipt is not None:
        expected = {"input_sha256": expected_export_sha256, "xml_sha256": xml_sha256,
                    "selected_coordinate_sha256": pose_binding["coordinate_source_sha256"]}
        if any(execution_receipt.get(k) != value for k, value in expected.items()) or not execution_receipt.get("tool_version") or execution_receipt.get("exit_code") != 0:
            raise ScientificError("RESIDUE_MAPPING_FAILURE", "PLIP execution receipt does not bind this input/XML/selected pose")
    sites = []
    for site in root.findall(".//bindingsite"):
        ids = site.find("identifiers")
        if ids is None:
            continue
        if ids.findtext("hetid") == pose_binding["ligand_resname"] and ids.findtext("chain") == pose_binding["ligand_chain"] and ids.findtext("position") == str(pose_binding["ligand_resseq"]):
            sites.append(site)
    if len(sites) != 1:
        raise ScientificError("RESIDUE_MAPPING_FAILURE", "PLIP ligand binding site absent or ambiguous")
    lookup = {}
    for row in mapping.rows:
        residue = row.get("selected")
        if isinstance(residue, dict):
            lookup.setdefault((residue["auth_asym_id"], str(residue["auth_seq_id"])), []).append(row)
    contacts = []
    for interaction in sites[0].iter():
        if interaction.tag not in INTERACTIONS:
            continue
        number, chain, aa = interaction.findtext("resnr"), interaction.findtext("reschain"), interaction.findtext("restype")
        if not number or not chain or not aa:
            raise ScientificError("RESIDUE_MAPPING_FAILURE", "PLIP interaction lacks protein residue identity")
        match = re.fullmatch(r"(-?\d+)([A-Za-z]?)", number.strip())
        if not match:
            raise ScientificError("RESIDUE_MAPPING_FAILURE", "Unrecognized PLIP residue numbering")
        number, suffix = match.groups()
        icode = interaction.findtext("icode") or interaction.findtext("resicode") or suffix
        matches = lookup.get((chain, number), [])
        matches = [r for r in matches if r["selected"].get("insertion_code", "") == icode]
        if len(matches) != 1 or one_letter(aa) != matches[0]["aa"]:
            raise ScientificError("RESIDUE_MAPPING_FAILURE", "PLIP chain/residue/insertion/AA cannot roundtrip", chain=chain, residue=number, insertion_code=icode)
        row = matches[0]
        if row["canonical_position"] is None:
            raise ScientificError("RESIDUE_MAPPING_FAILURE", "PLIP residue is an isoform insertion without canonical coordinate")
        contacts.append({"interaction_type": interaction.tag, "canonical_position": row["canonical_position"], "aa": row["aa"],
                         "construct_position": row["construct_position"], "chain": chain, "auth_seq_id": number, "insertion_code": icode,
                         "plip_interaction_id": interaction.get("id"), "source_xml_sha256": file_hash(xml_path)})
    rows = deepcopy(mapping.rows)
    for row in rows:
        row["plip"] = deepcopy(row["selected"]) if isinstance(row.get("selected"), dict) else None
    next_mapping = replace(mapping, rows=rows, stage="POST_PLIP", previous_sha256=mapping.sha256, evidence_sha256=file_hash(xml_path))
    validate_mapping(next_mapping)
    return {"status": "PASS", "contacts": contacts, "contact_count": len(contacts), "mapping": next_mapping.to_dict(), "mapping_sha256": next_mapping.sha256,
            "pose_binding": pose_binding, "plip_xml_sha256": xml_sha256, "scope": "XML_AND_RESIDUE_IDENTITY_ONLY_PLIP_EXECUTION_MUST_HAVE_SEPARATE_RECEIPT",
            "execution_binding_status": "BOUND" if execution_receipt else "NOT_PROVIDED",
            "scientific_status": "CONTACT_MAPPING_ELIGIBLE" if execution_receipt and execution_receipt.get("mode") != "TEST_DOUBLE" and execution_receipt.get('graph_validation')=='PASS' else "HOLD",
            "execution_receipt": execution_receipt}


def contact_jaccard(left, right, *, common_coverage):
    a = {r["canonical_position"] for r in left if r["canonical_position"] in common_coverage}
    b = {r["canonical_position"] for r in right if r["canonical_position"] in common_coverage}
    return {"j_res": len(a & b)/len(a | b) if a | b else None, "shared": sorted(a & b), "union": sorted(a | b), "coverage": sorted(common_coverage), "empty_union_is_zero": False}
