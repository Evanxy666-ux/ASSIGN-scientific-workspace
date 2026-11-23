"""Fixed local reconstruction entry point; no generation, network or docking."""
import argparse
import json
from pathlib import Path

from .contracts import digest
from .edit_validation import reconstruct_registered, EditValidationError
from ..run_paths import guarded, exclusive_json


def reconstruct(request):
    from rdkit import Chem
    from rdkit.Chem import Descriptors
    if set(request) not in ({'mapped_smiles', 'operations', 'request_sha256'},
                            {'mapped_smiles', 'operations', 'request_sha256', 'contract_binding'}):
        raise ValueError('FIXED_RECONSTRUCTION_SCHEMA_REQUIRED')
    version = None
    stage = 'REQUEST_CONTRACT'
    try:
        if 'contract_binding' in request:
            from .edit_proposal_schema import require_binding, RECONSTRUCTION_VERSION
            require_binding(request)
            version = RECONSTRUCTION_VERSION
        stage = 'RECONSTRUCTION'
        result = reconstruct_registered(request['mapped_smiles'], request['operations'], preserve_source_stereo=True,
                                        reconstruction_version=version)
        stage = 'MOLECULAR_WEIGHT'
        parent = Chem.MolFromSmiles(request['mapped_smiles'])
        product = Chem.MolFromSmiles(result['identity']['canonical_isomeric_smiles'])
        parent_mw, product_mw = Descriptors.MolWt(parent), Descriptors.MolWt(product)
        result['objective_evaluation'] = {'objective': 'LOWER_MW_PRESERVE_ALL_SOURCE_STEREO',
            'parent_MW': parent_mw, 'product_MW': product_mw, 'lower_MW': product_mw < parent_mw}
        if product_mw >= parent_mw:
            result.update(status='HOLD', scientific_status='LOWER_MW_OBJECTIVE_NOT_MET')
    except EditValidationError as exc:
        result = {'status': 'HOLD', 'scientific_status': 'RECONSTRUCTION_REJECTED', 'error_code': str(exc),
                  'error_detail': {'stage': stage, **exc.detail()}}
    except Exception as exc:
        result = {'status': 'HOLD', 'scientific_status': 'RECONSTRUCTION_REJECTED',
                  'error_code': 'LOCAL_CHEMISTRY_REJECTED',
                  'error_detail': {'stage': stage, 'error_class': type(exc).__name__}}
    return {'schema_version': version or 'assign.syncraft_reconstruction.v1', 'input_sha256': digest(request),
            'request_sha256': request['request_sha256'], 'validation': result,
            'new_model_generation': False, 'new_affinity_prediction': False}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--input', required=True)
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    source, target = guarded(Path(args.input)), guarded(Path(args.output))
    payload = json.loads(source.read_text(encoding='utf8'))
    exclusive_json(target, reconstruct(payload))


if __name__ == '__main__':
    main()
