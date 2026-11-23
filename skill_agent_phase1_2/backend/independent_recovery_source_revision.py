"""Exact v3→v4 performance repair and one reviewed pre-submit local recovery.

STAGED PROPOSAL. Prior v1/v2/v3 contracts retain their original semantics.
"""
import hashlib
import json
from pathlib import Path
import xml.etree.ElementTree as ET

from . import independent_source_revision as prior
from . import independent_gc_source_revision as gc
from . import independent_no_submit_recovery as recovery
from .conditional_execution import need, _manifest_index, _source_hash
from .db import json_value, new_id, serializable
from .independent_target_registry import artifact
from ..execution_context import BASE, PLATFORM_ROOT, platform_sources
from .independent_content_validation import digest

KIND = 'INDEPENDENT_EXECUTION_NO_SUBMIT_RECOVERY_SOURCE_REVISION'
SCHEMA = 'assign.independent_execution_source_revision.v4'
REVIEW_SCHEMA = 'assign.independent_source_revision_review.v4'
SCOPE = 'GC17_ONE_PRE_SUBMIT_LOCAL_RECOVERY_AND_PURE_VALIDATION_REPAIR_SAME_NINE_SCIENTIFIC_JOBS'
ROOT = gc.ROOT
AUTHORITY = gc.AUTHORITY
RESEARCH = ''
SOURCE9 = recovery.SOURCE9
V3_PIN = {}
EVIDENCE = {**prior.EVIDENCE, 'no_submission_audit': 'INDEPENDENT_NO_SUBMIT_REMOTE_AUDIT'}
BACKEND_FILES = {'independent_recovery_source_revision.py', 'independent_no_submit_recovery.py',
    'queue.py', 'launch_readiness.py', 'cloud_bootstrap.py', 'science_nodes.py', 'cloud_nodes.py',
    'independent_resource_admission.py', 'independent_source_revision.py', 'independent_gc_source_revision.py',
    'independent_content_validation.py', 'independent_execution.py', 'independent_target_registry.py',
    'research_compiler.py', 'research_execution.py', 'worker.py'}


def approved_rows(conn, authority_id):
    rows = conn.execute("SELECT * FROM approvals WHERE kind=%s AND scope->>'independent_execution_id'=%s AND status='APPROVED'",
        (KIND, authority_id)).fetchall()
    need(len(rows) <= 1, 'RECOVERY_REVISION_SINGLE_V4_ONLY')
    return rows


# Append-only compatibility for the original Worker's known-undelivered intent.
# This is implementation admission, not another scheduler or scientific grant.
WORKER_PATCH_KIND = 'INDEPENDENT_STANDARD_WORKER_IMPLEMENTATION_PATCH'
WORKER_PATCH_SCHEMA = 'assign.standard_worker_implementation_patch.v1'
WORKER_PATCH_BASE = ''
WORKER_PATCH_PARENT = ''
WORKER_PATCH_FILES = {
    'backend/cloud_nodes.py', 'backend/independent_no_submit_recovery.py',
    'backend/independent_recovery_source_revision.py', 'backend/independent_source_revision.py',
    'backend/implementation_compatibility.py', 'scientific/cloud_boltz.py',
    'scientific/launch_observation.py',
}


def worker_patch_rows(conn):
    rows = conn.execute("SELECT * FROM approvals WHERE kind=%s AND scope->>'independent_execution_id'=%s AND status='APPROVED' ORDER BY created_at,id",
                        (WORKER_PATCH_KIND, AUTHORITY)).fetchall()
    need(len(rows) <= 3, 'WORKER_PATCH_BOUNDED_REVIEW_CHAIN_REQUIRED')
    return rows


