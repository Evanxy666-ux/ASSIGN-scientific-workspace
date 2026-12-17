"""Deterministic local atom/bond editing and atom-map validation for BYOK proposals."""
from collections import deque
import json

from rdkit import Chem
from . import m1_chemistry as core
from .byok_edit_schema import validate_proposal
from .contracts import digest
from .byok_qualification import check_regions, depiction, goal

VERSION = "ASSIGN_BYOK_MAPPED_EDIT_V1"
ORDERS = {name: getattr(Chem.BondType, name) for name in ("SINGLE", "DOUBLE", "TRIPLE")}


def fail(code):
    raise ValueError(code)


def _edge(a, b):
    return tuple(sorted((a, b)))


def _atoms(mol):
    return {atom.GetAtomMapNum(): atom for atom in mol.GetAtoms()}


def _bonds(mol):
    return {_edge(b.GetBeginAtom().GetAtomMapNum(), b.GetEndAtom().GetAtomMapNum()): str(b.GetBondType())
            for b in mol.GetBonds()}


def _neighbors(atom):
    return [a.GetAtomMapNum() for a in atom.GetNeighbors()]


def _stereo(mol):
    """Local orientations using map references, independent of RDKit canonical atom order."""
    centers, doubles = {}, {}
    for a in mol.GetAtoms():
        tag = a.GetChiralTag()
        if tag == Chem.ChiralType.CHI_UNSPECIFIED:
            continue
        if tag not in (Chem.ChiralType.CHI_TETRAHEDRAL_CCW, Chem.ChiralType.CHI_TETRAHEDRAL_CW):
            fail("UNSUPPORTED_STEREO_CLASS")
        neighbors = _neighbors(a)
        inversions = sum(v > w for i, v in enumerate(neighbors) for w in neighbors[i + 1:])
        parity = (int(tag == Chem.ChiralType.CHI_TETRAHEDRAL_CW) + inversions) % 2
        centers[a.GetAtomMapNum()] = (tuple(sorted(neighbors)), parity)
    for b in mol.GetBonds():
        stereo = b.GetStereo()
        if stereo == Chem.BondStereo.STEREONONE:
            continue
        if stereo not in (Chem.BondStereo.STEREOE, Chem.BondStereo.STEREOZ,
                          Chem.BondStereo.STEREOCIS, Chem.BondStereo.STEREOTRANS):
            fail("UNSUPPORTED_STEREO_CLASS")
        endpoints = [b.GetBeginAtom(), b.GetEndAtom()]
        controls = [mol.GetAtomWithIdx(i).GetAtomMapNum() for i in b.GetStereoAtoms()]
        if len(controls) != 2:
            fail("INVALID_STEREO_CONTROLS")
        opposite = int(stereo in (Chem.BondStereo.STEREOE, Chem.BondStereo.STEREOTRANS))
        adjacent = []
        for i, atom in enumerate(endpoints):
            terminal_refs = sorted(set(_neighbors(atom)) - {endpoints[1 - i].GetAtomMapNum()})
            if controls[i] not in terminal_refs:
                fail("INVALID_STEREO_CONTROLS")
            opposite ^= int(controls[i] != terminal_refs[0])
            adjacent.append((atom.GetAtomMapNum(), tuple(terminal_refs)))
        doubles[_edge(*(a.GetAtomMapNum() for a in endpoints))] = (tuple(sorted(adjacent)), opposite)
    return centers, doubles


def _protected(mol):
    """Peel acyclic side chains to protect rings and all connecting core paths."""
    neighbors = {m: set(_neighbors(a)) for m, a in _atoms(mol).items()}
    leaves = deque(i for i, n in neighbors.items() if len(n) <= 1)
    while leaves:
        i = leaves.popleft()
        if i not in neighbors:
            continue
        for j in neighbors.pop(i):
            neighbors[j].remove(i)
            if len(neighbors[j]) == 1:
                leaves.append(j)
    locked = set(neighbors)
    for atom_id, (refs, _) in _stereo(mol)[0].items():
        locked.update((atom_id, *refs))
    for pair, (sides, _) in _stereo(mol)[1].items():
        locked.update(pair)
        for _, refs in sides:
            locked.update(refs)
    locked.update(i for i, a in _atoms(mol).items() if a.GetAtomicNum() == 1)
    return locked


