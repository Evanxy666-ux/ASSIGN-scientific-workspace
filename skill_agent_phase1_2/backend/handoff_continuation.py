"""Verified manual return -> exactly one persistent LOCAL preflight task.

This module has no provider or cloud executor and cannot authorize prediction.
"""
from uuid import UUID
from fastapi import HTTPException

from .db import new_id, json_value, event
from . import queue
from ..scientific.contracts import digest
from ..execution_context import source_manifest_hash

CAPABILITY = 'HANDOFF_LOCAL_PREFLIGHT'


def continuation_checks(conn, row, approval_id, *, root_id=None):
    from . import external_handoffs as h
    approval = conn.execute('SELECT * FROM approvals WHERE id=%s', (approval_id,)).fetchone() if approval_id else None
    result = conn.execute('SELECT * FROM external_handoff_results WHERE handoff_id=%s', (row['id'],)).fetchone()
    query_proof, reasons = h.current_query_proof(conn, row, result)
    panel, structure_proof = None, None
    qualification = row['qualification'] or {}
    if qualification.get('status') != 'QUALIFIED':
        reasons.append('QUALIFIED_TARGETS_REQUIRED')
    else:
        panel = conn.execute('SELECT * FROM target_panels WHERE id=%s AND research_id=%s',
            (qualification['target_panel_id'], row['research_id'])).fetchone()
        if not panel or digest(panel['payload']) != qualification['panel_sha256']:
            reasons.append('TARGET_PANEL_DRIFT')
        elif result:
            if result['binding_sha256'] != qualification['result_binding_sha256']:
                reasons.append('QUALIFIED_RESULT_BINDING_DRIFT')
            structure_proof, errors = h.trusted_target_proof(conn, row, result, panel)
            reasons.extend(errors)
            targets = panel['payload'].get('targets', [])
            qualified = panel['payload'].get('qualification', {})
            if (len(targets) != 1 or qualified.get('status') != 'ELIGIBLE'
                or any(not qualified.get(k) for k in ('construct_sha256', 'mapping_sha256', 'policy_sha256'))):
                reasons.append('TARGET_CONSTRUCT_MAPPING_POLICY_NOT_QUALIFIED')
            if root_id is not None:
                from .protein_target_registry import load_resolution_panel
                resolved = load_resolution_panel(conn, row['id'], panel['id'])['payload']
                selected = resolved.get('selection') or {}
                if (resolved.get('status') != 'SOURCE_TARGET_SELECTED'
                    or selected.get('status') != 'SELECTED_FOR_PREDICTION'
                    or selected.get('selection_before_prediction') is not True
                    or targets != [selected.get('selected', {}).get('target')]):
                    reasons.append('ROOT_QUALIFIED_PREOUTCOME_OFFTARGET_REQUIRED')
    molecule = h.registered_molecule(conn, row['research_id'], row['molecule_id'])
    reasons.extend(h.identity_blockers(conn, molecule))
    if root_id is None and (not approval or approval['kind'] != 'LOCAL_EVALUATION_CONTINUATION' or approval['status'] != 'APPROVED'
        or approval['scope'] != h.continuation_scope(row) or (approval['decision'] or {}).get('decision') != 'APPROVE'):
        reasons.append('EXACT_CONTINUATION_APPROVAL_REQUIRED')
    binding = {**h.continuation_scope(row), 'schema_version': 'HandoffLocalContinuation-1.0',
        'approval_id': str(approval_id), 'result_binding_sha256': result['binding_sha256'] if result else None,
        'query_proof': query_proof, 'target_proof': structure_proof,
        'panel_sha256': digest(panel['payload']) if panel else None,
        'registered_query': {'molecule_id': str(molecule['id']), 'input_sha256': molecule['input_sha256'],
            'identity_sha256': digest(molecule['identity'])},
        'task_kind': CAPABILITY, 'new_prediction_performed': False, 'gpu_tasks_created': 0}
    if root_id is not None:
        authority = root_local_authority(conn, row, molecule, root_id)
        if str(approval_id) != authority['approval_id']:
            reasons.append('ROOT_CONTINUATION_APPROVAL_MISMATCH')
        binding.update(schema_version='HandoffLocalContinuation-2.0', authority=authority)
    return binding, sorted(set(reasons)), molecule


