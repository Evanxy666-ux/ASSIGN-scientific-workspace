"""Offline molecular intake, recovery and pair computation. No network or persistence."""
import base64
import io
import json
import sys

from rdkit import Chem, DataStructs, rdBase
from rdkit.Chem import rdFingerprintGenerator
from rdkit.Chem.Scaffolds import MurckoScaffold

from .derivative_comparison import properties
from .m1_chemistry import MAX_ATOMS, check_representation, profile, record_error

STRICT = "MORGAN_R2_2048_CHIRAL_V1"
CONNECTIVITY = "MORGAN_R2_2048_CONNECTIVITY_V1"


def qualified_mol(smiles):
    if not isinstance(smiles, str) or not 0 < len(smiles) <= 10000:
        raise ValueError("SMILES_REQUIRED_OR_TOO_LONG")
    params = Chem.SmilesParserParams()
    params.parseName = False
    mol = Chem.MolFromSmiles(smiles, params)
    if mol is None or not 0 < mol.GetNumAtoms() <= MAX_ATOMS:
        raise ValueError("INVALID_STRUCTURE_OR_ATOM_LIMIT")
    if any(a.GetAtomMapNum() for a in mol.GetAtoms()):
        raise ValueError("SOURCE_ATOM_MAP_REQUIRES_REVIEW")
    try:
        check_representation(mol)
    except ValueError as exc:
        if str(exc) != "UNDEFINED_STEREO":
            raise
        return mol, "B"
    return mol, "A"


def describe(smiles):
    mol, grade = qualified_mol(smiles)
    result = profile(smiles, mol)
    return {"grade":grade, "identity":result["identity"], "svg":result["svg"],
            "descriptors":result["descriptors"], "rdkit_version":rdBase.rdkitVersion}


def sdf_rows(raw):
    if not raw or len(raw) > 1_000_000 or raw.rstrip().splitlines()[-1].strip() != b"$$$$":
        raise ValueError("SDF_RECORD_BOUNDARIES_INVALID")
    rows = []
    for index, mol in enumerate(Chem.ForwardSDMolSupplier(io.BytesIO(raw), removeHs=False), 1):
        if index > 500:
            raise ValueError("INPUT_ROW_LIMIT")
        name = mol.GetProp("_Name").strip() if mol is not None and mol.HasProp("_Name") else ""
        if mol is not None and mol.HasProp("mol_id"):
            name = mol.GetProp("mol_id").strip()
        row = {"mol_id":name or f"SDF-{index}", "smiles":""}
        if mol is not None:
            for key in ("source_namespace","public_id"):
                if mol.HasProp(key):
                    row[key] = mol.GetProp(key).strip()
        try:
            if mol is None:
                raise ValueError("INVALID_SDF_RECORD")
            try:
                check_representation(mol)
            except ValueError as exc:
                if str(exc) != "UNDEFINED_STEREO":
                    raise
            if any(a.GetAtomMapNum() for a in mol.GetAtoms()):
                raise ValueError("SOURCE_ATOM_MAP_REQUIRES_REVIEW")
            smiles = Chem.MolToSmiles(Chem.RemoveHs(mol), isomericSmiles=True)
            recovered, _ = qualified_mol(smiles)
            if not Chem.MolToInchiKey(mol) or Chem.MolToInchiKey(mol) != Chem.MolToInchiKey(recovered):
                raise ValueError("SDF_IDENTITY_ROUNDTRIP_FAILED")
            row["smiles"] = smiles
        except (ValueError, RuntimeError) as exc:
            row["error"] = record_error(exc)
        rows.append(row)
    if len(rows) != sum(line.strip() == b"$$$$" for line in raw.splitlines()):
        raise ValueError("SDF_RECORD_COUNT_MISMATCH")
    return rows


def connectivity(mol):
    plain = Chem.Mol(mol)
    Chem.RemoveStereochemistry(plain)
    # Retain all isotopes, charged fragments and bond orders.
    return Chem.MolToSmiles(plain, canonical=True, isomericSmiles=True)


def recover(original, authority, authority_key):
    source, source_grade = qualified_mol(original)
    target, target_grade = qualified_mol(authority)
    if source_grade != "B" or target_grade != "A":
        raise ValueError("RECOVERY_STEREO_QUALIFICATION")
    if Chem.MolToInchiKey(target) != authority_key:
        raise ValueError("AUTHORITY_IDENTITY_MISMATCH")
    if connectivity(source) != connectivity(target):
        raise ValueError("RECOVERY_CONNECTIVITY_CONFLICT")
    if not target.HasSubstructMatch(source, useChirality=True):
        raise ValueError("RECOVERY_EXISTING_STEREO_CONFLICT")
    return describe(authority) | {"grade":"C", "score_link_status":"NO_VERIFIED_SCORED_IDENTITY",
                                  "assay_link_status":"NO_VERIFIED_TESTED_STEREOISOMER"}


