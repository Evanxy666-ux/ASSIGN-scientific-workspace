"""Fixed local RDKit subprocess: audit a hash-bound parent ledger snapshot.

This worker does not connect to PostgreSQL or a cloud host, and cannot declare a
new production run. The parent must recheck its live ledger before publication.
"""
import argparse
import json
from pathlib import Path

from .cloud_preflight import scientific_key
from .cloud_identity import execution_identity
from .remote_boltz_wrapper import frozen_trace_directory
from .cloud_ssh import submission_key
from .contracts import ScientificError, ResidueMappingManifest, digest, file_hash
from .new_output_evidence import inspect_collection, audit_collected_artifacts
from .selected_pose import export_selected_pdb


def validate_snapshot(snapshot):
    record = snapshot['record']
    identity = {key: record[key] for key in ('job_id', 'attempt_id', 'scientific_key')}
    receipt = record.get('receipt') or {}
    if (record['state'] != 'COMPLETED' or record['mode'] != 'REGISTERED_PRODUCTION'
            or scientific_key(record['spec']) != identity['scientific_key']
            or identity != execution_identity(record['spec'])
            or identity['attempt_id'] != 'attempt_0001'
            or any(receipt.get(k) != v for k, v in identity.items())
            or receipt.get('submission_key') != submission_key(record)
            or any(not receipt.get(k) for k in ('pid', 'process_start_time', 'host_boot_id', 'process_group', 'host_id', 'gpu_uuid'))):
        raise ScientificError('AFFINITY_OUTPUT_INVALID', 'Production ledger snapshot is incomplete or mismatched')
    return identity


def run(snapshot_path, snapshot_sha256, output):
    source, target = Path(snapshot_path).resolve(), Path(output).resolve()
    if file_hash(source) != snapshot_sha256 or target.exists() or target.parent != source.parent:
        raise ScientificError('INPUT_SCHEMA_ERROR', 'QC snapshot hash/output binding differs')
    snapshot = json.loads(source.read_text(encoding='utf8'))
    identity = validate_snapshot(snapshot)
    record = snapshot['record']
    from ..backend.cloud_runtime import ResolvedCloudJob, verify_input_package
    binding = ResolvedCloudJob(record['spec'], Path(snapshot['input_package']), tuple(snapshot['input_files']), '')
    if verify_input_package(binding) != snapshot['input_manifest_sha256']:
        raise ScientificError('INPUT_SCHEMA_ERROR', 'Input package manifest differs')
    root = Path(snapshot['collection_root']) / identity['job_id'] / identity['attempt_id']
    paths = inspect_collection(root, record['receipt']['collection_manifest'], trace_directory=frozen_trace_directory(identity['job_id']))
    result = audit_collected_artifacts(record['spec'], identity, paths, binding.input_package)
    if result.get('new_prediction_claim') is not False:
        raise ScientificError('INPUT_SCHEMA_ERROR', 'CPU consumer cannot declare production provenance')
    if result['scientific_status'] == 'ELIGIBLE':
        mapping = ResidueMappingManifest(**result['selected_mapping'])
        atoms = result.pop('selected_atoms')
        names = result.pop('ligand_atom_names')
        # PDB ligand label is an export convention; graph names and all actual
        # selected coordinates remain from the qualified trace.
        for atom in atoms:
            if atom['chain'] == 'B':
                atom['resname'] = 'LIG'
        pose = export_selected_pdb(atoms, mapping, result['pose_binding'], target.parent / 'selected_complex.pdb', artifact_root=target.parent)
        sdf = target.parent / 'authority.sdf'
        with sdf.open('xb') as stream:
            stream.write((binding.input_package / 'input/molecule.sdf').read_bytes())
        if file_hash(sdf) != record['spec']['molecule']['sdf_sha256']:
            raise ScientificError('STEREO_MISMATCH', 'Export authority SDF differs')
        result['pose_binding'] = pose
        result['plip_input'] = {'scope': 'NEW_LOCAL_PLIP_ON_NEW_D2_SELECTED_POSE',
            'pdb_filename': 'selected_complex.pdb', 'sdf_filename': 'authority.sdf',
            'input_sha256': pose['export_sha256'], 'sdf_sha256': file_hash(sdf),
            'atom_names': names, 'selected_coordinate_sha256': pose['coordinate_source_sha256'],
            'expected_plip_version': '3.0.0', 'expected_smiles': record['spec']['molecule']['isomeric_smiles']}
    else:
        result.pop('selected_atoms', None)
        result.pop('ligand_atom_names', None)
    inspect_collection(root, record['receipt']['collection_manifest'], trace_directory=frozen_trace_directory(identity['job_id']))
    verify_input_package(binding)
    if file_hash(source) != snapshot_sha256:
        raise ScientificError('INPUT_SCHEMA_ERROR', 'Ledger snapshot changed during CPU audit')
    result.update(binding=identity, parent_snapshot_sha256=snapshot_sha256,
                  collection_manifest_sha256=record['receipt']['collection_manifest']['sha256'],
                  source_class='ARTIFACT_AUDIT_PENDING_PARENT_LEDGER_RECHECK', new_prediction_claim=False)
    with target.open('x', encoding='utf8') as stream:
        json.dump(result, stream, ensure_ascii=False, sort_keys=True, indent=2)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--snapshot', required=True)
    parser.add_argument('--snapshot-sha256', required=True)
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    run(args.snapshot, args.snapshot_sha256, args.output)


if __name__ == '__main__':
    main()
