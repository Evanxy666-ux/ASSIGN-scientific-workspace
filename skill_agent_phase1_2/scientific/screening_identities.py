"""Read a bounded batch on stdin using the existing registered-molecule identity policy."""
import json
import sys
from importlib.metadata import version

from .rdkit_properties import identity


def assess(smiles_list):
    if version('rdkit') not in {'2026.3.4', '2026.03.4'}:
        raise ValueError('RDKIT_ENVIRONMENT_VERSION_DRIFT')
    result = {}
    for smiles in smiles_list:
        try:
            mol, record = identity(smiles)
            if mol.GetStereoGroups() or any(atom.HasQuery() for atom in mol.GetAtoms()):
                raise ValueError('STRUCTURE_REPRESENTATION_REQUIRES_REVIEW')
            if record['stereo_status'] != 'AS_REPRESENTED':
                raise ValueError('UNDEFINED_STEREO')
            result[smiles] = {'identity': record}
        except ValueError as error:
            result[smiles] = {'error': str(error)}
    return result


if __name__ == '__main__':
    json.dump(assess(json.load(sys.stdin)), sys.stdout, ensure_ascii=True, allow_nan=False)
