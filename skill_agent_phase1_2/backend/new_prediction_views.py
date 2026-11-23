"""Read-only per-seed projection of qualified, exactly bound evidence chains."""
import json
import math
import re
from typing import Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from .artifacts import verified_bytes
from .db import serializable
from ..scientific.cloud_identity import execution_identity, execution_key
from ..scientific.cloud_job_contract import seed_reuse_sha256
from ..scientific.contracts import ConstructPlan, ResidueMappingManifest, digest
from ..scientific.residue_mapping import one_letter, structure_key, validate_mapping


class MoleculeEvaluation(BaseModel):
    """One source-bound molecule evaluation, retaining its three raw evidence rows."""
    model_config = ConfigDict(extra='allow')
    schema_version: Literal['MoleculeEvaluation-1.0'] = 'MoleculeEvaluation-1.0'
    run_id: str
    molecule_id: str
    id: str
    display_id: str
    source_class: Literal['NEW_D2_OUTPUT']
    identity: dict[str, Any]
    descriptors: dict[str, Any] = Field(default_factory=dict)
    admet: dict[str, Any] = Field(default_factory=dict)
    affinity: dict[str, Any]
    contacts: list[dict[str, Any]]
    artifacts: list[dict[str, Any]]
    evidence_bindings: list[dict[str, Any]]
    raw_evidence: list[dict[str, Any]]
    formal_ranking_eligible: Literal[False] = False
    experimental_validation: Literal['NOT_ESTABLISHED'] = 'NOT_ESTABLISHED'


def _need(condition, code):
    if not condition:
        raise ValueError(code)


def _one(items, code):
    _need(len(items) == 1, code)
    return items[0]


def _public_artifact(row):
    return {'id': str(row['id']), 'kind': row['kind'], 'sha256': row['sha256'],
            'url': '/api/v1/artifacts/' + str(row['id']) + '/download'}


def _node(task, artifacts):
    _need(task['status'] == 'COMPLETED', 'NEW_PREDICTION_NODE_NOT_COMPLETED')
    row = _one([a for a in artifacts if str(a['id']) == str(task['result'].get('artifact_id'))
                and a['run_id'] == task['run_id'] and a['execution_id'] == task['execution_id']
                and a['kind'] == 'SCIENTIFIC_NODE_RESULT'], 'NEW_PREDICTION_NODE_ARTIFACT_MISSING')
    payload = json.loads(verified_bytes(row))
    _need(payload == {k: v for k, v in task['result'].items() if k != 'artifact_id'},
          'NEW_PREDICTION_NODE_RESULT_DRIFT')
    return payload, row


def _file(task, artifacts, name, kind):
    row = _one([a for a in artifacts if a['run_id'] == task['run_id']
                and a['execution_id'] == task['execution_id'] and a['kind'] == kind
                and a['relative_path'].rsplit('/', 1)[-1] == name], 'NEW_PREDICTION_FILE_NOT_UNIQUE')
    return row, verified_bytes(row)


def _evidence(task, evidence, role, payload):
    row = _one([e for e in evidence if e['run_id'] == task['run_id']
                and e['execution_id'] == task['execution_id'] and e['role'] == role
                and e['molecule_external_id'] == task['parameters']['molecule_id']],
               'NEW_PREDICTION_PUBLISHED_EVIDENCE_MISSING')
    _need(row['eligibility'] == payload['scientific_status'] and row['payload'] == payload,
          'NEW_PREDICTION_PUBLISHED_EVIDENCE_DRIFT')
    return row


