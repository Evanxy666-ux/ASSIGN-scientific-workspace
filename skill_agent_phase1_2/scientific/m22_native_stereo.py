"""Stage 3B evidence from the original Boltz 2.2.1 Target, plus coordinate-only stereo review."""
import math


# Boltz 2.2.1 data.const.bond_types. Changes to schema.py require a new source pin.
_BOND_TYPES = ("OTHER", "SINGLE", "DOUBLE", "TRIPLE", "AROMATIC", "COVALENT")
_COORD_TOL = 0.001  # Angstrom; same precision guard as exported coordinate round-trip.


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def stereo_sites(mol):
    from rdkit import Chem
    from rdkit.Chem import rdCIPLabeler

    # RDKit's stereo routines may update computed properties. Always use an observer copy.
    copy = Chem.Mol(mol)
    Chem.AssignStereochemistry(copy, cleanIt=True, force=True)
    rdCIPLabeler.AssignCIPLabels(copy)
    centers = {a.GetIdx(): a.GetProp("_CIPCode") for a in copy.GetAtoms() if a.HasProp("_CIPCode")}
    doubles = {b.GetIdx(): b.GetProp("_CIPCode") for b in copy.GetBonds()
               if b.HasProp("_CIPCode") and b.GetBondType() == Chem.BondType.DOUBLE}
    return centers, doubles


def capture_indices(target, mol, names, offset):
    """Bind names to real structure rows and ligand-local Boltz constraint atom tuples."""
    structure = target.structure
    observed = {str(row["name"]): offset + i for i, row in
                enumerate(structure.atoms[offset:offset + len(names)])}
    _require(len(observed) == len(names) and set(observed) == set(names), "NATIVE_CAPTURE_ROW_BIJECTION")
    indices = [observed[name] for name in names]
    rdkit_for = {row: idx for idx, row in enumerate(indices)}

    model_bonds = {}
    for bond in structure.bonds:
        src, dst = int(bond["atom_1"]), int(bond["atom_2"])
        if src not in rdkit_for and dst not in rdkit_for:
            continue
        _require(src in rdkit_for and dst in rdkit_for, "NATIVE_CAPTURE_COVALENT_LIGAND_UNSUPPORTED")
        key = tuple(sorted((src, dst)))
        kind = int(bond["type"])
        _require(0 <= kind < len(_BOND_TYPES) and key not in model_bonds, "NATIVE_CAPTURE_MODEL_BOND_CONFLICT")
        model_bonds[key] = _BOND_TYPES[kind]
    topology = []
    for bond in mol.GetBonds():
        pair = sorted([indices[bond.GetBeginAtomIdx()], indices[bond.GetEndAtomIdx()]])
        _require(model_bonds.pop(tuple(pair), None) == str(bond.GetBondType()), "NATIVE_CAPTURE_MODEL_BOND_CONFLICT")
        topology.append({"rdkit_bond_index": bond.GetIdx(), "structure_indices": pair,
                         "bond_type": str(bond.GetBondType())})
    _require(not model_bonds, "NATIVE_CAPTURE_MODEL_BOND_CONFLICT")

    constraints = target.residue_constraints
    _require(constraints is not None, "NATIVE_CAPTURE_CONSTRAINT_TABLES_MISSING")
    coverage = summarize_constraints(mol, indices, constraints.chiral_atom_constraints, constraints.stereo_bond_constraints)
    return indices, topology, coverage


