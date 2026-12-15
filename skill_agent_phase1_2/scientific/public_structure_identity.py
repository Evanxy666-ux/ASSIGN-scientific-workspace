"""Validate a deposited ligand instance against the CCD graph and its unchanged coordinates."""
from collections import Counter
import json
from math import dist, isfinite
import sys

LEGACY_REVIEW = "ASSIGN_PUBLIC_CCD_INSTANCE_V3"
REVIEW = "ASSIGN_PUBLIC_CCD_INSTANCE_V4"


def phosphate_sites(mol):
    """Only non-isotopic oxygen phosphates with interchangeable terminal oxygens."""
    sites = set()
    for atom in mol.GetAtoms():
        if atom.GetSymbol()!="P" or atom.GetIsotope() or atom.GetFormalCharge() or atom.GetDegree()!=4:
            continue
        oxygens = list(atom.GetNeighbors())
        if any(a.GetSymbol()!="O" or a.GetIsotope() for a in oxygens):
            continue
        terminal = [a for a in oxygens if a.GetDegree()==1]
        oxo = [a for a in terminal if mol.GetBondBetweenAtoms(atom.GetIdx(),a.GetIdx()).GetBondTypeAsDouble()==2]
        if len(oxo)==1 and any(a not in oxo and (a.GetTotalNumHs()==1 or a.GetFormalCharge()==-1) for a in terminal):
            sites.add(atom.GetIdx())
    return sites


def normalized_identity(mol, error):
    from rdkit import Chem
    permitted = phosphate_sites(mol)
    for stereo in Chem.FindPotentialStereo(mol):
        if str(stereo.specified)=="Specified":
            continue
        if str(stereo.type)!="Atom_Tetrahedral" or stereo.centeredOn not in permitted:
            raise ValueError(error)
    normalized=Chem.Mol(mol)
    for idx in permitted:
        normalized.GetAtomWithIdx(idx).SetChiralTag(Chem.ChiralType.CHI_UNSPECIFIED)
    Chem.AssignStereochemistry(normalized,cleanIt=True,force=True)
    smiles,key=identity(normalized)
    if not key or key!=Chem.MolToInchiKey(mol):
        raise ValueError("PHOSPHATE_NORMALIZATION_CHANGED_IDENTITY")
    return smiles,key


def identity(mol):
    from rdkit import Chem
    return Chem.MolToSmiles(mol, isomericSmiles=True), Chem.MolToInchiKey(mol)


def authority_identity(descriptor):
    from rdkit import Chem
    results = set()
    for text in descriptor["smiles"]:
        mol = Chem.MolFromSmiles(text)
        if mol is None:
            raise ValueError("CCD_DESCRIPTOR_UNREADABLE")
        results.add(normalized_identity(mol, "CCD_STEREO_UNRESOLVED"))
    if len(results) != 1:
        raise ValueError("CCD_DESCRIPTOR_DISAGREEMENT")
    smiles, key = results.pop()
    if not key or key != descriptor["full_inchikey"]:
        raise ValueError("CCD_AUTHORITY_KEY_CONFLICT")
    return {"canonical_isomeric_smiles": smiles, "full_inchikey": key}


def observed_atoms(atoms):
    observed = [a for a in atoms if a["element"].upper() not in {"H", "D"}]
    if not 1 <= len(observed) <= 512:
        raise ValueError("LIGAND_ATOM_LIMIT")
    if any(a.get("alt") for a in observed):
        raise ValueError("INSTANCE_ALTLOC_REQUIRES_REVIEW")
    if any(not all(isfinite(float(v)) for v in a["xyz"]) or len(a["xyz"]) != 3 for a in observed):
        raise ValueError("INVALID_ATOM_COORDINATE")
    return observed


def qualified(mol, descriptor, source):
    from rdkit import Chem, rdBase
    observed = Chem.Mol(mol)
    Chem.AssignStereochemistryFrom3D(observed, replaceExistingTags=True)
    stereo, key = normalized_identity(observed, "UNRESOLVED_LIGAND_STEREOCHEMISTRY")
    authority = authority_identity(descriptor)
    if (stereo, key) != (authority["canonical_isomeric_smiles"], authority["full_inchikey"]):
        raise ValueError("INSTANCE_CCD_IDENTITY_OR_STEREO_CONFLICT")
    return {"canonical_isomeric_smiles": stereo, "full_inchikey": key, "heavy_atoms": mol.GetNumHeavyAtoms(),
            "rdkit": rdBase.rdkitVersion, "status": "QUALIFIED", "instance_source": source,
            "review_version": REVIEW}


def verify(sdf, descriptor, atoms):
    from rdkit import Chem
    blocks = [block for block in sdf.split("$$$$") if block.strip()]
    if len(blocks) != 1:
        raise ValueError("EXPECTED_SINGLE_INSTANCE_SDF")
    mol = Chem.MolFromMolBlock(blocks[0], sanitize=True, removeHs=True, strictParsing=True)
    if mol is None or mol.GetNumConformers() != 1 or not mol.GetConformer().Is3D():
        raise ValueError("INSTANCE_SDF_3D_REQUIRED")
    coord = mol.GetConformer()
    observed = observed_atoms(atoms)
    if len(observed) != mol.GetNumAtoms():
        raise ValueError("INSTANCE_HEAVY_ATOM_COUNT_MISMATCH")
    used = set()
    for atom in mol.GetAtoms():
        p = tuple(coord.GetAtomPosition(atom.GetIdx()))
        hits = [i for i, a in enumerate(observed) if atom.GetSymbol().upper() == a["element"].upper()
                and dist(a["xyz"], p) <= 0.015]
        if len(hits) != 1 or hits[0] in used:
            raise ValueError("INSTANCE_COORDINATES_MISMATCH")
        used.add(hits[0])
    result = qualified(mol, descriptor, "DEPOSITED_INSTANCE_SDF")
    if normalized_identity(mol, "UNRESOLVED_LIGAND_STEREOCHEMISTRY") != (result["canonical_isomeric_smiles"], result["full_inchikey"]):
        raise ValueError("INSTANCE_STEREO_COORDINATE_CONFLICT")
    return {**result, "coordinate_tolerance_angstrom": 0.015}