def _selected_residues(raw, qc, structure_sha):
    mapping = ResidueMappingManifest(**qc['selected_mapping'])
    validate_mapping(mapping)
    mapping_sha = mapping.sha256
    pose = qc['pose_binding']
    _need(mapping.stage == 'POST_AFFINITY' and mapping_sha == pose['mapping_sha256']
          and mapping.construct_sha256 == pose['construct_sha256']
          and mapping.evidence_sha256 == pose['coordinate_source_sha256'], 'SELECTED_MAPPING_BINDING_DRIFT')
    expected = {structure_key(r['selected']): r for r in mapping.rows if isinstance(r.get('selected'), dict)}
    residues, model, heavy_atoms = {}, 1, 0
    for line in raw.decode('ascii').splitlines():
        if line.startswith('MODEL '):
            model = int(line[10:14])
        if line.startswith('HETATM'):
            _need(line[21] == pose['ligand_chain'] and line[17:20].strip() == pose['ligand_resname']
                  and int(line[22:26]) == pose['ligand_resseq'], 'SELECTED_LIGAND_IDENTITY_DRIFT')
            element = line[76:78].strip().upper()
            _need(bool(element), 'SELECTED_LIGAND_ELEMENT_MISSING')
            heavy_atoms += element not in {'H', 'D', 'T'}
        if not line.startswith('ATOM  '):
            continue
        key = (str(model), line[21], str(int(line[22:26])), line[26].strip())
        source = expected.get(key)
        _need(source is not None and source['canonical_position'] is not None
              and one_letter(line[17:20].strip()) == source['aa'], 'SELECTED_RESIDUE_IDENTITY_DRIFT')
        residues[key] = {'accession': mapping.target, 'isoform': mapping.isoform,
            'canonical_position': source['canonical_position'], 'construct_position': source['construct_position'],
            'construct_sha256': mapping.construct_sha256, 'canonical_sequence_sha256': mapping.canonical_sequence_sha256,
            'chain': key[1], 'auth_seq_id': int(key[2]), 'insertion_code': key[3], 'model_id': model,
            'aa': source['aa'], 'residue_name': line[17:20].strip(), 'structure_sha256': structure_sha,
            'mapping_manifest_sha256': mapping_sha}
    _need(set(residues) == set(expected) and heavy_atoms > 0, 'SELECTED_STRUCTURE_COVERAGE_DRIFT')
    return mapping, sorted(residues.values(), key=lambda r: r['construct_position']), heavy_atoms


def _related(tasks, qc_task, kind):
    params = qc_task['parameters']
    matches = [t for t in tasks if t['kind'] == kind
                 and t['parameters'].get('molecule_id') == params['molecule_id']
                 and (kind == 'properties' or all(t['parameters'].get(k) == params[k]
                      for k in ('seed', 'target_accession', 'stage')))]
    binding = (qc_task.get('result') or {}).get('binding')
    if kind in {'d2', 'plip'} and binding:
        bound = [t for t in matches if (t.get('result') or {}).get('binding') == binding]
        if bound:
            matches = bound
    # Selection is not proof: _node and the complete ledger/parent checks replay it.
    return _one(matches, 'NEW_PREDICTION_NODE_AMBIGUOUS')


def _chain_label(task):
    params = task['parameters']
    return {'task_id': str(task['id']), 'node_key': task['node_key'],
            'molecule_id': params.get('molecule_id'), 'seed': params.get('seed'),
            'target_accession': params.get('target_accession'), 'stage': params.get('stage')}


