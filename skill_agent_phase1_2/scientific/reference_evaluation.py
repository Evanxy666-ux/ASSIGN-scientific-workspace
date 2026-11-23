"""Explicit, read-only comparisons of registered new D2 artifacts.

The two lookup functions are a server trust boundary: they must query the
authoritative Artifact registry, never request-supplied rows. Registration does
not confer scientific eligibility. All six seeds retain their own input hashes,
raw collection, selected/head trace and parent QC/PLIP relationships.
"""
from collections import Counter
import ast
import hashlib
import json
import math
from pathlib import Path, PurePosixPath
import statistics
import struct
import zipfile

from .affinity_outputs import aggregate_seeds, validate_affinity_output
from .cloud_qc_worker import validate_snapshot
from .complex_qc import qualify_result
from .construct_comparability import assess_comparability
from .construct_planner import load_policy
from .contracts import ResidueMappingManifest, ScientificError, digest, file_hash, is_sha256
from .d2_binding import _numeric_npz, validate_protocol, verify_trace_binding
from .new_output_evidence import QC_SOURCES, PREFIX, TRACE_FILES, _path, inspect_collection
from .plip_adapter import parse_plip_xml
from .residue_mapping import validate_mapping
from .reference_registry import REFERENCES
from .selected_pose import select_sample

SEEDS = (17, 29, 43)
REGISTRATION_KIND = 'SCIENTIFIC_COMPARISON_REGISTRATION'
COMPARISON_IDENTITY_POLICY = 'EXACT_MOLECULE_WITH_SEPARATE_REGISTRY_PROVENANCE_V1'


def _need(condition, reason):
    if not condition:
        raise ScientificError('AFFINITY_OUTPUT_INVALID', reason)


class RegisteredArtifactStore:
    """Read verified bytes selected by trusted database lookups; performs no writes."""
    def __init__(self, platform_root, lookup_artifact, lookup_path, *, synthetic=False, plip_request_validator=None):
        self.root = Path(platform_root).resolve(strict=True)
        self.lookup_artifact = lookup_artifact
        self.lookup_path = lookup_path
        self.synthetic = synthetic
        # Only server code may install this callback; artifact JSON is not authority.
        self.plip_request_validator = plip_request_validator

    def validate_plip_request(self, qc_row, qc, plip_row, plip, request):
        original = qc['plip_input']
        if request == original:
            return
        _need(self.plip_request_validator is not None, 'PLIP_INPUT_QC_BINDING_MISMATCH')
        approved = self.plip_request_validator(qc_row, qc, plip_row, plip)
        names, old_names = request.get('atom_names'), original.get('atom_names')
        _need(isinstance(approved, dict) and request == approved
              and {k: v for k, v in request.items() if k != 'atom_names'}
                  == {k: v for k, v in original.items() if k != 'atom_names'}
              and isinstance(names, list) and isinstance(old_names, list)
              and all(isinstance(n, str) for n in names + old_names)
              and len(names) == len(set(names)) == len(old_names)
              and Counter(names) == Counter(old_names), 'PLIP_INPUT_QC_BINDING_MISMATCH')

    def read(self, artifact_id, *, kind):
        row = self.lookup_artifact(str(artifact_id))
        _need(row is not None and str(row['id']) == str(artifact_id), 'REGISTERED_ARTIFACT_REQUIRED')
        _need(row['kind'] == kind, 'ARTIFACT_KIND_MISMATCH')
        _need(row.get('run_id') and row.get('execution_id'), 'ARTIFACT_EXECUTION_BINDING_REQUIRED')
        relative = row['relative_path']
        path = _path(self.root, relative)
        _need(is_sha256(row.get('sha256')) and path.stat().st_size == row['size_bytes']
              and file_hash(path) == row['sha256'], 'ARTIFACT_INTEGRITY_FAILURE')
        return row, path

    def json(self, artifact_id, *, kind):
        row, path = self.read(artifact_id, kind=kind)
        _need(path.stat().st_size <= 8 * 1024 * 1024, 'JSON_ARTIFACT_TOO_LARGE')
        return row, json.loads(path.read_text(encoding='utf-8-sig'))

    def related(self, anchor, path, *, kind, same_execution=False):
        path = Path(path)
        _need(path.resolve().is_relative_to(self.root), 'RELATED_ARTIFACT_OUTSIDE_PLATFORM')
        relative = path.relative_to(self.root).as_posix()
        row = self.lookup_path(str(anchor['run_id']), relative)
        _need(row is not None and str(row['run_id']) == str(anchor['run_id'])
              and row['relative_path'] == relative, 'RELATED_REGISTERED_ARTIFACT_REQUIRED')
        row, found = self.read(row['id'], kind=kind)
        _need(not same_execution or str(row['execution_id']) == str(anchor['execution_id']),
              'RELATED_ARTIFACT_EXECUTION_MISMATCH')
        return row, found


