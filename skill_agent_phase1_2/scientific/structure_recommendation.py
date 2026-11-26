"""Research-local ranking of deposited entities and imported, instance-qualified complexes."""
import re


# CCD identity describes the component. Cofactor function in a particular site
# still requires its own evidence; a deposited metal is displayed as a metal.
IONS = {"CL", "BR", "IOD", "F", "SO4", "PO4", "NO3"}
METALS = {"ZN", "MG", "MN", "FE", "FE2", "CO", "NI", "CU", "CA", "NA", "K", "CD", "HG"}
ADDITIVES = {"GOL", "EDO", "PEG", "MPD", "DMS", "ACT", "BME"}
COFACTORS = {"HEM", "HEC", "FAD", "FMN", "NAD", "NAP", "PLP", "TPP"}
SMILES_ATOM = re.compile(r"\[(?:\d+)?([A-Z][a-z]?|[a-z])[^\]]*\]|(Br|Cl|[BCNOPSFIbcnops])")


def component_role(ligand, pose, exact_reference):
    code = ligand["ccd"]
    for codes, role in ((IONS, "INORGANIC_ION"), (METALS, "METAL"),
                        (ADDITIVES, "COMMON_ADDITIVE"), (COFACTORS, "COFACTOR_COMPONENT")):
        if code in codes:
            return role
    if exact_reference:
        return "REFERENCE_LIGAND"
    ident = (pose or {}).get("ligand_identity") or {}
    smiles = ident.get("canonical_isomeric_smiles") or ligand.get("smiles") or ""
    if any((bracket or bare) in {"C", "c"} for bracket, bare in SMILES_ATOM.findall(smiles)):
        return "ORGANIC_LIGAND"
    return "UNCLASSIFIED"


def target_span(mapping):
    """Largest mapped segment for a chain, without adding overlapping chain ranges."""
    spans = [(int(b) - int(a) + 1) for a, b in re.findall(r"=(\d+)\s*-\s*(\d+)", mapping or "") if int(b) >= int(a)]
    return max(spans, default=0)


def ranked_view(entries, poses, associations):
    exact = {a["pose_id"] for a in associations if a["status"] == "EXACT_MATCH"
             and a.get("reference_role") != "STRUCTURAL_AUTHORITY_CONTROL"}
    by_component = {}
    for pose in poses:
        by_component.setdefault((pose["pdb_entry"], pose["instance"]["ccd"]), []).append(pose)
    ranks = {"REFERENCE_LIGAND": 0, "ORGANIC_LIGAND": 1, "UNCLASSIFIED": 2,
             "COFACTOR_COMPONENT": 3, "METAL": 4, "INORGANIC_ION": 5, "COMMON_ADDITIVE": 6}
    pose_order = {}
    displayed = []
    for original in entries:
        entry = dict(original)
        span = target_span(entry.get("mapping_evidence"))
        choices = []
        for ligand in entry.get("ligands", []):
            imported = by_component.get((entry["entry"], ligand["ccd"]), [])
            candidates = []
            for pose in imported or [None]:
                observed = len(set((pose or {}).get("coverage") or []))
                mapped = len(set((pose or {}).get("mapped_scope") or [])) or span
                role = component_role(ligand, pose, bool(pose and pose["id"] in exact))
                qualified = (pose or {}).get("qualifications", {}).get("ligand_identity") == "QUALIFIED"
                # This is a navigation priority only. A short mapped segment is
                # displayed with its actual coverage, including for peptide targets.
                rank = (0 < mapped <= 15, ranks[role], not qualified, -observed, -mapped,
                        min(entry.get("resolution") or [float("inf")]), entry["entry"], ligand["ccd"])
                context = {"role":role, "mapped_positions":mapped or None,
                           "observed_positions":observed or None, "short_segment":0 < mapped <= 15}
                if pose:
                    pose_order[pose["id"]] = (rank, context)
                candidates.append((rank, context))
            rank, context = min(candidates, key=lambda x: x[0])
            choices.append((rank, {**ligand, "selection_evidence":context}))
        choices.sort(key=lambda x: x[0])
        entry["ligands"] = [ligand for _, ligand in choices]
        entry["component_status"] = ("LIGANDS_LISTED" if choices else
                                     "APO_REPORTED" if re.search(r"\bapo\b", entry.get("title",""), re.I)
                                     else "NO_LISTED_NONPOLYMER")
        empty_rank = (True, 99, True, 0, 0, float("inf"), entry["entry"], "")
        displayed.append((choices[0][0] if choices else empty_rank, entry))
    displayed.sort(key=lambda x: x[0])
    ordered = sorted(poses, key=lambda p: pose_order[p["id"]][0] if p["id"] in pose_order else (True, 99))
    return [entry for _, entry in displayed], [
        {**p, "selection_evidence":pose_order[p["id"]][1] if p["id"] in pose_order else {}}
        for p in ordered]