def validate_worker_patch_material(scope, contents, *, current_manifest=None):
    from datetime import datetime, timezone
    need(scope.get('schema_version') == WORKER_PATCH_SCHEMA and scope.get('root_id') == ROOT
         and scope.get('independent_execution_id') == AUTHORITY
         and scope.get('previous_revision_id') == WORKER_PATCH_PARENT
         and scope.get('old_source_sha256') == WORKER_PATCH_BASE
         and scope.get('task_id') == recovery.TASK and scope.get('job_id') == recovery.JOB
         and scope.get('scientific_attempt_id') == 'attempt_0001'
         and scope.get('same_original_worker_adapter') is True
         and scope.get('new_resource_authorization') is False
         and scope.get('max_existing_intent_deliveries') == 1,
         'WORKER_PATCH_EXACT_EXISTING_EXECUTION_REQUIRED')
    expiry = datetime.fromisoformat(scope['expires_at'].replace('Z', '+00:00'))
    need(expiry.tzinfo is not None and expiry > datetime.now(timezone.utc), 'WORKER_PATCH_REVIEW_EXPIRED')
    kinds = {**prior.EVIDENCE, 'audit': 'GC17_NO_REMOTE_SUBMISSION_AUDIT',
             'user_authorization': 'GC17_STANDARD_WORKER_AUTHORIZATION'}
    need(set(contents) == set(kinds) == set(scope['evidence'])
         and all(hashlib.sha256(raw).hexdigest() == scope['evidence'][k]['sha256'] for k, raw in contents.items()),
         'WORKER_PATCH_REGISTERED_BYTES_REQUIRED')
    old, new, changes = [json.loads(contents[k]) for k in ('old_manifest', 'new_manifest', 'diff')]
    before, after = _manifest_index(old), _manifest_index(new)
    actual = [dict(path=p, before_sha256=before.get(p), after_sha256=after.get(p))
              for p in sorted(before.keys() | after.keys()) if before.get(p) != after.get(p)]
    need(actual and actual == changes and _source_hash(old) == WORKER_PATCH_BASE
         and _source_hash(new) == scope['new_source_sha256']
         and (current_manifest is None or new == current_manifest), 'WORKER_PATCH_EXACT_SOURCE_DIFF_REQUIRED')
    prefix = str(BASE).replace('\\', '/').lower()+'/'
    allowed = {prefix+p for p in WORKER_PATCH_FILES}
    need(all(c['path'].replace('\\', '/').lower() in allowed
             or c['path'].replace('\\', '/').lower().startswith(prefix+'tests/') for c in actual),
         'WORKER_PATCH_SCIENTIFIC_PRODUCER_CHANGE_FORBIDDEN')
    xml = ET.fromstring(contents['tests'])
    need(list(xml.iter('testcase')) and not list(xml.iter('failure')) and not list(xml.iter('error'))
         and any(not list(c.iter('skipped')) for c in xml.iter('testcase')), 'WORKER_PATCH_REAL_PASSING_TESTS_REQUIRED')
    review = json.loads(contents['independent_review'])
    need(review.get('decision') == 'APPROVE' and review.get('new_source_sha256') == scope['new_source_sha256']
         and review.get('old_source_sha256') == WORKER_PATCH_BASE
         and review.get('diff_sha256') == scope['evidence']['diff']['sha256']
         and review.get('test_report_sha256') == scope['evidence']['tests']['sha256']
         and review.get('audit_sha256') == scope['evidence']['audit']['sha256']
         and review.get('reviewer') and review.get('implementation_author')
         and review['reviewer'] != review['implementation_author'], 'WORKER_PATCH_INDEPENDENT_REVIEW_REQUIRED')
    retry = scope.get('prior_undelivered_preparation')
    history = scope.get('prior_undelivered_preparations')
    first = {'event_id':111, 'review_id':'private-binding-unavailable', 'fence':1571}
    second = {'event_id':112, 'review_id':'private-binding-unavailable', 'fence':1579}
    if history is not None:
        need(retry is None and history == [first, second]
             and scope.get('previous_patch', {}).get('id') == second['review_id'],
             'WORKER_PATCH_EXACT_UNSENT_PREPARATION_REQUIRED')
        audit_source = 'private-binding-unavailable'
    else:
        need((retry is None and scope.get('previous_patch') is None) or
             (isinstance(retry, dict) and set(retry) == {'event_id', 'review_id', 'fence'}
              and type(retry['event_id']) is int and retry['event_id'] > 0 and retry['fence'] == 1571
              and retry['review_id'] == first['review_id']
              and scope.get('previous_patch', {}).get('id') == retry['review_id']),
             'WORKER_PATCH_EXACT_UNSENT_PREPARATION_REQUIRED')
        audit_source = 'private-binding-unavailable' if retry else WORKER_PATCH_BASE
    audit = json.loads(contents['audit'])
    need(audit.get('status') == 'NO_REMOTE_EXECUTION_OBSERVED_LOCAL_INTENT_RETAINED'
         and audit.get('source_sha256') == audit_source
         and audit.get('identity', {}).get('job_id') == recovery.JOB
         and audit['identity'].get('attempt_id') == 'attempt_0001'
         and audit.get('source_and_original_local_evidence_unchanged') is True,
         'WORKER_PATCH_EXACT_UNDELIVERED_AUDIT_REQUIRED')
    user = json.loads(contents['user_authorization'])
    need(user.get('task_id') == recovery.TASK and user.get('job_id') == recovery.JOB
         and user.get('restore_original_worker') is True and user.get('new_job_authorized') is False
         and user.get('instruction'), 'WORKER_PATCH_ACTUAL_USER_INSTRUCTION_REQUIRED')


