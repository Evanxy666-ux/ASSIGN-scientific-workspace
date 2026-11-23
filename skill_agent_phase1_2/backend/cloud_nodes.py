"""Fenced cloud D2 lifecycle and local artifact-driven QC/contact DAG handlers."""
import json
import threading
from .release_config import model_python
from pathlib import Path

from . import queue
from .independent_msa_validation import scoped_validation
from .artifacts import register, verified_bytes, artifact_path
from .cloud_runtime import CloudDisabled, ResolvedCloudJob, get_cloud_runtime, validate_approval, verify_input_package
from .config import PROJECT, PLATFORM_ROOT
from .db import json_value, new_id, serializable
from .local_science import invoke, wsl_path, verify_checkpoint
from ..execution_context import execution_context, source_manifest_hash
from ..run_paths import exclusive_json, sha256, guarded
from ..scientific.contracts import digest, ResidueMappingManifest, ScientificError
from ..scientific.cloud_identity import execution_identity, execution_key
from ..scientific.new_output_evidence import inspect_collection
from ..scientific.cloud_qc_worker import validate_snapshot
from ..scientific.remote_boltz_wrapper import frozen_trace_directory

COLLECTION_ROOT = PLATFORM_ROOT / 'cloud'


def _prospective_preflight(spec,adapter,transport,observe):
    """Complete the immutable transport check before starting the GPU observation window."""
    from .launch_readiness import require_claim_window
    from fastapi import HTTPException
    static=transport.staging_contract(spec)
    if static.get('status')!='PASS':
        return None,static
    def check_live():
        current=observe()
        checked=adapter.preflight(spec,launch=current)
        require_claim_window(current)
        return current,checked
    try:
        return check_live()
    except HTTPException as exc:
        if exc.detail not in ('LAUNCH_OBSERVATION_STALE','LAUNCH_CLAIM_REQUIRES_THIRTY_SECOND_SUBMIT_WINDOW'):
            raise
        # A slow local verifier can exhaust the first observation. Re-read the
        # same GPU and the exact authorizations before any durable submit intent.
        return check_live()

# One independently reviewed LOCAL analysis correction. This never creates a
# cloud attempt and does not make scientific failures generally retryable.
PLIP_REANALYSIS_KIND = 'REVIEWED_PLIP_ATOM_ORDER_REANALYSIS'
PLIP_REANALYSIS_TASK = ''
PLIP_PREPROCESS_RECOVERY_KIND = 'REVIEWED_PLIP_PREPROCESS_RECOVERY'


def validate_plip_atom_order_correction(proof, qc):
    from .conditional_execution import need
    old = qc['plip_input']; new = proof['corrected_request']
    names = old['atom_names']; mapping = proof['sdf_index_mapping']
    need(qc.get('scientific_status') == 'ELIGIBLE' and qc.get('source_class') == 'NEW_D2_OUTPUT'
         and proof['old_request_sha256'] == digest(old), 'PLIP_REANALYSIS_ORIGINAL_QC_REQUIRED')
    need(len(names) == len(set(names)) == len(mapping)
         and all(type(i) is int for i in mapping) and sorted(mapping) == list(range(len(names))),
         'PLIP_REANALYSIS_BIJECTIVE_MAP_REQUIRED')
    reordered = [None] * len(names)
    for smiles_index, sdf_index in enumerate(mapping):
        reordered[sdf_index] = names[smiles_index]
    need(new == {**old, 'atom_names': reordered} and new != old,
         'PLIP_REANALYSIS_ONLY_ATOM_ORDER_MAY_CHANGE')
    need(qc['pose_binding']['export_sha256'] == old['input_sha256']
         and qc['pose_binding']['coordinate_source_sha256'] == old['selected_coordinate_sha256'],
         'PLIP_REANALYSIS_ORIGINAL_POSE_REQUIRED')
    return new