def prepare(item, method):
    smiles = item["smiles"]
    mol, grade = qualified_mol(smiles)
    if grade == "B" and method != CONNECTIVITY:
        raise ValueError("FULL_STEREO_REQUIRED")
    p = profile(smiles, mol)
    if item.get("full_inchikey") and item["full_inchikey"] != p["identity"]["full_inchikey"]:
        raise ValueError("SOURCE_IDENTITY_MISMATCH")
    if item.get("identity_hash") and item["identity_hash"] != p["identity"]["identity_hash"]:
        raise ValueError("SOURCE_IDENTITY_HASH_MISMATCH")
    if method == CONNECTIVITY:
        Chem.RemoveStereochemistry(mol)
    fp = rdFingerprintGenerator.GetMorganGenerator(radius=2, fpSize=2048, includeChirality=method == STRICT)
    scaffold = Chem.MolToSmiles(MurckoScaffold.GetScaffoldForMol(mol), isomericSmiles=True)
    return p, mol, fp.GetFingerprint(mol), scaffold


def pair(left, right):
    a, ma, fpa, sa = left
    b, mb, fpb, sb = right
    data = {"parent":a, "child":b}
    rows = properties(data, data, (ma, mb))
    return {"similarity":DataStructs.TanimotoSimilarity(fpa, fpb),
            "properties":[{"key":r["key"],"label":r["label"],"unit":r["unit"],"left":r["parent"],
                           "right":r["derivative"],"delta":r["delta"]} for r in rows],
            "left_scaffold":sa, "right_scaffold":sb,
            "scaffold_match":sa==sb if sa and sb else None}


def dispatch(job):
    op = job["op"]
    if op == "depictions":
        from rdkit.Chem.Draw import rdMolDraw2D
        from rdkit.Chem import rdDepictor
        if not 1 <= len(job["structures"]) <= 4:
            raise ValueError("DEPICTION_LIMIT")
        drawings = []
        for structure in job["structures"]:
            if not structure:
                drawings.append(None)
                continue
            mol, _ = qualified_mol(structure)
            rdDepictor.Compute2DCoords(mol)
            drawer = rdMolDraw2D.MolDraw2DSVG(480, 290)
            rdMolDraw2D.PrepareAndDrawMolecule(drawer, mol)
            drawer.FinishDrawing()
            drawings.append(drawer.GetDrawingText())
        return {"drawings": drawings, "rdkit_version": rdBase.rdkitVersion}
    if op == "sdf":
        return {"rows":sdf_rows(base64.b64decode(job["encoded"],validate=True))}
    if op == "inspect":
        results = {}
        for s in dict.fromkeys(job["smiles"]):
            try:
                results[s] = describe(s)
            except (ValueError, RuntimeError, OverflowError) as exc:
                results[s] = {"grade":"E", "error":record_error(exc)}
        return {"profiles":results}
    if op == "recover":
        return recover(job["original"],job["authority"],job["key"])
    if op != "compare" or job["method"] not in (STRICT, CONNECTIVITY) or not 1 <= len(job["pairs"]) <= 64:
        raise ValueError("INVALID_COMPARISON_REQUEST")
    prepared = {}
    for key, item in job["molecules"].items():
        try:
            prepared[key] = prepare(item, job["method"])
        except (ValueError, RuntimeError, OverflowError) as exc:
            prepared[key] = record_error(exc)
    output = {}
    for key,left,right in job["pairs"]:
        try:
            for side in (left, right):
                if isinstance(prepared[side], str):
                    raise ValueError(prepared[side])
            output[key] = pair(prepared[left], prepared[right])
        except (ValueError, RuntimeError, OverflowError) as exc:
            output[key] = {"error":record_error(exc)}
    return {"results":output,"rdkit_version":rdBase.rdkitVersion}


if __name__ == "__main__":
    from .geometry_worker import limit_memory
    try:
        limit_memory()
        print(json.dumps(dispatch(json.load(sys.stdin)),allow_nan=False))
    except (ValueError, RuntimeError, MemoryError) as failure:
        print(json.dumps({"error":record_error(failure)}))
        sys.exit(1)