def _completed_reuse_authority(conn, run, task, artifacts):
    """Pure registered completed-read authority; no chemistry or execution grant."""
    from .research_execution import get_root, _plan
    from .formal_source_bindings import load_source_bundle, source_bundle_store
    from .implementation_compatibility import source_hash
    from ..scientific.cloud_job_contract import ARTIFACT_FIELDS
    payload, artifact = _node(task, artifacts)
    _need(task['kind'] == 'reused_seed_gate', 'COMPLETED_REUSE_CONSUMER_REQUIRED')
    reference = task['parameters']['reuse_reference']
    if task['parameters'].get('prospective_scope_sha256'):
        from .prospective_seed_reuse import completed_gates
        from .comparison_registry import artifact_store
        refs=completed_gates(conn,run['research_id'],run['target_policy_id'],task['parameters']['registry_molecule_id'],[run['id']])
        _need(refs==[reference] and task['parameters'].get('seed')==17,'REUSE_PROSPECTIVE_CONSUMER_DRIFT')
        return payload,artifact,artifact_store(conn,run['research_id']),reference
    _need(type(task['parameters'].get('seed')) is int and type(reference.get('seed')) is int
          and task['parameters']['seed'] == reference['seed'] == 17
          and task['parameters'].get('stage') == 'PARENT', 'REUSE_COMPLETED_CONSUMER_SEED_STAGE_DRIFT')
    root = get_root(conn, task['parameters']['research_root_id'])
    _need(str(root['research_id']) == str(run['research_id'])
          and root['contract']['source_manifest_sha256'] == run['source_manifest_sha256'], 'REUSE_ORIGINAL_ROOT_SOURCE_DRIFT')
    _, raw = _file(task, artifacts, 'PLATFORM_SOURCE_MANIFEST.json', 'SOURCE_MANIFEST')
    manifest = json.loads(raw)
    _need(manifest['run_id'] == str(run['id']) and manifest['attempt_id'] == str(task['execution_id'])
          and source_hash(manifest['implementation_sources']) == run['source_manifest_sha256'], 'REUSE_COMPLETED_CONSUMER_MANIFEST_DRIFT')
    authority = reference['source_bundle']
    read_row = conn.execute('''SELECT a.* FROM artifacts a JOIN runs r ON r.id=a.run_id
        WHERE a.id=%s AND r.research_id=%s AND a.kind='ROOT_SOURCE_REUSE_BINDING' ''',
        (authority['bundle_artifact_id'], run['research_id'])).fetchone()
    _need(read_row and read_row['sha256'] == authority['bundle_sha256'], 'REUSE_COMPLETED_READ_ARTIFACT_DRIFT')
    saved = conn.execute('SELECT * FROM research_compiler_source_reads WHERE artifact_id=%s', (read_row['id'],)).fetchone()
    binding = json.loads(verified_bytes(read_row))
    _need(saved and saved['binding'] == binding and saved['binding_sha256'] == digest(binding)
          and str(saved['root_id']) == str(root['id']) == binding['root_id']
          and binding['root_contract_sha256'] == root['contract_sha256']
          and binding['destination_research_id'] == str(run['research_id'])
          and binding['source_manifest_sha256'] == run['source_manifest_sha256']
          and binding['execution_authorized'] is False
          and binding['scope'] == 'EXPLICIT_READ_ONLY_FROZEN_BUNDLE_AND_ORIGINAL_SEED_ARTIFACTS', 'REUSE_COMPLETED_READ_BINDING_DRIFT')
    plan = _plan(conn, root['contract']['evaluation_plan_id'], root['contract']['evaluation_plan_research_id'])
    pin = plan['plan']['source_bundle']
    _need(plan['plan_sha256'] == root['contract']['evaluation_plan_sha256']
          and binding['source_research_id'] == str(root['contract']['evaluation_plan_research_id'])
          and binding['source_bundle'] == pin and authority['approval_record_id'] == pin['approval_record_id'], 'REUSE_COMPLETED_PLAN_READ_AUTHORITY_DRIFT')
    bundle, current = load_source_bundle(conn, binding['source_research_id'],
        [s['registry_molecule_id'] for s in plan['plan']['scientific_protocol']['sources']], bundle_artifact_id=pin['bundle_artifact_id'])
    _need(bundle and current == pin, 'REUSE_COMPLETED_SOURCE_BUNDLE_DRIFT')
    store = source_bundle_store(conn, bundle['research_id'], bundle)
    entry = {key: reference['artifacts'][key]['artifact_id'] for key in ARTIFACT_FIELDS}
    _need(reference['original_run_id'] != str(run['id'])
          and reference['registered_molecule_id'] == task['parameters']['molecule_id']
          and reference['target_accession'] == task['parameters']['target_accession'], 'REUSE_COMPLETED_ORIGINAL_EVIDENCE_DRIFT')
    expected = {'scientific_status': 'ORIGINAL_REGISTERED_EVIDENCE_VERIFIED', 'seed': 17,
        'molecule_id': reference['registered_molecule_id'], 'target_accession': reference['target_accession'],
        'source_class': 'REUSED_REGISTERED_PRODUCTION_EVIDENCE', 'original_run_id': reference['original_run_id'],
        'original_binding': reference['original_binding'], 'original_artifacts': reference['artifacts'],
        'scientific_contract_sha256': reference['scientific_contract_sha256'],
        'new_prediction_claim': False, 'new_prediction_performed': False, 'execution_authorized': False,
        'seed_artifacts': {'seed': 17, **entry}}
    _need(payload == expected, 'REUSE_COMPLETED_PAYLOAD_DRIFT')
    return payload, artifact, store, reference


def _completed_reuse_projection(conn, run, task, artifacts):
    """Existing scientific display projection retains its complete original audit."""
    from .cloud_seed_reuse import _audit_original
    from ..scientific.cloud_job_contract import ARTIFACT_FIELDS
    payload, artifact, store, reference = _completed_reuse_authority(conn, run, task, artifacts)
    entry = {key: reference['artifacts'][key]['artifact_id'] for key in ARTIFACT_FIELDS}
    spec, audit = _audit_original(conn, run['research_id'], entry, store=store)
    _need(reference['target_accession'] == spec['target']['accession']
          and reference['candidate_id'] == spec['molecule']['molecule_id']
          and audit['artifacts'] == reference['artifacts'] and audit['original_binding'] == reference['original_binding']
          and audit['seed_identity'] == 17 and seed_reuse_sha256(spec) == reference['scientific_contract_sha256']
          and all(r['original_run_id'] == reference['original_run_id'] for r in audit['artifacts'].values()), 'REUSE_COMPLETED_ORIGINAL_EVIDENCE_DRIFT')
    return payload, artifact


