"""Offline 3D query construction for a registered parent, without a docking pose."""
import hashlib
import io
import json
import math
import sys
from uuid import UUID

from rdkit import Chem, rdBase
from rdkit.Chem import AllChem
from .m1_chemistry import parse_smiles, record_error
from .rdkit_properties import identity


METHOD = "RDKIT_ETKDGV3_SINGLE_CONFORMER_V1"
SEED = 20261124


def generate(smiles, identity_hash, full_inchikey, handoff_id):
    mol = parse_smiles(smiles)
    _, ident = identity(smiles, expected_inchikey=full_inchikey)
    if ident["rdkit_version"] not in {"2026.3.4", "2026.03.4"} or ident["identity_hash"] != identity_hash:
        raise ValueError("FISHING_PARENT_IDENTITY_DRIFT")
    if mol.GetNumAtoms() > 256 or len(Chem.GetMolFrags(mol)) != 1:
        raise ValueError("FISHING_SINGLE_BOUNDED_PARENT_REQUIRED")
    explicit = Chem.AddHs(mol)
    params = AllChem.ETKDGv3()
    params.randomSeed = SEED
    params.numThreads = 1
    params.enforceChirality = True
    if AllChem.EmbedMolecule(explicit, params) < 0:
        raise ValueError("FISHING_CONFORMER_GENERATION_FAILED")
    explicit.SetProp("_Name", "ASSIGN-query-" + str(UUID(str(handoff_id))))
    sdf = Chem.MolToMolBlock(explicit) + "$$$$\n"
    raw = sdf.encode("ascii")
    items = list(Chem.ForwardSDMolSupplier(io.BytesIO(raw), removeHs=False, strictParsing=True))
    if len(items) != 1 or items[0] is None or not items[0].GetConformer().Is3D():
        raise ValueError("FISHING_SDF_3D_ROUNDTRIP_FAILED")
    restored = items[0]
    source_atoms = [(a.GetAtomicNum(), a.GetFormalCharge(), a.GetIsotope()) for a in explicit.GetAtoms()]
    stored_atoms = [(a.GetAtomicNum(), a.GetFormalCharge(), a.GetIsotope()) for a in restored.GetAtoms()]
    def edges(m):
        return sorted((min(b.GetBeginAtomIdx(), b.GetEndAtomIdx()), max(b.GetBeginAtomIdx(), b.GetEndAtomIdx()),
                       str(b.GetBondType())) for b in m.GetBonds())
    if source_atoms != stored_atoms or edges(explicit) != edges(restored):
        raise ValueError("FISHING_SDF_ATOM_GRAPH_DRIFT")
    xyz = restored.GetConformer().GetPositions()
    if not all(math.isfinite(float(n)) for p in xyz for n in p):
        raise ValueError("FISHING_INVALID_COORDINATES")
    if any(math.dist(xyz[b.GetBeginAtomIdx()], xyz[b.GetEndAtomIdx()]) < 0.3 for b in restored.GetBonds()):
        raise ValueError("FISHING_DEGENERATE_BOND")
    # Derive stereochemistry from the rounded, serialized geometry independently.
    Chem.RemoveStereochemistry(restored)
    Chem.AssignStereochemistryFrom3D(restored, replaceExistingTags=True)
    rebuilt = Chem.RemoveHs(restored)
    if (Chem.MolToInchiKey(rebuilt) != full_inchikey or
            Chem.MolToSmiles(rebuilt, isomericSmiles=True) != ident["canonical_isomeric_smiles"]):
        raise ValueError("FISHING_SDF_GEOMETRIC_STEREO_DRIFT")
    return {"sdf": sdf, "receipt": {"method": METHOD, "tool": "RDKit", "tool_version": ident["rdkit_version"],
            "conformer_seed": SEED, "identity_hash": identity_hash, "full_inchikey": full_inchikey,
            "heavy_atom_count": restored.GetNumHeavyAtoms(), "atom_count": len(stored_atoms),
            "atom_index_mapping": "IDENTITY_IN_INPUT_ATOM_ORDER_EXPLICIT_H_APPENDED", "coordinate_unit": "angstrom",
            "geometric_stereochemistry": "MATCHED", "sdf_sha256": hashlib.sha256(raw).hexdigest(),
            "provenance": "REAL_COMPUTED", "scientific_status": "QUERY_CONFORMER_ONLY"}}


if __name__ == "__main__":
    try:
        with rdBase.BlockLogs():
            result = generate(**json.loads(sys.stdin.buffer.read(30000)))
    except (ValueError, TypeError, RuntimeError, OverflowError) as exc:
        print(json.dumps({"error": record_error(exc)}))
        sys.exit(2)
    print(json.dumps(result))
