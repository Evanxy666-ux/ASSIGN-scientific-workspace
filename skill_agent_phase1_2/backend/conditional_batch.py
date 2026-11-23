"""Conditional property-engineering lineage on the existing B worker and ledger.

Preparation is metadata only. The approved amendment supplies exact source and
provenance authority; original contracts, reservations and scientific gates stay
immutable. There is no provider transport or separate execution loop here.
"""
from copy import deepcopy

from .db import json_value, new_id
from . import conditional_execution as amendment
from ..scientific.contracts import digest
from ..providers.base import ProviderUnknown

SCHEMA = 'assign.conditional_syncraft_lineage.v1'


def provenance(effective):
    return {'amendment_id': effective['id'], 'contract_sha256': effective['contract_sha256'],
        'execution_track': amendment.TRACK, 'query_provenance': 'CONDITIONAL_PROVENANCE',
        'optimization_type': 'PROPERTY_ORIENTED_OPTIMIZATION', 'formal_optimization_ready': False,
        'retroactive_formal_relabel_allowed': False}


def build_contract(predecessor, root, objective, effective):
    """Exact successor: retain catalogue/config/immutable scientific bindings."""
    from .syncraft_batch import B, need
    source, authority = predecessor['contract'], effective['contract']
    need(str(predecessor['id']) == authority['predecessor_batch_id'] == amendment.PREDECESSOR_BATCH_ID
         and digest(source) == predecessor['contract_sha256'] == authority['predecessor_contract_sha256']
         and str(root['id']) == authority['root_id'] == amendment.ROOT_ID
         and digest(root['contract']) == root['contract_sha256'] == authority['root_contract_sha256']
         and digest(authority) == effective['contract_sha256'], 'CONDITIONAL_EXACT_LINEAGE_REQUIRED')
    need(str(predecessor['research_id']) == str(root['research_id']) == authority['research_id']
         and str(predecessor['pool_id']) == str(root['pool_id']) == authority['pool_id']
         and source.get('research_root_id') == str(root['id'])
         and source.get('research_root_contract_sha256') == root['contract_sha256'],
         'CONDITIONAL_ORIGINAL_ROOT_POOL_REQUIRED')
    need(str(objective['id']) == str(root['objective_id']) == authority['objective_id']
         and digest(objective['contract']) == objective['contract_sha256'] == authority['objective_sha256']
         and objective['mode'] == 'PROPERTY' and objective['contract']['primary_endpoint'] == 'MW_REDUCTION',
         'CONDITIONAL_UNCHANGED_PROPERTY_OBJECTIVE_REQUIRED')
    need(source.get('catalog_artifact_id') == authority['catalog_artifact_id']
         and source.get('catalog_sha256') == authority['catalog_sha256']
         and root['contract']['source_manifest_sha256'] == authority['original_source_manifest_sha256']
         and digest(root['contract']['bindings']) == authority['scientific_bindings_sha256']
         and {'purpose': 'SYNCRAFT_GENERATION', 'config_sha256': source['provider_config_sha256']}
             in root['contract']['registered_provider_configs'], 'CONDITIONAL_ORIGINAL_SOURCE_PINS_REQUIRED')
    need(source.get('allowed_modes') == [B] and source.get('goal') == 1
         and source.get('max_new_calls') == 6 and source.get('max_incremental_usd') == '5'
         and source.get('concurrency') == 1 and source.get('consecutive_no_progress_limit') == 3
         and authority['limits'] == amendment.limits(), 'CONDITIONAL_EXACT_ORIGINAL_B_LIMITS_REQUIRED')
    result = deepcopy(source)
    old_minimal = result.pop('minimal_loop', None)
    need(old_minimal and old_minimal['execution_track'] == 'FORMAL_OPTIMIZATION'
         and 'conditional_execution' not in result, 'CONDITIONAL_UNUSED_FORMAL_PREDECESSOR_REQUIRED')
    result.update(source_manifest_sha256=authority['execution_source_manifest_sha256'],
        conditional_execution=provenance(effective),
        conditional_lineage={'schema_version': SCHEMA, 'predecessor_batch_id': str(predecessor['id']),
            'predecessor_contract_sha256': predecessor['contract_sha256'], 'original_minimal_loop': old_minimal,
            'predecessor_source_manifest_sha256': source['source_manifest_sha256'],
            'root_budget_accounting': 'ORIGINAL_ROOT_ALL_CHILDREN_AND_REVISIONS'})
    return result