def _verified_job(conn, run, params, qc, d2_task, d2):
    ledger = _one(conn.execute('''SELECT j.spec,j.spec_sha256,j.scientific_key,j.mode,a.state,a.receipt,e.request_hash
        FROM external_jobs e JOIN assign_cloud_jobs j ON j.job_id=e.remote_id
        JOIN assign_cloud_attempts a ON a.job_id=j.job_id AND a.attempt_id=%s
        WHERE e.task_id=%s AND e.provider='CLOUD_BOLTZ' AND j.job_id=%s''',
        (qc['binding']['attempt_id'], d2_task['id'], qc['binding']['job_id'])).fetchall(),
        'NEW_PREDICTION_LEDGER_BINDING_MISSING')
    spec, receipt = ledger['spec'], ledger['receipt']
    _need(digest(spec) == ledger['spec_sha256'] and execution_identity(spec) == qc['binding']
          and execution_key(spec) == ledger['request_hash'] and ledger['state'] == 'COMPLETED'
          and ledger['mode'] == 'REGISTERED_PRODUCTION'
          and spec.get('execution_namespace', {}).get('id') == str(run['id'])
          and spec['molecule']['molecule_id'] == params['molecule_id'] and spec['seed'] == params['seed']
          and receipt.get('state') == 'COMPLETED'
          and receipt.get('submission_key') == digest(qc['binding'])
          and all(receipt.get(k) == v for k, v in qc['binding'].items())
          and receipt.get('collection_manifest', {}).get('sha256') == qc['collection_manifest_sha256']
          and qc['collection_manifest_sha256'] == d2['collection_manifest_sha256']
          and qc['parent_snapshot_sha256'] == d2['snapshot_sha256'],
          'NEW_PREDICTION_LEDGER_BINDING_DRIFT')
    return spec


def stage_predictions(conn, research_id, run_id):
    """Read completed affinity QC while other nodes still own their separate outcomes."""
    run = conn.execute(
        "SELECT id FROM runs WHERE id=%s AND research_id=%s AND recipe='SCIENCE_EVALUATION_V1'",
        (run_id, research_id)).fetchone()
    if not run:
        raise HTTPException(404, 'PREDICTION_RUN_NOT_FOUND')
    tasks = conn.execute("SELECT * FROM tasks WHERE run_id=%s ORDER BY node_key", (run_id,)).fetchall()
    artifacts = conn.execute("SELECT * FROM artifacts WHERE run_id=%s AND kind='SCIENTIFIC_NODE_RESULT'",
                             (run_id,)).fetchall()
    evidence = conn.execute("SELECT * FROM evidence WHERE run_id=%s AND role='PREDICTION'", (run_id,)).fetchall()
    rows = []
    for task in tasks:
        if task['kind'] != 'qc' or task['status'] != 'COMPLETED':
            continue
        p = task['parameters']
        row = {'molecule_id': p['molecule_id'], 'seed': p['seed'], 'target': p['target_accession']}
        try:
            qc, artifact = _node(task, artifacts)
            _evidence(task, evidence, 'PREDICTION', qc)
            d2_task = _related(tasks, task, 'd2')
            d2, _ = _node(d2_task, artifacts)
            spec = _verified_job(conn, run, p, qc, d2_task, d2)
            pose = qc['pose_binding']
            affinity = qc['affinity']
            _need(qc['scientific_status'] == 'ELIGIBLE' and qc['source_class'] == 'NEW_D2_OUTPUT'
                  and qc['new_prediction_claim'] is True and qc['historical_fallback'] is False
                  and qc['binding'] == d2['binding'] and pose['job_id'] == qc['binding']['job_id']
                  and pose['attempt_id'] == qc['binding']['attempt_id'] and pose['pose_layer'] == 'AFFINITY_SELECTED'
                  and pose['seed'] == p['seed'] and spec['target']['accession'] == p['target_accession']
                  and pose['construct_sha256'] == ConstructPlan(**spec['construct']).sha256
                  and pose['protocol_sha256'] == digest(spec['protocol'])
                  and pose['ligand_identity'] == spec['molecule']['inchikey']
                  and qc['selected_index'] == affinity['selected_index'] == pose['selected_index']
                  and affinity['status'] == 'PASS' and affinity['selected_sha256'] == pose['coordinate_source_sha256'],
                  'STAGE_QC_BINDING_INVALID')
            nm = affinity['predicted_ic50_like_nm']
            probability = affinity['raw_affinity']['affinity_probability_binary']
            _need(type(nm) in (int, float) and math.isfinite(nm) and nm > 0
                  and type(probability) in (int, float) and 0 <= probability <= 1, 'STAGE_VALUES_INVALID')
            row.update(status='VERIFIED', predicted_nm=nm, binder_probability=probability,
                       qc_artifact_id=str(artifact['id']), construct_sha256=pose['construct_sha256'],
                       protocol_sha256=pose['protocol_sha256'])
        except (ValueError, KeyError, TypeError, OSError, AttributeError, UnicodeError):
            row['status'] = 'UNVERIFIED'
        rows.append(row)
    return {'study': str(research_id), 'run': str(run_id), 'rows': rows}