def verify_deposited_graph(atoms, descriptor, component_atoms, component_bonds, export_sdf=False):
    """Named archive component bonds and hydrogen counts; heavy positions only from this instance."""
    from rdkit import Chem
    observed = observed_atoms(atoms)
    names = {a["name"]: a for a in observed}
    definitions = {a["atom_id"]: a for a in component_atoms}
    if len(names) != len(observed) or len(definitions) != len(component_atoms):
        raise ValueError("AMBIGUOUS_DEPOSITED_ATOM_NAMES")
    heavy = {k for k, a in definitions.items() if a["type_symbol"].upper() not in {"H", "D"}}
    if not component_bonds or heavy != set(names):
        raise ValueError("INCOMPLETE_DEPOSITED_COMPONENT_GRAPH")
    mol = Chem.RWMol()
    positions = Chem.Conformer(len(observed))
    positions.Set3D(True)
    indices = {}
    for name, item in names.items():
        symbol = definitions[name]["type_symbol"]
        if symbol.upper() != item["element"].upper():
            raise ValueError("INSTANCE_ELEMENT_MISMATCH")
        atom = Chem.Atom(symbol.capitalize())
        atom.SetNoImplicit(True)
        # Missing charge stays neutral provisionally; full graph and authority identity must agree.
        charge = item.get("charge") or definitions[name].get("charge")
        if charge:
            atom.SetFormalCharge(int(charge))
        indices[name] = mol.AddAtom(atom)
        positions.SetAtomPosition(indices[name], tuple(item["xyz"]))
    orders = {"SING": Chem.BondType.SINGLE, "DOUB": Chem.BondType.DOUBLE, "TRIP": Chem.BondType.TRIPLE,
              "AROM": Chem.BondType.AROMATIC}
    seen = set()
    hydrogen_bonds = Counter()
    assigned_h = set()
    for bond in component_bonds:
        a, b = bond["atom_id_1"], bond["atom_id_2"]
        pair = tuple(sorted((a, b)))
        order = orders.get(bond["value_order"].upper())
        if a == b or pair in seen or a not in definitions or b not in definitions or order is None:
            raise ValueError("INVALID_DEPOSITED_COMPONENT_BOND")
        seen.add(pair)
        if a in indices and b in indices:
            mol.AddBond(indices[a], indices[b], order)
            continue
        h, partner = (a, b) if a not in indices else (b, a)
        if (partner not in indices or definitions[h]["type_symbol"].upper() != "H"
                or order != Chem.BondType.SINGLE or h in assigned_h):
            raise ValueError("UNSUPPORTED_COMPONENT_HYDROGEN")
        assigned_h.add(h)
        hydrogen_bonds[partner] += 1
    if assigned_h != set(definitions) - heavy:
        raise ValueError("INCOMPLETE_COMPONENT_HYDROGEN_BONDS")
    for name, count in hydrogen_bonds.items():
        mol.GetAtomWithIdx(indices[name]).SetNumExplicitHs(count)
    mol.AddConformer(positions)
    Chem.SanitizeMol(mol)
    Chem.AssignStereochemistryFrom3D(mol, replaceExistingTags=True)
    from rdkit.Chem import rdCIPLabeler
    rdCIPLabeler.AssignCIPLabels(mol)
    for name, idx in indices.items():
        atom = mol.GetAtomWithIdx(idx)
        expected = definitions[name].get("pdbx_stereo_config")
        if expected in ("R", "S") and (not atom.HasProp("_CIPCode") or atom.GetProp("_CIPCode") != expected):
            raise ValueError("DEPOSITED_ATOM_STEREO_CONFLICT")
    for row in component_bonds:
        stereo = row.get("pdbx_stereo_config")
        if stereo not in ("E", "Z"):
            continue
        a, b = indices.get(row["atom_id_1"]), indices.get(row["atom_id_2"])
        if a is None or b is None:
            raise ValueError("DEPOSITED_BOND_STEREO_CONFLICT")
        bond = mol.GetBondBetweenAtoms(a,b)
        if not bond.HasProp("_CIPCode") or bond.GetProp("_CIPCode") != stereo:
            raise ValueError("DEPOSITED_BOND_STEREO_CONFLICT")
    result=qualified(mol, descriptor, "DEPOSITED_MMCIF_NAMED_GRAPH")
    if export_sdf:
        result["posed_sdf"]=Chem.MolToMolBlock(mol)+"\n$$$$\n"
    return result


def dispatch(job):
    operation = job.pop("operation", "sdf")
    if operation == "authority":
        return {"status": "QUALIFIED", **authority_identity(job["descriptor"])}
    if operation == "graph":
        return verify_deposited_graph(**job)
    if operation == "sdf":
        return verify(**job)
    raise ValueError("UNKNOWN_INSTANCE_OPERATION")


if __name__ == "__main__":
    from .geometry_worker import limit_memory
    limit_memory()
    try:
        result = dispatch(json.load(sys.stdin))
    except (ValueError, KeyError, RuntimeError, TypeError) as exc:
        result = {"status": "HOLD", "reason": str(exc)[:160]}
    print(json.dumps(result))