def _json(path):
    _need(path.stat().st_size <= 8 * 1024 * 1024, 'JSON_ARTIFACT_TOO_LARGE')
    return json.loads(path.read_text(encoding='utf-8-sig'))


def _input_files(snapshot):
    entries = snapshot['input_files']
    _need(isinstance(entries, list) and 0 < len(entries) <= 128
          and digest(entries) == snapshot['input_manifest_sha256'], 'INPUT_MANIFEST_BINDING_MISMATCH')
    root = Path(snapshot['input_package']).resolve(strict=True)
    paths = {}
    for item in entries:
        _need(item['name'] not in paths, 'DUPLICATE_INPUT_ARTIFACT')
        path = _path(root, item['name'])
        _need(is_sha256(item['sha256']) and path.stat().st_size == item['size_bytes']
              and file_hash(path) == item['sha256'], 'INPUT_ARTIFACT_HASH_DRIFT')
        paths[item['name']] = path
    return paths


def _coordinates(paths, trace, index):
    """Check actual numeric tensors without NumPy, pickle, or a model invocation."""
    arrays, hashes = {}, {}
    for filename in ('all_affinity_samples.npz', 'selected_affinity_sample.npz', 'head1_input.npz', 'head2_input.npz'):
        array = _numeric_npz(paths['trace/' + filename], ('coords',))['coords']
        with zipfile.ZipFile(paths['trace/' + filename]) as archive:
            _need(len(archive.namelist()) == len(set(archive.namelist())), 'DUPLICATE_NUMERIC_TRACE_MEMBER')
            with archive.open('coords.npy') as stream:
                prefix = stream.read(8)
                length = int.from_bytes(stream.read(2 if prefix[6] == 1 else 4), 'little')
                _need(length <= 65536, 'NUMERIC_TRACE_HEADER_TOO_LARGE')
                actual_dtype = ast.literal_eval(stream.read(length).decode('latin1'))['descr']
        tensor = trace['tensors'][filename + ':coords']
        shape, values = array['shape'], array['values']
        dtype = tensor['dtype']
        _need(dtype in {'<f4', '<f8'} and actual_dtype == dtype and list(shape) == tensor['shape']
              and all(math.isfinite(v) for v in values), 'SELECTED_HEAD_TENSOR_INVALID')
        header = json.dumps({'dtype': dtype, 'shape': list(shape)}, sort_keys=True, separators=(',', ':')).encode() + b'\n'
        fmt = '<f' if dtype == '<f4' else '<d'
        h = hashlib.sha256(header)
        for value in values:
            h.update(struct.pack(fmt, value))
        _need(h.hexdigest() == tensor['sha256'], 'ACTUAL_TENSOR_HASH_MISMATCH')
        arrays[filename], hashes[filename] = array, h.hexdigest()
    allx, selected = arrays['all_affinity_samples.npz'], arrays['selected_affinity_sample.npz']
    _need(len(allx['shape']) == 3 and allx['shape'][0] == 5 and allx['shape'][-1] == 3,
          'FIVE_ORIGINAL_SAMPLES_REQUIRED')
    width = allx['shape'][1] * 3
    _need(selected['shape'] == (1, 1, allx['shape'][1], 3)
          and selected['values'] == allx['values'][index * width:(index + 1) * width],
          'SELECTED_COORDINATES_NOT_ORIGINAL_IPTM_SAMPLE')
    _need(all(arrays[name] == selected and hashes[name] == hashes['selected_affinity_sample.npz']
              for name in ('head1_input.npz', 'head2_input.npz')), 'HEAD_COORDINATES_DIFFER_FROM_SELECTED')
    heads = _json(paths['trace/head_input_hash.json'])
    for label, filename in (('selected', 'selected_affinity_sample.npz'), ('head1', 'head1_input.npz'), ('head2', 'head2_input.npz')):
        _need(heads[label] == trace['tensors'][filename + ':coords'], 'HEAD_HASH_RECORD_MISMATCH')
    return hashes['selected_affinity_sample.npz']


