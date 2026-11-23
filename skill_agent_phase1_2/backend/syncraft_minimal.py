"""Immutable stop-after-first narrowing of an existing batch and approved root.

Preparation creates metadata only. Source drift and unresolved receipts remain
HOLDs; this module neither refreshes an authority hash nor dispatches work.
"""
from copy import deepcopy
from typing import Literal
from uuid import UUID

from fastapi import HTTPException

from . import provider_config as drafts
from .db import json_value, new_id
from ..providers.base import ProviderDisabled, ProviderUnknown
from ..scientific.contracts import digest

FORMAL = 'FORMAL_OPTIMIZATION'
ENGINEERING = 'ENGINEERING_VALIDATION'
SCHEMA = 'assign.syncraft_minimal_loop.v1'


class PrepareMinimal(drafts.DraftModel):
    research_root_id: UUID
    execution_track: Literal['FORMAL_OPTIMIZATION', 'ENGINEERING_VALIDATION'] = FORMAL


def narrow_contract(parent, root, objective, *, execution_track=FORMAL):
    """Pure construction, retaining every original source pin and legacy goal."""
    from .syncraft_batch import B, need
    from .provider_budget import usd
    source = parent['contract']
    authority = root['contract']
    bindings = authority['bindings']
    need(digest(source) == parent['contract_sha256'] and
         digest(authority) == root['contract_sha256'] and
         digest(objective['contract']) == objective['contract_sha256'], 'MINIMAL_PARENT_AUTHORITY_HASH_DRIFT')
    need('minimal_loop' not in source, 'MINIMAL_ALREADY_NARROWED')
    need(execution_track in (FORMAL, ENGINEERING), 'MINIMAL_EXECUTION_TRACK_INVALID')
    need(source['research_id'] == str(root['research_id']) == str(objective['research_id'])
         and source['pool_id'] == str(root['pool_id'])
         and str(root['objective_id']) == str(objective['id'])
         and authority['objective_sha256'] == objective['contract_sha256']
         and source.get('research_root_id', str(root['id'])) == str(root['id'])
         and source.get('research_root_contract_sha256', root['contract_sha256']) == root['contract_sha256'],
         'MINIMAL_ORIGINAL_ROOT_RESEARCH_POOL_REQUIRED')
    expected = {'catalog_artifact_id': 'catalog_artifact_id', 'catalog_sha256': 'catalog_sha256',
                'source_run_id': 'catalog_source_run_id', 'source_execution_id': 'catalog_source_execution_id',
                'source_snapshot_sha256': 'catalog_source_binding_sha256', 'source_binding': 'catalog_source_binding'}
    need(all(source.get(key) == bindings.get(pin) and source.get(key) is not None
             for key, pin in expected.items()), 'MINIMAL_EXACT_ROOT_CATALOG_BINDING_REQUIRED')
    need({'purpose': 'SYNCRAFT_GENERATION', 'config_sha256': source['provider_config_sha256']}
         in authority['registered_provider_configs'], 'MINIMAL_ROOT_PROVIDER_CONFIG_REQUIRED')
    need(B in source['allowed_modes'] and source['goal'] >= 1 and source['max_new_calls'] >= 6
         and usd(source['max_incremental_usd']) >= 5
         and source['concurrency'] == 1 and source['consecutive_no_progress_limit'] == 3
         and authority['limits']['generation_calls'] == 6 and authority['limits']['generation_usd'] == '5',
         'MINIMAL_ORIGINAL_SIX_CALL_SCOPE_REQUIRED')
    need(objective['mode'] == 'PROPERTY' and objective['contract']['primary_endpoint'] == 'MW_REDUCTION',
         'MINIMAL_APPROVED_PROPERTY_OBJECTIVE_REQUIRED')
    narrowed = deepcopy(source)
    narrowed.update(research_root_id=str(root['id']), research_root_contract_sha256=root['contract_sha256'],
        optimization_objective_id=str(objective['id']), optimization_objective_sha256=objective['contract_sha256'],
        optimization_objective_mode=objective['mode'], optimization_primary_endpoint=objective['contract']['primary_endpoint'],
        goal=1, min_acceptable=1, allowed_modes=[B], c_qualification=None,
        max_new_calls=6, b_call_cap=min(source['b_call_cap'], 6), max_incremental_usd='5')
    narrowed['minimal_loop'] = {'schema_version': SCHEMA, 'parent_batch_id': str(parent['id']),
        'parent_contract_sha256': parent['contract_sha256'], 'legacy_goal': source['goal'],
        'accepted_new_identity_target': 1, 'execution_track': execution_track,
        'root_budget_accounting': 'ORIGINAL_ROOT_ALL_CHILDREN_AND_REVISIONS',
        'unknown_policy': 'RESERVED_NO_RESEND', 'consecutive_no_progress_limit': 3,
        'formal_required_evidence': ['ON_TARGET_THREE_SEEDS', 'OFF_TARGET_THREE_SEEDS',
            'SELECTED_POSE_PLIP', 'ADMET', 'PATHWAY_CONTEXT'],
        'engineering_dispatch_enabled': False, 'retroactive_formal_relabel_allowed': False,
        'new_affinity_prediction': False, 'experimental_validation': False}
    return narrowed