def _authority(conn, root_id, amendment_id):
    from .research_execution import get_root, _approval, _immutable_source_guard
    root = get_root(conn, root_id)
    original, _ = _approval(conn, root, require_approved=True)
    objective, _, _ = _immutable_source_guard(conn, root)
    effective = amendment.guard_root(conn, root, amendment_id)
    return root, objective, original, effective


def prepare_conditional_batch(conn, predecessor_batch_id, root_id, amendment_id):
    from .syncraft_batch import get_batch, batch_dto, need
    predecessor = get_batch(conn, predecessor_batch_id)
    conn.execute('SELECT id FROM provider_budget_pools WHERE id=%s FOR UPDATE', (predecessor['pool_id'],))
    predecessor = get_batch(conn, predecessor_batch_id, lock=True)
    root, objective, _, effective = _authority(conn, root_id, amendment_id)
    contract = build_contract(predecessor, root, objective, effective)
    sha = digest(contract)
    old = conn.execute('SELECT * FROM syncraft_batches WHERE research_id=%s AND contract_sha256=%s',
                       (root['research_id'], sha)).fetchone()
    if old:
        scope_guard(conn, old)
        return batch_dto(conn, old)
    need(predecessor['status'] == 'PREPARED' and not predecessor['run_id']
         and not conn.execute('SELECT 1 FROM syncraft_batch_attempts WHERE batch_id=%s', (predecessor['id'],)).fetchone(),
         'CONDITIONAL_UNUSED_PREDECESSOR_REQUIRED')
    need(not conn.execute("""SELECT id FROM syncraft_batches WHERE contract->>'research_root_id'=%s
        AND (contract ? 'conditional_execution' OR status IN ('QUEUED','RUNNING'))""",
        (str(root['id']),)).fetchone(), 'CONDITIONAL_SINGLE_INACTIVE_LINEAGE_REQUIRED')
    row = conn.execute('''INSERT INTO syncraft_batches(id,research_id,source_run_id,pool_id,contract_sha256,contract)
        VALUES(%s,%s,%s,%s,%s,%s) RETURNING *''', (new_id(), predecessor['research_id'], predecessor['source_run_id'],
        predecessor['pool_id'], sha, json_value(contract))).fetchone()
    return batch_dto(conn, row)


def scope_guard(conn, batch):
    from .syncraft_batch import get_batch, need
    contract = batch['contract']
    pins = contract.get('conditional_execution') or {}
    root, objective, original, effective = _authority(conn, contract.get('research_root_id'), pins.get('amendment_id'))
    predecessor = get_batch(conn, effective['contract']['predecessor_batch_id'])
    need(digest(contract) == batch['contract_sha256']
         and digest(contract) == digest(build_contract(predecessor, root, objective, effective)),
         'CONDITIONAL_BATCH_CONTRACT_DRIFT')
    revision = effective.get('execution_source_revision')
    if revision:
        need(revision['contract']['batch_id'] == str(batch['id'])
             and revision['contract']['batch_contract_sha256'] == batch['contract_sha256'],
             'CONDITIONAL_SOURCE_REVISION_EXACT_BATCH_REQUIRED')
    siblings = conn.execute("""SELECT id FROM syncraft_batches WHERE contract->>'research_root_id'=%s
        AND contract ? 'conditional_execution'""", (str(root['id']),)).fetchall()
    need(len(siblings) == 1 and str(siblings[0]['id']) == str(batch['id']), 'CONDITIONAL_SINGLE_BATCH_REQUIRED')
    return root, original, effective