def _plip_reanalysis_proof(conn, task, pin, *, admission=False, allow_previous_maintenance=False):
    from .conditional_execution import need
    from .research_execution import get_root
    from .independent_execution import guard_task
    from .production_execution_revision import maintenance_pin
    run = conn.execute('SELECT * FROM runs WHERE id=%s', (task['run_id'],)).fetchone()
    effective = guard_task(conn, get_root(conn, task['parameters']['research_root_id']), run, task)
    row = conn.execute('SELECT * FROM artifacts WHERE id=%s AND run_id=%s AND kind=%s',
        (pin['artifact_id'], task['run_id'], PLIP_REANALYSIS_KIND)).fetchone()
    need(row and row['sha256'] == pin['sha256'], 'PLIP_REANALYSIS_REGISTERED_PROOF_REQUIRED')
    proof = json.loads(verified_bytes(row))
    maintenance = [maintenance_pin(effective)]
    if allow_previous_maintenance:
        maintenance += [item['revision'] for item in effective.get('production_local_output_maintenance_chain', [])]
    need(proof['schema_version'] == 'assign.local_plip_atom_order_reanalysis.v1'
         and str(task['id']) == PLIP_REANALYSIS_TASK == proof['task_id'] and task['kind'] == 'plip'
         and str(task['execution_id']) == proof['execution_id'] and str(task['run_id']) == proof['run_id']
         and digest(task['parameters']) == proof['parameters_sha256']
         and proof['maintenance_revision'] in maintenance
         and not conn.execute('SELECT 1 FROM external_jobs WHERE task_id=%s', (task['id'],)).fetchone(),
         'PLIP_REANALYSIS_EXACT_LOCAL_TASK_REQUIRED')
    attempt = conn.execute('SELECT * FROM task_attempts WHERE task_id=%s AND ordinal=1', (task['id'],)).fetchone()
    need(attempt and digest(serializable(attempt)) == proof['failed_attempt_sha256'] and attempt['ended_at']
         and str(attempt['execution_id']) == proof['execution_id'], 'PLIP_REANALYSIS_ORIGINAL_FAILURE_REQUIRED')
    if admission:
        need(task['status'] == 'NEEDS_REVIEW' and task['attempt_count'] == 1
             and task['error_code'] == 'LOCAL_SCIENTIFIC_PROCESS_FAILED_SEE_LOG'
             and task['lease_until'] is None, 'PLIP_REANALYSIS_SINGLE_FAILED_LOCAL_ATTEMPT_REQUIRED')
    qc_row = conn.execute('SELECT * FROM artifacts WHERE id=%s AND run_id=%s AND kind=%s',
        (proof['qc_artifact']['artifact_id'], task['run_id'], 'SCIENTIFIC_NODE_RESULT')).fetchone()
    need(qc_row and qc_row['sha256'] == proof['qc_artifact']['sha256'], 'PLIP_REANALYSIS_QC_HASH_DRIFT')
    parent = conn.execute("SELECT p.* FROM task_dependencies d JOIN tasks p ON p.run_id=d.run_id AND p.node_key=d.depends_on "
        "WHERE d.run_id=%s AND d.node_key=%s AND p.kind='qc' AND p.status='COMPLETED'", (task['run_id'], task['node_key'])).fetchall()
    need(len(parent) == 1 and parent[0]['result']['artifact_id'] == str(qc_row['id']), 'PLIP_REANALYSIS_COMPLETED_PARENT_REQUIRED')
    qc = json.loads(verified_bytes(qc_row)); validate_plip_atom_order_correction(proof, qc)
    prior = execution_context(task['run_id'], task['execution_id']).path('integration_runs', str(task['id']))
    need(set(proof['preserved_files']) == {'input.json', 'plip.log', 'authority.sdf', 'selected_complex.pdb'},
         'PLIP_REANALYSIS_EXACT_FAILURE_FILES_REQUIRED')
    for name, expected in proof['preserved_files'].items():
        need(sha256(prior / name) == expected, 'PLIP_REANALYSIS_FAILURE_BYTES_DRIFT')
    need(b'PLIP_ATOM_ELEMENT_MISMATCH' in (prior / 'plip.log').read_bytes()
         and json.loads((prior / 'input.json').read_bytes()) == qc['plip_input']
         and proof['preserved_files']['authority.sdf'] == qc['plip_input']['sdf_sha256']
         and proof['preserved_files']['selected_complex.pdb'] == qc['plip_input']['input_sha256'],
         'PLIP_REANALYSIS_ATOM_ORDER_FAILURE_REQUIRED')
    review_row = conn.execute('SELECT * FROM artifacts WHERE id=%s AND run_id=%s AND kind=%s',
        (proof['independent_review']['artifact_id'], task['run_id'], 'IMPLEMENTATION_INDEPENDENT_REVIEW')).fetchone()
    need(review_row and review_row['sha256'] == proof['independent_review']['sha256'], 'PLIP_REANALYSIS_REVIEW_REQUIRED')
    review = json.loads(verified_bytes(review_row)); scope = {k:v for k,v in proof.items() if k != 'independent_review'}
    need(review.get('scope_sha256') == digest(scope) and review.get('decision') == 'APPROVE'
         and review.get('reviewer') and review.get('implementation_author')
         and review['reviewer'] != review['implementation_author']
         and all(review.get(k) is True for k in ('same_sdf_pdb_coordinates', 'stereo_preserving_mapping',
            'element_and_bond_correspondence_verified', 'no_new_gpu_or_model_call', 'original_failure_preserved')),
         'PLIP_REANALYSIS_INDEPENDENT_SCIENTIFIC_REVIEW_REQUIRED')
    return proof


def approved_plip_reanalysis(conn, task, *, allow_previous_maintenance=False):
    if str(task['id']) != PLIP_REANALYSIS_TASK or task['kind'] != 'plip':
        return None
    rows = conn.execute("SELECT * FROM approvals WHERE kind=%s AND scope->>'task_id'=%s AND status='APPROVED'",
        (PLIP_REANALYSIS_KIND, str(task['id']))).fetchall()
    if not rows:
        return None
    from .conditional_execution import need
    need(len(rows) == 1, 'PLIP_REANALYSIS_SINGLE_REVIEW_REQUIRED')
    review = rows[0]; pin = review['scope']['proof']
    need(str(review['run_id']) == str(task['run_id']) and review['decision'].get('decision') == 'APPROVE'
         and review['decision'].get('scope_sha256') == digest(review['scope']), 'PLIP_REANALYSIS_DECISION_DRIFT')
    return _plip_reanalysis_proof(conn, task, pin, allow_previous_maintenance=allow_previous_maintenance)


def plip_reanalysis_pending(conn, task):
    return (str(task['id']) == PLIP_REANALYSIS_TASK and task['kind'] == 'plip' and task['attempt_count'] == 1
            and task['status'] == 'QUEUED' and bool(approved_plip_reanalysis(conn, task)))


def register_plip_reanalysis(conn, task_id, pin):
    from .conditional_execution import need
    from .db import event
    task = conn.execute('SELECT * FROM tasks WHERE id=%s', (task_id,)).fetchone()
    need(task and str(task_id) == PLIP_REANALYSIS_TASK, 'PLIP_REANALYSIS_EXACT_TASK_REQUIRED')
    queue.lock_run(conn, task['run_id'])
    task = conn.execute('SELECT * FROM tasks WHERE id=%s FOR UPDATE', (task_id,)).fetchone()
    need(not conn.execute("SELECT 1 FROM approvals WHERE kind=%s AND scope->>'task_id'=%s",
        (PLIP_REANALYSIS_KIND, str(task_id))).fetchone(), 'PLIP_REANALYSIS_ONE_REVIEW_ONLY')
    proof = _plip_reanalysis_proof(conn, task, pin, admission=True)
    scope = {'task_id':str(task_id), 'proof':pin, 'local_analysis_only':True, 'new_gpu_jobs':0, 'new_model_calls':0}
    identifier = new_id()
    conn.execute("INSERT INTO approvals(id,run_id,kind,status,scope,decision) VALUES(%s,%s,%s,'APPROVED',%s,%s)",
        (identifier, task['run_id'], PLIP_REANALYSIS_KIND, json_value(scope),
         json_value({'decision':'APPROVE', 'scope_sha256':digest(scope), 'resource_authorization_created':False})))
    conn.execute("UPDATE tasks SET status='QUEUED',error_code=NULL,worker_id=NULL,lease_until=NULL,fence=fence+1 WHERE id=%s",
        (task_id,))
    event(conn, task['run_id'], 'REVIEWED_LOCAL_PLIP_REANALYSIS_QUEUED', {'review_id':identifier, **scope,
        'original_failure_sha256':proof['failed_attempt_sha256'], 'original_execution_id':str(task['execution_id'])})
    queue.unblock_retry_dependents(conn, task['run_id'])
    return identifier