def _authority(conn, root_id):
    from .research_execution import get_root
    from .optimization_objectives import get_objective
    root = get_root(conn, root_id)
    objective = get_objective(conn, root['objective_id'], root['research_id'], revalidate=False)
    return root, objective


def prepare_minimal_batch(conn, parent_batch_id, research_root_id, *, execution_track=FORMAL):
    """Inert helper; immutable existing tables suffice, with no schema migration."""
    from .syncraft_batch import get_batch, batch_dto, need
    from .research_execution import _approval
    parent = get_batch(conn, parent_batch_id)
    conn.execute('SELECT id FROM provider_budget_pools WHERE id=%s FOR UPDATE', (parent['pool_id'],))
    parent = get_batch(conn, parent_batch_id, lock=True)
    root, objective = _authority(conn, research_root_id)
    _approval(conn, root, require_approved=True)
    contract = narrow_contract(parent, root, objective, execution_track=execution_track)
    sha = digest(contract)
    old = conn.execute('SELECT * FROM syncraft_batches WHERE research_id=%s AND contract_sha256=%s',
                       (parent['research_id'], sha)).fetchone()
    if old:
        return batch_dto(conn, old)
    # A track is selected once. A second child cannot reset progress, replace
    # engineering provenance, or create a competing six-call allowance.
    need(not conn.execute("""SELECT id FROM syncraft_batches WHERE
        (contract->>'research_root_id'=%s AND contract ? 'minimal_loop') OR
        contract->'minimal_loop'->>'parent_batch_id'=%s""", (str(root['id']), str(parent['id']))).fetchone(),
        'MINIMAL_ROOT_ALREADY_NARROWED')
    need(parent['status'] == 'PREPARED' and not parent['run_id']
         and not conn.execute('SELECT 1 FROM syncraft_batch_attempts WHERE batch_id=%s', (parent['id'],)).fetchone(),
         'MINIMAL_UNUSED_PREPARED_PARENT_REQUIRED')
    need(not conn.execute("""SELECT id FROM syncraft_batches WHERE contract->>'research_root_id'=%s
        AND status IN ('QUEUED','RUNNING')""", (str(root['id']),)).fetchone(), 'MINIMAL_ACTIVE_ROOT_BATCH_REQUIRES_REVIEW')
    row = conn.execute('''INSERT INTO syncraft_batches(id,research_id,source_run_id,pool_id,contract_sha256,contract)
        VALUES(%s,%s,%s,%s,%s,%s) RETURNING *''',
        (new_id(), parent['research_id'], parent['source_run_id'], parent['pool_id'], sha, json_value(contract))).fetchone()
    return batch_dto(conn, row)


def scope_guard(conn, batch):
    """Prevent legacy/sibling restart and verify the entire exact child contract."""
    from .syncraft_batch import get_batch, need
    contract = batch['contract']
    root_id = contract.get('research_root_id')
    if contract.get('conditional_execution'):
        from .conditional_batch import scope_guard as conditional_scope
        conditional_scope(conn, batch)
        return contract['conditional_execution']
    if root_id:
        from .conditional_execution import get_effective_amendment
        need(get_effective_amendment(conn, root_id) is None,
             'CONDITIONAL_APPROVED_SUCCESSOR_REQUIRED_OLD_FORMAL_BATCH_HELD')
    restrictions = conn.execute("""SELECT id FROM syncraft_batches WHERE
        (contract->'minimal_loop'->>'parent_batch_id'=%s OR
         (contract->>'research_root_id'=%s AND contract ? 'minimal_loop') OR
         (%s::text IS NULL AND research_id=%s AND pool_id=%s AND
          contract->>'catalog_artifact_id'=%s AND contract ? 'minimal_loop'))""",
        (str(batch['id']), root_id, root_id, batch['research_id'], batch['pool_id'], contract['catalog_artifact_id'])).fetchall()
    need(all(str(row['id']) == str(batch['id']) for row in restrictions), 'MINIMAL_NARROWED_CHILD_REQUIRED')
    child = contract.get('minimal_loop')
    if child:
        parent = get_batch(conn, child['parent_batch_id'])
        root, objective = _authority(conn, root_id)
        need(contract == narrow_contract(parent, root, objective, execution_track=child.get('execution_track')),
             'MINIMAL_CHILD_CONTRACT_DRIFT')
    return child


