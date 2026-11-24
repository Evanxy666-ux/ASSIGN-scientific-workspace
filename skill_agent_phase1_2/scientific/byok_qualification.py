"""Scientific qualification of scoped edits and descriptor-only design objectives."""
import re

from rdkit import Chem
from rdkit.Chem import rdDepictor
from rdkit.Chem.Draw import rdMolDraw2D


def check_regions(atoms, allowed, operations):
    """Never let a bridge through new atoms join separate parent side chains."""
    unvisited = set(allowed)
    region = {}
    while unvisited:
        root = unvisited.pop()
        region[root] = root
        pending = [root]
        while pending:
            i = pending.pop()
            for n in atoms[i].GetNeighbors():
                j = n.GetAtomMapNum()
                if j in unvisited:
                    unvisited.remove(j)
                    region[j] = root
                    pending.append(j)
    touched = set()
    new_ids = {op["map_id"] for op in operations if op["op"] == "ADD_ATOM"}
    graph = {i: set() for i in new_ids}
    for op in operations:
        names = [op[k] for k in ("map_id", "map_a", "map_b") if k in op]
        touched.update(region[i] for i in names if i in region)
        if len(names) != 2:
            continue
        i, j = names
        if i in region and j in region and region[i] != region[j]:
            raise ValueError("CROSS_REGION_BOND_FORBIDDEN")
        if op["op"] == "ADD_BOND":
            if i in new_ids:
                graph[i].add(j)
            if j in new_ids:
                graph[j].add(i)
    if len(touched) > 2:
        raise ValueError("MAX_TWO_EDIT_REGIONS")
    for i in new_ids:
        seen = {i}
        pending = [i]
        attachments = set()
        while pending:
            for j in graph[pending.pop()]:
                if j in new_ids and j not in seen:
                    seen.add(j)
                    pending.append(j)
                elif j in region:
                    attachments.add(region[j])
        if len(attachments) != 1:
            raise ValueError("NEW_ATOMS_MUST_ATTACH_TO_ONE_EDIT_REGION")


def goal(objective, kind, parent, child):
    choices = {"LOWER_MW": "MW", "LOWER_CLOGP": "cLogP", "HYPOTHESIS_ONLY": None}
    if kind is None:
        name = re.sub(r"\s+", " ", str(objective or "").casefold()).strip().strip(".。!")
        terms = {
            "LOWER_MW": ("lower mw", "reduce mw", "lower molecular weight", "reduce molecular weight", "降低分子量", "减小分子量", "降低mw"),
            "LOWER_CLOGP": ("lower clogp", "reduce clogp", "lower calculated logp", "降低clogp", "降低 clogp"),
        }
        kind = next((k for k, values in terms.items() if name in values), "HYPOTHESIS_ONLY")
    if not isinstance(kind, str) or kind not in choices:
        raise ValueError("UNKNOWN_DESCRIPTOR_OBJECTIVE")
    descriptor = choices[kind]
    if descriptor is None:
        return {"kind": kind, "status": "DESIGN_HYPOTHESIS_NOT_VALIDATED", "measured": False}
    before, after = parent[descriptor], child[descriptor]
    return {"kind": kind, "descriptor": descriptor, "operator": "<", "parent_value": before, "child_value": after,
            "delta": after - before, "unit": "Da" if descriptor == "MW" else "dimensionless",
            "status": "DESCRIPTOR_GOAL_MET" if after < before else "DESCRIPTOR_GOAL_NOT_MET",
            "measured": False, "method": "LOCAL_RDKIT_DESCRIPTOR_COMPARISON"}


def depiction(molecule, atom_indices, bond_edges):
    drawing = Chem.Mol(molecule)
    for a in drawing.GetAtoms():
        a.SetAtomMapNum(0)
    marked_bonds = []
    for a, b in bond_edges:
        bond = drawing.GetBondBetweenAtoms(a, b)
        if bond is not None:
            marked_bonds.append(bond.GetIdx())
    rdDepictor.Compute2DCoords(drawing)
    drawer = rdMolDraw2D.MolDraw2DSVG(600, 420)
    color = (1.0, 0.69, 0.23)
    drawer.DrawMolecule(drawing, highlightAtoms=atom_indices, highlightBonds=marked_bonds,
                        highlightAtomColors={i: color for i in atom_indices},
                        highlightBondColors={i: color for i in marked_bonds})
    drawer.FinishDrawing()
    return drawer.GetDrawingText()