def root_local_authority(conn, row, molecule, root_id):
    """Derive LOCAL authority from the current root, never a new approval/grant."""
    from . import research_execution as r
    from .structure_exports import get_export, export_sdf
    import hashlib
    root = r.get_root(conn, root_id)
    approval, _ = r._approval(conn, root, require_approved=True)
    r._source_guard(conn, root)
    parent = root['contract']['bindings']
    r.need(row['manifest'].get('contract_version') == '2.0', 'ROOT_AUTO_CONTINUATION_REQUIRES_V2')
    r.need(str(row['research_id']) == str(root['research_id'])
        and str(row['molecule_id']) == parent.get('parent_molecule_id')
        and molecule['identity'].get('full_inchikey') == parent.get('parent_full_inchikey')
        and digest(molecule['identity']) == parent.get('parent_identity_sha256')
        and molecule['input_sha256'] == parent.get('parent_input_sha256'), 'ROOT_CONTINUATION_PARENT_BINDING_DRIFT')
    export = get_export(conn, row['manifest'].get('structure_export_id'), row['research_id'], row['molecule_id'])
    sdf = export_sdf(conn, export)
    r.need(export['manifest_sha256'] == row['manifest'].get('structure_export_manifest_sha256')
        and export['manifest'] == row['manifest'].get('structure_manifest')
        and export['manifest']['molecule_identity'] == molecule['identity']
        and hashlib.sha256(sdf).hexdigest() == row['manifest']['files']['query.sdf']['sha256'],
        'ROOT_CONTINUATION_STRUCTURE_EXPORT_DRIFT')
    return {'source': 'DERIVED_FROM_RESEARCH_APPROVAL', 'root_id': str(root['id']),
        'approval_id': str(approval['id']), 'root_contract_sha256': root['contract_sha256'],
        'root_approval_scope_sha256': digest(approval['scope']),
        'effective_from': approval['scope']['effective_from'], 'expires_at': approval['scope']['expires_at'],
        'scope': 'LOCAL_EVALUATION_PREFLIGHT_ONLY', 'human_item_approval_created': False,
        'new_gpu_authorization_created': False, 'external_execution_authorized': False}


def lock_research_roots_for_handoff(conn, handoff_id):
    """Root-before-handoff order makes both event orders race safe."""
    row = conn.execute('SELECT research_id FROM external_handoffs WHERE id=%s', (handoff_id,)).fetchone()
    if row:
        conn.execute('SELECT id FROM research_execution_roots WHERE research_id=%s ORDER BY id FOR UPDATE',
            (row['research_id'],)).fetchall()


def auto_continue_for_handoff(conn, row, *, root_id=None):
    """Caller locks root(s), then handoff. No new approval or external task."""
    from . import external_handoffs as h
    if row['manifest'].get('contract_version') != '2.0' or (row['qualification'] or {}).get('status') != 'QUALIFIED':
        return h.public_handoff(conn, row)
    if conn.execute('SELECT 1 FROM external_handoff_continuations WHERE handoff_id=%s', (row['id'],)).fetchone():
        return h.public_handoff(conn, row)
    roots = conn.execute('SELECT id,approval_id FROM research_execution_roots WHERE research_id=%s'
        + (' AND id=%s' if root_id else '') + ' ORDER BY created_at,id',
        (row['research_id'], root_id) if root_id else (row['research_id'],)).fetchall()
    reasons = []
    for root in roots:
        try:
            binding, blockers, molecule = continuation_checks(conn, row, root['approval_id'], root_id=root['id'])
            if blockers:
                reasons.extend(blockers)
                continue
        except (HTTPException, ValueError, OSError, KeyError, TypeError) as error:
            reasons.append(str(error.detail) if isinstance(error, HTTPException) else 'ROOT_CONTINUATION_PROOF_REVALIDATION_FAILED')
            continue
        return _enqueue_binding(conn, row, root['approval_id'], binding, molecule)
    # The qualified evidence stays qualified; this records an execution HOLD only.
    result = h.public_handoff(conn, row)
    result['auto_local_preflight'] = {'status': 'HOLD', 'hold_reasons': sorted(set(reasons or ['APPROVED_RESEARCH_ROOT_REQUIRED'])),
        'task_created': False, 'gpu_tasks_created': 0, 'external_submit_allowed': False}
    return result


