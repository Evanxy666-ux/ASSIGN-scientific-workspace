"""Small deterministic geometry/identity gates, with explicitly bounded scope."""
import math
from .contracts import CheckResult, ScientificError, digest, is_sha256


def validate_stereo(expected, observed):
    """Compare registered stereocentres/bonds; source-unknown stays unknown.

    Values are indexed by stable identity, not transient atom ordering.
    Coordinate stereo assignment is an upstream consumer responsibility.
    """
    if set(expected) != set(observed):
        raise ScientificError("STEREO_MISMATCH", "Stereo centre/bond identities differ")
    for identity, source in expected.items():
        target = observed[identity]
        if source in (None, "UNKNOWN", "UNSPECIFIED"):
            if target not in (None, "UNKNOWN", "UNSPECIFIED"):
                raise ScientificError("STEREO_MISMATCH", "Source-unknown stereo was silently assigned", identity=identity)
        elif source != target:
            raise ScientificError("STEREO_MISMATCH", "Selected pose stereo differs from frozen source", identity=identity, expected=source, observed=target)
    return {"status": "PASS" if expected else "NOT_APPLICABLE", "scope": "REGISTERED_STEREO_IDENTITY_COMPARISON"}


def validate_complex(atoms, *, expected_ligand_identity, observed_ligand_identity, protein_chain="A", ligand_chain="B", bonds=()):
    if expected_ligand_identity != observed_ligand_identity:
        raise ScientificError("STEREO_MISMATCH", "Full selected-ligand identity differs from source")
    if protein_chain == ligand_chain or not atoms:
        raise ScientificError("STRUCTURE_QC_FAILURE", "Missing complex or overlapping protein/ligand chains")
    seen, chains = set(), set()
    coords = []
    for atom in atoms:
        identity = (atom["chain"], atom["residue"], atom.get("insertion_code", ""), atom["atom_name"])
        if identity in seen or atom.get("occupancy", 1) <= 0:
            raise ScientificError("STRUCTURE_QC_FAILURE", "Duplicate/zero-occupancy atom identity")
        seen.add(identity)
        chains.add(atom["chain"])
        point = atom["xyz"]
        if len(point) != 3 or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in point):
            raise ScientificError("STRUCTURE_QC_FAILURE", "Non-finite or invalid coordinates")
        coords.append(point)
    if not {protein_chain, ligand_chain} <= chains:
        raise ScientificError("STRUCTURE_QC_FAILURE", "Protein or ligand chain absent")
    for bond in bonds:
        i, j = bond["atoms"]
        if type(i) is not int or type(j) is not int or not (0 <= i < len(atoms) and 0 <= j < len(atoms)) or i == j:
            raise ScientificError("STRUCTURE_QC_FAILURE", "Invalid bond indices")
        length = math.dist(coords[i], coords[j])
        if not bond["min_angstrom"] <= length <= bond["max_angstrom"]:
            raise ScientificError("STRUCTURE_QC_FAILURE", "Gross bond-length failure", atoms=[i, j], distance=length)
    return CheckResult("complex_coordinates", "PASS", "NOT_EVALUATED", evidence={"atom_count": len(atoms), "coordinates_sha256": digest(coords), "scope": "FINITE_COORDINATES_CHAIN_IDENTITY_AND_SPECIFIED_BOND_LENGTHS_NOT_FULL_PHYSICAL_VALIDATION"})


def qualify_result(checks, *, execution_status, required=("mapping", "constraint", "stereo", "geometry", "msa", "head_trace", "protocol")):
    """Execution success alone can never grant scientific eligibility."""
    missing = [name for name in required if name not in checks]
    failed = [name for name in required if name in checks and checks[name].get("status") not in {"PASS", "NOT_APPLICABLE"}]
    unbound = [name for name in required if name in checks and not is_sha256(checks[name].get("evidence_sha256"))]
    # NOT_APPLICABLE must be justified (empty constraints, source has no stereo).
    unjustified = [name for name in required if name in checks and checks[name].get("status") == "NOT_APPLICABLE" and not checks[name].get("reason")]
    eligible = execution_status == "COMPLETED" and not (missing or failed or unbound or unjustified)
    return {"execution_status": execution_status, "scientific_status": "ELIGIBLE" if eligible else ("EXECUTED_BUT_INELIGIBLE" if execution_status == "COMPLETED" else "NOT_EVALUATED"),
            "missing_checks": missing, "failed_checks": failed, "unbound_checks": unbound, "unjustified_not_applicable": unjustified, "experimental_validation": False}