def _plip_preprocess_recovery_proof(conn, task, pin, *, admission=False, allow_previous_maintenance=False):
    """Exact attempt3 permission after a proven pre-PLIP path failure only."""
    from .conditional_execution import need
    from .research_execution import get_root
    from .independent_execution import guard_task
    from .production_execution_revision import maintenance_pin
    need(str(task['id']) == PLIP_REANALYSIS_TASK and task['kind'] == 'plip'
         and task['attempt_count'] in {2, 3}, 'PLIP_PREPROCESS_EXACT_LOCAL_TASK_REQUIRED')
    need(not allow_previous_maintenance or (not admission and task['status'] == 'COMPLETED'),
         'PLIP_PREPROCESS_COMPLETED_READ_REQUIRED')
    run = conn.execute('SELECT * FROM runs WHERE id=%s', (task['run_id'],)).fetchone()
    effective = guard_task(conn, get_root(conn, task['parameters']['research_root_id']), run, task)
    maintenance = [maintenance_pin(effective)]
    if allow_previous_maintenance:
        maintenance += [item['revision'] for item in effective.get('production_local_output_maintenance_chain', [])]
    row = conn.execute('SELECT * FROM artifacts WHERE id=%s AND run_id=%s AND kind=%s',
        (pin['artifact_id'], task['run_id'], PLIP_PREPROCESS_RECOVERY_KIND)).fetchone()
    need(row and row['sha256'] == pin['sha256'], 'PLIP_PREPROCESS_REGISTERED_PROOF_REQUIRED')
    proof = json.loads(verified_bytes(row))
    original = approved_plip_reanalysis(conn, task, allow_previous_maintenance=True)
    review = conn.execute('SELECT * FROM approvals WHERE id=%s', (proof['reanalysis_review_id'],)).fetchone()
    need(original and review and review['kind'] == PLIP_REANALYSIS_KIND and review['status'] == 'APPROVED'
         and str(review['run_id']) == str(task['run_id']) and review['scope'].get('task_id') == str(task['id'])
         and proof['schema_version'] == 'assign.local_plip_preprocess_recovery.v1'
         and proof['task_id'] == str(task['id']) and proof['run_id'] == str(task['run_id'])
         and proof['execution_id'] == str(task['execution_id'])
         and proof['parameters_sha256'] == digest(task['parameters'])
         and proof['maintenance_revision'] in maintenance
         and proof['reanalysis_proof_sha256'] == digest(original)
         and proof['next_local_attempt_ordinal'] == 3 and proof['new_gpu_jobs'] == proof['new_model_calls'] == 0,
         'PLIP_PREPROCESS_EXACT_REVIEWED_SCOPE_REQUIRED')
    attempts = conn.execute('SELECT * FROM task_attempts WHERE task_id=%s ORDER BY ordinal', (task['id'],)).fetchall()
    need(len(attempts) == task['attempt_count'] and [a['ordinal'] for a in attempts[:2]] == [1, 2]
         and proof['failed_attempts_sha256'] == [digest(serializable(a)) for a in attempts[:2]]
         and all(a['ended_at'] and a['status'] == 'NEEDS_REVIEW'
                 and a['execution_id'] == task['execution_id'] for a in attempts[:2])
         and attempts[1]['error_code'] == 'FILENOTFOUNDERROR', 'PLIP_PREPROCESS_FAILED_ATTEMPTS_DRIFT')
    if len(attempts) == 3:
        need(attempts[2]['ordinal'] == 3 and attempts[2]['execution_id'] == task['execution_id']
             and attempts[2]['fence'] > attempts[1]['fence'], 'PLIP_PREPROCESS_ONLY_APPEND_THIRD_ATTEMPT')
    if admission:
        need(task['attempt_count'] == 2 and task['status'] == 'NEEDS_REVIEW'
             and task['error_code'] == 'FILENOTFOUNDERROR' and task['lease_until'] is None
             and task['worker_id'] is None, 'PLIP_PREPROCESS_ENDED_PATH_FAILURE_REQUIRED')
    prior = execution_context(task['run_id'], task['execution_id']).path('integration_runs', str(task['id']))
    folder = prior / ('local_reanalysis_' + digest(original)[:16])
    need(not any(p.is_symlink() for p in (folder, *folder.parents))
         and {p.name for p in folder.iterdir()} == {'REANALYSIS_PROOF.json'}
         and proof['preprocess_files'] == {'REANALYSIS_PROOF.json': sha256(folder / 'REANALYSIS_PROOF.json')}
         and json.loads((folder / 'REANALYSIS_PROOF.json').read_bytes()) == original,
         'PLIP_PREPROCESS_NO_PLIP_STARTED_REQUIRED')
    review_row = conn.execute('SELECT * FROM artifacts WHERE id=%s AND run_id=%s AND kind=%s',
        (proof['independent_review']['artifact_id'], task['run_id'], 'IMPLEMENTATION_INDEPENDENT_REVIEW')).fetchone()
    need(review_row and review_row['sha256'] == proof['independent_review']['sha256'], 'PLIP_PREPROCESS_REVIEW_REQUIRED')
    independent = json.loads(verified_bytes(review_row)); scope = {k:v for k,v in proof.items() if k != 'independent_review'}
    reviewer, author = independent.get('reviewer'), independent.get('implementation_author')
    need(independent.get('scope_sha256') == digest(scope) and independent.get('decision') == 'APPROVE'
         and isinstance(reviewer, str) and reviewer.strip() and isinstance(author, str) and author.strip()
         and reviewer.strip().casefold() != author.strip().casefold()
         and all(independent.get(k) is True for k in ('local_preprocess_only', 'plip_not_started',
             'both_failed_attempts_preserved', 'same_qc_sdf_pdb_mapping', 'no_new_gpu_or_model_call')),
         'PLIP_PREPROCESS_INDEPENDENT_REVIEW_REQUIRED')
    return {'proof': proof, 'reanalysis': original}


def approved_plip_preprocess_recovery(conn, task, *, allow_previous_maintenance=False):
    if str(task['id']) != PLIP_REANALYSIS_TASK or task['kind'] != 'plip':
        return None
    from .conditional_execution import need
    need(not allow_previous_maintenance or task['status'] == 'COMPLETED',
         'PLIP_PREPROCESS_COMPLETED_READ_REQUIRED')
    rows = conn.execute("SELECT * FROM approvals WHERE kind=%s AND scope->>'task_id'=%s AND status='APPROVED'",
        (PLIP_PREPROCESS_RECOVERY_KIND, str(task['id']))).fetchall()
    if not rows:
        return None
    need(len(rows) == 1, 'PLIP_PREPROCESS_SINGLE_REVIEW_REQUIRED')
    review = rows[0]
    need(str(review['run_id']) == str(task['run_id']) and review['decision'].get('decision') == 'APPROVE'
         and review['decision'].get('scope_sha256') == digest(review['scope']), 'PLIP_PREPROCESS_DECISION_DRIFT')
    return _plip_preprocess_recovery_proof(conn, task, review['scope']['proof'],
        allow_previous_maintenance=allow_previous_maintenance)