def worker_patch(conn, *, current=False):
    rows = worker_patch_rows(conn)
    if not rows:
        return None
    previous_patch = None
    for index, row in enumerate(rows):
        saved = row['scope']
        expected = ({'id': str(previous_patch['id']), 'scope_sha256': digest(previous_patch['scope'])}
                    if previous_patch else None)
        need(saved.get('previous_patch') == expected, 'WORKER_PATCH_APPEND_ONLY_REVIEW_CHAIN_REQUIRED')
        if previous_patch:
            need((index == 1 and str(previous_patch['id']) == 'private-binding-unavailable'
                  and saved.get('prior_undelivered_preparation') is not None)
                 or (index == 2 and str(previous_patch['id']) == 'private-binding-unavailable'
                     and saved.get('prior_undelivered_preparations') is not None),
                 'WORKER_PATCH_PREPARATION_REPAIR_REVIEW_REQUIRED')
        _validated_worker_patch(conn, row, current=current and index == len(rows)-1)
        previous_patch = row
    return {'id': str(row['id']), 'scope_sha256': digest(saved), 'scope': saved}


def _validated_worker_patch(conn, row, *, current=False):
    saved = row['scope']
    previous = conn.execute('SELECT * FROM approvals WHERE id=%s', (WORKER_PATCH_PARENT,)).fetchone()
    need(previous and previous['status'] == 'APPROVED' and previous['kind'] == KIND
         and previous['run_id'] == row['run_id']
         and previous['scope']['contract_sha256'] == 'private-binding-unavailable',
         'WORKER_PATCH_ORIGINAL_APPROVED_PARENT_REQUIRED')
    kinds = {**prior.EVIDENCE, 'audit': 'GC17_NO_REMOTE_SUBMISSION_AUDIT',
             'user_authorization': 'GC17_STANDARD_WORKER_AUTHORIZATION'}
    contents = {k: artifact(conn, RESEARCH, saved['evidence'][k], kind)[1] for k, kind in kinds.items()}
    validate_worker_patch_material(saved, contents, current_manifest=platform_sources() if current else None)
    need(row['decision'].get('decision') == 'APPROVE'
         and row['decision'].get('approved_scope_sha256') == digest(saved)
         and row['decision'].get('existing_resource_scope_only') is True,
         'WORKER_PATCH_REGISTERED_APPROVAL_REQUIRED')
    return {'id': str(row['id']), 'scope_sha256': digest(saved), 'scope': saved}


def with_worker_patch(conn, effective, *, current=False):
    patch = worker_patch(conn, current=current)
    if patch is None:
        return effective
    need(prior.revision_pin(effective)['id'] == WORKER_PATCH_PARENT
         and effective['source_revision']['contract']['new_source_sha256'] == WORKER_PATCH_BASE,
         'WORKER_PATCH_ORIGINAL_V4_CHAIN_REQUIRED')
    return {**effective, 'worker_implementation_patch': patch}


def require_previous(root, effective):
    need(RESEARCH, 'PRIVATE_HISTORICAL_BINDING_UNAVAILABLE')
    need(str(root['id']) == ROOT and str(root['research_id']) == RESEARCH and effective['id'] == AUTHORITY
        and prior.revision_pin(effective) == V3_PIN and prior.execution_source(effective) == SOURCE9
        and effective['source_revision']['contract']['schema_version'] == gc.SCHEMA,
        'RECOVERY_REVISION_EXACT_APPROVED_V3_REQUIRED')


