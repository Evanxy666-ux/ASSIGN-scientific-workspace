"""Structure evidence for local parent selection on map-free, stereochemical graphs."""
from functools import lru_cache

from .catalog_chemistry import plain_molecule


FINGERPRINT_POLICY = {"type": "Morgan", "radius": 2, "bits": 2048, "includeChirality": True}


@lru_cache(maxsize=1)
def morgan_generator():
    from rdkit.Chem import rdFingerprintGenerator
    return rdFingerprintGenerator.GetMorganGenerator(radius=2, fpSize=2048, includeChirality=True)


def structure_evidence(smiles, expected_key):
    """Keep identity, fingerprint and scaffold distinct; never strip salt or infer stereo."""
    from rdkit import Chem
    from rdkit.Chem.Scaffolds import MurckoScaffold

    if not isinstance(smiles, str) or not 0 < len(smiles) <= 10000:
        raise ValueError("STRUCTURE_IDENTITY_UNVERIFIED")
    molecule = Chem.MolFromSmiles(smiles)
    if molecule is None or not molecule.GetNumAtoms():
        raise ValueError("STRUCTURE_IDENTITY_UNVERIFIED")
    molecule = plain_molecule(molecule)
    if not expected_key or Chem.MolToInchiKey(molecule) != expected_key:
        raise ValueError("STRUCTURE_IDENTITY_UNVERIFIED")
    scaffold = MurckoScaffold.GetScaffoldForMol(molecule)
    return (Chem.MolToSmiles(molecule, isomericSmiles=True),
            morgan_generator().GetFingerprint(molecule),
            Chem.MolToSmiles(scaffold, isomericSmiles=True) or None)


def distance_matrix(fingerprints):
    from rdkit import DataStructs
    keys = sorted(fingerprints)
    result = {key: {key: 0.0} for key in keys}
    for i, left in enumerate(keys):
        for right in keys[:i]:
            distance = 1.0 - DataStructs.TanimotoSimilarity(fingerprints[left], fingerprints[right])
            result[left][right] = result[right][left] = distance
    return result
