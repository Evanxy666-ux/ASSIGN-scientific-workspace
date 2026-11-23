"""Residue and atom identity checks; in-bounds wrong identities are errors."""
from .contracts import ConstraintBindingManifest, ScientificError, digest
from .residue_mapping import one_letter, roundtrip, validate_mapping


def bind_constraints(manifest, constraints, *, supported_kinds=("RESIDUE_OBSERVATION",)):
    validate_mapping(manifest)
    bound = []
    for constraint in constraints:
        if constraint.get("kind") not in supported_kinds:
            raise ScientificError("D2_CONSTRAINT_FAILURE", "Constraint consumer not qualified", kind=constraint.get("kind"))
        edge = roundtrip(manifest, constraint["canonical_position"])
        if one_letter(constraint["aa"]) != edge["aa"] or constraint.get("chain", "A") != edge["destination"]["chain"]:
            raise ScientificError("D2_CONSTRAINT_FAILURE", "Constraint amino acid/chain differs from mapped identity")
        if "claimed_input_position" in constraint and constraint["claimed_input_position"] != edge["construct_position"]:
            raise ScientificError("D2_CONSTRAINT_FAILURE", "In-bounds constraint points to the wrong residue")
        bound.append({"original": constraint, "mapping": edge, "status": "BOUND_NOT_CONSUMED"})
    return ConstraintBindingManifest(manifest.sha256, tuple(bound), "BOUND" if bound else "NOT_APPLICABLE")


ARITY = {"rdkit_bounds_index": 2, "chiral_atom_index": 4, "stereo_bond_index": 4, "planar_bond_index": 6,
         "planar_ring_5_index": 5, "planar_ring_6_index": 6, "connected_atom_index": 2}


def remap_atom_constraints(constraints, source_atoms, destination_atoms, crosswalk, *, already_remapped=False,
                           consumed_fields=(), non_index_before=None, non_index_after=None):
    """Crosswalk indexes are 0-based; atom identities are caller-provided full identities.

    Full identities must include chain, residue identity, atom name and element.
    Any additional identity metadata (entity, symmetry, record) is also compared.
    This JSON gate uses tuple-major lists, not the Boltz arity-by-N tensor layout.
    Padding cannot be mapped; dropped atoms used by any constraint fail closed.
    """
    def fail(message, **details):
        raise ScientificError("D2_CONSTRAINT_FAILURE", message, **details)
    if already_remapped:
        fail("Repeated remap is forbidden")
    if non_index_before != non_index_after:
        fail("Non-index features changed during remap")
    if len(crosswalk) != len(source_atoms):
        fail("Crosswalk cardinality mismatch")
    used, signatures = set(), set()
    required = {"chain", "residue", "atom_name", "element"}
    for atom in source_atoms + destination_atoms:
        if not required <= atom.keys():
            fail("Atom identity must include chain, residue, atom name and element")
    def identity(atom):
        return {k: v for k, v in atom.items() if k != "padding"}
    for atoms in (source_atoms, destination_atoms):
        labels = [digest(identity(a)) for a in atoms if not a.get("padding")]
        if len(labels) != len(set(labels)):
            fail("Ambiguous duplicate source or target atom identity")
    real_target = {i for i, atom in enumerate(destination_atoms) if not atom.get("padding")}
    if real_target != set(range(len(real_target))):
        fail("Target padding is not trailing")
    for source_index, dest in enumerate(crosswalk):
        if dest is None:
            continue
        if type(dest) is not int or not 0 <= dest < len(destination_atoms) or dest in used:
            fail("Invalid, duplicate or padding crosswalk index")
        source, target = source_atoms[source_index], destination_atoms[dest]
        if source.get("padding") or target.get("padding"):
            fail("Padding atoms cannot satisfy constraints")
        source_identity = identity(source)
        if source_identity != identity(target):
            fail("Crosswalk changed atom identity despite valid index", source_index=source_index, destination_index=dest)
        signature = digest(source_identity)
        if signature in signatures:
            fail("Ambiguous duplicate atom identity")
        signatures.add(signature)
        used.add(dest)
    if used != real_target:
        fail("Target atom crosswalk is not a complete bijection")
    output, reports = {}, {}
    for name, tuples in constraints.items():
        if name not in ARITY:
            if tuples:
                fail("Nonempty constraint consumer unsupported", field=name)
            output[name], reports[name] = [], {"status": "NOT_APPLICABLE"}
            continue
        mapped = []
        for entry in tuples:
            if len(entry) != ARITY[name]:
                fail("Constraint tuple cardinality mismatch", field=name)
            row = []
            for index in entry:
                if type(index) is not int or not 0 <= index < len(source_atoms) or crosswalk[index] is None:
                    fail("Required constrained atom missing from crop", field=name, index=index)
                row.append(crosswalk[index])
            # List order is intentionally preserved (chirality/bond direction).
            if [crosswalk.index(i) for i in row] != list(entry):
                fail("Atom reverse mapping mismatch")
            mapped.append(row)
        output[name] = mapped
        reports[name] = {"status": "PASS" if tuples else "NOT_APPLICABLE", "source_tuple_count": len(tuples), "target_tuple_count": len(mapped),
                         "consumption_status": "OBSERVED" if name in consumed_fields and tuples else "NOT_YET_GENERATED", "satisfaction_status": "NOT_EVALUATED"}
    return {"constraints": output, "checks": reports, "crosswalk_sha256": digest(crosswalk), "status": "PASS", "index_base": 0,
            "json_constraint_layout": "N_BY_ARITY", "boltz_tensor_layout": "ARITY_BY_N_REQUIRES_VERIFIED_CONSUMER_TRANSPOSE",
            "scientific_scope": "IDENTITY_REMAP_ONLY_NOT_GEOMETRY_OR_CONSUMER_VALIDATION"}