def plip_preprocess_recovery_pending(conn, task):
    return (str(task['id']) == PLIP_REANALYSIS_TASK and task['kind'] == 'plip' and task['attempt_count'] == 2
            and task['status'] == 'QUEUED' and bool(approved_plip_preprocess_recovery(conn, task)))


def register_plip_preprocess_recovery(conn, task_id, pin):
    from .conditional_execution import need
    from .db import event
    task = conn.execute('SELECT * FROM tasks WHERE id=%s', (task_id,)).fetchone()
    need(task and str(task_id) == PLIP_REANALYSIS_TASK, 'PLIP_PREPROCESS_EXACT_TASK_REQUIRED')
    queue.lock_run(conn, task['run_id'])
    task = conn.execute('SELECT * FROM tasks WHERE id=%s FOR UPDATE', (task_id,)).fetchone()
    need(not conn.execute("SELECT 1 FROM approvals WHERE kind=%s AND scope->>'task_id'=%s",
        (PLIP_PREPROCESS_RECOVERY_KIND, str(task_id))).fetchone(), 'PLIP_PREPROCESS_ONE_REVIEW_ONLY')
    verified = _plip_preprocess_recovery_proof(conn, task, pin, admission=True)
    scope = {'task_id':str(task_id), 'proof':pin, 'local_preprocess_only':True,
        'next_local_attempt_ordinal':3, 'new_gpu_jobs':0, 'new_model_calls':0}
    identifier = new_id()
    conn.execute("INSERT INTO approvals(id,run_id,kind,status,scope,decision) VALUES(%s,%s,%s,'APPROVED',%s,%s)",
        (identifier, task['run_id'], PLIP_PREPROCESS_RECOVERY_KIND, json_value(scope),
         json_value({'decision':'APPROVE', 'scope_sha256':digest(scope), 'resource_authorization_created':False})))
    conn.execute("UPDATE tasks SET status='QUEUED',error_code=NULL,worker_id=NULL,lease_until=NULL,fence=fence+1 WHERE id=%s", (task_id,))
    event(conn, task['run_id'], 'REVIEWED_LOCAL_PLIP_PREPROCESS_RECOVERY_QUEUED', {'review_id':identifier, **scope,
        'failed_attempts_sha256':verified['proof']['failed_attempts_sha256'], 'original_execution_id':str(task['execution_id'])})
    queue.unblock_retry_dependents(conn, task['run_id'])
    return identifier


def plip_reanalysis_context(db, task, folder):
    if str(task['id']) != PLIP_REANALYSIS_TASK or task['kind'] != 'plip' or task['attempt_count'] not in {2, 3}:
        return folder, None
    with db.transaction() as conn:
        queue.fenced(conn, task)
        recovery = approved_plip_preprocess_recovery(conn, task) if task['attempt_count'] == 3 else None
        proof = recovery['reanalysis'] if recovery else approved_plip_reanalysis(conn, task) if task['attempt_count'] == 2 else None
    if proof is None:
        raise CloudDisabled('PLIP_REANALYSIS_REVIEW_REQUIRED')
    target = folder / (('lr3_' + digest(recovery['proof'])[:16]) if recovery else ('local_reanalysis_' + digest(proof)[:16]))
    target.mkdir(parents=True, exist_ok=True)
    _write(target / 'REANALYSIS_PROOF.json', proof)
    if recovery:
        _write(target / 'RECOVERY_PROOF.json', recovery['proof'])
    return target, proof


def _write(path, payload):
    if path.exists():
        if json.loads(path.read_text(encoding='utf8')) != payload:
            raise CloudDisabled('IMMUTABLE_CLOUD_NODE_ARTIFACT_DRIFT')
    else:
        exclusive_json(path, payload)


def _publish(db, task, run, folder, payload, status='COMPLETED', error=None):
    if source_manifest_hash() != run['source_manifest_sha256']:
        from .implementation_compatibility import check_task_source
        check_task_source(db,run,task)
    context = execution_context(task['run_id'], task['execution_id'])
    from .independent_no_submit_recovery import bind_context
    bind_context(db,task,context)
    if task['parameters'].get('independent_execution_id'):
        from .independent_execution import provenance_for_task
        with db.transaction() as conn:
            queue.fenced(conn,task)
            payload={**payload,**provenance_for_task(conn,task)}
    output = folder / 'NODE_RESULT.json'
    _write(output, payload)
    with db.transaction() as conn:
        queue.fenced(conn, task)
        result_artifact = None
        for path in sorted(folder.rglob('*')):
            if path.is_file():
                row = register(conn, task['run_id'], task['execution_id'], path,
                    'SCIENTIFIC_NODE_RESULT' if path == output else 'CLOUD_SCIENTIFIC_PROVENANCE')
                if path == output:
                    result_artifact = row
        # Keep cloud paths short enough for Windows. The job key is globally
        # unique and task association is durable; all registered bytes still
        # belong to this fenced run/execution and must match the ledger manifest.
        manifest = payload.get('collection_manifest')
        if manifest:
            if digest(manifest['files']) != manifest['sha256']:
                raise CloudDisabled('CLOUD_COLLECTION_MANIFEST_DRIFT')
            identity = payload['binding']
            for item in manifest['files']:
                path = guarded(COLLECTION_ROOT / identity['job_id'] / identity['attempt_id'] / item['name'])
                if sha256(path) != item['sha256'] or path.stat().st_size != item['size_bytes']:
                    raise CloudDisabled('CLOUD_COLLECTION_CHANGED_BEFORE_PUBLISH')
                register(conn, task['run_id'], task['execution_id'], path, 'CLOUD_COLLECTED_OUTPUT')
        register(conn, task['run_id'], task['execution_id'], context.root / 'PLATFORM_SOURCE_MANIFEST.json', 'SOURCE_MANIFEST')
        desired = queue.lock_run(conn, task['run_id'])['desired_state']
        # Preserve the registered output of an already dispatched Job during a
        # pause. The queue continues to hold downstream QC, PLIP and new Seeds.
        if status == 'COMPLETED' and desired != 'RUNNING' and not (desired=='PAUSED' and task['kind']=='d2'):
            queue.finish(conn, task, desired, result={'artifact_id': str(result_artifact['id']),
                'scientific_status': 'NOT_PUBLISHED_RUN_CONTROL', 'new_prediction_claim': False})
            return
        if status == 'COMPLETED' and task['kind'] in {'qc', 'plip'}:
            conn.execute('''INSERT INTO evidence(id,run_id,execution_id,molecule_external_id,role,payload,eligibility)
                VALUES(%s,%s,%s,%s,%s,%s,%s)''',
                (new_id(), task['run_id'], task['execution_id'], task['parameters']['molecule_id'],
                 'PREDICTION' if task['kind'] == 'qc' else 'CONTACT', json_value(payload), payload['scientific_status']))
        queue.finish(conn, task, status, error, {**payload, 'artifact_id': str(result_artifact['id'])})