def _comparison_identity(spec, qc):
    protocol, construct, msa = spec['protocol'], spec['construct'], spec['msa']
    # A registry version is source provenance, not a change to the selected ligand.
    # Retain every other molecule field in exact replicate equality; never edit spec.
    molecule, provenance = dict(spec['molecule']), {}
    if 'identity_registry_sha256' in molecule:
        _need(is_sha256(molecule['identity_registry_sha256']), 'LIGAND_IDENTITY_REGISTRY_HASH_INVALID')
        provenance['identity_registry_sha256'] = molecule.pop('identity_registry_sha256')
    return {'target': spec['target']['accession'], 'isoform': construct['isoform'],
        'canonical_sequence_sha256': construct['canonical_sequence_sha256'],
        'construct_segments': construct['segments'], 'construct_sequence_sha256': construct['sequence_sha256'],
        'protocol_sha256': digest(protocol), 'model_weights_sha256': digest(spec['model_weights']),
        'msa_policy_sha256': digest({'protocol': protocol['msa'], **{k: msa.get(k) for k in
            ('parser_cap', 'parser_version', 'remote_generation_allowed', 'raw_sha256', 'parsed_sequences_sha256',
             'parsed_deletions_sha256', 'loaded_sequences_sha256', 'loaded_deletions_sha256')}}),
        'template_policy_sha256': digest(spec['templates']), 'pose_layer': 'AFFINITY_SELECTED',
        'seed_policy': protocol['seed_policy'], 'qc_policy_sha256': digest(qc['qc_source_hashes']),
        'ligand_identity': molecule, 'ligand_identity_provenance': provenance,
        'scientific_status': 'ELIGIBLE', 'classification': construct['classification']}