def _project_chain(conn, run, tasks, artifacts, evidence, qc_task):
    params = qc_task['parameters']
    _need(params.get('stage') in {'PILOT', 'PARENT', 'DERIVATIVE', 'TARGET_PANEL'}
          and params.get('seed') in {17, 29, 43}
          and (params['stage'] != 'PILOT' or params['seed'] == 17), 'NEW_PREDICTION_STAGE_SEED_UNSUPPORTED')
    related = lambda kind: _related(tasks, qc_task, kind)
    qc, qc_artifact = _node(qc_task, artifacts)
    plip_task, property_task, d2_task = related('plip'), related('properties'), related('d2')
    plip, plip_artifact = _node(plip_task, artifacts)
    properties, property_artifact = _node(property_task, artifacts)
    d2, d2_artifact = _node(d2_task, artifacts)
    _need(qc.get('scientific_status') == 'ELIGIBLE' and qc.get('source_class') == 'NEW_D2_OUTPUT'
          and qc.get('new_prediction_claim') is True and qc.get('historical_fallback') is False,
          'QUALIFIED_NEW_QC_REQUIRED')
    _need(plip.get('scientific_status') == 'CONTACT_MAPPING_ELIGIBLE'
          and plip.get('source_class') == 'NEW_D2_SELECTED_POSE_CONTACTS'
          and plip.get('historical_fallback') is False and plip.get('execution_binding_status') == 'BOUND'
          and plip.get('parent_qc_artifact_id') == str(qc_artifact['id'])
          and plip.get('binding') == qc['binding'] == d2['binding'], 'NEW_PLIP_PARENT_BINDING_DRIFT')
    prediction_evidence = _evidence(qc_task, evidence, 'PREDICTION', qc)
    contact_evidence = _evidence(plip_task, evidence, 'CONTACT', plip)
    spec = _verified_job(conn, run, params, qc, d2_task, d2)
    _need(qc['pose_binding']['job_id'] == qc['binding']['job_id']
          and qc['pose_binding']['attempt_id'] == qc['binding']['attempt_id']
          and qc['pose_binding']['pose_layer'] == 'AFFINITY_SELECTED'
          and qc['pose_binding']['seed'] == params['seed']
          and qc['selected_index'] == qc['pose_binding']['selected_index'] == qc['affinity']['selected_index']
          and qc['affinity']['status'] == 'PASS'
          and qc['affinity']['selected_sha256'] == qc['pose_binding']['coordinate_source_sha256']
          and properties['identity']['full_inchikey'] == spec['molecule']['inchikey'] == qc['pose_binding']['ligand_identity'],
          'NEW_PREDICTION_SELECTED_POSE_DRIFT')
    pdb_artifact, pdb = _file(qc_task, artifacts, 'selected_complex.pdb', 'CLOUD_SCIENTIFIC_PROVENANCE')
    _need(pdb_artifact['sha256'] == qc['pose_binding']['export_sha256'] == plip['pose_binding']['export_sha256'],
          'SELECTED_PDB_HASH_DRIFT')
    _need(all(plip['pose_binding'].get(k) == qc['pose_binding'].get(k) for k in
              ('job_id', 'attempt_id', 'seed', 'selected_index', 'mapping_sha256', 'coordinate_source_sha256',
               'construct_sha256', 'protocol_sha256', 'ligand_identity', 'pose_layer')),
          'PLIP_SELECTED_POSE_DRIFT')
    mapping, residues, heavy_atoms = _selected_residues(pdb, qc, pdb_artifact['sha256'])
    construct = ConstructPlan(**spec['construct'])
    _need(params['target_accession'] == spec['target']['accession'] == construct.target == mapping.target
          and construct.sha256 == mapping.construct_sha256 == qc['pose_binding']['construct_sha256']
          and mapping.canonical_sequence_sha256 == construct.canonical_sequence_sha256
          and mapping.construct_sequence_sha256 == construct.sequence_sha256,
          'NEW_PREDICTION_TARGET_CONSTRUCT_DRIFT')
    # The original pilot carrier predates the optional protocol hash. New stages require it.
    _need((params['stage'] == 'PILOT' and 'protocol_sha256' not in qc['pose_binding'])
          or qc['pose_binding'].get('protocol_sha256') == digest(spec['protocol']),
          'NEW_PREDICTION_POSE_PROTOCOL_DRIFT')
    evaluation_binding = {'run_id': str(run['id']), 'molecule_id': params['molecule_id'],
        'full_inchikey': properties['identity']['full_inchikey'], 'target_accession': construct.target,
        'construct_sha256': construct.sha256, 'protocol_sha256': digest(spec['protocol']),
        'seed': params['seed'], **qc['binding']}
    drawing_artifact, _ = _file(property_task, artifacts, 'molecule.svg', 'STRUCTURE_2D')
    candidate = _one([e for e in evidence if e['execution_id'] == property_task['execution_id']
                      and e['role'] == 'CANDIDATE' and e['molecule_external_id'] == params['molecule_id']],
                     'NEW_PREDICTION_PROPERTY_EVIDENCE_MISSING')
    _need(candidate['payload'].get('drawing_artifact_id') == str(drawing_artifact['id'])
          and all(candidate['payload'].get(k) == v for k, v in properties.items()), 'PROPERTY_2D_BINDING_DRIFT')
    xml_artifact, _ = _file(plip_task, artifacts, 'report.xml', 'CLOUD_SCIENTIFIC_PROVENANCE')
    _need(xml_artifact['sha256'] == plip['plip_xml_sha256']
          and len(plip['contacts']) == plip['contact_count']
          and plip['execution_receipt'].get('input_sha256') == pdb_artifact['sha256']
          and plip['execution_receipt'].get('xml_sha256') == xml_artifact['sha256'], 'PLIP_EXPORT_BINDING_DRIFT')
    contacts = []
    for contact in plip['contacts']:
        matched = [r for r in residues if
            contact['canonical_position'] == r['canonical_position'] and contact['construct_position'] == r['construct_position']
            and contact['chain'] == r['chain'] and str(contact['auth_seq_id']) == str(r['auth_seq_id'])
            and contact['insertion_code'] == r['insertion_code'] and contact['aa'] == r['aa']]
        _need(contact.get('source_xml_sha256') == xml_artifact['sha256'] and len(matched) == 1,
              'PLIP_CONTACT_MAPPING_DRIFT')
        contacts.append({**contact, 'residue_name': matched[0]['residue_name']})
    log_artifact, log = _file(d2_task, artifacts, 'model.log', 'CLOUD_COLLECTED_OUTPUT')
    warning = re.search(r'larger than (\d+) heavy-atoms, which was the maximum during training', log.decode('utf8', errors='replace'))
    training_max = int(warning.group(1)) if warning else None
    model_warning = {'heavy_atoms': heavy_atoms, 'training_max': training_max,
        'status': 'OUTSIDE_TRAINING_SIZE_RANGE' if warning else 'NO_SIZE_WARNING_RECORDED',
        'affinity_reliability': 'MAY_BE_INACCURATE' if warning else 'NOT_ESTABLISHED',
        'source_artifact_id': str(log_artifact['id'])}
    selected_artifacts = [property_artifact, qc_artifact, plip_artifact, d2_artifact,
                          drawing_artifact, pdb_artifact, xml_artifact, log_artifact]
    raw_rows = [candidate, prediction_evidence, contact_evidence]
    return MoleculeEvaluation.model_validate(serializable({
        'record_id': digest(evaluation_binding), 'evaluation_binding': evaluation_binding,
        'scientific_contract_sha256': seed_reuse_sha256(spec),
        'run_id': str(run['id']), 'id': params['molecule_id'], 'display_id': params['molecule_id'],
        'eligibility': qc['scientific_status'], 'descriptors': properties.get('descriptors', {}),
        'admet': properties.get('admet', {}),
        'evidence_bindings': [{'evidence_id': str(e['id']), 'role': e['role'], 'execution_id': str(e['execution_id']),
                               'payload_sha256': digest(e['payload'])} for e in raw_rows],
        'raw_evidence': [{'evidence_id': str(e['id']), 'role': e['role'], 'payload': e['payload'],
                          'eligibility': e['eligibility']} for e in raw_rows],
        'molecule_id': params['molecule_id'], 'seed': params['seed'], **qc['binding'],
        'scientific_context': {'target': spec['construct']['target'],
            'construct': '-'.join(map(str,spec['construct']['segments'][0])) if len(spec['construct']['segments'])==1 else None,
            'construct_sha256': mapping.construct_sha256, 'construct_length': len(construct.sequence),
            'protocol': spec['protocol']['protocol_id'], 'protocol_sha256': digest(spec['protocol'])},
        'scientific_status': qc['scientific_status'], 'source_class': 'NEW_D2_OUTPUT',
        'identity': properties['identity'], 'affinity': qc['affinity'], 'checks': qc['checks'],
        'selected_index': qc['selected_index'], 'qualification_scope': qc['qualification_scope'],
        'model_warning': model_warning, 'drawing': _public_artifact(drawing_artifact),
        'structure': {**_public_artifact(pdb_artifact), 'seed': params['seed'], 'pose_layer': 'AFFINITY_SELECTED',
            'mapping_sha256': mapping.sha256, 'mapping_manifest_sha256': mapping.sha256,
            'mapping_artifact_id': str(qc_artifact['id']), 'mapping_artifact_sha256': qc_artifact['sha256'],
            'construct_sha256': mapping.construct_sha256, 'canonical_sequence_sha256': mapping.canonical_sequence_sha256,
            'residues': residues}, 'contacts': contacts, 'contact_count': plip['contact_count'],
        'contact_status': plip['scientific_status'], 'artifacts': [_public_artifact(a) for a in selected_artifacts],
        'limitations': ['Predicted IC50-like values are not experimental activity.',
            'One model seed is not a biological replicate or a three-seed comparison.',
            'QC covers identity, stereo, gross geometry and trace; it is not full energy validation.',
            'Selected affinity crop coverage is partial; missing residues are not evidence of non-binding.',
            'PLIP contacts describe this predicted pose and do not validate binding or selectivity.']})).model_dump(mode='json')