def _wait(db, task, reason, **result):
    from datetime import datetime, timezone
    import math
    payload = {'scientific_status': 'NOT_EVALUATED', 'reason': reason,
               'automatic_retry': False, 'new_prediction_claim': False, **result}
    delay = 30
    if result.get('next_reconcile_at'):
        due = datetime.fromisoformat(result['next_reconcile_at'].replace('Z', '+00:00'))
        if due.tzinfo is None:
            raise CloudDisabled('RECONCILIATION_TIMESTAMP_REQUIRES_TIMEZONE')
        delay = max(1, min(86400, math.ceil((due - datetime.now(timezone.utc)).total_seconds())))
    with db.transaction() as conn:
        if result.get('reconciliation_status') == 'RECONCILIATION_REQUIRED':
            # Retain the original external UNKNOWN and reservation. Only this
            # local observer stops; no cancellation or scientific retry occurs.
            queue.finish(conn, task, 'HOLD', 'RECONCILIATION_REQUIRED', result=payload)
        else:
            queue.wait_external(conn, task, delay_seconds=delay, result=payload)


class _Heartbeat:
    def __init__(self, db, task):
        self.db, self.task = db, task
        self.stop, self.lost = threading.Event(), threading.Event()

    def __enter__(self):
        def beat():
            while not self.stop.wait(self.db.settings.heartbeat_seconds):
                try:
                    if not queue.heartbeat(self.db, self.task):
                        self.lost.set()
                        return
                except Exception:
                    self.lost.set()
                    return
        self.thread = threading.Thread(target=beat, daemon=True)
        self.thread.start()
        return self

    def check(self):
        if self.lost.is_set():
            raise queue.LostLease('CLOUD_LEASE_LOST')
        with self.db.transaction() as conn:
            queue.fenced(conn, self.task)

    def __exit__(self, *args):
        self.stop.set()
        self.thread.join(timeout=2)


def _ledger(db):
    import psycopg
    from .db import bounded_connection
    from ..scientific.remote_job_ledger import RemoteJobLedger
    return RemoteJobLedger(lambda: bounded_connection(db.settings.dsn, connect_timeout=5))


def _record_snapshot(record):
    return {k: record[k] for k in ('job_id', 'attempt_id', 'scientific_key', 'spec', 'mode', 'state', 'receipt')}


def _dependency(db, task, kind):
    with db.transaction() as conn:
        queue.fenced(conn, task)
        rows = conn.execute('''SELECT p.* FROM task_dependencies d JOIN tasks p
            ON p.run_id=d.run_id AND p.node_key=d.depends_on
            WHERE d.run_id=%s AND d.node_key=%s AND p.kind=%s AND p.status='COMPLETED' ''',
            (task['run_id'], task['node_key'], kind)).fetchall()
        if len(rows) != 1:
            raise CloudDisabled('UNIQUE_COMPLETED_CLOUD_DEPENDENCY_REQUIRED')
        parent = rows[0]
        row = conn.execute('SELECT * FROM artifacts WHERE id=%s AND run_id=%s AND execution_id=%s',
            (parent['result'].get('artifact_id'), task['run_id'], parent['execution_id'])).fetchone()
        if not row:
            raise CloudDisabled('REGISTERED_CLOUD_DEPENDENCY_ARTIFACT_REQUIRED')
        result = json.loads(verified_bytes(row))
    if any(parent['parameters'].get(k) != task['parameters'].get(k) for k in ('molecule_id', 'target_accession', 'seed', 'stage')):
        raise CloudDisabled('CLOUD_DEPENDENCY_SCIENTIFIC_IDENTITY_DRIFT')
    return parent, result, artifact_path(row).parent


def _associated_record(adapter, association):
    """Recover the exact durable Job even when another Job has equal inputs."""
    try:
        record = adapter.ledger.get(association['remote_id'])
    except ScientificError as error:
        if error.failure_class == 'EXTERNAL_JOB_UNKNOWN':
            return None
        raise
    if (execution_key(record['spec']) != association['request_hash']
            or execution_identity(record['spec']) != {k: record[k] for k in ('job_id', 'attempt_id', 'scientific_key')}):
        raise CloudDisabled('CLOUD_ASSOCIATION_IDENTITY_INVALID')
    return record