def _parent(req):
    smiles = req.get("smiles")
    mol = core.parse_smiles(smiles)
    params = Chem.SmilesParserParams()
    params.removeHs = False
    params.parseName = False
    explicit = Chem.MolFromSmiles(smiles, params)
    if explicit.GetNumAtoms() != mol.GetNumAtoms():
        fail("EXPLICIT_HYDROGEN_MAPPING_REQUIRES_REVIEW")
    if len(Chem.GetMolFrags(mol)) != 1 or any(a.GetNumRadicalElectrons() for a in mol.GetAtoms()):
        fail("PARENT_REQUIRES_SINGLE_CLOSED_SHELL_GRAPH")
    if mol.GetNumAtoms() >= 10000:
        fail("PARENT_MAP_RANGE_EXCEEDED")
    for a in mol.GetAtoms():
        a.SetAtomMapNum(a.GetIdx() + 1)
    atoms = _atoms(mol)
    available = set(atoms) - _protected(mol)
    requested = req.get("allowed_map_ids")
    if requested is not None:
        if (not isinstance(requested, list) or any(type(i) is not int or i not in available for i in requested)
                or len(set(requested)) != len(requested)):
            fail("INVALID_EDIT_REGION")
        available = set(requested)
    if not available:
        fail("NO_ELIGIBLE_EDIT_REGION")
    anchors = set().union(*[set(_neighbors(atoms[i])) - available for i in available])
    mapped = Chem.MolToSmiles(mol, isomericSmiles=True)
    ident = core.profile(smiles)["identity"]
    maps = sorted(available)
    binding = {"mapped_smiles": mapped, "allowed_map_ids": maps, "anchors": sorted(anchors),
               "parent_identity_hash": ident["identity_hash"], "map_version": VERSION}
    binding["map_sha256"] = digest(binding)
    if req.get("expected_map_sha256", binding["map_sha256"]) != binding["map_sha256"]:
        fail("PARENT_MAPPING_CHANGED")
    binding["atom_maps"] = [{"map_id": i, "parent_index": a.GetIdx(), "element": a.GetSymbol()}
                            for i, a in atoms.items()]
    return mol, binding


def parent(req):
    return _parent(req)[1]


def _apply(mol, allowed, operations):
    check_regions(_atoms(mol), allowed, operations)
    rw = Chem.RWMol(mol)
    parent_ids = set(_atoms(mol))
    atom_fields, added, bond_fields = set(), set(), set()
    expected_bonds = _bonds(mol)
    # Record and compare full atom identities independently of canonical serialization.
    required_atoms = {i: (a.GetSymbol(), a.GetFormalCharge(), a.GetIsotope()) for i, a in _atoms(mol).items()}
    for op in operations:
        name = op["op"]
        atoms = _atoms(rw)
        if name in ("ADD_ATOM", "DEL_ATOM", "MUTATE_ATOM"):
            i = op["map_id"]
            if i in atom_fields:
                fail("CONFLICTING_ATOM_EDIT")
            atom_fields.add(i)
            if name == "ADD_ATOM":
                if i < 10000 or i in parent_ids or len(added) >= 2:
                    fail("NEW_ATOM_OUTSIDE_CONTRACT")
                new = Chem.Atom(op["element"])
                new.SetAtomMapNum(i)
                rw.AddAtom(new)
                added.add(i)
                required_atoms[i] = (op["element"], 0, 0)
                continue
            if i not in allowed or i not in atoms:
                fail("ATOM_OUTSIDE_EDIT_REGION")
            a = atoms[i]
            if name == "DEL_ATOM":
                if any(i in edge for edge in bond_fields):
                    fail("CONFLICTING_ATOM_AND_BOND_EDIT")
                rw.RemoveAtom(a.GetIdx())
                del required_atoms[i]
                expected_bonds = {pair: v for pair, v in expected_bonds.items() if i not in pair}
            else:
                if a.GetSymbol() == op["element"]:
                    fail("NO_OP_ELEMENT_CHANGE")
                a.SetAtomicNum(Chem.GetPeriodicTable().GetAtomicNumber(op["element"]))
                required_atoms[i] = (op["element"], a.GetFormalCharge(), a.GetIsotope())
            continue
        a, b = op["map_a"], op["map_b"]
        edge = _edge(a, b)
        if (a == b or edge in bond_fields or any(i not in atoms or i not in allowed | added for i in edge)):
            fail("INVALID_BOND_TARGET_OR_REGION")
        bond_fields.add(edge)
        prev = rw.GetBondBetweenAtoms(atoms[a].GetIdx(), atoms[b].GetIdx())
        if name == "ADD_BOND":
            if prev:
                fail("BOND_ALREADY_EXISTS")
            rw.AddBond(atoms[a].GetIdx(), atoms[b].GetIdx(), ORDERS[op["order"]])
            expected_bonds[edge] = op["order"]
        elif name == "DEL_BOND":
            if not prev:
                fail("BOND_DOES_NOT_EXIST")
            rw.RemoveBond(atoms[a].GetIdx(), atoms[b].GetIdx())
            del expected_bonds[edge]
        else:
            if not prev or prev.GetBondType() == ORDERS[op["order"]] or prev.GetIsAromatic():
                fail("INVALID_BOND_ORDER_CHANGE")
            prev.SetBondType(ORDERS[op["order"]])
            expected_bonds[edge] = op["order"]
    if not rw.GetNumAtoms() or len(Chem.GetMolFrags(rw)) != 1:
        fail("FRAGMENT_OR_EMPTY_PRODUCT")
    try:
        Chem.SanitizeMol(rw)
        Chem.AssignStereochemistry(rw, cleanIt=True, force=True)
    except (ValueError, RuntimeError) as exc:
        raise ValueError("PRODUCT_VALENCE_OR_SANITIZATION_FAILED") from exc
    if any(a.GetNumRadicalElectrons() for a in rw.GetAtoms()):
        fail("OPEN_SHELL_PRODUCT")
    graph_atoms = {i: (a.GetSymbol(), a.GetFormalCharge(), a.GetIsotope()) for i, a in _atoms(rw).items()}
    if required_atoms != graph_atoms or expected_bonds != _bonds(rw):
        fail("REALIZED_GRAPH_DIFFERS_FROM_DECLARED_EDITS")
    if _stereo(mol) != _stereo(rw):
        fail("SOURCE_STEREO_OR_NEIGHBORHOOD_CHANGED")
    return rw, required_atoms, expected_bonds