def summarize_constraints(mol, indices, atom_constraints, bond_constraints):
    rdkit_for = {idx: i for i, idx in enumerate(indices)}
    centers, doubles = stereo_sites(mol)
    chiral = {idx: {"rdkit_index": idx, "structure_index": indices[idx], "expected": label, "constraints": []}
              for idx, label in centers.items()}
    stereo = {}
    for idx, label in doubles.items():
        bond = mol.GetBondWithIdx(idx)
        ends = tuple(sorted((bond.GetBeginAtomIdx(), bond.GetEndAtomIdx())))
        stereo[ends] = {"rdkit_bond_index": idx, "structure_indices": [indices[i] for i in ends],
                        "expected": label, "constraints": []}
    for kind, table in (("atom", atom_constraints), ("bond", bond_constraints)):
        for item in table:
            rows = [int(i) for i in item["atom_idxs"]]
            if not any(r in rdkit_for for r in rows):
                continue
            _require(len(rows) == len(set(rows)) == 4 and all(r in rdkit_for for r in rows),
                     "NATIVE_CAPTURE_CONSTRAINT_SCOPE")
            a, b, c, d = [rdkit_for[r] for r in rows]
            if kind == "atom":
                site = chiral.get(d)
                edges = ((a,d), (b,d), (c,d))
                direction = {"is_r": bool(item["is_r"])}
            else:
                site = stereo.get(tuple(sorted((b,c))))
                edges = ((a,b), (b,c), (c,d))
                direction = {"is_e": bool(item["is_e"])}
            _require(site is not None and all(mol.GetBondBetweenAtoms(i,j) is not None for i,j in edges),
                     "NATIVE_CAPTURE_CONSTRAINT_IDENTITY")
            # Non-reference tuples can use other substituents; retain native atom order and polarity.
            site["constraints"].append({"structure_indices": rows, "is_reference": bool(item["is_reference"]), **direction})
    for site in (*chiral.values(), *stereo.values()):
        site["covered"] = any(row["is_reference"] for row in site["constraints"])
        for row in site["constraints"]:
            if row["is_reference"] and site["expected"] in ("R","S","E","Z"):
                _require(row.get("is_r", row.get("is_e")) == (site["expected"] in ("R","E")),
                         "NATIVE_CAPTURE_CONSTRAINT_ORIENTATION_CONFLICT")
    return {"chiral_centers": list(chiral.values()), "stereo_bonds": list(stereo.values()),
            "covered_chiral_centers": sum(s["covered"] for s in chiral.values()),
            "covered_stereo_bonds": sum(s["covered"] for s in stereo.values())}


def replay_coverage(mol, indices, coverage):
    """Recheck coverage against the authoritative graph; upstream authenticity is receipt-bound."""
    def native_rows(sites, field):
        for site in sites:
            for row in site["constraints"]:
                yield {"atom_idxs":row["structure_indices"], "is_reference":row["is_reference"], field:row[field]}
    return summarize_constraints(mol, indices, native_rows(coverage["chiral_centers"], "is_r"),
                                 native_rows(coverage["stereo_bonds"], "is_e"))


def sdf_declarations(raw):
    """Return literal V3000 stereo declarations, independently of RDKit's 3D interpretation."""
    text = raw.decode("utf8")
    sections = {}
    for kind in ("ATOM", "BOND"):
        start = "M  V30 BEGIN " + kind
        end = "M  V30 END " + kind
        _require(text.count(start) == text.count(end) == 1, "NATIVE_CHEM_V3000_DECLARATIONS_REQUIRED")
        value = text.split(start, 1)[1].split(end, 1)[0].replace("-\nM  V30 ", "")
        entries = []
        for line in value.splitlines():
            fields = line.split()
            if len(fields) < 4 or fields[:2] != ["M","V30"]:
                continue
            cfg = [token[4:] for token in fields if token.startswith("CFG=")]
            if cfg:
                _require(len(cfg)==1 and cfg[0] in ("0","1","2","3"), "NATIVE_CHEM_V3000_CFG_INVALID")
                entry = {"molfile_index":int(fields[2]), "cfg":int(cfg[0])}
                if kind == "BOND":
                    entry["molfile_atom_indices"] = [int(fields[4]),int(fields[5])]
                entries.append(entry)
        sections[kind.lower()] = entries
    return sections


def _sub(a, b):
    return tuple(x-y for x,y in zip(a,b))


def _dot(a, b):
    return sum(x*y for x,y in zip(a,b))


def _cross(a,b):
    return (a[1]*b[2]-a[2]*b[1], a[2]*b[0]-a[0]*b[2], a[0]*b[1]-a[1]*b[0])


def _length(a):
    return math.sqrt(_dot(a,a))


