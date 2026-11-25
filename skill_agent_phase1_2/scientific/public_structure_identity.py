"""Check a deposited instance against CCD chemistry and unchanged experimental coordinates."""
import json
from math import dist
import sys


def verify(sdf, descriptor, atoms):
    from rdkit import Chem, rdBase
    raw=sdf.split("$$$$")
    if len([block for block in raw if block.strip()])!=1: raise ValueError("EXPECTED_SINGLE_INSTANCE_SDF")
    mol=Chem.MolFromMolBlock(raw[0],sanitize=True,removeHs=True,strictParsing=True)
    if mol is None or mol.GetNumConformers()!=1 or not mol.GetConformer().Is3D():
        raise ValueError("INSTANCE_SDF_3D_REQUIRED")
    if not 1<=mol.GetNumAtoms()<=512: raise ValueError("LIGAND_ATOM_LIMIT")
    coord=mol.GetConformer()
    observed=[a for a in atoms if a["element"].upper() not in {"H","D"}]
    if any(a["alt"] for a in observed):raise ValueError("INSTANCE_ALTLOC_REQUIRES_REVIEW")
    if len(observed)!=mol.GetNumAtoms():raise ValueError("INSTANCE_HEAVY_ATOM_COUNT_MISMATCH")
    used=set()
    for atom in mol.GetAtoms():
        p=tuple(coord.GetAtomPosition(atom.GetIdx()))
        matches=[i for i,a in enumerate(observed) if atom.GetSymbol().upper()==a["element"].upper() and dist(a["xyz"],p)<=0.015]
        if len(matches)!=1 or matches[0] in used:raise ValueError("INSTANCE_COORDINATES_MISMATCH")
        used.add(matches[0])
    def identity(m):
        return Chem.MolToSmiles(m,isomericSmiles=True),Chem.MolToInchiKey(m)
    stereo,key=identity(mol)
    derived=Chem.Mol(mol)
    Chem.AssignStereochemistryFrom3D(derived,replaceExistingTags=True)
    if identity(derived)!=(stereo,key):raise ValueError("INSTANCE_STEREO_COORDINATE_CONFLICT")
    if any(str(s.specified)!="Specified" for s in Chem.FindPotentialStereo(mol)):
        raise ValueError("UNRESOLVED_LIGAND_STEREOCHEMISTRY")
    authorities=[Chem.MolFromSmiles(s) for s in descriptor["smiles"]]
    if key!=descriptor["full_inchikey"] or not any(a is not None and identity(a)==(stereo,key) for a in authorities):
        raise ValueError("INSTANCE_CCD_IDENTITY_OR_STEREO_CONFLICT")
    return {"canonical_isomeric_smiles":stereo,"full_inchikey":key,"heavy_atoms":len(used),"rdkit":rdBase.rdkitVersion,
            "coordinate_tolerance_angstrom":0.015,"status":"QUALIFIED"}


if __name__=="__main__":
    from .geometry_worker import limit_memory
    limit_memory()
    try:
        result=verify(**json.load(sys.stdin))
    except (ValueError,KeyError,RuntimeError) as exc:
        result={"status":"HOLD","reason":str(exc)[:160]}
    print(json.dumps(result))