def _project(conn, run):
    _need(run['recipe'] == 'SCIENCE_EVALUATION_V1', 'NEW_PREDICTION_RECIPE_REQUIRED')
    tasks = conn.execute('SELECT * FROM tasks WHERE run_id=%s ORDER BY node_key', (run['id'],)).fetchall()
    _need(bool(tasks), 'NEW_PREDICTION_WORKFLOW_MISSING')
    artifacts = conn.execute('SELECT * FROM artifacts WHERE run_id=%s ORDER BY created_at,id', (run['id'],)).fetchall()
    evidence = conn.execute('SELECT * FROM evidence WHERE run_id=%s ORDER BY id', (run['id'],)).fetchall()
    records, chains, reused = [], [], []
    for qc_task in [t for t in tasks if t['kind'] == 'qc']:
        label = _chain_label(qc_task)
        try:
            chain = [qc_task] + [_related(tasks, qc_task, kind) for kind in ('d2', 'plip', 'properties')]
            unfinished = [t for t in chain if t['status'] != 'COMPLETED']
            if unfinished:
                blocked = any(t['status'] in {'FAILED', 'HOLD', 'BLOCKED', 'NEEDS_REVIEW', 'CANCELLED'} for t in unfinished)
                chains.append({**label, 'status': 'HOLD' if blocked else 'PENDING',
                    'reason': 'CHAIN_NODE_BLOCKED' if blocked else 'CHAIN_NOT_COMPLETED',
                    'nodes': [{'task_id': str(t['id']), 'kind': t['kind'], 'status': t['status']} for t in unfinished]})
                continue
            record = _project_chain(conn, run, tasks, artifacts, evidence, qc_task)
            records.append(record)
            chains.append({**label, 'status': 'QUALIFIED', 'record_id': record['record_id']})
        except (ValueError, KeyError, TypeError, OSError, AttributeError, UnicodeError) as error:
            # Keep invalid chains explicit; never turn missing/corrupt output into zero or a fallback.
            reason = str(error) if isinstance(error, ValueError) and re.fullmatch(r'[A-Z][A-Z0-9_]+', str(error)) else 'CHAIN_EVIDENCE_INVALID'
            chains.append({**label, 'status': 'HOLD', 'reason': reason})
    for task in [t for t in tasks if t['kind'] == 'reused_seed_gate']:
        label = _chain_label(task)
        if task['status'] != 'COMPLETED':
            chains.append({**label, 'status': 'PENDING' if task['status'] in {'QUEUED', 'PAUSED', 'RUNNING', 'WAITING_EXTERNAL'} else 'HOLD', 'reason': 'REUSE_GATE_NOT_COMPLETED'})
            continue
        try:
            actual, artifact = _completed_reuse_projection(conn, run, task, artifacts)
            reused.append({**label, 'status': 'VERIFIED_REUSE', 'source_class': actual['source_class'],
                'new_prediction_claim': False, 'original_run_id': actual['original_run_id'],
                'scientific_contract_sha256': actual['scientific_contract_sha256'],
                'original_binding': actual['original_binding'], 'artifact': _public_artifact(artifact)})
        except (ValueError, KeyError, TypeError, OSError, AttributeError, UnicodeError, HTTPException):
            chains.append({**label, 'status': 'HOLD', 'reason': 'REUSED_EVIDENCE_NOT_VERIFIED'})
    if not records:
        if chains and all(c['status'] == 'PENDING' for c in chains):
            raise HTTPException(409, 'NEW_PREDICTION_CHAIN_PENDING')
        raise HTTPException(409, 'NEW_PREDICTION_EVIDENCE_NOT_VERIFIED')
    _need(len({r['record_id'] for r in records}) == len(records), 'NEW_PREDICTION_DUPLICATE_BINDING')
    records.sort(key=lambda r: r['record_id'])
    groups = []
    for record in records:
        b = record['evaluation_binding']
        key = {k: b[k] for k in ('molecule_id', 'full_inchikey', 'target_accession', 'construct_sha256', 'protocol_sha256')}
        if any(g['binding'] == key for g in groups):
            continue
        available = sorted({r['seed'] for r in records if all(r['evaluation_binding'][k] == v for k, v in key.items())})
        # Reuse is reported separately. Formal comparison alone may count its full verified contract.
        reused_seeds = sorted({x['seed'] for x in reused if x['molecule_id'] == b['molecule_id']
            and x['target_accession'] == b['target_accession']
            and x['scientific_contract_sha256'] == record['scientific_contract_sha256']})
        unverified_reuse = sorted({x['seed'] for x in chains if x['molecule_id'] == b['molecule_id']
            and x['target_accession'] == b['target_accession'] and type(x['seed']) is int and x['seed'] == 17
            and x.get('reason', '').startswith('REUSE')})
        groups.append({'binding': key, 'qualified_new_seeds': available, 'verified_reused_seeds': reused_seeds,
            'unverified_reused_seeds': unverified_reuse,
            'missing_new_seeds': sorted({17, 29, 43} - set(available)),
            'missing_seeds': sorted({17, 29, 43} - set(available) - set(reused_seeds) - set(unverified_reuse)),
            'status': 'HOLD', 'reference_comparison': 'NOT_VERIFIED'})
    return serializable({'run_id': run['id'], 'scope': 'NEW_PREDICTION', 'execution_status': run['status'],
        'schema_version': 'MoleculeEvaluationCollection-1.0',
        'snapshot_id': digest({'records': [{'record_id': r['record_id'], 'artifacts': r['artifacts'],
            'evidence_bindings': r['evidence_bindings']} for r in records], 'reused': reused}),
        'qualification': 'QUALIFIED_SEED_OUTPUTS_NOT_FORMAL_COMPARISON',
        'chain_statuses': chains, 'reused_evidence': reused,
        'formal_comparison': {'status': 'HOLD', 'reason': 'THREE_SEED_AND_REFERENCE_COMPARISON_NOT_VERIFIED', 'groups': groups},
        'records': records})