@scoped_validation
def _d2(db, task, run, folder, runtime):
    with db.transaction() as conn:
        queue.fenced(conn, task)
        existing = conn.execute("SELECT * FROM external_jobs WHERE task_id=%s AND provider='CLOUD_BOLTZ'", (task['id'],)).fetchone()
    if not runtime.enabled:
        if existing:
            return _wait(db, task, 'TRUSTED_CLOUD_RUNTIME_REQUIRED_FOR_RECONCILIATION', job_id=existing['remote_id'])
        raise CloudDisabled('TRUSTED_CLOUD_RUNTIME_NOT_CONFIGURED')
    adapter = runtime.adapter(db)
    binding = None
    input_binding_file = folder / 'CLOUD_INPUT_BINDING.json'
    if existing:
        # Reconciliation and cancellation use the original durable identity.
        # Changed local inputs or a resolver outage cannot prevent stopping it.
        record = _associated_record(adapter, existing)
        if record is None:
            return _wait(db, task, 'DURABLE_ASSOCIATION_WITHOUT_LEDGER_REQUIRES_RECONCILIATION', job_id=existing['remote_id'])
        spec = record['spec']
    with _Heartbeat(db, task) as heartbeat:
        if not existing:
            from .science_nodes import identity_result
            binding = runtime.resolve(run, task, identity_result(db, task))
            spec = binding.spec
            verify_input_package(binding)
            ticket=None
            report=None
            specific=adapter._spec(spec) if hasattr(adapter,'_spec') else adapter
            prospective=bool(run['parameters'].get('prospective_scope_sha256') or
                             task['parameters'].get('prospective_scope_sha256'))
            from ..scientific.cloud_ssh import FixedSshBoltzTransport
            if task['parameters'].get('research_root_id'):
                from .launch_readiness import load_ticket, refresh_worker_ticket
                from . import independent_no_submit_recovery as recovery
                if (task['parameters'].get('independent_execution_id')
                        and (task['attempt_count'] == 1 or task['attempt_count'] == 2 and str(task['id']) == recovery.SEED29_TASK)
                        and type(getattr(specific, 'transport', None)) is FixedSshBoltzTransport):
                    ticket = refresh_worker_ticket(db, task, spec, specific.registration)
                else:
                    with db.transaction() as conn:
                        ticket=load_ticket(conn,task,spec,specific.registration)
                        queue.fenced(conn,task)
            elif prospective and type(getattr(specific,'transport',None)) is FixedSshBoltzTransport:
                from .launch_readiness import prospective_worker_observation
                from fastapi import HTTPException
                try:
                    ticket,report=_prospective_preflight(spec,adapter,specific.transport,
                        lambda:prospective_worker_observation(db,run,task,binding,specific.registration))
                except HTTPException as exc:
                    code=exc.detail if isinstance(exc.detail,str) else 'PROSPECTIVE_LAUNCH_AUTHORITY_INVALID'
                    raise CloudDisabled(code) from None
            if report is None:
                report = adapter.preflight(spec,launch=ticket) if ticket is not None else adapter.preflight(spec)
            if report.get('status') != 'PASS':
                return _publish(db, task, run, folder, {'scientific_status': 'HOLD', 'preflight': report,
                    'new_prediction_claim': False, 'automatic_retry': False}, 'HOLD', 'CLOUD_PREFLIGHT_BLOCKED')
            _write(input_binding_file, {'spec_sha256': digest(spec), 'input_package': str(binding.input_package),
                'input_files': list(binding.input_files), 'input_manifest_sha256': binding.input_manifest_sha256,
                'approval_id': binding.approval_id})
            with db.transaction() as conn:
                active = queue.lock_run(conn, task['run_id'])
                if active['desired_state'] != 'RUNNING':
                    queue.finish(conn, task, active['desired_state'])
                    return
                if (ticket is None or prospective) and source_manifest_hash() != run['source_manifest_sha256']:
                    from .implementation_compatibility import require_task_source
                    require_task_source(conn,run,task)
                row = conn.execute('SELECT * FROM approvals WHERE id=%s AND run_id=%s FOR UPDATE',
                    (binding.approval_id, run['id'])).fetchone()
                validate_approval(row, run, task, binding)
                from .research_execution import validate_root_cloud_child
                from fastapi import HTTPException
                if ticket is None or prospective:
                    try:
                        validate_root_cloud_child(conn,row,run,task,binding)
                    except HTTPException as exc:
                        raise CloudDisabled(str(exc.detail)) from None
                register(conn, task['run_id'], task['execution_id'], input_binding_file, 'CLOUD_INPUT_BINDING')
                if ticket is not None and task['parameters'].get('research_root_id'):
                    # load_ticket inside consumption validates this exact job's
                    # source, registered child, root budget and staging bytes.
                    from .launch_readiness import consume_ticket
                    ticket=consume_ticket(conn,db,task,spec,specific.registration,ticket)
                queue.fenced(conn, task)
                if prospective:
                    from .prospective_execution import admit
                    try:
                        admit(conn,run,task,binding,row,report)
                    except HTTPException as exc:
                        raise CloudDisabled(str(exc.detail)) from None
                if run['parameters'].get('portfolio_id') or any(k.startswith('portfolio_') for k in task['parameters']):
                    from .optimization_portfolio import bind_worker_job
                    try:
                        bind_worker_job(conn,run,task,binding,row)
                    except HTTPException as exc:
                        raise CloudDisabled(str(exc.detail)) from None
                if prospective and ticket is not None:
                    from .launch_readiness import require_claim_window
                    require_claim_window(ticket)
                existing = queue.bind_cloud_intent(conn, task, spec)
            # The preceding transaction is committed before a network-capable call.
            heartbeat.check()
            response = adapter.submit(spec,launch=ticket) if ticket is not None else adapter.submit(spec)
            if response.get('state') == 'PREFLIGHT_BLOCKED':
                return _wait(db, task, 'PREFLIGHT_CHANGED_AFTER_DURABLE_INTENT_REVIEW_REQUIRED', job_id=existing['remote_id'])
        else:
            # Existing associations stay reconcile-only except an independently
            # reviewed, exact undelivered intent restored through this Worker.
            record = _associated_record(adapter, existing)
            if record is None:
                return _wait(db, task, 'DURABLE_ASSOCIATION_WITHOUT_LEDGER_REQUIRES_RECONCILIATION', job_id=existing['remote_id'])
            with db.transaction() as conn:
                desired = queue.lock_run(conn, task['run_id'])['desired_state']
            if desired == 'CANCELLED' and record['state'] not in {'COMPLETED', 'FAILED', 'CANCELLED'}:
                if record['state'] in {'SUBMIT_INTENT', 'EXTERNAL_JOB_UNKNOWN'}:
                    adapter.reconcile(record['job_id'])
                    record = adapter.ledger.get(record['job_id'])
                if record['state'] not in {'COMPLETED', 'FAILED', 'CANCELLED'}:
                    adapter.cancel(record['job_id'])
            else:
                from .independent_no_submit_recovery import undelivered_pending, prepare_worker_delivery
                with db.transaction() as conn:
                    continuation_pending = (desired == 'RUNNING' and record['state'] == 'EXTERNAL_JOB_UNKNOWN'
                                            and undelivered_pending(conn, task))
                if continuation_pending:
                    ticket, continuation = prepare_worker_delivery(db, task, folder, adapter, record)
                    heartbeat.check()
                    # Same original Worker, Adapter, durable intent and transport.
                    # Ordinary existing/UNKNOWN records remain reconcile-only.
                    response = adapter.submit(spec, launch=ticket, continuation=continuation)
                    diagnosis = response.get('continuation_diagnostic') if isinstance(response, dict) else None
                    if diagnosis:
                        phase, code = diagnosis.get('phase'), diagnosis.get('error_code')
                        if (phase in {'AUTHORIZE', 'PREFLIGHT', 'LAUNCH_CHECK', 'TRANSPORT_PRE_SEND'}
                                and isinstance(code, str) and 1 <= len(code) <= 128
                                and code.isascii() and code.replace('_', '').isalnum() and code == code.upper()):
                            from .db import json_value
                            with db.transaction() as conn:
                                queue.fenced(conn, task)
                                conn.execute('INSERT INTO assign_cloud_events(job_id,attempt_id,event,detail) VALUES(%s,%s,%s,%s)',
                                    (record['job_id'], record['attempt_id'], 'ORIGINAL_WORKER_DELIVERY_DIAGNOSTIC',
                                     json_value({'phase': phase, 'error_code': code, 'fence': task['fence']})))
                else:
                    adapter.reconcile(record['job_id'])
        heartbeat.check()
        record = _associated_record(adapter, existing)
        if record is None:
            return _wait(db, task, 'CLOUD_LEDGER_OUTCOME_UNKNOWN', job_id=existing['remote_id'])
        if record['state'] not in {'COMPLETED', 'FAILED', 'CANCELLED'}:
            return _wait(db, task, record['state'], job_id=record['job_id'], attempt_id=record['attempt_id'],
                next_reconcile_at=record.get('next_reconcile_at'),
                reconciliation_status=record.get('reconciliation_status'),
                requires_human_reconciliation=record.get('requires_human_reconciliation', False))
        if record['state'] != 'COMPLETED':
            collection_status, collection_error = 'COLLECTION_INCOMPLETE', None
            try:
                adapter.collect(record['job_id'], output_root=guarded(COLLECTION_ROOT))
                record = adapter.ledger.get(record['job_id'])
                collection_status = 'COLLECTED_PARTIAL_TERMINAL_ARTIFACTS'
            except Exception as error:
                collection_error = type(error).__name__
            heartbeat.check()
            return _publish(db, task, run, folder, {'scientific_status': 'NOT_EVALUATED',
                'binding': {k: record[k] for k in ('job_id', 'attempt_id', 'scientific_key')},
                'external_state': record['state'], 'new_prediction_claim': False,
                'collection_status': collection_status, 'collection_error_type': collection_error,
                'collection_manifest': (record.get('receipt') or {}).get('collection_manifest')}, record['state'], 'CLOUD_' + record['state'])
        if binding is None:
            with db.transaction() as conn:
                queue.fenced(conn, task)
                input_artifact = conn.execute('''SELECT * FROM artifacts WHERE run_id=%s AND execution_id=%s
                    AND relative_path=%s AND kind='CLOUD_INPUT_BINDING' ''',
                    (task['run_id'], task['execution_id'], input_binding_file.relative_to(PLATFORM_ROOT).as_posix())).fetchone()
                if not input_artifact:
                    raise CloudDisabled('REGISTERED_CLOUD_INPUT_BINDING_REQUIRED')
                saved = json.loads(verified_bytes(input_artifact))
            binding = ResolvedCloudJob(record['spec'], Path(saved['input_package']), tuple(saved['input_files']), saved['approval_id'])
            if saved['spec_sha256'] != digest(record['spec']) or saved['input_manifest_sha256'] != binding.input_manifest_sha256:
                raise CloudDisabled('PERSISTED_CLOUD_INPUT_BINDING_DRIFT')
        verify_input_package(binding)
        collection = guarded(COLLECTION_ROOT)
        if not (record.get('receipt') or {}).get('collection_manifest'):
            adapter.collect(record['job_id'], output_root=collection)
            record = adapter.ledger.get(record['job_id'])
        heartbeat.check()
        inspect_collection(collection / record['job_id'] / record['attempt_id'], record['receipt']['collection_manifest'],
                           trace_directory=frozen_trace_directory(record['job_id']))
        snapshot = {'record': _record_snapshot(record), 'collection_root': str(collection),
                    'input_package': str(binding.input_package), 'input_files': list(binding.input_files),
                    'input_manifest_sha256': binding.input_manifest_sha256}
        validate_snapshot(snapshot)
        _write(folder / 'CLOUD_SNAPSHOT.json', snapshot)
        return _publish(db, task, run, folder, {'scientific_status': 'COLLECTED_NOT_YET_QUALIFIED',
            'binding': {k: record[k] for k in ('job_id', 'attempt_id', 'scientific_key')},
            'snapshot_sha256': sha256(folder / 'CLOUD_SNAPSHOT.json'), 'external_state': 'COMPLETED',
            'collection_manifest_sha256': record['receipt']['collection_manifest']['sha256'],
            'collection_manifest': record['receipt']['collection_manifest'],
            'new_prediction_claim': False, 'automatic_retry': False, 'historical_fallback': False})


