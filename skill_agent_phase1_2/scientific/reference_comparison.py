"""Run only inside the local RDKit environment. No normalization or API lookup."""
import json
import sys
from rdkit import DataStructs, rdBase, Chem
from rdkit.Chem import rdFingerprintGenerator
from rdkit.Chem.Scaffolds import MurckoScaffold
from .derivative_comparison import PROPERTIES, composition
from .m1_chemistry import parse_smiles, profile

FP = rdFingerprintGenerator.GetMorganGenerator(radius=2, fpSize=2048, includeChirality=True)


def describe(item):
    supplied=item["identity"]
    smiles=supplied["canonical_isomeric_smiles"]
    mol=parse_smiles(smiles)
    p=profile(smiles,mol)
    if p["identity"]["full_inchikey"]!=supplied["full_inchikey"]:
        raise ValueError("REFERENCE_IDENTITY_MISMATCH")
    if supplied.get("identity_hash") and supplied["identity_hash"]!=p["identity"]["identity_hash"]:
        raise ValueError("FROZEN_IDENTITY_MISMATCH")
    scaffold=Chem.MolToSmiles(MurckoScaffold.GetScaffoldForMol(mol),isomericSmiles=True)
    return (p | {"scaffold":scaffold}, FP.GetFingerprint(mol),composition(mol))


def compare(request):
    if len(request["subjects"])>3 or len(request["references"])>8:
        raise ValueError("COMPARISON_LIMIT")
    subjects=[(s,describe(s)) for s in request["subjects"]]
    valid, comparisons, limits, rejected = [], [], [], []
    for ref in request["references"]:
        try:
            data, fp, counts=describe(ref)
        except (ValueError, RuntimeError) as exc:
            reason=str(exc)
            code = reason if reason in {"UNDEFINED_STEREO","REFERENCE_IDENTITY_MISMATCH","FROZEN_IDENTITY_MISMATCH","INVALID_SMILES"} else "REQUIRES_REVIEW"
            rejected.append({"id":ref["id"],"reason":code})
            limits.append(f"{ref['id']}: chemical identity QC ({code})")
            continue
        valid.append({**ref,"identity":data["identity"],"properties":data["descriptors"],"svg":data["svg"],"scaffold":data["scaffold"]})
        for subject,(p,fp2,c2) in subjects:
            props=[]
            for key,label,unit in PROPERTIES:
                a,b=data["descriptors"][key],p["descriptors"][key]
                delta=b-a if key!="Formula" else ", ".join(
                    f"{c2[k]-counts[k]:+d} {k}" for k in sorted(set(c2)|set(counts)) if c2[k]!=counts[k]) or "0"
                props.append({"key":key,"label":label,"unit":unit,"reference":a,"subject":b,"delta":delta})
            comparisons.append({"reference_id":ref["id"],"reference_name":ref["name"],
                "identity_hash":p["identity"]["identity_hash"],"subject_name":subject["name"],"subject_identity":p["identity"],
                "subject_svg":p["svg"],"subject_scaffold":p["scaffold"],"similarity":DataStructs.TanimotoSimilarity(fp,fp2),
                "reference_scaffold":data["scaffold"],"scaffold_match":(data["scaffold"]==p["scaffold"]) if data["scaffold"] and p["scaffold"] else None,
                "properties":props})
    return {"references":valid,"comparisons":comparisons,"limitations":limits,"rejected":rejected,
            "method":{"fingerprint":"Morgan","radius":2,"bits":2048,"chirality":True,"metric":"Tanimoto",
                      "scaffold":"Bemis-Murcko","rdkit":rdBase.rdkitVersion,"activity_inference":False}}


if __name__=="__main__":
    from .geometry_worker import limit_memory
    limit_memory()
    print(json.dumps(compare(json.load(sys.stdin)),allow_nan=False))