def build_recovery_revision(conn, root, effective, *, evidence, new_source_sha256, frozen_recovery=None):
    # Public construction/admission always reads the original closures itself.
    return _build_recovery_revision(conn, root, effective, evidence=evidence,
        new_source_sha256=new_source_sha256, frozen_recovery=frozen_recovery)


def _build_recovery_revision(conn, root, effective, *, evidence, new_source_sha256,
        frozen_recovery=None, historical_contract=None):
    require_previous(root, effective)
    need(set(evidence) == set(EVIDENCE), 'RECOVERY_REVISION_EXACT_EVIDENCE_REQUIRED')
    base = prior.build_revision(conn, root, {k: v for k, v in effective.items() if k != 'source_revision'},
        evidence={k: evidence[k] for k in prior.EVIDENCE}, new_source_sha256=new_source_sha256)
    old = effective['source_revision']['contract']
    need(base['tasks'] == old['tasks'] and base['branches'] == old['branches'] and len(base['tasks']) == 39
        and new_source_sha256 not in {SOURCE9, gc.SOURCE74, gc.ORIGINAL_SOURCE}, 'RECOVERY_REVISION_ORIGINAL_39_TASKS_REQUIRED')
    if frozen_recovery is None:
        saved = recovery.capture(conn)
    else:
        task = conn.execute('SELECT * FROM tasks WHERE id=%s', (recovery.TASK,)).fetchone()
        recovery.preserve(conn, task, frozen_recovery); saved = frozen_recovery
    if historical_contract is None:
        completed = {'completed_gb_evidence': gc.completed_gb_evidence(conn, root, effective),
            'completed_gc_local_evidence': gc.completed_gc_local_evidence(conn, root, effective)}
    else:
        need(historical_contract == old and digest(historical_contract) == V3_PIN['contract_sha256'],
            'RECOVERY_PREVIOUS_COMPLETION_DRIFT')
        completed = {k: historical_contract[k] for k in ('completed_gb_evidence', 'completed_gc_local_evidence')}
    return {**base, 'schema_version': SCHEMA, 'scope': SCOPE, 'evidence': evidence,
        'previous_revision': V3_PIN, 'original_source_sha256': gc.ORIGINAL_SOURCE,
        'old_source_sha256': SOURCE9, **completed,
        'remaining_five_gc_slots': [s for s in gc.GC_SLOTS if s != recovery.SLOT],
        'no_submit_recovery': saved, 'launch_state': prior._launch_state(conn, root, effective),
        'fresh_launch_ticket_required_after_revision': True, 'old_ticket_reuse_authorized': False,
        'local_recovery_attempts': 1, 'scientific_retry_authorized': False}


def validate_audit(raw):
    need(hashlib.sha256(raw).hexdigest() == recovery.AUDIT_SHA, 'RECOVERY_EXACT_REAL_REMOTE_AUDIT_REQUIRED')
    body = json.loads(raw)
    need(body['schema_version'] == 'assign.gc17_no_submission_audit.v1'
        and body['status'] == 'NO_EXTERNAL_RESPONSIBILITY_EVIDENCE_OBSERVED'
        and body['source_sha256'] == SOURCE9 and body['task_id'] == recovery.TASK and body['run_id'] == recovery.RUN
        and body['identity']['job_id'] == recovery.JOB and body['identity']['attempt_id'] == 'attempt_0001'
        and all(body[k] is True for k in ('local_responsibility_empty_before_and_after',
            'task_and_failed_attempt_unchanged', 'source_and_original_local_evidence_unchanged'))
        and body['execution_authorized'] is False and body['automatic_retry_authorized'] is False,
        'RECOVERY_REMOTE_AUDIT_SCOPE_DRIFT')
    # Original audited local receipts are evidence, never commands or authority.
    for pin in body['evidence']:
        path = Path(pin['path'])
        need(path.resolve().is_relative_to(PLATFORM_ROOT.resolve()) and path.is_file()
            and not any(p.is_symlink() for p in (path, *path.parents))
            and hashlib.sha256(path.read_bytes()).hexdigest() == pin['sha256'], 'RECOVERY_AUDIT_ORIGINAL_RECEIPT_DRIFT')