def _qc(db, task, run, folder):
    parent, d2, origin = _dependency(db, task, 'd2')
    source = origin / 'CLOUD_SNAPSHOT.json'
    if sha256(source) != d2['snapshot_sha256']:
        raise CloudDisabled('PARENT_CLOUD_SNAPSHOT_HASH_DRIFT')
    snapshot = json.loads(source.read_text(encoding='utf8'))
    identity = validate_snapshot(snapshot)
    ledger = _ledger(db)
    if _record_snapshot(ledger.get(identity['job_id'])) != snapshot['record']:
        raise CloudDisabled('PARENT_CLOUD_LEDGER_SNAPSHOT_DRIFT')
    request, result_file, checkpoint = folder / 'snapshot.json', folder / 'qc.json', folder / 'qc.checkpoint.json'
    _write(request, snapshot)
    if result_file.exists():
        if not checkpoint.exists():
            raise CloudDisabled('UNCOMMITTED_CLOUD_QC_OUTPUT_REQUIRES_REVIEW')
        verify_checkpoint(request, result_file, checkpoint)
    else:
        command = ['C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe', '-NoProfile', '-NonInteractive',
            '-ExecutionPolicy', 'Bypass', '-File', str(PROJECT / 'scripts/run_rdkit_python.ps1'),
            '-B', '-m', 'skill_agent_phase1_2.scientific.cloud_qc_worker', '--snapshot', str(request),
            '--snapshot-sha256', sha256(request), '--output', str(result_file)]
        invoke(db, task, command, folder / 'qc.log', timeout=900)
        exclusive_json(checkpoint, {'sha256': sha256(result_file), 'input_sha256': sha256(request)})
    result = json.loads(result_file.read_text(encoding='utf8'))
    if (result.get('parent_snapshot_sha256') != sha256(request) or result.get('binding') != identity
            or result.get('collection_manifest_sha256') != snapshot['record']['receipt']['collection_manifest']['sha256']
            or result.get('new_prediction_claim') is not False):
        raise CloudDisabled('CLOUD_QC_PROCESS_BINDING_DRIFT')
    if _record_snapshot(ledger.get(identity['job_id'])) != snapshot['record']:
        raise CloudDisabled('CLOUD_LEDGER_CHANGED_DURING_QC')
    inspect_collection(Path(snapshot['collection_root']) / identity['job_id'] / identity['attempt_id'], snapshot['record']['receipt']['collection_manifest'],
                       trace_directory=frozen_trace_directory(identity['job_id']))
    result.update(source_class='NEW_D2_OUTPUT', new_prediction_claim=True,
                  execution_provenance='POSTGRESQL_RECEIPT_AND_COLLECTED_BYTES', historical_fallback=False)
    status = 'COMPLETED' if result['scientific_status'] == 'ELIGIBLE' else 'HOLD'
    return _publish(db, task, run, folder, result, status, None if status == 'COMPLETED' else 'NEW_D2_QC_NOT_ELIGIBLE')