def _load_seed(entry, molecule, target, store):
    snapshot_row, snapshot = store.json(entry['snapshot_artifact_id'], kind='CLOUD_SCIENTIFIC_PROVENANCE')
    qc_row, qc = store.json(entry['qc_artifact_id'], kind='SCIENTIFIC_NODE_RESULT')
    plip_row, plip = store.json(entry['plip_artifact_id'], kind='SCIENTIFIC_NODE_RESULT')
    _need(len({str(r['run_id']) for r in (snapshot_row, qc_row, plip_row)}) == 1, 'SEED_ARTIFACT_RUN_MISMATCH')
    identity = validate_snapshot(snapshot)
    record, spec = snapshot['record'], snapshot['record']['spec']
    from .independent_provenance import seed_scope
    execution_scope=seed_scope(spec,qc,plip)
    _need(store.synthetic or (spec.get('environment', {}).get('mode') != 'TEST_DOUBLE'
          and spec.get('executor') != 'TEST_DOUBLE'), 'SYNTHETIC_SOURCE_NOT_PRODUCTION_EVIDENCE')
    _need(spec['molecule']['molecule_id'] == molecule and spec['target']['accession'] == target
          and type(spec['seed']) is int and spec['seed'] == entry['seed'], 'REGISTERED_MOLECULE_TARGET_SEED_MISMATCH')
    _need(spec['construct'].get('scientific_status') == 'ELIGIBLE'
          and spec['construct'].get('approved') is True and spec['construct'].get('classification') in {'A', 'B'},
          'CONSTRUCT_NOT_FORMALLY_QUALIFIED')
    _need(spec['target']['sequence_sha256'] == spec['construct']['canonical_sequence_sha256'], 'TARGET_CONSTRUCT_MISMATCH')
    validate_protocol(spec['protocol'])
    _need(spec['protocol']['seed_policy'] == list(SEEDS), 'REQUIRED_SEED_POLICY_MISMATCH')
    _need(spec['model_weights'] and all(is_sha256(v) for v in spec['model_weights'].values()), 'MODEL_WEIGHTS_UNBOUND')
    _need(spec['molecule'].get('stereo') is not None, 'SOURCE_STEREO_UNDEFINED')
    stereo = spec['molecule']['stereo']
    def undefined(value):
        return (value is None or isinstance(value, str) and value.upper() in {'UNKNOWN', 'UNSPECIFIED', 'UNDEFINED'}
                or isinstance(value, dict) and any(undefined(v) for v in value.values())
                or isinstance(value, list) and any(undefined(v) for v in value))
    _need(not undefined(stereo), 'SOURCE_STEREO_UNDEFINED')
    _need(qc.get('scientific_status') == 'ELIGIBLE' and qc.get('source_class') == 'NEW_D2_OUTPUT'
          and qc.get('execution_provenance') == 'POSTGRESQL_RECEIPT_AND_COLLECTED_BYTES'
          and qc.get('historical_fallback') is False and qc['binding'] == identity
          and qc['parent_snapshot_sha256'] == snapshot_row['sha256'], 'QC_PRODUCTION_PARENT_BINDING_REQUIRED')
    _need(qc['qc_source_hashes'] == QC_SOURCES, 'QC_VERSION_MISMATCH')
    _need(qualify_result(qc['checks'], execution_status='COMPLETED')['scientific_status'] == 'ELIGIBLE', 'RAW_QC_CHECKS_NOT_QUALIFIED')
    inputs = _input_files(snapshot)
    manifest = record['receipt']['collection_manifest']
    root = Path(snapshot['collection_root']) / identity['job_id'] / identity['attempt_id']
    _need(root.resolve().is_relative_to(store.root), 'COLLECTION_OUTSIDE_PLATFORM')
    paths = inspect_collection(root, manifest)
    affinity_path = paths[PREFIX + 'predictions/input/affinity_input.json']
    for path in paths.values():
        collected, _ = store.related(snapshot_row, path, kind='CLOUD_COLLECTED_OUTPUT')
        if path == affinity_path:
            affinity_source = {key: str(collected[key]) for key in ('id', 'run_id', 'execution_id', 'sha256')}
    _need(qc['collection_manifest_sha256'] == manifest['sha256'], 'QC_COLLECTION_BINDING_MISMATCH')
    expected_binding = {'job_id': identity['job_id'], 'record_id': 'input', 'compound': molecule, 'seed': str(entry['seed']),
        'manifest_sha256': file_hash(inputs['05_manifest/PROTOCOL_D2_VALIDATION_MANIFEST.csv']),
        'input_hashes': {'input_yaml_hash': file_hash(inputs['input/input.yaml']), 'sdf_hash': file_hash(inputs['input/molecule.sdf']),
            'raw_msa_sha256': spec['msa']['raw_sha256'], 'protein_sequence_sha256': spec['construct']['sequence_sha256']},
        'source_hashes': spec['d2_sources']}
    _need(expected_binding['input_hashes']['sdf_hash'] == spec['molecule']['sdf_sha256'], 'MOLECULE_INPUT_HASH_MISMATCH')
    trace = _json(paths['trace/affinity_trace_manifest.json'])
    verify_trace_binding(trace, expected_binding, paths['trace/affinity_trace_manifest.json'].parent)
    _need(trace.get('status') == 'COMPLETE' and trace.get('attempt') == identity['attempt_id']
          and set(TRACE_FILES) <= set(trace['payloads']), 'TRACE_INCOMPLETE')
    metadata, selection = _json(paths['trace/sample_metadata.json']), _json(paths['trace/selected_index.json'])
    _need(metadata['original_indices'] == list(range(5)), 'ORIGINAL_SAMPLE_ORDER_CHANGED')
    index = select_sample([{'iptm': value} for value in metadata['iptm']], selection['best_idx'])['index']
    coordinate = _coordinates(paths, trace, index)
    mapping = ResidueMappingManifest(**qc['selected_mapping'])
    validate_mapping(mapping)
    pose = qc['pose_binding']
    _need(mapping.stage == 'POST_AFFINITY' and mapping.sha256 == pose['mapping_sha256']
          and mapping.evidence_sha256 == coordinate and mapping.construct_sequence_sha256 == spec['construct']['sequence_sha256']
          and mapping.canonical_sequence_sha256 == spec['target']['sequence_sha256'], 'SELECTED_MAPPING_BINDING_MISMATCH')
    _need(pose['job_id'] == identity['job_id'] and pose['attempt_id'] == identity['attempt_id']
          and pose['seed'] == entry['seed'] and pose['ligand_identity'] == spec['molecule']['inchikey']
          and pose['construct_sha256'] == digest(spec['construct']) and pose['protocol_sha256'] == digest(spec['protocol'])
          and pose['pose_layer'] == 'AFFINITY_SELECTED' and pose['selected_index'] == qc['selected_index'] == index
          and pose['coordinate_source_sha256'] == qc['selected_coordinate_sha256'] == coordinate,
          'SELECTED_POSE_BINDING_MISMATCH')
    checks = qc['checks']
    _need(checks['mapping']['evidence_sha256'] == digest(qc['selected_mapping'])
          and checks['head_trace']['evidence_sha256'] == digest({'selected': coordinate, 'index': index}), 'QC_MAPPING_HEAD_DIGEST_MISMATCH')
    chosen = qc['all_sample_qc'][index]
    _need(len(qc['all_sample_qc']) == 5 and checks['geometry']['evidence_sha256'] == digest(chosen)
          and checks['stereo']['evidence_sha256'] == digest(chosen)
          and chosen['geometry_status'] == 'PASS'
          and all(chosen[k] in {'PASS', 'NOT_APPLICABLE'} for k in ('tetrahedral_stereo', 'double_bond_stereo')),
          'SELECTED_STEREO_GEOMETRY_NOT_QUALIFIED')
    official = _json(affinity_path)
    affinity = validate_affinity_output({**official, 'binding': identity, 'selected_index': index,
        'mw_correction_already_applied': True, 'ensemble_logic_sha256': spec['d2_sources']['source_model_hash']},
        identity, selected_index=index, selected_sha256=coordinate, head_sha256=[coordinate, coordinate])
    _need(qc['affinity'] == affinity, 'QC_AFFINITY_DIFFERS_FROM_RAW_OUTPUT')
    folder = store.root / PurePosixPath(plip_row['relative_path']).parent
    related = {}
    for filename in ('report.xml', 'receipt.json', 'input.json', 'selected_complex.pdb', 'authority.sdf'):
        _, related[filename] = store.related(plip_row, folder / filename, kind='CLOUD_SCIENTIFIC_PROVENANCE', same_execution=True)
    receipt, request = _json(related['receipt.json']), _json(related['input.json'])
    store.validate_plip_request(qc_row, qc, plip_row, plip, request)
    _need(request['scope'] == 'NEW_LOCAL_PLIP_ON_NEW_D2_SELECTED_POSE'
          and request['input_sha256'] == pose['export_sha256']
          and request['selected_coordinate_sha256'] == coordinate
          and request['sdf_sha256'] == file_hash(related['authority.sdf']) == spec['molecule']['sdf_sha256'],
          'PLIP_INPUT_QC_BINDING_MISMATCH')
    _need(receipt.get('mode') == request['scope'] and receipt.get('input_request_sha256') == file_hash(related['input.json'])
          and receipt.get('tool_version') == request['expected_plip_version'] and receipt.get('sdf_sha256') == request['sdf_sha256']
          and receipt.get('coordinate_adapter_change') is False and receipt.get('historical_fallback') is False,
          'PLIP_EXECUTION_BINDING_MISMATCH')
    rebound_pose = {**pose, 'export_path': str(related['selected_complex.pdb'])}
    parsed = parse_plip_xml(related['report.xml'], mapping, rebound_pose, execution_receipt=receipt)
    _need(parsed['scientific_status'] == plip.get('scientific_status') == 'CONTACT_MAPPING_ELIGIBLE'
          and plip['contacts'] == parsed['contacts']
          and plip['mapping_sha256'] == parsed['mapping_sha256'] and plip['pose_binding'] == rebound_pose
          and plip['binding'] == identity and str(plip['parent_qc_artifact_id']) == str(qc_row['id'])
          and plip['source_class'] == 'NEW_D2_SELECTED_POSE_CONTACTS' and plip.get('historical_fallback') is False,
          'PLIP_PARENT_OR_RAW_CONTACT_BINDING_MISMATCH')
    coverage = {r['canonical_position'] for r in mapping.rows if isinstance(r.get('selected'), dict) and r['canonical_position'] is not None}
    _need(coverage == set(pose['coverage_canonical']), 'SELECTED_COVERAGE_BINDING_MISMATCH')
    return {**execution_scope,'contact_anchors':spec.get('binding_region',{}).get('required_residues',[]),
        'seed': entry['seed'], 'scientific_status': 'ELIGIBLE', 'affinity_pred_value': official['affinity_pred_value'],
        'affinity_evidence': {'source': affinity_source, 'raw_fields': affinity['raw_affinity'],
            'model': spec['protocol']['model'], 'weights': spec['model_weights'], 'selected_sample_index': index},
        'identity': _comparison_identity(spec, qc), 'contacts': parsed['contacts'], 'coverage': coverage,
        'plip_version': receipt['tool_version'], 'input_hashes': expected_binding['input_hashes'],
        'ligand_identity': dict(spec['molecule']),
        'binding': identity, 'artifacts': {k: str(entry[k]) for k in ('snapshot_artifact_id', 'qc_artifact_id', 'plip_artifact_id')}}