def attempt_history(conn, batch, *, exclude_request_id=None):
    """Root-wide ordering survives batch revisions; the ledger is never reset."""
    from .syncraft_batch import attempts
    if not (batch['contract'].get('minimal_loop') or batch['contract'].get('conditional_execution')):
        return attempts(conn, batch['id'])
    rows = conn.execute('''SELECT a.*,q.ordinal AS root_ordinal FROM research_provider_requests q
        JOIN syncraft_batch_attempts a ON a.request_id=q.request_id
        WHERE q.root_id=%s AND q.purpose='SYNCRAFT_GENERATION' ORDER BY q.ordinal''',
        (batch['contract']['research_root_id'],)).fetchall()
    return [row for row in rows if row['request_id'] != exclude_request_id]


def root_request_guard(conn, root, authorization, request):
    """Enforce narrowing at both root binding and ledger reservation boundaries."""
    from .syncraft_batch import B, get_batch, choose_mode, need
    children = conn.execute("""SELECT id FROM syncraft_batches WHERE
        contract->>'research_root_id'=%s AND contract ? 'minimal_loop'""", (str(root['id']),)).fetchall()
    if not children:
        return
    need(len(children) == 1, 'MINIMAL_SINGLE_CHILD_REQUIRED')
    batch = get_batch(conn, children[0]['id'])
    child = scope_guard(conn, batch)
    data = request.get('data') or {}
    need(child['execution_track'] == FORMAL, 'ENGINEERING_VALIDATION_DISPATCH_NOT_CONFIGURED')
    need(data.get('batch_id') == str(batch['id']) and data.get('batch_contract_sha256') == batch['contract_sha256']
         and data.get('mode') == B and type(data.get('ordinal')) is int
         and authorization.approval_id == f"batch:{batch['id']}:{data['ordinal']}",
         'MINIMAL_EXACT_CHILD_REQUEST_REQUIRED')
    mode, stop = choose_mode(batch['contract'], attempt_history(conn, batch, exclude_request_id=request['request_id']))
    need(mode == B and stop is None, stop or 'MINIMAL_B_ONLY_SCOPE_REQUIRED')


def preflight(conn, batch_id):
    """Read-only HOLD report; even a ready report does not submit or approve."""
    from .syncraft_batch import get_batch, verify_contract, root_grant, choose_mode
    from .provider_budget import usd
    batch = get_batch(conn, batch_id)
    reasons = []
    for check in (lambda: scope_guard(conn, batch), lambda: verify_contract(conn, batch),
                  lambda: root_grant(conn, batch)):
        try:
            check()
        except (ProviderDisabled, ProviderUnknown, HTTPException) as exc:
            reasons.append(str(exc.detail) if isinstance(exc, HTTPException) else str(exc))
    contract = batch['contract']
    root_id = contract.get('research_root_id')
    requests = conn.execute("SELECT request_id FROM research_provider_requests WHERE root_id=%s AND purpose='SYNCRAFT_GENERATION'",
                            (root_id,)).fetchall() if root_id else []
    calls = conn.execute('''SELECT c.* FROM research_provider_requests q JOIN provider_budget_calls c USING(request_id)
        WHERE q.root_id=%s AND q.purpose='SYNCRAFT_GENERATION' ''', (root_id,)).fetchall() if root_id else []
    unresolved = conn.execute("SELECT request_id FROM provider_budget_calls WHERE pool_id=%s AND status<>'CONFIRMED'",
                              (batch['pool_id'],)).fetchall()
    if unresolved:
        try:
            if contract.get('conditional_execution'):
                from .conditional_batch import scope_guard as conditional_scope, unresolved_guard
                root, _, effective = conditional_scope(conn, batch)
                unresolved_guard(conn, root, effective)
            else:
                reasons.append('ROOT_UNKNOWN_REQUIRES_RECONCILIATION_NO_RESEND')
        except (ProviderDisabled, ProviderUnknown, HTTPException) as exc:
            reasons.append(str(exc.detail) if isinstance(exc, HTTPException) else str(exc))
    if len(requests) >= 6:
        reasons.append('ROOT_PROVIDER_CALL_LIMIT')
    mode, stop = choose_mode(contract, attempt_history(conn, batch))
    if stop:
        reasons.append(stop)
    reasons = list(dict.fromkeys(reasons))
    return {'schema_version': 'assign.syncraft_minimal_preflight.v1', 'batch_id': str(batch['id']),
        'status': 'HOLD' if reasons else 'READY_FOR_EXPLICIT_START', 'hold_reasons': reasons,
        'root_id': root_id, 'root_call_bindings_used': len(requests), 'root_calls_used': len(calls),
        'root_call_limit': 6, 'root_reserved_usd': str(sum((c['reserved_usd'] for c in calls if c['status'] != 'CONFIRMED'), usd(0))),
        'pool_unresolved_count': len(unresolved), 'execution_track':
            (contract.get('conditional_execution') or contract.get('minimal_loop', {})).get('execution_track'),
        'legacy_goal': contract.get('minimal_loop', {}).get('legacy_goal', contract['goal']),
        'effective_goal': contract['goal'], 'next_mode': mode if not reasons else None,
        'submit_allowed': False, 'new_calls': 0, 'new_gpu_jobs': 0}
