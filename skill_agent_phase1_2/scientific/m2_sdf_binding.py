"""Isolated RDKit identity check for bounded historical SDF artifacts."""
import base64
import io
import json
import sys

from rdkit import Chem


def identify(blobs):
    if not 1 <= len(blobs) <= 96:
        raise ValueError("PREDICTION_SDF_COUNT")
    result={}
    for key, encoded in blobs.items():
        raw=base64.b64decode(encoded,validate=True)
        if not 0 < len(raw) <= 1024*1024:
            raise ValueError("PREDICTION_SDF_SIZE")
        supplier=Chem.ForwardSDMolSupplier(io.BytesIO(raw),sanitize=True,removeHs=False)
        mol=next(supplier,None)
        if mol is None or next(supplier,None) is not None or not 0 < mol.GetNumAtoms() <= 1024:
            raise ValueError("PREDICTION_SDF_INVALID")
        for atom in mol.GetAtoms():
            atom.SetAtomMapNum(0)
        result[key]=Chem.MolToInchiKey(mol)
    return result


if __name__=="__main__":
    print(json.dumps(identify(json.load(sys.stdin))))

