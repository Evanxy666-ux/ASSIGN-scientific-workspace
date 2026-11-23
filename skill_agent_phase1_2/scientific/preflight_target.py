"""Prospective construct evidence from the registered canonical human UniProt entry."""
import re

from .contracts import sequence_hash
from .public_target import public_target_identity


def target_options(record, accession):
    identity = public_target_identity(record, accession)
    sequence = record.get("sequence", {})
    residues = sequence.get("value", "")
    if (not isinstance(residues, str) or not re.fullmatch("[ACDEFGHIKLMNPQRSTVWY]+", residues)
            or len(residues) != sequence.get("length")):
        raise ValueError("CANONICAL_PROTEIN_SEQUENCE_REQUIRED")
    features = []
    for entry in record.get("features", []):
        kind = entry.get("type")
        if kind not in {"Transmembrane", "Binding site", "Domain", "Topological domain", "Active site"}:
            continue
        location = entry.get("location", {})
        ends = [location.get(side, {}) for side in ("start", "end")]
        if any(e.get("modifier", "EXACT") != "EXACT" for e in ends):
            continue
        start, end = [e.get("value") for e in ends]
        if type(start) is int and type(end) is int and 1 <= start <= end <= len(residues):
            item = {"type": kind, "start": start, "end": end, "description": entry.get("description", "")}
            if kind == "Binding site":
                item["ligand"] = (entry.get("ligand") or {}).get("name", "")
            features.append(item)
    structures = []
    for ref in record.get("uniProtKBCrossReferences", []):
        db = ref.get("database")
        if db not in {"PDB", "AlphaFoldDB"}:
            continue
        identifier = ref.get("id", "")
        if db == "PDB" and not re.fullmatch("[0-9][A-Za-z0-9]{3}", identifier):
            continue
        if db == "AlphaFoldDB" and identifier != accession:
            continue
        props = {p["key"]: p.get("value") for p in ref.get("properties", []) if "key" in p}
        structures.append({"source": db, "id": identifier, "method": props.get("Method"),
                           "resolution": props.get("Resolution"), "chain_coverage": props.get("Chains")})
    return {"identity": identity, "sequence_length": len(residues), "sequence_sha256": sequence_hash(residues),
            "features": features, "transmembrane": [r for r in features if r["type"] == "Transmembrane"],
            "structures": structures, "construct_options": [
                {"segments": [[1, len(residues)]], "basis": "CANONICAL_SEQUENCE",
                 "requires_coordinate_review": True}],
            "selection_required": True, "template_conditioning": False, "pocket_conditioning": False}
