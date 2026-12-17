"""Identity and stereo evidence for one originally registered, research-owned SDF."""
import base64
import io
import json
import sys
from rdkit import Chem


def stereo(job):
    raw=base64.b64decode(job["sdf"],validate=True)
    if not 0<len(raw)<=1_000_000 or raw.rstrip().splitlines()[-1].strip()!=b"$$$$":
        raise ValueError("D2_SDF_BOUNDS")
    records=Chem.ForwardSDMolSupplier(io.BytesIO(raw),sanitize=True,removeHs=False)
    original=next(records,None)
    expected=Chem.MolFromSmiles(job["smiles"])
    if original is None or expected is None or next(records,None) is not None:
        raise ValueError("D2_AUTHORITY_SDF_REQUIRED")
    original=Chem.RemoveHs(original)
    if Chem.MolToInchiKey(original)!=job["full_inchikey"] or Chem.MolToSmiles(original)!=Chem.MolToSmiles(expected) or any(
            str(x.specified)!="Specified" for x in Chem.FindPotentialStereo(expected)):
        raise ValueError("D2_AUTHORITY_SDF_IDENTITY_CONFLICT")
    atoms=[{"atom_index":a.GetIdx(),"CIP":a.GetProp("_CIPCode")} for a in expected.GetAtoms() if a.HasProp("_CIPCode")]
    bonds=[]
    for b in expected.GetBonds():
        label=str(b.GetStereo()).replace("STEREO","")
        if label in ("E","Z"):
            bonds.append({"bond_index":b.GetIdx(),"atoms":[b.GetBeginAtomIdx(),b.GetEndAtomIdx()],
                          "CIP":label,"controls":list(b.GetStereoAtoms()),"elements":b.GetBeginAtom().GetSymbol()+"="+b.GetEndAtom().GetSymbol()})
    return {"explicit_R_S":atoms,"explicit_E_Z":bonds}


if __name__=="__main__":
    print(json.dumps(stereo(json.load(sys.stdin))))