def _oriented_volume(conf, center, neighbors):
    # With 3 heavy neighbours use the central atom as the fourth point (implicit H).
    points = [tuple(conf.GetAtomPosition(i)) for i in neighbors]
    pivot = points.pop() if len(points) == 4 else tuple(conf.GetAtomPosition(center))
    x,y,z = [_sub(p, pivot) for p in points]
    vol = _dot(_cross(x,y),z)
    e = 2*math.sqrt(3)*_COORD_TOL
    a,b,c = map(_length,(x,y,z))
    uncertainty = e*(a*b+b*c+c*a) + e*e*(a+b+c) + e**3
    return vol, abs(vol) > uncertainty


def _ez_geometry(conf, bond):
    ids = list(bond.GetStereoAtoms())
    if len(ids) != 2:
        return None, False
    a,b = (tuple(conf.GetAtomPosition(i)) for i in (bond.GetBeginAtomIdx(),bond.GetEndAtomIdx()))
    u,v = (tuple(conf.GetAtomPosition(i)) for i in ids)
    axis = _sub(b,a)
    s,t = _sub(u,a), _sub(v,b)
    n,m = _cross(axis,s), _cross(axis,t)
    dot = _dot(n,m)
    e = 2*math.sqrt(3)*_COORD_TOL
    dn,dm = (e*(_length(axis)+_length(w))+e*e for w in (s,t))
    uncertainty = dn*_length(m) + dm*_length(n) + dn*dm
    return dot, abs(dot) > uncertainty


def coordinate_stereo(mol):
    """Independently assign from the original coordinates on a tag-stripped graph copy."""
    from rdkit import Chem

    expected_atoms, expected_bonds = stereo_sites(mol)
    actual = Chem.Mol(mol)
    Chem.RemoveStereochemistry(actual)
    for obj in (*actual.GetAtoms(), *actual.GetBonds()):
        for prop in ("_CIPCode", "_CIPRank", "_MolFileBondStereo", "_MolFileBondCfg"):
            if obj.HasProp(prop):
                obj.ClearProp(prop)
    for bond in actual.GetBonds():
        bond.SetBondDir(Chem.BondDir.NONE)
    Chem.AssignStereochemistryFrom3D(actual, confId=0, replaceExistingTags=True)
    atoms, bonds = stereo_sites(actual)
    sites = []
    for idx, label in expected_atoms.items():
        neighbors = sorted(a.GetIdx() for a in mol.GetAtomWithIdx(idx).GetNeighbors())
        value, stable = (_oriented_volume(actual.GetConformer(), idx, neighbors)
                         if len(neighbors) in (3,4) else (None,False))
        sites.append({"kind":"tetrahedron", "rdkit_index":idx, "neighbor_indices":neighbors,
                      "volume6_A3":None if value is None else round(value,6), "expected":label,
                      "observed":atoms.get(idx) if stable else None})
    for idx,label in expected_bonds.items():
        bond = mol.GetBondWithIdx(idx)
        value, stable = _ez_geometry(actual.GetConformer(), bond)
        sites.append({"kind":"double_bond", "rdkit_bond_index":idx, "substituent_indices":list(bond.GetStereoAtoms()),
                      "plane_normal_dot_A4":None if value is None else round(value,6), "expected":label,
                      "observed":bonds.get(idx) if stable else None})
    for site in sites:
        site["status"] = ("UNKNOWN" if site["observed"] is None else
                          "MATCH" if site["observed"] == site["expected"] else "MISMATCH")
    graph_matches = Chem.MolToSmiles(actual) == Chem.MolToSmiles(mol)
    status = ("MISMATCH" if any(s["status"] == "MISMATCH" for s in sites) else
              "UNKNOWN" if any(s["status"] == "UNKNOWN" for s in sites) else
              "MATCH" if graph_matches else "MISMATCH")
    return actual, {"status":status, "coordinate_precision_guard_A":_COORD_TOL, "sites":sites}


class StereoReviewError(ValueError):
    def __init__(self, report):
        super().__init__("NATIVE_CHEM_POSE_STEREO_" + report["status"])
        self.report = report