def validate_evidence(contract, contents, *, current_manifest=None):
    need(set(contents) == set(EVIDENCE) and all(hashlib.sha256(v).hexdigest() == contract['evidence'][k]['sha256']
        for k, v in contents.items()), 'RECOVERY_REVISION_REGISTERED_EVIDENCE_BYTES_REQUIRED')
    old, new, changes = [json.loads(contents[k]) for k in ('old_manifest', 'new_manifest', 'diff')]
    before, after = _manifest_index(old), _manifest_index(new)
    actual = [dict(path=p, before_sha256=before.get(p), after_sha256=after.get(p))
        for p in sorted(before.keys() | after.keys()) if before.get(p) != after.get(p)]
    need(actual == changes and _source_hash(old) == contract['old_source_sha256'] == SOURCE9
        and _source_hash(new) == contract['new_source_sha256'] and (current_manifest is None or new == current_manifest),
        'RECOVERY_REVISION_EXACT_SOURCE_DIFF_REQUIRED')
    prefix = str(BASE).replace('\\', '/').lower()+'/'
    allowed = {prefix+'backend/'+name for name in BACKEND_FILES}
    need(actual and all(c['path'].replace('\\', '/').lower() in allowed
        or c['path'].replace('\\', '/').lower().startswith(prefix+'tests/') for c in actual),
        'RECOVERY_REVISION_ONLY_NARROW_VALIDATION_AND_RECOVERY_FILES')
    changed = {c['path'].replace('\\', '/').lower() for c in actual}
    need(all(prefix+'backend/'+name in changed for name in ('independent_recovery_source_revision.py',
        'independent_no_submit_recovery.py', 'queue.py', 'launch_readiness.py')), 'RECOVERY_REVISION_REQUIRED_EXACT_PLUMBING')
    xml = ET.fromstring(contents['tests'])
    need(list(xml.iter('testcase')) and not list(xml.iter('failure')) and not list(xml.iter('error'))
        and any(not list(c.iter('skipped')) for c in xml.iter('testcase')), 'RECOVERY_REVISION_PASSING_TESTS_REQUIRED')
    validate_audit(contents['no_submission_audit'])
    expected = {'schema_version': REVIEW_SCHEMA, 'decision': 'APPROVE', 'scope_sha256': prior.scope_sha256(contract),
        **{k: contract[k] for k in ('scope', 'root_id', 'root_contract_sha256', 'independent_execution_id',
            'independent_contract_sha256', 'original_source_sha256', 'old_source_sha256', 'new_source_sha256', 'previous_revision')},
        'diff_sha256': contract['evidence']['diff']['sha256'], 'test_report_sha256': contract['evidence']['tests']['sha256'],
        'no_submission_audit_sha256': recovery.AUDIT_SHA, 'no_submit_recovery_sha256': digest(contract['no_submit_recovery']),
        'launch_state_sha256': digest(contract['launch_state']),
        'completed_gb_evidence_sha256': digest(contract['completed_gb_evidence']),
        'completed_gc_local_evidence_sha256': digest(contract['completed_gc_local_evidence']),
        'original_failed_attempt_and_three_local_files_preserved': True,
        'only_one_additional_local_attempt_same_first_scientific_job': True,
        'local_attempt_counter_and_fence_never_decrease': True,
        'all_39_task_identities_nine_slots_and_budgets_unchanged': True,
        'fresh_270_300_second_lease_and_submit_gates_unchanged': True,
        'dynamic_authority_checks_not_cached': True, 'unknown_or_external_intent_never_retryable': True,
        'no_frozen_producer_or_scientific_input_changed': True, 'formal_promotion_forbidden': True,
        'no_new_resource_authorization': True}
    review = json.loads(contents['independent_review'])
    need(all(review.get(k) == v for k, v in expected.items()) and review.get('reviewer') and review.get('implementation_author')
        and review['reviewer'] != review['implementation_author'], 'RECOVERY_REVISION_INDEPENDENT_REVIEW_REQUIRED')