def auto_continue_for_root(conn, root_id):
    """APPROVE event hook; transaction ownership remains with the caller."""
    from . import external_handoffs as h, research_execution as r
    root = r.get_root(conn, root_id, lock=True)
    try:
        r._approval(conn, root, require_approved=True)
        r._source_guard(conn, root)
    except (HTTPException, ValueError, OSError) as error:
        return {'status': 'HOLD', 'items': [], 'hold_reasons': [str(getattr(error, 'detail', error))],
            'gpu_tasks_created': 0, 'external_submit_allowed': False}
    identifiers = conn.execute("SELECT id FROM external_handoffs WHERE research_id=%s "
        "AND manifest->>'contract_version'='2.0' ORDER BY created_at,id", (root['research_id'],)).fetchall()
    items = [auto_continue_for_handoff(conn, h.get_handoff(conn, item['id'], lock=True), root_id=root['id']) for item in identifiers]
    return {'status': 'LOCAL_PREFLIGHT_ASSESSED', 'items': items, 'hold_reasons': [],
        'gpu_tasks_created': 0, 'external_submit_allowed': False}


def enqueue_continuation(conn, row, approval_id):
    """Caller holds handoff row lock; all inserts commit in that same transaction."""
    from . import external_handoffs as h
    try:
        existing = conn.execute('SELECT * FROM external_handoff_continuations WHERE handoff_id=%s', (row['id'],)).fetchone()
        derived = (existing['binding'].get('authority') or {}) if existing else {}
        # Repeating the legacy endpoint must not replace a derived task or ask
        # for a fictional per-item human approval. Recheck its actual root.
        if derived.get('source') == 'DERIVED_FROM_RESEARCH_APPROVAL':
            approval_id = existing['approval_id']
        binding, reasons, molecule = continuation_checks(conn, row, approval_id, root_id=derived.get('root_id'))
    except (ValueError, OSError, HTTPException):
        return h.public_handoff(conn, h.transition(conn, row, 'HOLD', 'CONTINUATION_BLOCKED',
            reasons=['CONTINUATION_PROOF_REVALIDATION_FAILED']))
    if reasons:
        return h.public_handoff(conn, h.transition(conn, row, 'HOLD', 'CONTINUATION_BLOCKED', reasons=reasons))
    return _enqueue_binding(conn, row, approval_id, binding, molecule)