def load_registered_seed(entry, molecule, target, store):
    """Dispatch by registered kind; never relax the strict new-output loader."""
    if entry.get('evidence_type') == 'HISTORICAL_IMPORT':
        _need(set(entry) <= {'evidence_type', 'seed', 'import_artifact_id', 'molecule_id'}
              and entry.get('import_artifact_id'), 'HISTORICAL_TYPED_SELECTOR_REQUIRED')
        store.read(entry['import_artifact_id'], kind='HISTORICAL_EVIDENCE_IMPORT')
        from .historical_evidence_import import load_registered_historical_seed
        return load_registered_historical_seed(entry['import_artifact_id'], store,
            expected_molecule=molecule, expected_target=target, expected_seed=entry['seed'])
    _need(entry.get('evidence_type', 'NEW_D2') == 'NEW_D2' and 'import_artifact_id' not in entry,
          'REGISTERED_SEED_SELECTOR_KIND_MISMATCH')
    result = _load_seed(entry, molecule, target, store)
    return {**result, 'prediction_origin': 'REGISTERED_D2', 'new_gpu_prediction': False}


def _contact_sets(seed, common):
    contacts = [row for row in seed['contacts'] if row['canonical_position'] in common]
    return ({row['canonical_position'] for row in contacts},
            {(row['canonical_position'], row['interaction_type']) for row in contacts})