def _plip(db, task, run, folder):
    from ..scientific.plip_adapter import parse_plip_xml
    parent, qc, origin = _dependency(db, task, 'qc')
    if qc.get('scientific_status') != 'ELIGIBLE' or qc.get('source_class') != 'NEW_D2_OUTPUT' or qc.get('new_prediction_claim') is not True:
        raise CloudDisabled('QUALIFIED_NEW_SELECTED_POSE_REQUIRED')
    mapping, pose = ResidueMappingManifest(**qc['selected_mapping']), dict(qc['pose_binding'])
    request = qc['plip_input']
    reanalysis = None
    recovery = None
    if str(task['id']) == PLIP_REANALYSIS_TASK and task['attempt_count'] in {2, 3}:
        with db.transaction() as conn:
            queue.fenced(conn, task)
            recovery = approved_plip_preprocess_recovery(conn, task) if task['attempt_count'] == 3 else None
            reanalysis = recovery['reanalysis'] if recovery else approved_plip_reanalysis(conn, task) if task['attempt_count'] == 2 else None
        if reanalysis is None:
            raise CloudDisabled('PLIP_REANALYSIS_REVIEW_REQUIRED')
        request = validate_plip_atom_order_correction(reanalysis, qc)
    if request.get('scope') != 'NEW_LOCAL_PLIP_ON_NEW_D2_SELECTED_POSE':
        raise CloudDisabled('NEW_D2_CONTACT_SCOPE_REQUIRED')
    for filename, expected in (('selected_complex.pdb', pose['export_sha256']), ('authority.sdf', request['sdf_sha256'])):
        source, target = origin / filename, folder / filename
        if sha256(source) != expected:
            raise CloudDisabled('QUALIFIED_SELECTED_EXPORT_DRIFT')
        if target.exists():
            if sha256(target) != expected:
                raise CloudDisabled('PLIP_INPUT_COPY_DRIFT')
        else:
            with target.open('xb') as stream:
                stream.write(source.read_bytes())
    pose['export_path'] = str(folder / 'selected_complex.pdb')
    input_file, receipt, checkpoint = folder / 'input.json', folder / 'receipt.json', folder / 'plip.checkpoint.json'
    _write(input_file, request)
    if receipt.exists():
        if not checkpoint.exists():
            raise CloudDisabled('UNCOMMITTED_NEW_POSE_PLIP_REQUIRES_REVIEW')
        verify_checkpoint(input_file, receipt, checkpoint)
    else:
        invoke(db, task, [model_python('PLIP'), '-B',
            str(PROJECT / 'skill_agent_phase1_2/scientific/local_plip_worker.py'), '--input', str(input_file)], folder / 'plip.log')
        exclusive_json(checkpoint, {'sha256': sha256(receipt), 'input_sha256': sha256(input_file)})
    execution = json.loads(receipt.read_text(encoding='utf8'))
    if execution.get('mode') != request['scope'] or execution.get('input_request_sha256') != sha256(input_file):
        raise CloudDisabled('NEW_POSE_PLIP_RECEIPT_BINDING_DRIFT')
    result = parse_plip_xml(folder / 'report.xml', mapping, pose, execution_receipt=execution)
    result.update(source_class='NEW_D2_SELECTED_POSE_CONTACTS', new_prediction_claim=False,
                  parent_qc_artifact_id=parent['result']['artifact_id'], binding=qc['binding'], historical_fallback=False)
    if reanalysis:
        result['local_reanalysis'] = {'scope':'ATOM_ORDER_ADAPTER_CORRECTION', 'proof_sha256':digest(reanalysis),
            'original_failure_sha256':reanalysis['failed_attempt_sha256'], 'new_gpu_jobs':0,
            'original_qc_preserved':True, 'selected_coordinates_unchanged':True}
    if recovery:
        result['local_preprocess_recovery'] = {'proof_sha256':digest(recovery['proof']),
            'failed_attempts_sha256':recovery['proof']['failed_attempts_sha256'], 'local_attempt_ordinal':3,
            'new_gpu_jobs':0, 'new_model_calls':0}
    status = 'COMPLETED' if result['scientific_status'] == 'CONTACT_MAPPING_ELIGIBLE' else 'HOLD'
    return _publish(db, task, run, folder, result, status, None if status == 'COMPLETED' else 'NEW_POSE_PLIP_NOT_ELIGIBLE')


def execute_cloud_node(db, task, run, folder, *, runtime=None):
    """Fixed entry point called by science_nodes for d2/qc/plip only."""
    try:
        if task['kind'] == 'd2':
            return _d2(db, task, run, folder, runtime or get_cloud_runtime())
        if task['kind'] == 'qc':
            return _qc(db, task, run, folder)
        if task['kind'] == 'plip':
            return _plip(db, task, run, folder)
        raise CloudDisabled('UNREGISTERED_CLOUD_SCIENTIFIC_NODE')
    except CloudDisabled as error:
        with db.transaction() as conn:
            external = queue.unresolved_external(conn, task['id'])
        if external:
            return _wait(db, task, str(error))
        return _publish(db, task, run, folder, {'scientific_status': 'HOLD', 'reason': str(error),
            'new_prediction_claim': False, 'automatic_retry': False, 'historical_fallback': False}, 'HOLD', str(error))
    except queue.LostLease:
        raise
    except Exception as error:
        # Even a transport/collection exception cannot erase a possible remote
        # job. Release this lease for reconciliation; never repeat submission.
        with db.transaction() as conn:
            external = queue.unresolved_external(conn, task['id'])
        if external:
            return _wait(db, task, 'CLOUD_OPERATION_UNCONFIRMED', exception_type=type(error).__name__)
        raise