def _enqueue_binding(conn, row, approval_id, binding, molecule):
    from . import external_handoffs as h
    sha = digest(binding)
    existing = conn.execute('SELECT * FROM external_handoff_continuations WHERE handoff_id=%s', (row['id'],)).fetchone()
    if existing:
        if existing['binding_sha256'] != sha or existing['binding'] != binding:
            raise HTTPException(409, 'CONTINUATION_BINDING_CONFLICT')
        return h.public_handoff(conn, row)
    run_id, task_id, execution_id = new_id(), new_id(), new_id()
    conn.execute('''INSERT INTO runs(id,research_id,input_batch_id,target_policy_id,recipe,evidence_scope,status,execution_id,source_manifest_sha256)
        VALUES(%s,%s,%s,'handoff-local-evaluation-preflight-v1','HANDOFF_LOCAL_PREFLIGHT','LOCAL_EVALUATION_PREFLIGHT','QUEUED',%s,%s)''',
        (run_id, row['research_id'], molecule['batch_id'], execution_id, source_manifest_hash()))
    parameters = {'handoff_id': str(row['id']), 'binding_sha256': sha, 'external_submission_authorized': False}
    conn.execute('''INSERT INTO tasks(id,run_id,node_key,kind,status,execution_id,parameters,required_capability)
        VALUES(%s,%s,'handoff.local_preflight','HANDOFF_LOCAL_PREFLIGHT','QUEUED',%s,%s,'HANDOFF_LOCAL_PREFLIGHT')''',
        (task_id, run_id, execution_id, json_value(parameters)))
    conn.execute('''INSERT INTO external_handoff_continuations(handoff_id,run_id,task_id,approval_id,binding_sha256,binding)
        VALUES(%s,%s,%s,%s,%s,%s)''', (row['id'], run_id, task_id, approval_id, sha, json_value(binding)))
    continuation = {**h.continuation_scope(row), 'approval_id': str(approval_id), 'status': 'QUEUED_LOCAL_PREFLIGHT',
        'run_id': run_id, 'task_id': task_id, 'binding_sha256': sha, 'task_created': True,
        'new_prediction_performed': False, 'gpu_tasks_created': 0, 'next_action': 'EXECUTE_LOCAL_PREFLIGHT'}
    if binding.get('authority'):
        continuation['authority'] = binding['authority']
    conn.execute('UPDATE external_handoffs SET continuation=%s WHERE id=%s', (json_value(continuation), row['id']))
    event(conn, run_id, 'HANDOFF_LOCAL_PREFLIGHT_QUEUED', continuation)
    return h.public_handoff(conn, h.transition(conn, row, 'READY', 'LOCAL_CONTINUATION_QUEUED', continuation))


def execute_local_preflight(db, task):
    """Revalidate proofs after dequeue; persist a frozen plan without prediction."""
    from . import external_handoffs as h
    from .evaluation_plans import EvaluationPlanCreate, create_plan
    if not queue.boundary(db, task, 'handoff.local_preflight'):
        return
    with db.transaction() as conn:
        queue.fenced(conn, task)
        record = conn.execute('SELECT * FROM external_handoff_continuations WHERE task_id=%s AND run_id=%s',
            (task['id'], task['run_id'])).fetchone()
        if not record or digest(record['binding']) != record['binding_sha256'] or task['parameters'].get('binding_sha256') != record['binding_sha256']:
            queue.finish(conn, task, 'HOLD', 'CONTINUATION_BINDING_INTEGRITY_FAILURE')
            return
        row = h.get_handoff(conn, record['handoff_id'])
        try:
            authority = record['binding'].get('authority') or {}
            binding, reasons, _ = continuation_checks(conn, row, record['approval_id'], root_id=authority.get('root_id'))
        except (ValueError, OSError, HTTPException):
            queue.finish(conn, task, 'HOLD', 'CONTINUATION_PROOF_REVALIDATION_FAILED')
            return
        if digest(binding) != record['binding_sha256']:
            reasons.append('CONTINUATION_BINDING_DRIFT')
        if row['state'] != 'READY':
            reasons.append('HANDOFF_CONTINUATION_NOT_READY')
        if reasons:
            queue.finish(conn, task, 'HOLD', 'CONTINUATION_PREFLIGHT_HOLD', {'hold_reasons': sorted(set(reasons)),
                'new_prediction_performed': False, 'external_submit_allowed': False})
            return
        plan = create_plan(conn, row['research_id'], EvaluationPlanCreate(kind='B1_SINGLE_SEED',
            molecule_ids=[UUID(str(row['molecule_id']))], target_panel_id=row['qualification']['target_panel_id'],
            handoff_id=UUID(str(row['id']))))
        queue.finish(conn, task, 'COMPLETED', result={'status': 'LOCAL_PREFLIGHT_COMPLETED',
            'evaluation_plan_id': str(plan['id']), 'plan_sha256': plan['plan_sha256'],
            'handoff_id': str(row['id']), 'continuation_binding_sha256': record['binding_sha256'],
            'new_prediction_performed': False, 'gpu_tasks_created': 0, 'external_submit_allowed': False,
            'next_action': 'RESEARCH_ROOT_EXECUTION_COMPILATION_REQUIRED' if authority.get('root_id')
                else 'SEPARATE_EXACT_EXECUTION_APPROVAL_REQUIRED'})