def edit(req):
    proposal = req.get("proposal")
    ops = validate_proposal(proposal)
    mol, binding = _parent(req)
    rw, required_atoms, expected_bonds = _apply(mol, set(binding["allowed_map_ids"]), ops)
    plain = Chem.Mol(rw)
    product_ids = [a.GetAtomMapNum() for a in plain.GetAtoms()]
    for a in plain.GetAtoms():
        a.SetAtomMapNum(0)
    Chem.AssignStereochemistry(plain, cleanIt=True, force=True)
    core.check_representation(plain)
    smi = Chem.MolToSmiles(plain, canonical=True, isomericSmiles=True)
    order = json.loads(plain.GetProp("_smilesAtomOutputOrder"))
    parsed = core.parse_smiles(smi)
    if (len(order) != len(required_atoms) or sorted(order) != list(range(len(order)))
            or len(order) != parsed.GetNumAtoms() or Chem.MolToInchiKey(plain) != Chem.MolToInchiKey(parsed)):
        fail("CANONICAL_ROUNDTRIP_FAILED")
    child_maps = [product_ids[i] for i in order]
    for atom, i in zip(parsed.GetAtoms(), child_maps):
        atom.SetAtomMapNum(i)
    check = {i: (a.GetSymbol(), a.GetFormalCharge(), a.GetIsotope()) for i, a in _atoms(parsed).items()}
    if check != required_atoms or expected_bonds != _bonds(parsed) or _stereo(mol) != _stereo(parsed):
        fail("CANONICAL_MAPPING_OR_STEREO_FAILED")
    parent_profile, child = core.profile(req["smiles"]), core.profile(smi)
    if parent_profile["identity"]["full_inchikey"] == child["identity"]["full_inchikey"]:
        fail("EDIT_PRODUCED_NO_NEW_IDENTITY")
    parent_atoms = _atoms(mol)
    child_index = {i: j for j, i in enumerate(child_maps)}
    mapping = [{"map_id": i, "parent_index": a.GetIdx(), "child_index": child_index[i]}
               for i, a in parent_atoms.items() if i in child_index]
    all_ids = sorted(set(parent_atoms) | set(child_index))
    parent_bonds = _bonds(mol)
    different_bonds = sorted(k for k in parent_bonds.keys() | expected_bonds.keys()
                             if parent_bonds.get(k) != expected_bonds.get(k))
    affected = {i for k in different_bonds for i in k}
    changed_atoms = []
    for i in all_ids:
        before = parent_atoms[i].GetSymbol() if i in parent_atoms else None
        after = required_atoms[i][0] if i in required_atoms else None
        if before != after or i in affected:
            changed_atoms.append({"map_id": i, "before": before, "after": after,
                                  "parent_index": parent_atoms[i].GetIdx() if i in parent_atoms else None,
                                  "child_index": child_index.get(i)})
    for field, profile, drawing, indices in (
        ("parent_index", parent_profile, mol, {i: a.GetIdx() for i, a in parent_atoms.items()}),
        ("child_index", child, parsed, child_index),
    ):
        marks = [a[field] for a in changed_atoms if a[field] is not None]
        edges = [(indices[a], indices[b]) for a, b in different_bonds if a in indices and b in indices]
        profile["highlighted_svg"] = depiction(drawing, marks, edges)
    qualification = goal(req.get("objective"), req.get("objective_kind"), parent_profile["descriptors"], child["descriptors"])
    return {"status": "PASS", "method": VERSION, "origin": "AI_PROPOSAL", "parent": parent_profile, "child": child,
            "parent_identity_hash": binding["parent_identity_hash"], "child_identity_hash": child["identity"]["identity_hash"],
            "map_sha256": binding["map_sha256"], "operations": ops + [{"op": "STOP"}], "atom_mapping": mapping,
            "changed_atoms": changed_atoms, "changed_bonds": [{"maps": list(k), "before": parent_bonds.get(k),
            "after": expected_bonds.get(k)} for k in different_bonds],
            "stereo": {"status": "PRESERVED", "criterion": "MAPPED_LOCAL_PARITY_AND_DOUBLE_BOND_CONTROLS"},
            "provenance": "REAL_COMPUTED", "new_affinity_prediction": False,
            "predicted_ic50_like": None, "experimental_activity": "NOT_AVAILABLE",
            "goal_status": qualification["status"], "objective_qualification": qualification}