def _jaccard(left, right):
    union = left | right
    return len(left & right) / len(union) if union else None


def summarize_contacts(subject, baseline, *, anchors):
    """2/3 means distinct seeds; uncovered residues never count as zero contacts."""
    _need(tuple(sorted(s['seed'] for s in subject)) == SEEDS
          and tuple(sorted(s['seed'] for s in baseline)) == SEEDS, 'COMPLETE_UNIQUE_CONTACT_SEEDS_REQUIRED')
    common = set.intersection(*(set(s['coverage']) for s in subject + baseline))
    sides = []
    for rows in (subject, baseline):
        residues, interactions = Counter(), Counter()
        for row in rows:
            r, i = _contact_sets(row, common)
            residues.update(r)
            interactions.update(i)
        sides.append((set(r for r, n in residues.items() if n >= 2), set(i for i, n in interactions.items() if n >= 2)))
    per_seed = []
    for left, right in zip(sorted(subject, key=lambda s: s['seed']), sorted(baseline, key=lambda s: s['seed'])):
        a, b = _contact_sets(left, common), _contact_sets(right, common)
        per_seed.append({'seed': left['seed'], 'j_res': _jaccard(a[0], b[0]), 'j_int': _jaccard(a[1], b[1])})
    anchor_rows = []
    for anchor in anchors:
        pos = anchor['canonical']
        row = {'canonical_position': pos, 'aa': anchor['aa'], 'common_coverage': pos in common}
        for label, samples in (('subject', subject), ('baseline', baseline)):
            observed = [s for s in samples if pos in s['coverage']]
            count = sum(any(c['canonical_position'] == pos for c in s['contacts']) for s in observed)
            row[label] = {'covered_seeds': sorted(s['seed'] for s in observed),
                'contact_seed_count': count if observed else None,
                'consensus_2_of_3': count >= 2 if len(observed) == 3 else None}
        anchor_rows.append(row)
    return {'common_coverage': sorted(common), 'per_seed': per_seed,
        'consensus_threshold': 'AT_LEAST_2_OF_3_DISTINCT_SEEDS',
        'subject_consensus_residues': sorted(sides[0][0]), 'baseline_consensus_residues': sorted(sides[1][0]),
        'subject_consensus_interactions': [list(x) for x in sorted(sides[0][1])],
        'baseline_consensus_interactions': [list(x) for x in sorted(sides[1][1])],
        'consensus_j_res': _jaccard(sides[0][0], sides[1][0]), 'consensus_j_int': _jaccard(sides[0][1], sides[1][1]),
        'seven_anchor_contacts': anchor_rows, 'empty_union_is_zero': False,
        'outside_common_coverage': 'NOT_COMPARABLE_NOT_ZERO',
        'anchor_scope': 'COMPUTATIONAL_CONTACT_OBSERVATIONS_NOT_CONSTRAINTS_OR_CONFIRMED_POCKET'}