def root_grant(conn, batch, approval_id=None):
    from .syncraft_batch import B, need
    root, original, effective = scope_guard(conn, batch)
    grant = effective['approval']
    need(approval_id is None or str(approval_id) == effective['id'], 'CONDITIONAL_AMENDMENT_APPROVAL_REQUIRED')
    scope = {**original['scope'], 'batch_id': str(batch['id']), 'contract_sha256': batch['contract_sha256'],
        'provider_config_sha256': batch['contract']['provider_config_sha256'], 'pool_id': str(root['pool_id']),
        'allowed_modes': [B], 'max_new_calls': 6, 'max_incremental_usd': '5', 'concurrency': 1,
        'max_tokens_per_call': 20480, 'max_cost_per_call': '5', 'expires_at': effective['contract']['expires_at'],
        'conditional_execution': provenance(effective), 'original_approval_id': str(original['id']),
        'original_approval_scope_sha256': digest(original['scope'])}
    if effective.get('execution_source_revision'):
        scope.update(execution_source_revision=amendment.source_revision_pin(effective),
                     execution_source_manifest_sha256=amendment.execution_source_sha256(effective))
    # This is a derived view of two verified decisions, never a new approval.
    return {**grant, 'scope': scope, 'decision': deepcopy(grant['decision'])}


def source_guard(conn, batch, current_source):
    """Check a reviewed source overlay while retaining the original batch hash."""
    from .syncraft_batch import need
    _, _, effective = scope_guard(conn, batch)
    need(current_source == amendment.execution_source_sha256(effective), 'BATCH_SOURCE_CODE_DRIFT')
    return effective


def conditional_request_guard(conn, root, authorization, request):
    """Return exact conditional authority, or None to retain the formal guard."""
    from .syncraft_batch import B, get_batch, choose_mode, need
    from .syncraft_minimal import attempt_history
    data = request.get('data') or {}
    if not data.get('batch_id'):
        return None
    batch = get_batch(conn, data['batch_id'])
    if not batch['contract'].get('conditional_execution'):
        return None
    bound_root, _, effective = scope_guard(conn, batch)
    need(str(bound_root['id']) == str(root['id']) and data.get('batch_contract_sha256') == batch['contract_sha256']
         and request.get('research_id') == str(root['research_id']) and authorization.research_id == str(root['research_id'])
         and request.get('purpose') == authorization.purpose == 'SYNCRAFT_GENERATION'
         and data.get('mode') == B and type(data.get('ordinal')) is int
         and request.get('request_id') == f"syncraft-batch-{batch['id']}-{data['ordinal']}"
         and authorization.approval_id == f"batch:{batch['id']}:{data['ordinal']}",
         'CONDITIONAL_EXACT_B_REQUEST_REQUIRED')
    mode, stop = choose_mode(batch['contract'], attempt_history(conn, batch, exclude_request_id=request['request_id']))
    need(mode == B and stop is None, stop or 'CONDITIONAL_B_ONLY_REQUIRED')
    return effective


def unresolved_guard(conn, root, effective, *, request=None):
    """Only the exact approved reviewed liability may remain held unchanged."""
    unresolved = conn.execute("SELECT request_id FROM provider_budget_calls WHERE pool_id=%s AND status<>'CONFIRMED'",
                              (root['pool_id'],)).fetchall()
    if not unresolved:
        return None
    pin = effective['contract'].get('reviewed_liability') if effective else None
    if not pin:
        raise ProviderUnknown('ROOT_UNKNOWN_REQUIRES_RECONCILIATION_NO_RESEND')
    from .provider_liability_review import validate_review
    return validate_review(conn, root, pin, request=request)


def task_guard(conn, batch, task):
    from ..execution_context import source_manifest_hash
    from .syncraft_batch import need
    _, _, effective = scope_guard(conn, batch)
    run = conn.execute('SELECT * FROM runs WHERE id=%s', (task['run_id'],)).fetchone()
    need(run and str(batch['run_id']) == str(run['id'])
         and task['parameters'].get('batch_id') == str(batch['id'])
         and task['parameters'].get('contract_sha256') == batch['contract_sha256'],
         'CONDITIONAL_EXACT_BATCH_TASK_REQUIRED')
    amendment.validate_task(effective, run, task, current_source=source_manifest_hash())