def admission_boundary(conn, root, effective, contract):
    require_previous(root, effective)
    from .research_execution import _immutable_source_guard
    _immutable_source_guard(conn, root)
    need(recovery.capture(conn) == contract['no_submit_recovery'], 'RECOVERY_ORIGINAL_FAILURE_ADMISSION_DRIFT')
    _, _, d2s = prior.frozen_tasks(conn, root, effective)
    pending = [t for t in d2s if t['parameters']['research_root_slot_id'] in contract['remaining_five_gc_slots']]
    need(len(pending) == 5 and all(t['status'] == 'PAUSED' and t['attempt_count'] == 0 for t in pending),
        'RECOVERY_REVISION_FIVE_OTHER_GC_PAUSED_UNATTEMPTED')
    ids = [t['id'] for t in pending]
    need(not conn.execute('SELECT 1 FROM task_attempts WHERE task_id=ANY(%s::uuid[])', (ids,)).fetchone()
        and not conn.execute('SELECT 1 FROM external_jobs WHERE task_id=ANY(%s::uuid[])', (ids,)).fetchone()
        and not conn.execute('SELECT 1 FROM research_launch_consumptions WHERE task_id=ANY(%s::uuid[])', (ids,)).fetchone()
        and not conn.execute('SELECT 1 FROM research_gpu_children WHERE task_id=ANY(%s::uuid[])', (ids,)).fetchone(),
        'RECOVERY_REVISION_FIVE_OTHER_GC_NO_CHILD_ATTEMPT_OR_INTENT')
    need(gc.completed_gb_evidence(conn, root, effective, qualify=True) == contract['completed_gb_evidence']
        and gc.completed_gc_local_evidence(conn, root, effective) == contract['completed_gc_local_evidence']
        and prior._launch_state(conn, root, effective) == contract['launch_state'], 'RECOVERY_REVISION_ORIGINAL_SCIENCE_OR_LAUNCH_DRIFT')


def scope(row, contract):
    return {**prior._scope(row, contract), 'previous_revision': V3_PIN,
        'no_submit_recovery_sha256': digest(contract['no_submit_recovery']),
        'completed_gb_evidence_sha256': digest(contract['completed_gb_evidence']),
        'completed_gc_local_evidence_sha256': digest(contract['completed_gc_local_evidence']),
        'launch_state_sha256': digest(contract['launch_state'])}


def load_contract(conn, root, effective, pin, *, current=False):
    # Public preparation/decision never accepts a caller-supplied validated set.
    return _load_contract(conn, root, effective, pin, current=current)


def _load_contract(conn, root, effective, pin, *, current=False, historical_contract=None):
    row, raw = artifact(conn, root['research_id'], pin, KIND); contract = json.loads(raw)
    expected = _build_recovery_revision(conn, root, effective, evidence=contract['evidence'],
        new_source_sha256=contract['new_source_sha256'], frozen_recovery=contract['no_submit_recovery'],
        historical_contract=historical_contract)
    frozen = contract['launch_state']; actual = expected['launch_state']
    need(set(frozen) == {'children', 'tickets'} and all(all(p in actual[k] for p in frozen[k]) for k in frozen),
        'RECOVERY_REVISION_PRIOR_LAUNCH_HISTORY_DRIFT')
    expected['launch_state'] = frozen
    need(contract == expected, 'RECOVERY_REVISION_IMMUTABLE_SCOPE_DRIFT')
    contents = {k: artifact(conn, root['research_id'], contract['evidence'][k], kind)[1] for k, kind in EVIDENCE.items()}
    validate_evidence(contract, contents, current_manifest=platform_sources() if current else None)
    return row, contract


def _load_after_verified_v3(conn, root, effective, pin, *, current):
    # Called immediately after gc.resolve_approved in prior.with_revision. That
    # call has just checked the live rows, every original artifact byte, and the
    # missing TRACE_ERROR condition. Carry only its equal immutable completion
    # content through this call; no database, file or authority cache survives.
    require_previous(root, effective)
    previous = effective['source_revision']['contract']
    need(digest(previous) == V3_PIN['contract_sha256'], 'RECOVERY_PREVIOUS_COMPLETION_DRIFT')
    return _load_contract(conn, root, effective, pin, current=current, historical_contract=previous)