def with_display_names(conn,run,result):
    """Decorate the verified HTTP view without changing its underlying records or snapshot."""
    derivatives={}
    for row in result['records']:
        identity=row['molecule_id']
        bound=row.get('evaluation_binding') or {}
        if (re.fullmatch(r'derivative-[0-9a-f]{64}',identity) and bound.get('molecule_id')==identity
                and bound.get('run_id')==result['run_id']==str(run['id']) and bound.get('full_inchikey')):
            derivatives[row['record_id']]=(identity,bound['full_inchikey'])
    if not derivatives:
        return result
    aliases=conn.execute("""SELECT b.derivative_record_id,b.full_inchikey,a.display_alias
        FROM derivative_display_aliases b JOIN derivative_identity_aliases a USING(full_inchikey)
        JOIN derivative_records d ON d.id=b.derivative_record_id AND d.research_id=b.research_id
        WHERE b.research_id=%s AND b.derivative_record_id=ANY(%s)
          AND b.source_binding->'product_identity'=a.product_identity
          AND d.payload->'product_identity'=a.product_identity
          AND b.product_identity_hash=a.product_identity_hash
          AND a.product_identity->>'full_inchikey'=b.full_inchikey""",
        (run['research_id'],sorted({identity for identity,_ in derivatives.values()}))).fetchall()
    names={(a['derivative_record_id'],a['full_inchikey']):a['display_alias'] for a in aliases}
    records=[]
    for row in result['records']:
        pair=derivatives.get(row.get('record_id'))
        if pair in names:
            row={**row,'display_binding':{'display_alias':names[pair],'derivative_record_id':pair[0],
                                         'full_inchikey':pair[1],'run_id':str(run['id'])}}
        records.append(row)
    return {**result,'records':records}


def new_predictions(conn, run, *, request_cache=None):
    """No writes, registrations, current-source rebinding or historical fallback."""
    key = (str(run['id']), str(run['execution_id']), run['status'], run['recipe'])
    if request_cache is not None and key in request_cache:
        return request_cache[key]
    try:
        result = _project(conn, run)
        if request_cache is not None:
            request_cache[key] = result
        return result
    except (ValueError, KeyError, TypeError, OSError, AttributeError, UnicodeError):
        raise HTTPException(409, 'NEW_PREDICTION_EVIDENCE_NOT_VERIFIED') from None