def assess_registered_comparison(registration_artifact_id, store):
    """No raw status/dictionary input; a registered comparison ID is the selector."""
    report = {'registration_artifact_id': str(registration_artifact_id), 'scientific_status': 'HOLD',
        'formal_ranking_eligible': False, 'current4_modified': False, 'experimental_nomination_created': False,
        'new_prediction_performed': False, 'reasons': [], 'comparison': None,
        'qc_recomputed': False,
        'comparison_identity_policy': COMPARISON_IDENTITY_POLICY,
        'verification_scope': 'REGISTERED_QC_AND_RAW_BYTE_BINDINGS_WITH_NUMERIC_SELECTED_HEAD_RECHECK_AND_PLIP_XML_REPARSE',
        'interpretation': 'PREDICTED_COMPUTATIONAL_COMPARISON_NOT_EXPERIMENTAL_ACTIVITY'}
    try:
        _, registration = store.json(registration_artifact_id, kind=REGISTRATION_KIND)
        _need(registration.get('schema_version') == 1 and registration.get('comparison') in {'REFERENCE', 'PARENT_DERIVATIVE'},
              'COMPARISON_REGISTRATION_INVALID')
        expected_mode = 'ENGINEERING_SYNTHETIC' if store.synthetic else 'REGISTERED_PRODUCTION'
        _need(registration.get('evidence_mode') == expected_mode, 'EVIDENCE_MODE_MISMATCH')
        report.update(comparison=registration['comparison'], evidence_mode=expected_mode)
        if registration['comparison'] == 'REFERENCE':
            _need(registration.get('reference_id') in REFERENCES, 'PUBLIC_REFERENCE_NOT_REGISTERED')
            report['reference_id'] = registration['reference_id']
        else:
            report['relationship_scope'] = 'PAIRED_COMPUTATIONAL_COMPARISON_RELATIONSHIP_REQUIRES_SERVER_REGISTRY_CHECK'
            report['relationship_verified'] = False
            report['relationship_validation_status'] = 'REQUIRES_SERVER_REGISTRY_CHECK'
        sides = []
        for label in ('subject', 'baseline'):
            side = registration[label]
            report[label] = {k: side[k] for k in ('molecule_id', 'target_accession')}
            _need(len(side['seeds']) == 3 and tuple(sorted(e['seed'] for e in side['seeds'])) == SEEDS,
                  'COMPLETE_UNIQUE_REGISTERED_SEEDS_REQUIRED')
            rows = [load_registered_seed(e, side['molecule_id'], side['target_accession'], store)
                    for e in sorted(side['seeds'], key=lambda e: e['seed'])]
            _need(all(assess_comparability(rows[0]['identity'], row['identity'], comparison='REPLICATE').status == 'COMPARABLE'
                      for row in rows[1:]), 'SEEDS_NOT_COMPARABLE')
            sides.append(rows)
        _need(report['subject']['molecule_id'] != report['baseline']['molecule_id'], 'DISTINCT_COMPARISON_MOLECULES_REQUIRED')
        left, right = sides
        from .independent_provenance import comparison_scope
        execution_scope=comparison_scope(sides)
        report.update(execution_scope)
        if registration['comparison'] == 'REFERENCE':
            _need(all(row['ligand_identity']['inchikey'] == REFERENCES[registration['reference_id']]['inchikey'] for row in right),
                  'BASELINE_REGISTERED_REFERENCE_IDENTITY_MISMATCH')
        comparison = assess_comparability(left[0]['identity'], right[0]['identity'], comparison=registration['comparison'])
        report['construct_comparability'] = comparison.to_dict()
        _need(comparison.status == 'COMPARABLE', 'MATCHED_PROTOCOL_COMPARABILITY_REQUIRED')
        _need(len({s['plip_version'] for s in left + right}) == 1, 'PLIP_VERSION_MISMATCH')
        policy = load_policy()
        if report['subject']['target_accession'] == policy['accession']:
            anchors=policy['anchors']
        else:
            _need(execution_scope and all(s.get('independent_execution') for s in left+right),
                  'REGISTERED_TARGET_CONTACT_POLICY_REQUIRED')
            anchors=left[0]['contact_anchors']
            _need(anchors and all(s['contact_anchors']==anchors for s in left+right),
                  'INDEPENDENT_SAME_REGISTERED_CONTACT_ANCHORS_REQUIRED')
        contacts = summarize_contacts(left, right, anchors=anchors)
        report.update(contacts=contacts, seed_evidence={label: [{k: s[k] for k in ('seed', 'ligand_identity', 'input_hashes', 'binding', 'artifacts')} for s in rows]
            for label, rows in zip(('subject', 'baseline'), sides)})
        for label, rows in zip(('subject', 'baseline'), sides):
            for view, seed in zip(report['seed_evidence'][label], rows):
                view['ligand_identity_provenance'] = seed['identity']['ligand_identity_provenance']
                view.update({k: seed[k] for k in ('prediction_origin', 'import_artifact_id', 'target_input_hashes',
                    'identity_equivalence', 'input_binding_audit', 'revalidation_runtime', 'revalidated_at_utc', 'plip_runtime', 'limitations',
                    'independent_execution','formal_evidence_eligible','provenance_scope') if k in seed})
        report['evidence_origins'] = sorted({s['prediction_origin'] for s in left + right})
        _need(bool(contacts['common_coverage']), 'NO_COMMON_CANONICAL_COVERAGE')
        report['subject_affinity'], report['baseline_affinity'] = aggregate_seeds(left), aggregate_seeds(right)
        deltas = [a['affinity_pred_value'] - b['affinity_pred_value'] for a, b in zip(left, right)]
        # These are paired model seeds, not biological effect sizes or confidence intervals.
        median = statistics.median(deltas)
        fold = 10.0 ** (-median)
        _need(math.isfinite(fold) and fold > 0, 'PAIRED_DERIVED_VALUE_INVALID')
        report['paired_prediction'] = {'seeds': list(SEEDS), 'subject_minus_baseline_log10_values': deltas,
            'median_log10_difference': median, 'baseline_over_subject_geometric_median_fold': fold,
            'direction': 'LOWER_PREDICTED_IC50_LIKE' if median < 0 else 'HIGHER_PREDICTED_IC50_LIKE' if median > 0 else 'NO_CHANGE',
            'uncertainty_scope': 'MODEL_SEED_DISPERSION_NOT_BIOLOGICAL_REPLICATES'}
        report['calculation_status'] = 'COMPLETE'
        report['scientific_status'] = 'ENGINEERING_SYNTHETIC_NOT_SCIENTIFIC_EVIDENCE' if store.synthetic else 'QUALIFIED_COMPUTATIONAL_COMPARISON'
        report['formal_ranking_eligible'] = not store.synthetic and not execution_scope
        if execution_scope and not store.synthetic:report['scientific_status']='QUALIFIED_INDEPENDENT_COMPUTATIONAL_COMPARISON'
        report['author_review_required'] = True
    except (ScientificError, KeyError, IndexError, AttributeError, TypeError, ValueError, SyntaxError, OSError,
            OverflowError, zipfile.BadZipFile, struct.error) as exc:
        report['reasons'] = [str(exc) if isinstance(exc, ScientificError) else 'REGISTERED_ARTIFACT_OR_SCHEMA_INVALID']
        report['failure_class'] = exc.failure_class.value if isinstance(exc, ScientificError) else 'INPUT_SCHEMA_ERROR'
    return report
