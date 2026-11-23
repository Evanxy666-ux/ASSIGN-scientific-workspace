"""Parse a local SD file into source records for the existing molecular identity workflow."""
import hashlib
import io
import json
import sys


def read_records(raw):
    from rdkit import Chem, rdBase
    from .catalog_chemistry import plain_molecule
    if not raw or len(raw) > 1_000_000:
        raise ValueError('SDF_SIZE_LIMIT')
    lines = raw.rstrip().splitlines()
    separators = sum(line == b'$$$$' for line in lines)
    if not lines or lines[-1] != b'$$$$' or not 1 <= separators <= 500:
        raise ValueError('SDF_RECORD_BOUNDARIES_INVALID')
    mols = Chem.ForwardSDMolSupplier(io.BytesIO(raw), sanitize=True, removeHs=False, strictParsing=True)
    rows = []
    for i, mol in enumerate(mols, 1):
        if mol is None or not 0 < mol.GetNumAtoms() <= 2000:
            raise ValueError('SDF_STRUCTURE_UNREADABLE_OR_LIMIT_EXCEEDED')
        if mol.GetStereoGroups() or any(a.HasQuery() for a in mol.GetAtoms()) or any(b.HasQuery() for b in mol.GetBonds()):
            raise ValueError('SDF_STEREO_OR_QUERY_REPRESENTATION_REQUIRES_REVIEW')
        clean = plain_molecule(mol)
        smiles = Chem.MolToSmiles(Chem.RemoveHs(clean), isomericSmiles=True)
        recovered = Chem.MolFromSmiles(smiles)
        key = Chem.MolToInchiKey(clean)
        if (not key or len(smiles) > 10000 or recovered is None or
                Chem.MolToInchiKey(recovered) != key or Chem.MolToSmiles(recovered, isomericSmiles=True) != smiles):
            raise ValueError('SDF_IDENTITY_ROUNDTRIP_FAILED')
        name = mol.GetProp('_Name') if mol.HasProp('_Name') else ''
        rows.append({'external_id': f'SDF-{i:04d}', 'smiles': smiles, 'source_title': name,
                     'ordinal': i-1, 'full_inchikey_as_parsed': key, 'role': 'CANDIDATE'})
    if len(rows) != separators:
        raise ValueError('SDF_RECORD_BOUNDARIES_INVALID')
    return {'rows': rows, 'rdkit_version': rdBase.rdkitVersion, 'sha256': hashlib.sha256(raw).hexdigest()}


if __name__=='__main__':
    try:
        print(json.dumps(read_records(sys.stdin.buffer.read(1_000_001))))
    except ValueError as exc:
        print(json.dumps({'error':str(exc) if str(exc).replace('_','').isupper() else 'SDF_PARSE_FAILURE'}))
        raise SystemExit(2)