def resolve_approved(conn, root, effective, rows, *, require_current):
    if not rows: return effective
    require_previous(root, effective); approval = rows[0]; saved = approval['scope']
    row, contract = _load_after_verified_v3(conn, root, effective,
        {'artifact_id': saved['artifact_id'], 'sha256': saved['artifact_sha256']}, current=require_current)
    need(approval['run_id'] == root['source_run_id'] and saved == scope(row, contract)
        and approval['decision'].get('decision') == 'APPROVE'
        and approval['decision'].get('explicit_source_compatibility_approval') is True
        and approval['decision'].get('explicit_no_submit_recovery_approval') is True
        and approval['decision'].get('prepared_scope_sha256') == digest(saved)
        and approval['decision'].get('approved_contract_sha256') == digest(contract), 'RECOVERY_REVISION_APPROVAL_DRIFT')
    return {**effective, 'source_revision': {'id': str(approval['id']), 'artifact_id': str(row['id']),
        'artifact_sha256': row['sha256'], 'contract_sha256': digest(contract), 'contract': contract}}


def locked_previous(conn, root_id, authority_id):
    from .research_execution import get_root
    from .independent_execution import guard_root
    from .queue import lock_run
    root = get_root(conn, root_id); effective = guard_root(conn, root, authority_id, require_current=False)
    require_previous(root, effective)
    tasks, branches, _ = prior.frozen_tasks(conn, root, effective)
    for branch in branches: lock_run(conn, branch['run_id'])
    conn.execute('SELECT id FROM tasks WHERE id=ANY(%s::uuid[]) ORDER BY id FOR UPDATE', ([t['task_id'] for t in tasks],)).fetchall()
    root = get_root(conn, root_id, lock=True); effective = guard_root(conn, root, authority_id, require_current=False)
    require_previous(root, effective)
    return root, effective


def prepare_recovery_revision(conn, root_id, authority_id, pin):
    root, effective = locked_previous(conn, root_id, authority_id)
    row, contract = load_contract(conn, root, effective, pin, current=True)
    admission_boundary(conn, root, effective, contract); saved = scope(row, contract)
    old = conn.execute("SELECT * FROM approvals WHERE kind=%s AND scope->>'independent_execution_id'=%s", (KIND, authority_id)).fetchall()
    if old:
        need(len(old) == 1 and old[0]['status'] == 'PENDING' and old[0]['scope'] == saved, 'RECOVERY_REVISION_SINGLE_V4_ONLY')
        return serializable(old[0])
    return serializable(conn.execute("INSERT INTO approvals(id,run_id,kind,status,scope,decision) VALUES(%s,%s,%s,'PENDING',%s,%s) RETURNING *",
        (new_id(), root['source_run_id'], KIND, json_value(saved), json_value({'prepared_scope_sha256': digest(saved),
            'explicit_source_compatibility_approval': False, 'explicit_no_submit_recovery_approval': False,
            'resource_authorization_created': False}))).fetchone())


def decide_recovery_revision(conn, root_id, authority_id, revision_id, *, decision, reason):
    need(decision in {'APPROVE', 'REJECT'} and isinstance(reason, str) and 1 <= len(reason.strip()) <= 1000,
        'RECOVERY_REVISION_EXPLICIT_DECISION_REQUIRED')
    root, effective = locked_previous(conn, root_id, authority_id)
    approval = conn.execute('SELECT * FROM approvals WHERE id=%s FOR UPDATE', (revision_id,)).fetchone()
    need(approval and approval['kind'] == KIND and approval['status'] == 'PENDING'
        and approval['scope']['root_id'] == str(root_id) and approval['scope']['independent_execution_id'] == str(authority_id),
        'RECOVERY_REVISION_PENDING_REQUIRED')
    if decision == 'APPROVE':
        row, contract = load_contract(conn, root, effective,
            {'artifact_id': approval['scope']['artifact_id'], 'sha256': approval['scope']['artifact_sha256']}, current=True)
        need(approval['scope'] == scope(row, contract) and approval['decision']['prepared_scope_sha256'] == digest(approval['scope']),
            'RECOVERY_REVISION_PREPARED_SCOPE_DRIFT')
        admission_boundary(conn, root, effective, contract)
    result = {**approval['decision'], 'decision': decision, 'reason': reason,
        'explicit_source_compatibility_approval': decision == 'APPROVE', 'explicit_no_submit_recovery_approval': decision == 'APPROVE',
        'approved_contract_sha256': approval['scope']['contract_sha256'] if decision == 'APPROVE' else None}
    return serializable(conn.execute('UPDATE approvals SET status=%s,decision=%s WHERE id=%s RETURNING *',
        ('APPROVED' if decision == 'APPROVE' else 'REJECTED', json_value(result), approval['id'])).fetchone())
