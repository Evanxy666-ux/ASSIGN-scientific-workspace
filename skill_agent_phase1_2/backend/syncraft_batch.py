"""Bounded SynCraft batches. HTTP prepares; the fenced Worker alone executes.

Contracts are immutable. Each derived scope allows exactly one call. The existing
provider_budget_calls table remains the only expense/reservation ledger.
"""
from datetime import datetime, timezone
import json
import os
import subprocess
from typing import Literal
from uuid import UUID

from fastapi import HTTPException, Request
from pydantic import Field

from . import provider_config as drafts, queue
from .artifacts import verified_bytes
from .db import new_id, json_value, serializable, event
from .provider_budget import usd, pool_summary, bind_scope, SharedBudgetLedger
from .syncraft_runtime import get_syncraft_runtime, capability
from ..execution_context import source_manifest_hash
from ..providers.base import ProviderAuthorization, ProviderDisabled, ProviderUnknown, ProviderResult, sanitize_data
from ..scientific.contracts import digest, is_sha256

B = 'RULE_ENUMERATED_MODEL_SELECTED'
C = 'LLM_PROPOSED_BOUNDED_EDIT'
POLICY = 'syncraft-batch-40calls-5usd-v1'
CATALOG_KIND = 'SYNCRAFT_EDIT_CATALOG'
QUALIFICATION_KIND = 'SYNCRAFT_C_QUALIFICATION'
EMPTY_BUDGET = {'calls_used': 0, 'tokens_reserved': 0, 'cost_reserved': '0'}


def need(condition, reason):
    if not condition:
        raise ProviderDisabled(reason)


class PrepareBatch(drafts.DraftModel):
    catalog_artifact_id: UUID
    provider_config_id: UUID
    scope_policy_id: Literal['syncraft-batch-40calls-5usd-v1'] = POLICY
    allowed_modes: list[Literal['RULE_ENUMERATED_MODEL_SELECTED', 'LLM_PROPOSED_BOUNDED_EDIT']] = Field(default_factory=lambda: [B])
    c_qualification_artifact_id: UUID | None = None
    research_root_id: UUID | None = None


class StartBatch(drafts.DraftModel):
    approval_id: UUID


class Empty(drafts.DraftModel):
    pass


def registered_catalog(conn, artifact_id, research_id=None):
    from ..scientific.parent_edit_catalog import VERSION
    row = conn.execute('''SELECT a.*,r.research_id,r.execution_id AS current_execution_id
        FROM artifacts a JOIN runs r ON r.id=a.run_id WHERE a.id=%s AND a.kind=%s''',
        (artifact_id, CATALOG_KIND)).fetchone()
    need(row and (research_id is None or str(row['research_id']) == str(research_id)), 'REGISTERED_CATALOG_REQUIRED')
    value = json.loads(verified_bytes(row))
    need(value.get('schema_version') in {'assign.syncraft_edit_catalog.v1', VERSION} and value.get('mode') == B
         and isinstance(value.get('entries'), list) and isinstance(value.get('source_binding'), dict), 'CATALOG_SCHEMA_INVALID')
    ids = [entry.get('catalog_entry_id') for entry in value['entries']]
    need(all(isinstance(item, str) and item for item in ids) and len(ids) == len(set(ids)), 'CATALOG_ENTRY_IDENTIFIERS_INVALID')
    from ..scientific.edit_catalog import catalog_hash,entry_hash
    need(value.get('catalog_sha256')==catalog_hash(value)
         and all(e.get('entry_sha256')==entry_hash(e) for e in value['entries']), 'CATALOG_CONTENT_HASH_INVALID')
    return row, value


def catalog_dto(conn, row, value):
    from copy import deepcopy
    value = deepcopy(value)
    views = conn.execute("SELECT * FROM artifacts WHERE run_id=%s AND kind='SYNCRAFT_CATALOG_VIEW'",(row['run_id'],)).fetchall()
    for view in views:
        mapping = json.loads(verified_bytes(view))
        if mapping.get('catalog_artifact_id') == str(row['id']):
            value['parent']['artifacts'].update(mapping['parent'])
            for entry in value['entries']:
                entry['artifacts'].update(mapping['entries'].get(entry['catalog_entry_id'],{}))
            value['downloads'] = mapping['downloads']
    qualification=None
    for qual in conn.execute('SELECT * FROM artifacts WHERE run_id=%s AND execution_id=%s AND kind=%s ORDER BY created_at DESC',
            (row['run_id'],row['execution_id'],QUALIFICATION_KIND)).fetchall():
        metadata=json.loads(verified_bytes(qual))
        if (metadata.get('schema_version')=='assign.syncraft_c_qualification.v1' and metadata.get('passed') is True
                and metadata.get('mode')==C and metadata.get('source_binding')==value['source_binding']
                and metadata.get('source_manifest_sha256')==source_manifest_hash()):
            qualification={'artifact_id':str(qual['id']),'sha256':qual['sha256'],'passed':True,'mode':C,
                'source_manifest_sha256':metadata['source_manifest_sha256'],'source_snapshot_sha256':digest(value['source_binding'])}
            break
    return {**value, 'artifact_id': str(row['id']), 'artifact_sha256': row['sha256'],
        'research_id': str(row['research_id']), 'source_run_id': str(row['run_id']),
        'catalog_run_id': str(row['run_id']), 'parent_source_run_id': value['source_binding'].get('source_run_id'),
        'source_execution_id': str(row['execution_id']), 'url': f"/api/v1/artifacts/{row['id']}/download",
        'source_snapshot_sha256': digest(value['source_binding']),
        'qualification_status': 'OFFLINE_CATALOG_ONLY', 'model_selected_count': 0,
        'registered_derivative_count': 0, 'paid_execution_enabled': False,
        'local_profile': catalog_profile_dto(conn,row,value),'c_qualification':qualification}


def catalog_profile_dto(conn, catalog_row, catalog):
    run=conn.execute("SELECT * FROM runs WHERE research_id=%s AND recipe='LOCAL_PROFILE' AND parameters->>'catalog_artifact_id'=%s ORDER BY created_at DESC LIMIT 1",(catalog_row['research_id'],str(catalog_row['id']))).fetchone()
    if not run:return None
    need(run['parameters'].get('catalog_sha256')==catalog_row['sha256'],'CATALOG_PROFILE_BINDING_DRIFT')
    dto={'run_id':str(run['id']),'status':run['status'],'catalog_artifact_id':str(catalog_row['id']),
        'catalog_sha256':catalog_row['sha256'],'source_snapshot_sha256':digest(catalog['source_binding']),
        'evidence_artifact_id':None,'evidence_sha256':None,'model':'ADMET-AI 2.0.1','provenance':None,'records':[]}
    artifacts=conn.execute("SELECT * FROM artifacts WHERE run_id=%s AND execution_id=%s AND kind='LOCAL_PROPERTY_EVIDENCE'",(run['id'],run['execution_id'])).fetchall()
    packages=[a for a in artifacts if a['relative_path'].replace('\\','/').endswith('/EVIDENCE_PACKAGE.json')]
    if not packages:return dto
    need(len(packages)==1 and run['status']=='COMPLETED','CATALOG_PROFILE_COMPLETE_SINGLE_PACKAGE_REQUIRED')
    artifact=packages[0];package=json.loads(verified_bytes(artifact))
    need(package.get('run_id')==str(run['id']) and package.get('recipe')=='LOCAL_PROFILE'
         and package.get('new_affinity_jobs')==0,'CATALOG_PROFILE_PACKAGE_SCOPE_INVALID')
    identities={_profile_parent_id(catalog):('PARENT',catalog['parent']['identity'])}
    identities.update({e['catalog_entry_id']:(e['catalog_entry_id'],e['identity']) for e in catalog['entries']})
    records=[]
    for row in package['evidence']['records']:
        expected=identities.get(row['display_id'])
        identity=row.get('identity') or {};admet=row.get('admet') or {}
        binding=bool(expected and identity.get('full_inchikey')==expected[1].get('full_inchikey')
            and identity.get('original_smiles')==expected[1].get('canonical_isomeric_smiles')
            and admet.get('full_inchikey')==expected[1].get('full_inchikey')
            and admet.get('canonical_isomeric_smiles')==identity.get('canonical_isomeric_smiles'))
        records.append({**row,'catalog_entry_id':expected[0] if expected else None,
            'catalog_identity_hash':expected[1].get('identity_hash') if expected else None,
            'binding_valid':binding})
    dto.update(evidence_artifact_id=str(artifact['id']),evidence_sha256=artifact['sha256'],
        evidence_url=f"/api/v1/artifacts/{artifact['id']}/download",provenance=package['provenance'],records=records)
    return dto


def prepare_batch(conn, source_run_id, body):
    source = drafts._run(conn, source_run_id)
    row, catalog = registered_catalog(conn, body.catalog_artifact_id, source['research_id'])
    need(row['run_id'] == source['id'] and row['execution_id'] == source['execution_id'], 'CATALOG_SOURCE_EXECUTION_MISMATCH')
    config, _ = drafts._config_from_artifact(conn, source, body.provider_config_id)
    # The draft picks existing metadata only. An old approval supplies a config
    # association, never authority for this batch or any additional call.
    configs = conn.execute('''SELECT DISTINCT s.pool_id,s.config_sha256 FROM provider_budget_scopes s
        JOIN approvals a ON a.id::text=s.approval_id
        WHERE s.research_id=%s AND s.purpose='SYNCRAFT_GENERATION'
        AND a.scope->>'draft_config_sha256'=%s''', (source['research_id'], config['config_sha256'])).fetchall()
    need(len(configs) == 1, 'EXACT_REGISTERED_PROVIDER_CONFIG_AND_POOL_REQUIRED')
    modes = body.allowed_modes
    need(modes in ([B], [B, C]), 'EXPLICIT_ORDERED_BATCH_MODES_REQUIRED')
    if catalog['schema_version'] != 'assign.syncraft_edit_catalog.v1':
        need(modes == [B], 'INDEPENDENT_PARENT_C_MODE_QUALIFICATION_REQUIRED')
    qualification = None
    if C in modes:
        need(body.c_qualification_artifact_id is not None, 'C_INDEPENDENT_OFFLINE_QUALIFICATION_REQUIRED')
        qual = conn.execute('SELECT * FROM artifacts WHERE id=%s AND run_id=%s AND kind=%s',
            (body.c_qualification_artifact_id, source['id'], QUALIFICATION_KIND)).fetchone()
        need(qual and qual['execution_id'] == source['execution_id'], 'C_QUALIFICATION_SOURCE_MISMATCH')
        content = json.loads(verified_bytes(qual))
        need(content.get('schema_version') == 'assign.syncraft_c_qualification.v1'
             and content.get('passed') is True and content.get('mode') == C
             and content.get('source_binding') == catalog['source_binding']
             and content.get('source_manifest_sha256') == source_manifest_hash(), 'C_OFFLINE_QUALIFICATION_NOT_CURRENT')
        qualification = {'artifact_id': str(qual['id']), 'sha256': qual['sha256']}
    parent_molecule_id = None
    if catalog['source_binding'].get('source_run_id'):
        parent_run=conn.execute('SELECT * FROM runs WHERE id=%s AND research_id=%s',
            (catalog['source_binding']['source_run_id'],source['research_id'])).fetchone()
        parents=conn.execute("SELECT id FROM molecules WHERE batch_id=%s AND identity->>'full_inchikey'=%s",
            (parent_run['input_batch_id'],catalog['source_binding'].get('full_inchikey'))).fetchall() if parent_run else []
        need(len(parents)==1,'BATCH_REGISTERED_PARENT_IDENTITY_REQUIRED')
        parent_molecule_id=str(parents[0]['id'])
    contract = {'schema_version': 'assign.syncraft_batch_contract.v1', 'scope_policy_id': POLICY,
        'source_run_id': str(source['id']), 'source_execution_id': str(source['execution_id']),
        'research_id': str(source['research_id']), 'source_manifest_sha256': source_manifest_hash(),
        'parent_registered_molecule_id':parent_molecule_id,
        'source_snapshot_sha256': digest(catalog['source_binding']), 'source_binding': catalog['source_binding'],
        'catalog_artifact_id': str(row['id']), 'catalog_sha256': row['sha256'], 'catalog_id': catalog['catalog_id'],
        'provider_config_id': str(body.provider_config_id), 'draft_config_sha256': config['config_sha256'],
        'provider_config_sha256': configs[0]['config_sha256'], 'pool_id': str(configs[0]['pool_id']),
        'allowed_modes': modes, 'c_qualification': qualification, 'goal': 3, 'min_acceptable': 1,
        'max_new_calls': 40, 'max_incremental_usd': '5', 'concurrency': 1,
        'catalog_count': len(catalog['entries']), 'b_call_cap': min(3, len(catalog['entries'])) + 3 if catalog['entries'] else 0,
        'consecutive_no_progress_limit': 3, 'local_profile': True, 'cloud_authorized': False}
    if body.research_root_id:
        from .research_execution import bind_formal_batch_contract
        contract=bind_formal_batch_contract(conn,body.research_root_id,contract)
    existing = conn.execute('SELECT * FROM syncraft_batches WHERE research_id=%s AND contract_sha256=%s',
        (source['research_id'], digest(contract))).fetchone()
    if existing:
        return batch_dto(conn, existing)
    batch = conn.execute('''INSERT INTO syncraft_batches(id,research_id,source_run_id,pool_id,contract_sha256,contract)
        VALUES(%s,%s,%s,%s,%s,%s) RETURNING *''', (new_id(), source['research_id'], source['id'],
        configs[0]['pool_id'], digest(contract), json_value(contract))).fetchone()
    return batch_dto(conn, batch)


def get_batch(conn, batch_id, *, lock=False):
    row = conn.execute('SELECT * FROM syncraft_batches WHERE id=%s' + (' FOR UPDATE' if lock else ''), (batch_id,)).fetchone()
    if not row:
        raise HTTPException(404, 'SYNCRAFT_BATCH_NOT_FOUND')
    need(digest(row['contract']) == row['contract_sha256'], 'BATCH_CONTRACT_HASH_DRIFT')
    return row


def attempts(conn, batch_id):
    return conn.execute('SELECT * FROM syncraft_batch_attempts WHERE batch_id=%s ORDER BY ordinal', (batch_id,)).fetchall()


def progress(conn, batch):
    rows = attempts(conn, batch['id'])
    calls = conn.execute('SELECT * FROM provider_budget_calls WHERE batch_id=%s ORDER BY batch_ordinal', (batch['id'],)).fetchall()
    accepted = [r for r in rows if (r['outcome'] or {}).get('accepted') is True]
    accepted_requests = {r['request_id'] for r in accepted}
    selected_call = next((r for r in calls if r['status'] == 'CONFIRMED'
                          and r.get('request_id') in accepted_requests), None)
    streak = 0
    for row in reversed(rows):
        if row['status'] != 'PROCESSED' or (row['outcome'] or {}).get('accepted'):
            break
        streak += 1
    return {'calls_used': len(calls), 'confirmed_spend_usd': str(sum((r['actual_usd'] for r in calls if r['status'] == 'CONFIRMED'), usd(0))),
        'reserved_usd': str(sum((r['reserved_usd'] for r in calls if r['status'] != 'CONFIRMED'), usd(0))),
        'accepted_count': len(accepted), 'mode': rows[-1]['mode'] if rows else B,
        'consecutive_no_progress': streak, 'unknown_count': sum(r['status'] != 'CONFIRMED' for r in calls),
        'stop_reason': batch['stop_reason'], 'minimum_met': len(accepted) >= batch['contract']['min_acceptable'],
        'goal_met': len(accepted) >= batch['contract']['goal'], 'effective_goal': batch['contract']['goal'],
        'model_selected_at': selected_call.get('settled_at') if selected_call else None,
        'selection_time_basis': 'CONFIRMED_RESPONSE_LEDGER_TIME' if selected_call else 'NOT_RECORDED',
        'registration_processed_at': accepted[0].get('processed_at') if accepted else None}


def batch_dto(conn, batch):
    rows = attempts(conn, batch['id'])
    outcomes=[]
    for row in rows:
        outcome=dict(row['outcome']) if row['outcome'] else None
        if outcome and outcome.get('local_profile_run_id'):
            child=conn.execute('SELECT status FROM runs WHERE id=%s AND research_id=%s AND recipe=%s',
                (outcome['local_profile_run_id'],batch['research_id'],'LOCAL_PROFILE')).fetchone()
            outcome['stages']={**outcome['stages'],'D_REAL_ADMET':child['status'] if child else 'MISSING_REGISTERED_RUN'}
        outcomes.append(outcome)
    processed=[r for r in outcomes if r is not None]
    chemical=sum(r.get('chemical_pass') is True for r in processed)
    novel=sum(r.get('accepted') is True for r in processed)
    def rate(n,d,label):return {'numerator':n,'denominator':d,'denominator_label':label,'value':n/d if d else None}
    metrics={'chemical_pass_rate':rate(chemical,len(processed),'PROCESSED_CONFIRMED_RESPONSES'),
        'novel_registration_rate':rate(novel,chemical,'CHEMICALLY_QUALIFIED_RESPONSES'),
        'goal_reference_rate':rate(sum(r.get('goal_pass') is True for r in processed),chemical,'CHEMICALLY_QUALIFIED_RESPONSES'),
        'local_admet_completion_rate':rate(sum(r.get('stages',{}).get('D_REAL_ADMET')=='COMPLETED' for r in processed),novel,'NEW_REGISTERED_DERIVATIVES')}
    result = {k: batch[k] for k in ('id','research_id','source_run_id','run_id','approval_id','status','contract','contract_sha256','created_at','updated_at')}
    result.update(progress=progress(conn, batch), attempts=[{
        'attempt_id': f"{r['batch_id']}:{r['ordinal']}", 'ordinal': r['ordinal'], 'request_id': r['request_id'],
        'request_sha256': r['request_sha256'], 'mode': r['mode'], 'status': r['status'],
        'outcome': outcome, 'created_at': r['created_at'], 'processed_at': r['processed_at'],
        'source_snapshot_sha256': batch['contract']['source_snapshot_sha256']}
        for r,outcome in zip(rows,outcomes)], metrics=metrics, capabilities={'paid_execution_enabled': False, 'requires_explicit_batch_approval': True,
            'local_profile': True, 'cloud': False, 'local_reconciliation_only': True})
    return serializable(result)


def verify_contract(conn, batch):
    contract = batch['contract']
    if contract.get('conditional_execution'):
        from .conditional_batch import source_guard
        source_guard(conn, batch, source_manifest_hash())
    else:
        need(contract['source_manifest_sha256'] == source_manifest_hash(), 'BATCH_SOURCE_CODE_DRIFT')
    source = conn.execute('SELECT * FROM runs WHERE id=%s', (batch['source_run_id'],)).fetchone()
    need(source and str(source['execution_id']) == contract['source_execution_id']
         and source['research_id'] == batch['research_id'], 'BATCH_SOURCE_EXECUTION_DRIFT')
    row, catalog = registered_catalog(conn, contract['catalog_artifact_id'], batch['research_id'])
    need(row['sha256'] == contract['catalog_sha256'] and row['run_id'] == source['id']
         and digest(catalog['source_binding']) == contract['source_snapshot_sha256'], 'BATCH_CATALOG_DRIFT')
    config, _ = drafts._config_from_artifact(conn, source, UUID(contract['provider_config_id']))
    need(config['config_sha256'] == contract['draft_config_sha256'], 'BATCH_PROVIDER_DRAFT_DRIFT')
    if contract['c_qualification']:
        qual = conn.execute('SELECT * FROM artifacts WHERE id=%s', (contract['c_qualification']['artifact_id'],)).fetchone()
        need(qual and qual['sha256'] == contract['c_qualification']['sha256'], 'C_QUALIFICATION_DRIFT')
        verified_bytes(qual)
    return catalog


def root_grant(conn, batch, approval_id=None):
    if batch['contract'].get('conditional_execution'):
        from .conditional_batch import root_grant as conditional_grant
        return conditional_grant(conn, batch, approval_id)
    from .syncraft_minimal import scope_guard, ENGINEERING
    narrowing = scope_guard(conn, batch)
    need(not narrowing or narrowing['execution_track'] != ENGINEERING,
         'ENGINEERING_VALIDATION_DISPATCH_NOT_CONFIGURED')
    if batch['contract'].get('research_root_id'):
        from .research_execution import formal_batch_grant
        return formal_batch_grant(conn,batch,approval_id)
    identifier = approval_id or batch['approval_id']
    row = conn.execute('SELECT * FROM approvals WHERE id=%s AND run_id=%s', (identifier, batch['source_run_id'])).fetchone() if identifier else None
    scope = row['scope'] if row else {}
    decision = (row['decision'] or {}) if row else {}
    try:
        expiry = datetime.fromisoformat(scope['expires_at'].replace('Z', '+00:00'))
        fresh = expiry.tzinfo is not None and expiry > datetime.now(timezone.utc)
    except (KeyError, ValueError, TypeError):
        fresh = False
    expected = {'batch_id': str(batch['id']), 'contract_sha256': batch['contract_sha256'],
        'provider_config_sha256': batch['contract']['provider_config_sha256'], 'pool_id': str(batch['pool_id']),
        'allowed_modes': batch['contract']['allowed_modes'], 'max_new_calls': 40, 'max_incremental_usd': '5', 'concurrency': 1}
    need(row and row['kind'] == 'SYNCRAFT_BATCH' and row['status'] == 'APPROVED'
         and decision.get('decision') == 'APPROVE' and decision.get('explicit_batch_grant') is True
         and is_sha256(decision.get('authority_sha256')) and fresh
         and all(scope.get(k) == value for k, value in expected.items())
         and type(scope.get('concurrency')) is int and type(scope.get('max_new_calls')) is int
         and type(scope.get('max_tokens_per_call')) is int and 1 <= scope['max_tokens_per_call'] <= 1_000_000
         and 0 < usd(scope.get('max_cost_per_call', 0)) <= 5,
         'EXISTING_EXPLICIT_EXACT_BATCH_GRANT_REQUIRED')
    return row


def start_batch(conn, db, batch_id, approval_id, *, runtime=None):
    runtime = runtime or get_syncraft_runtime()
    batch = get_batch(conn, batch_id)
    conn.execute('SELECT id FROM provider_budget_pools WHERE id=%s FOR UPDATE', (batch['pool_id'],))
    batch = get_batch(conn, batch_id, lock=True)
    verify_contract(conn, batch)
    grant = root_grant(conn, batch, approval_id)
    if batch['run_id']:
        need(batch['approval_id'] == grant['id'], 'BATCH_CANNOT_SWITCH_ROOT_APPROVAL')
        return batch_dto(conn, batch)
    need(batch['status'] == 'PREPARED', 'BATCH_NOT_PREPARED')
    provider = runtime.provider(batch['contract']['provider_config_sha256'])
    need(provider.config.purpose == 'SYNCRAFT_GENERATION' and getattr(provider,'shared_budget_enforced',False), 'BATCH_PROVIDER_SHARED_LEDGER_REQUIRED')
    pool = conn.execute('SELECT * FROM provider_budget_pools WHERE id=%s FOR UPDATE', (batch['pool_id'],)).fetchone()
    need(pool and pool['status'] == 'READY' and usd(pool_summary(conn, pool)['available_usd']) > 0, 'SHARED_BUDGET_NOT_READY')
    from .syncraft_queue import fresh_worker
    need(fresh_worker(conn, provider.config.sha256, db.settings.lease_seconds), 'MATCHING_FRESH_SYNCRAFT_WORKER_REQUIRED')
    run_id, execution_id = new_id(), new_id()
    params = {'batch_id': str(batch['id']), 'contract_sha256': batch['contract_sha256'], 'new_affinity_prediction': False}
    if batch['contract'].get('conditional_execution'):
        from .conditional_batch import scope_guard as conditional_scope
        from .conditional_execution import task_pins
        _, _, effective = conditional_scope(conn, batch)
        params.update(task_pins(effective))
    conn.execute('''INSERT INTO runs(id,research_id,target_policy_id,recipe,evidence_scope,status,execution_id,source_manifest_sha256,parameters)
        VALUES(%s,%s,%s,'SYNCRAFT_BATCH','GENERATION_PROPOSAL','QUEUED',%s,%s,%s)''',
        (run_id,batch['research_id'],POLICY,execution_id,source_manifest_hash(),json_value(params)))
    conn.execute('''INSERT INTO tasks(id,run_id,kind,status,execution_id,required_capability,parameters)
        VALUES(%s,%s,'SYNCRAFT_BATCH','QUEUED',%s,%s,%s)''',
        (new_id(),run_id,execution_id,capability(provider.config.sha256),json_value(params)))
    conn.execute("UPDATE syncraft_batches SET approval_id=%s,run_id=%s,status='QUEUED',updated_at=now() WHERE id=%s", (grant['id'],run_id,batch['id']))
    event(conn,run_id,'SYNCRAFT_BATCH_STARTED', {'batch_id':str(batch['id']), 'contract_sha256':batch['contract_sha256']})
    return batch_dto(conn,get_batch(conn,batch['id']))


def choose_mode(contract, rows):
    """Pure scheduling policy; UNKNOWN and unfinished work always precede next-call policy."""
    if any(row['status'] != 'PROCESSED' for row in rows):
        return None, 'RECONCILE_PERSISTED_ATTEMPT_ONLY'
    accepted = [r for r in rows if (r['outcome'] or {}).get('accepted')]
    if len(accepted) >= contract['goal']:
        return None, 'GOAL_REACHED'
    if len(rows) >= contract['max_new_calls']:
        return None, 'BATCH_CALL_LIMIT'
    streak = 0
    for row in reversed(rows):
        if row['outcome'].get('accepted'):
            break
        streak += 1
    if streak >= contract['consecutive_no_progress_limit']:
        return None, 'CONSECUTIVE_NO_PROGRESS_LIMIT'
    attempted_entries = {r['outcome'].get('catalog_entry_id') for r in rows if r['mode'] == B and r['outcome'].get('catalog_entry_id')}
    b_count = sum(r['mode'] == B for r in rows)
    exhausted = len(attempted_entries) >= contract['catalog_count']
    if not exhausted and b_count < contract['b_call_cap']:
        return B, None
    if not exhausted:
        return None, 'B_CALL_CAP_BEFORE_CATALOG_EXHAUSTION'
    if C in contract['allowed_modes'] and contract['c_qualification']:
        return C, None
    return None, 'CATALOG_EXHAUSTED_NO_AUTHORIZED_QUALIFIED_C'


def make_request(batch, catalog, rows, mode, *, history=None):
    from .syncraft_batch_contract import binding
    history = rows if history is None else history
    used = {r['outcome'].get('catalog_entry_id') for r in history if r['outcome']}
    feedback = [{'ordinal': r['ordinal'], 'status': r['outcome'].get('status'),
        'reason': r['outcome'].get('reason'), 'catalog_entry_id': r['outcome'].get('catalog_entry_id'),
        'identity_hash': r['outcome'].get('identity_hash')} for r in history[-3:]]
    data = {'batch_id':str(batch['id']), 'batch_contract_sha256':batch['contract_sha256'], 'ordinal':len(rows)+1,
        'mode':mode, 'batch_contract_binding':binding(mode), 'source_binding':catalog['source_binding'], 'previous_outcome_sha256':digest(rows[-1]['outcome']) if rows else None,
        'feedback':feedback, 'objective':'LOWER_MW_PRESERVE_ALL_SOURCE_STEREO', 'max_proposals':1}
    if batch['contract'].get('research_root_id'):
        need(batch['contract'].get('optimization_objective_mode')=='PROPERTY'
             and batch['contract'].get('optimization_primary_endpoint')=='MW_REDUCTION',
             'HOLD_UNSUPPORTED_TARGETED_OBJECTIVE')
        # Full assessment hashes/selectors stay in the local attempt binding.
        # No target identities, contacts, coordinates or pathway details leave.
        data['objective']={'mode':'PROPERTY','primary_endpoint':'MW_REDUCTION',
            'instruction':'LOWER_MW_PRESERVE_ALL_SOURCE_STEREO',
            'qualification': ('CONDITIONAL_PROVENANCE_PROPERTY_ENGINEERING_NOT_FORMAL_EVIDENCE'
                if batch['contract'].get('conditional_execution') else
                'SERVER_VERIFIED_FORMAL_EVIDENCE_REQUIRED_BEFORE_TRANSPORT')}
    if mode == B:
        if catalog.get('_portfolio_request_objective') and catalog.get('schema_version') != 'assign.syncraft_edit_catalog.v1':
            data['objective'] = catalog['_portfolio_request_objective']
        data['catalog_choices'] = [{k:e[k] for k in ('catalog_entry_id','entry_sha256','rule_id','typed_operations','descriptors') if k in e}
            for e in catalog['entries'] if e['catalog_entry_id'] not in used]
        data['response_contract'] = {'catalog_entry_id':'one offered ID', 'entry_sha256':'exact offered hash', 'brief_rationale':'at most 600 characters'}
    else:
        from ..scientific.controlled_editing import controlled_schema
        from ..scientific.edit_catalog import DEFAULT_INPUT,INPUT_SHA256
        from ..scientific.contracts import file_hash
        need(file_hash(DEFAULT_INPUT)==INPUT_SHA256,'C_PINNED_PARENT_INPUT_DRIFT')
        parent_input=json.loads(DEFAULT_INPUT.read_text(encoding='utf8'))
        need(digest(parent_input['mapped_smiles'])==catalog['source_binding']['mapped_smiles_sha256'], 'C_PARENT_MAPPED_SMILES_DRIFT')
        data['mapped_smiles']=parent_input['mapped_smiles']
        data['source_binding_sha256']=digest(catalog['source_binding'])
        data['bounded_edit_contract'] = controlled_schema()
    request = {'request_id':f"syncraft-batch-{batch['id']}-{len(rows)+1}", 'research_id':str(batch['research_id']),
        'purpose':'SYNCRAFT_GENERATION','data_ids':[str(batch['source_run_id']),batch['contract']['catalog_artifact_id']], 'data':sanitize_data(data)}
    return request


def plan_attempt(conn, batch, task, provider):
    from .syncraft_minimal import attempt_history
    current_task = queue.fenced(conn, task)
    if batch['contract'].get('conditional_execution'):
        from .conditional_batch import task_guard
        task_guard(conn, batch, current_task)
    catalog = verify_contract(conn,batch)
    grant = root_grant(conn,batch)
    rows = attempts(conn,batch['id'])
    history = attempt_history(conn, batch)
    mode, reason = choose_mode(batch['contract'],history)
    if mode is None:
        return None, reason
    from .optimization_portfolio import scoped_choices
    catalog, reason = scoped_choices(conn, batch, catalog, mode)
    if reason:
        return None, reason
    if mode == C:
        need(not conn.execute("SELECT 1 FROM provider_budget_calls WHERE pool_id=%s AND status<>'CONFIRMED' LIMIT 1",(batch['pool_id'],)).fetchone(),
            'C_FALLBACK_REQUIRES_NO_UNRESOLVED_POOL_RECEIPT')
    request = make_request(batch,catalog,rows,mode,history=history)
    if mode == B and '_portfolio_request_objective' in catalog and not request['data']['catalog_choices']:
        return None, 'NO_UNUSED_QUALIFIED_CATALOG_EDITS'
    scope = grant['scope']
    auth = ProviderAuthorization(approval_id=f"batch:{batch['id']}:{len(rows)+1}",research_id=str(batch['research_id']),
        provider_id=provider.config.provider_id,model_id=provider.config.model_id,endpoint=provider.config.endpoint,
        purpose='SYNCRAFT_GENERATION',expires_at=scope['expires_at'],allowed_fields=tuple(request['data']),
        allowed_data_ids=tuple(request['data_ids']),max_calls=1,max_tokens=scope['max_tokens_per_call'],
        max_cost=scope['max_cost_per_call'],approved=True)
    if '_portfolio_request_objective' in catalog:
        from .optimization_portfolio import guard_provider_reservation
        guard_provider_reservation(conn,batch,provider.preflight(request,auth,EMPTY_BUDGET)['reserve_cost'])
    elif provider.mode == 'TEST_DOUBLE':
        provider.preflight(request,auth,EMPTY_BUDGET)
    bind_scope(conn,batch['pool_id'],provider.config,auth)
    if batch['contract'].get('research_root_id'):
        from .research_execution import bind_provider_request
        bind_provider_request(conn,batch['contract']['research_root_id'],auth,request,provider.config.sha256)
    binding = {'request':request,'provider_config_sha256':provider.config.sha256,'source_snapshot_sha256':batch['contract']['source_snapshot_sha256'],
        'root_approval_id':str(grant['id']), 'root_scope_sha256':digest(scope),'root_decision_sha256':digest(grant['decision']),
        'task_id':str(task['id']),'run_id':str(task['run_id']),'fence':task['fence'],'worker_id':str(task['worker_id']),
        'previous_outcome_sha256':request['data']['previous_outcome_sha256']}
    if batch['contract'].get('research_root_id'):
        binding['optimization_objective']={
            'id':batch['contract']['optimization_objective_id'],
            'sha256':batch['contract']['optimization_objective_sha256'],
            'mode':batch['contract']['optimization_objective_mode'],
            'primary_endpoint':batch['contract']['optimization_primary_endpoint']}
        if batch['contract'].get('conditional_execution'):
            binding['conditional_execution_assessment'] = scope['conditional_execution']
        else:
            binding['optimization_objective'].update(assessment_id=scope['objective_assessment_id'],
                assessment_sha256=scope['objective_assessment_sha256'])
    if batch['contract'].get('minimal_loop'):
        binding['minimal_loop'] = batch['contract']['minimal_loop']
    row = conn.execute('''INSERT INTO syncraft_batch_attempts(batch_id,ordinal,request_id,request_sha256,approval_id,mode,binding,call_authorization)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *''',(batch['id'],len(rows)+1,request['request_id'],digest(request),auth.approval_id,mode,json_value(binding),json_value(auth.to_dict()))).fetchone()
    return row,None


def validate_derived_authorization(conn, authorization, *, request=None):
    row = conn.execute('SELECT * FROM syncraft_batch_attempts WHERE approval_id=%s',(authorization.approval_id,)).fetchone()
    need(row and digest(row['call_authorization']) == digest(authorization.to_dict()) and authorization.max_calls == 1,
         'BATCH_DERIVED_SINGLE_SCOPE_REQUIRED')
    batch = get_batch(conn,row['batch_id'])
    grant = root_grant(conn,batch)
    need(digest(grant['scope']) == row['binding']['root_scope_sha256'] and digest(grant['decision']) == row['binding']['root_decision_sha256'], 'BATCH_ROOT_APPROVAL_DRIFT')
    if request is not None:
        need(digest(request) == row['request_sha256'] and request == row['binding']['request'], 'BATCH_EXACT_DERIVED_REQUEST_REQUIRED')
    return batch,row


def transport_fence(conn,batch,attempt):
    binding=attempt['binding']
    task={'id':UUID(binding['task_id']),'run_id':UUID(binding['run_id']),
        'worker_id':UUID(binding['worker_id']),'fence':binding['fence']}
    current_task = queue.fenced(conn,task)
    if batch['contract'].get('conditional_execution'):
        from .conditional_batch import task_guard
        task_guard(conn, batch, current_task)
    state=conn.execute('SELECT desired_state FROM runs WHERE id=%s',(task['run_id'],)).fetchone()
    need(batch['status'] in {'QUEUED','RUNNING'} and state['desired_state']=='RUNNING', 'BATCH_STOPPED_BEFORE_TRANSPORT')


def reserve_guard(conn, authorization, request, preflight, pool):
    """Called with parent pool lock in the existing ledger transaction."""
    batch, row = validate_derived_authorization(conn,authorization,request=request)
    # Lock order: parent pool, batch, then existing fenced run/task.
    batch = get_batch(conn,batch['id'],lock=True)
    binding = row['binding']
    task = {'id':UUID(binding['task_id']),'run_id':UUID(binding['run_id']), 'worker_id':UUID(binding['worker_id']),'fence':binding['fence']}
    current_task = queue.fenced(conn,task)
    if batch['contract'].get('conditional_execution'):
        from .conditional_batch import task_guard
        task_guard(conn, batch, current_task)
    need(batch['status'] in {'QUEUED','RUNNING'} and row['status'] == 'PLANNED', 'BATCH_NOT_ACTIVE_OR_ATTEMPT_ALREADY_RESERVED')
    state = conn.execute('SELECT desired_state FROM runs WHERE id=%s',(batch['run_id'],)).fetchone()
    need(state and state['desired_state'] == 'RUNNING', 'BATCH_STOPPED_BEFORE_TRANSPORT')
    verify_contract(conn,batch)
    if batch['contract'].get('minimal_loop') or batch['contract'].get('conditional_execution'):
        from .syncraft_minimal import attempt_history
        mode, stop = choose_mode(batch['contract'], attempt_history(conn, batch, exclude_request_id=request['request_id']))
        need(mode == B and row['mode'] == B and stop is None,
             stop or 'MINIMAL_B_ONLY_SCOPE_REQUIRED')
    calls = conn.execute('SELECT * FROM provider_budget_calls WHERE batch_id=%s',(batch['id'],)).fetchall()
    need(not any(c['status'] != 'CONFIRMED' for c in calls), 'BATCH_UNKNOWN_OR_IN_FLIGHT_NO_NEW_CALL')
    need(len(calls) < batch['contract']['max_new_calls'] and row['ordinal'] == len(calls)+1, 'BATCH_CALL_LIMIT_OR_ORDINAL_MISMATCH')
    used = sum((c['actual_usd'] if c['status']=='CONFIRMED' else c['reserved_usd'] for c in calls),usd(0))
    need(used + usd(preflight['reserve_cost']) <= 5, 'BATCH_INCREMENTAL_BUDGET_EXHAUSTED')
    from .optimization_portfolio import guard_provider_reservation
    guard_provider_reservation(conn,batch,preflight['reserve_cost'])
    conn.execute("UPDATE syncraft_batch_attempts SET status='INTENT' WHERE batch_id=%s AND ordinal=%s",(batch['id'],row['ordinal']))
    conn.execute("UPDATE syncraft_batches SET status='RUNNING',updated_at=now() WHERE id=%s",(batch['id'],))
    conn.execute("UPDATE tasks SET lease_mode='RECONCILE' WHERE id=%s",(task['id'],))
    return batch['id'],row['ordinal']


def enqueue_local_profile(conn, batch, record):
    """Local CPU ADMET is independent of D2 and the formal evaluation guard."""
    from .inputs import create_input
    from .models import InputCreate, RunRequest
    from .preflight import profile_preflight
    old = conn.execute("SELECT * FROM runs WHERE research_id=%s AND recipe='LOCAL_PROFILE' AND parameters->>'derivative_record_id'=%s",
        (batch['research_id'],record['derivative_record_id'])).fetchone()
    if old:
        return str(old['id'])
    imported = create_input(conn,InputCreate(research_id=batch['research_id'],records=[{
        'external_id':record['derivative_record_id'],'smiles':record['product_identity']['canonical_isomeric_smiles']}]))
    request = RunRequest(research_id=batch['research_id'],input_batch_id=imported['id'],recipe='LOCAL_PROFILE',target_policy_id='local-properties-v1')
    checks = profile_preflight(conn,request)
    need(checks['ready'],'BATCH_LOCAL_PROFILE_PREFLIGHT_NOT_READY')
    run_id, execution_id = new_id(),new_id()
    parameters = {'parent_run_id':str(batch['source_run_id']),'batch_id':str(batch['id']),
        'derivative_record_id':record['derivative_record_id'],'external_submission_authorized':False}
    conn.execute('''INSERT INTO runs(id,research_id,input_batch_id,target_policy_id,recipe,evidence_scope,status,execution_id,source_manifest_sha256,parameters)
        VALUES(%s,%s,%s,'local-properties-v1','LOCAL_PROFILE','NEW_LOCAL_CPU','QUEUED',%s,%s,%s)''',
        (run_id,batch['research_id'],imported['id'],execution_id,checks['source_manifest_sha256'],json_value(parameters)))
    conn.execute("INSERT INTO tasks(id,run_id,kind,status,execution_id) VALUES(%s,%s,'LOCAL_PROFILE','QUEUED',%s)", (new_id(),run_id,execution_id))
    return run_id


def local_validation(batch, catalog, attempt, content):
    """Only fixed local launcher/module; input and output are hash-bound."""
    from ..run_paths import guarded, exclusive_json
    folder = guarded(drafts.PLATFORM_ROOT/'syncraft_batches'/str(batch['id'])/str(attempt['ordinal']))
    folder.mkdir(parents=True,exist_ok=True)
    payload = {'catalog':catalog,'mode':attempt['mode'],'content':sanitize_data(content),
        'request_sha256':attempt['request_sha256']}
    source, output = folder/'validation_input.json',folder/'validation_output.json'
    if source.exists():
        need(json.loads(source.read_text(encoding='utf8')) == payload,'BATCH_LOCAL_INPUT_CONFLICT')
    else:
        exclusive_json(source,payload)
    if not output.exists():
        command = ['C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe','-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass',
            '-File',str(drafts.PROJECT/'scripts/run_rdkit_python.ps1'),'-B','-m',
            'skill_agent_phase1_2.backend.syncraft_batch_local','--input',str(source),'--output',str(output)]
        result = subprocess.run(command,cwd=drafts.PROJECT,capture_output=True,timeout=120,
            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0) if os.name=='nt' else 0)
        need(result.returncode == 0,'BATCH_LOCAL_RECONSTRUCTION_FAILED')
    value = json.loads(output.read_text(encoding='utf8'))
    need(value.get('input_sha256') == digest(payload) and value.get('request_sha256') == attempt['request_sha256'], 'BATCH_LOCAL_OUTPUT_HASH_DRIFT')
    return value


def process_receipt(conn, batch, attempt, result, local):
    from .derivatives import register_unique_batch
    conditional = batch['contract'].get('conditional_execution')
    if conditional:
        from .conditional_batch import scope_guard as conditional_scope
        conditional_scope(conn, batch)
    elif batch['contract'].get('minimal_loop'):
        from .syncraft_minimal import scope_guard, FORMAL
        need(scope_guard(conn, batch)['execution_track'] == FORMAL,
             'ENGINEERING_VALIDATION_CANNOT_REGISTER_FORMAL_DERIVATIVE')
    validation = local.get('validation')
    chemical_pass = bool(validation and (validation.get('chemical_status') == 'QUALIFIED' or
        validation.get('scientific_status') == 'EDIT_AND_CHEMICAL_IDENTITY_QUALIFIED')
        and validation.get('identity')
        and validation.get('source_stereo_preservation',{}).get('status') == 'PASS'
        and validation.get('source_stereo_preservation',{}).get('scope') == 'ALL_SOURCE_DEFINED_STEREO_PRESERVED')
    goal_status = (validation or {}).get('goal_status','NOT_EVALUATED')
    goal_pass = bool(chemical_pass and goal_status == 'REFERENCE_MET')
    parent_hash = local.get('parent_identity_hash')
    need(is_sha256(parent_hash),'BATCH_VALIDATED_PARENT_IDENTITY_REQUIRED')
    operations = local.get('operations')
    proposal = {'parent_id':batch['contract'].get('parent_registered_molecule_id') or str(batch['source_run_id']),'parent_identity_sha256':parent_hash,
        'proposal_id':'proposal-'+digest({'request':result.request_id,'response':result.response_sha256}),
        'proposal':{'operations':operations} if operations else None,
        'status':'PROPOSED_PENDING_RECONSTRUCTION' if operations else 'REJECTED_PROPOSAL',
        'provider_receipt':{k:v for k,v in result.to_dict().items() if k!='content'},'mode':result.mode}
    registered = register_unique_batch(conn,batch['research_id'],batch['id'],
        {'identity_hash':parent_hash,'full_inchikey':local.get('parent_full_inchikey')},proposal,validation,
        conditional_execution=conditional)
    record = registered['record']
    # A distinct identity must also correspond to a distinct edit fingerprint.
    fingerprint = local.get('edit_fingerprint_sha256')
    need(not chemical_pass or is_sha256(fingerprint),'VALIDATED_CANONICAL_EDIT_FINGERPRINT_REQUIRED')
    repeated_edit = bool(fingerprint and conn.execute("SELECT 1 FROM syncraft_batch_attempts WHERE batch_id=%s AND outcome->>'edit_sha256'=%s AND outcome->>'accepted'='true'",(batch['id'],fingerprint)).fetchone())
    accepted = registered['accepted'] and not repeated_edit
    local_run_id = enqueue_local_profile(conn,batch,record) if accepted else None
    provenance = (conditional or ({'execution_track': batch['contract']['minimal_loop']['execution_track'],
        'minimal_contract_sha256': batch['contract_sha256'],
        'parent_batch_id': batch['contract']['minimal_loop']['parent_batch_id'],
        'root_id': batch['contract']['research_root_id'], 'retroactive_formal_relabel_allowed': False}
        if batch['contract'].get('minimal_loop') else None))
    return {'status':record['status'] if not repeated_edit else 'DUPLICATE_EDIT','accepted':accepted,
        'reason':local.get('reason'),'catalog_entry_id':local.get('catalog_entry_id'),
        'derivative_record_id':record['derivative_record_id'],'identity_hash':(record.get('product_identity') or {}).get('identity_hash'),
        'edit_sha256':fingerprint,'chemical_pass':chemical_pass,'goal_pass':goal_pass,
        'validation':validation,'local_profile_run_id':local_run_id,
        'stages':{'A_CHEMISTRY':'PASS' if chemical_pass else 'FAIL',
            'B_IDENTITY_REGISTRATION':'REGISTERED' if accepted else 'NOT_NEW_IDENTITY',
            'C_OBJECTIVE':'PASS' if goal_pass else goal_status,'D_REAL_ADMET':'QUEUED' if local_run_id else 'NOT_RUN',
            'E_D2_PLIP':'NOT_RUN','F_COMPARABILITY':'NOT_COMPARABLE'},
        'model_selection_status':'TEST_DOUBLE' if result.mode=='TEST_DOUBLE' else 'MODEL_RESPONSE_RECEIVED',
        'generation_provenance': provenance, 'new_affinity_prediction':False,'experimental_validation':False}


def finish_batch(conn, task, batch, reason, *, review=False):
    queue.fenced(conn,task)
    review = review or bool((batch['contract'].get('minimal_loop') or batch['contract'].get('conditional_execution'))
                            and reason == 'CONSECUTIVE_NO_PROGRESS_LIMIT')
    state = 'NEEDS_REVIEW' if review else 'COMPLETED' if reason=='GOAL_REACHED' else 'EXHAUSTED'
    conn.execute('UPDATE syncraft_batches SET status=%s,stop_reason=%s,updated_at=now() WHERE id=%s',(state,reason,batch['id']))
    queue.finish(conn,task,'NEEDS_REVIEW' if review else 'COMPLETED',reason if review else None,
        result={'batch_id':str(batch['id']),'stop_reason':reason,'external_evaluation_authorized':False})


def publish_accepted_alias(conn, batch, attempt, outcome):
    """Publish supported display names without undoing accepted chemistry.

    The caller has already persisted the confirmed, PROCESSED receipt. Alias
    integrity failures remain explicit review states; they never invent a name.
    """
    if attempt['mode'] != B:
        return {'status':'NOT_ELIGIBLE','reason':'DISPLAY_ALIAS_MODE_NOT_SUPPORTED','requires_review':False}
    if not batch['contract'].get('parent_registered_molecule_id'):
        return {'status':'NOT_ELIGIBLE','reason':'DISPLAY_ALIAS_REGISTERED_PARENT_REQUIRED','requires_review':False}
    from .accepted_derivative_views import ensure_display_alias
    try:
        # Nested psycopg transactions use a savepoint, so partial alias writes
        # roll back independently of the accepted identity and provider facts.
        with conn.transaction():
            alias = ensure_display_alias(conn,batch['research_id'],outcome['derivative_record_id'])
            name = alias['display_alias']
        return {'status':'REGISTERED','display_alias':name,'requires_review':False}
    except Exception as exc:
        known_codes = {
            'ACCEPTED_IDENTITY_NOT_FOUND','ACCEPTED_PRODUCTION_IDENTITY_REQUIRED',
            'ACCEPTED_BATCH_BINDING_DRIFT','ACCEPTED_RECEIPT_REQUIRED','ACCEPTED_CHEMISTRY_BINDING_DRIFT',
            'ACCEPTED_CATALOG_BINDING_DRIFT','ACCEPTED_PRODUCT_IDENTITY_DRIFT','ACCEPTED_SCOPE_BINDING_DRIFT',
            'ACCEPTED_PARENT_DISPLAY_ID_REQUIRED','ACCEPTED_ALIAS_BINDING_DRIFT',
            'ACCEPTED_ALIAS_ORIGIN_PARENT_CONFLICT','ACCEPTED_ALIAS_PRODUCT_IDENTITY_CONFLICT',
            'ACCEPTED_ALIAS_NAME_CONFLICT'}
        detail = exc.detail if isinstance(exc,HTTPException) else None
        code = detail if isinstance(detail,str) and detail in known_codes else 'DISPLAY_ALIAS_PUBLICATION_FAILED'
        return {'status':'NEEDS_REVIEW','reason':code,'requires_review':True}


def execute_batch_task(db, task, *, runtime=None, validator=None, allow_test_double=False):
    try:
        return _execute_batch_task(db,task,runtime=runtime,validator=validator,allow_test_double=allow_test_double)
    except (ProviderDisabled,ValueError,OSError,HTTPException) as exc:
        # Configuration/local reconstruction drift is review-only. Confirmed
        # usage remains confirmed and the saved receipt supports local recovery.
        with db.transaction() as conn:
            batch=get_batch(conn,task['parameters']['batch_id'])
            conn.execute('SELECT id FROM provider_budget_pools WHERE id=%s FOR UPDATE',(batch['pool_id'],))
            batch=get_batch(conn,batch['id'],lock=True)
            queue.fenced(conn,task)
            if batch['status']=='STOPPED':
                queue.finish(conn,task,'PAUSED')
                return
            reason=str(exc) if isinstance(exc,ProviderDisabled) else 'BATCH_LOCAL_BINDING_OR_VALIDATION_REVIEW'
            finish_batch(conn,task,batch,reason,review=True)


def _execute_batch_task(db, task, *, runtime=None, validator=None, allow_test_double=False):
    """A receipt can outlive a fence; publication and advancement cannot."""
    runtime = runtime or get_syncraft_runtime()
    validator = validator or local_validation
    from .syncraft_queue import _LeaseHeartbeat
    with _LeaseHeartbeat(db,task) as heartbeat:
        recovery_only = task['lease_mode'] == 'RECONCILE'
        while True:
            with db.transaction() as conn:
                batch = get_batch(conn,task['parameters']['batch_id'])
                conn.execute('SELECT id FROM provider_budget_pools WHERE id=%s FOR UPDATE',(batch['pool_id'],))
                batch = get_batch(conn,batch['id'],lock=True)
                heartbeat.check(conn)
                need(batch['run_id'] == task['run_id'] and batch['contract_sha256'] == task['parameters']['contract_sha256'], 'BATCH_TASK_BINDING_DRIFT')
                if batch['status'] == 'STOPPED':
                    queue.finish(conn,task,'PAUSED'); return
                catalog = verify_contract(conn,batch)
                rows = attempts(conn,batch['id'])
                pending = [r for r in rows if r['status']!='PROCESSED']
                need(len(pending)<=1,'BATCH_CONCURRENT_ATTEMPTS_FORBIDDEN')
                if pending:
                    attempt = pending[0]
                    receipt = conn.execute('SELECT * FROM provider_budget_calls WHERE request_id=%s',(attempt['request_id'],)).fetchone()
                    if not receipt or receipt['status'] != 'CONFIRMED':
                        if receipt and receipt['status']=='INTENT':
                            conn.execute("UPDATE provider_budget_calls SET status='UNKNOWN' WHERE request_id=%s",(attempt['request_id'],))
                        if attempt['status']!='UNKNOWN':
                            conn.execute("UPDATE syncraft_batch_attempts SET status='UNKNOWN' WHERE batch_id=%s AND ordinal=%s",(batch['id'],attempt['ordinal']))
                        finish_batch(conn,task,batch,'UNKNOWN_RECEIPT_RECONCILE_NO_RESEND',review=True); return
                    result = ProviderResult(**receipt['receipt'])
                    new_attempt = False
                elif recovery_only:
                    finish_batch(conn,task,batch,'LOCAL_RECONCILIATION_COMPLETE_NO_REAUTHORIZE'); return
                else:
                    provider = runtime.provider(batch['contract']['provider_config_sha256'])
                    need(provider.mode=='REGISTERED_PRODUCTION' or allow_test_double and provider.mode=='TEST_DOUBLE','BATCH_TRUSTED_PROVIDER_REQUIRED')
                    need(getattr(provider,'shared_budget_enforced',False),'BATCH_PROVIDER_SHARED_LEDGER_REQUIRED')
                    attempt, reason = plan_attempt(conn,batch,task,provider)
                    if attempt is None:
                        finish_batch(conn,task,batch,reason); return
                    new_attempt = True
            if new_attempt:
                auth = ProviderAuthorization(**{**attempt['call_authorization'],
                    'allowed_fields':tuple(attempt['call_authorization']['allowed_fields']),
                    'allowed_data_ids':tuple(attempt['call_authorization']['allowed_data_ids'])})
                try:
                    # Production factory already composes SharedBudgetProvider;
                    # test injection must compose the same real PostgreSQL ledger.
                    result = provider.complete(attempt['binding']['request'],auth,EMPTY_BUDGET)
                except Exception:
                    with db.transaction() as conn:
                        heartbeat.check(conn)
                        conn.execute("UPDATE syncraft_batch_attempts SET status='UNKNOWN' WHERE batch_id=%s AND ordinal=%s AND status<>'PROCESSED'",(batch['id'],attempt['ordinal']))
                        finish_batch(conn,task,batch,'PROVIDER_OUTCOME_OR_BUDGET_REVIEW_NO_RESEND',review=True)
                    return
            # Local validation may be rerun from the exact saved receipt. It has
            # no provider access and consumes no call allowance.
            local = validator(batch,catalog,attempt,result.content)
            with db.transaction() as conn:
                conn.execute('SELECT id FROM provider_budget_pools WHERE id=%s FOR UPDATE',(batch['pool_id'],))
                current = get_batch(conn,batch['id'],lock=True)
                heartbeat.check(conn)
                need(current['status'] != 'STOPPED','BATCH_STOPPED_BEFORE_LOCAL_PUBLICATION')
                desired=conn.execute('SELECT desired_state FROM runs WHERE id=%s',(task['run_id'],)).fetchone()
                need(desired['desired_state']=='RUNNING','BATCH_RUN_STOPPED_BEFORE_LOCAL_PUBLICATION')
                verify_contract(conn,current)
                receipt = conn.execute('SELECT * FROM provider_budget_calls WHERE request_id=%s',(attempt['request_id'],)).fetchone()
                need(receipt and receipt['status']=='CONFIRMED' and receipt['receipt']==result.to_dict(),'BATCH_CONFIRMED_PERSISTED_RECEIPT_REQUIRED')
                from .optimization_portfolio import verify_selection_response, bind_child
                local = verify_selection_response(conn,current,attempt,local)
                outcome = process_receipt(conn,current,attempt,result,local)
                conn.execute("UPDATE syncraft_batch_attempts SET status='PROCESSED',outcome=%s,processed_at=now() WHERE batch_id=%s AND ordinal=%s",
                    (json_value(outcome),batch['id'],attempt['ordinal']))
                bind_child(conn,current,attempt,outcome)
                if outcome['accepted']:
                    outcome['display_alias'] = publish_accepted_alias(conn,current,attempt,outcome)
                    conn.execute('UPDATE syncraft_batch_attempts SET outcome=%s WHERE batch_id=%s AND ordinal=%s',
                        (json_value(outcome),batch['id'],attempt['ordinal']))
                event(conn,task['run_id'],'SYNCRAFT_BATCH_ATTEMPT_PROCESSED',{'ordinal':attempt['ordinal'],'accepted':outcome['accepted'],'status':outcome['status']})
                if outcome.get('display_alias',{}).get('requires_review'):
                    finish_batch(conn,task,current,outcome['display_alias']['reason'],review=True)
                    return
                if local.get('catalog_execution_drift') is True:
                    finish_batch(conn,task,current,'PREQUALIFIED_CATALOG_EXECUTION_DRIFT',review=True)
                    return


def control_batch(conn, batch_id, *, reconcile=False):
    batch = get_batch(conn,batch_id)
    conn.execute('SELECT id FROM provider_budget_pools WHERE id=%s FOR UPDATE',(batch['pool_id'],))
    batch = get_batch(conn,batch_id,lock=True)
    need(batch['run_id'] is not None,'STARTED_BATCH_REQUIRED')
    queue.lock_run(conn,batch['run_id'])
    task = conn.execute('SELECT * FROM tasks WHERE run_id=%s FOR UPDATE',(batch['run_id'],)).fetchone()
    if reconcile:
        need(task['status']!='RUNNING','BATCH_ACTIVE_LEASE_CANNOT_BE_REPLACED')
        need(any(r['status']!='PROCESSED' for r in attempts(conn,batch['id'])),'PERSISTED_UNFINISHED_ATTEMPT_REQUIRED')
        conn.execute("UPDATE syncraft_batches SET status='QUEUED',stop_reason='LOCAL_RECONCILIATION_ONLY',updated_at=now() WHERE id=%s",(batch['id'],))
        conn.execute("UPDATE runs SET desired_state='RUNNING',status='WAITING_EXTERNAL',error_code=NULL WHERE id=%s",(batch['run_id'],))
        conn.execute("UPDATE tasks SET status='WAITING_EXTERNAL',lease_mode='RECONCILE',next_check_at=now(),error_code=NULL WHERE id=%s",(task['id'],))
    else:
        conn.execute("UPDATE syncraft_batches SET status='STOPPED',stop_reason='USER_STOP',updated_at=now() WHERE id=%s",(batch['id'],))
        conn.execute("UPDATE runs SET desired_state='PAUSED' WHERE id=%s",(batch['run_id'],))
        if task['status']!='RUNNING':
            conn.execute("UPDATE tasks SET status='PAUSED' WHERE id=%s",(task['id'],))
        queue.aggregate(conn,batch['run_id'])
    return batch_dto(conn,get_batch(conn,batch_id))


def mount_batch_routes(app, mutate):
    from .parent_edit_catalogs import mount
    mount(app, mutate)

    @app.get('/api/v1/syncraft/catalogs')
    def catalogs(research_id: UUID):
        with app.state.db.transaction() as conn:
            rows = conn.execute('''SELECT a.id FROM artifacts a JOIN runs r ON r.id=a.run_id
                WHERE r.research_id=%s AND a.kind=%s ORDER BY a.created_at DESC''',(research_id,CATALOG_KIND)).fetchall()
            return {'items':[catalog_dto(conn,*registered_catalog(conn,r['id'],research_id)) for r in rows],'default_mode':B}

    @app.get('/api/v1/syncraft/batches')
    def batches(research_id: UUID):
        with app.state.db.transaction() as conn:
            return {'items':[batch_dto(conn,r) for r in conn.execute('SELECT * FROM syncraft_batches WHERE research_id=%s ORDER BY created_at DESC',(research_id,)).fetchall()]}

    @app.get('/api/v1/syncraft/batches/{batch_id}')
    def detail(batch_id: UUID):
        with app.state.db.transaction() as conn:
            return batch_dto(conn,get_batch(conn,batch_id))

    async def mutation(request, operation):
        try:
            return await mutate(request,operation)
        except (ProviderDisabled, ProviderUnknown) as exc:
            raise HTTPException(409,str(exc)) from None

    @app.post('/api/v1/runs/{source_run_id}/syncraft/batches/prepare')
    async def prepare(source_run_id: UUID, request: Request):
        body = await drafts._body(request,PrepareBatch)
        return await mutation(request,lambda conn:prepare_batch(conn,source_run_id,body))

    @app.post('/api/v1/syncraft/batches/{batch_id}/start')
    async def start(batch_id: UUID, request: Request):
        body = await drafts._body(request,StartBatch)
        return await mutation(request,lambda conn:start_batch(conn,app.state.db,batch_id,body.approval_id))

    @app.post('/api/v1/syncraft/batches/{batch_id}/minimal-child/prepare')
    async def prepare_minimal(batch_id: UUID, request: Request):
        from .syncraft_minimal import PrepareMinimal, prepare_minimal_batch
        body = await drafts._body(request, PrepareMinimal)
        return await mutation(request, lambda conn: prepare_minimal_batch(conn, batch_id,
            body.research_root_id, execution_track=body.execution_track))

    @app.get('/api/v1/syncraft/batches/{batch_id}/minimal-preflight')
    def minimal_preflight(batch_id: UUID):
        from .syncraft_minimal import preflight
        with app.state.db.transaction() as conn:
            return preflight(conn, batch_id)

    @app.post('/api/v1/syncraft/batches/{batch_id}/stop')
    async def stop(batch_id: UUID, request: Request):
        await drafts._body(request,Empty)
        return await mutation(request,lambda conn:control_batch(conn,batch_id))

    @app.post('/api/v1/syncraft/batches/{batch_id}/resume-local-reconciliation')
    async def reconcile(batch_id: UUID, request: Request):
        await drafts._body(request,Empty)
        return await mutation(request,lambda conn:control_batch(conn,batch_id,reconcile=True))


def register_catalog_package(conn, research_id, report_path):
    """Trusted local publication only; no public path-taking endpoint.

    All source reports remain byte-identical. A separate immutable view maps
    files to registered artifact URLs, never changes the catalog chemistry hash.
    """
    from pathlib import Path
    from .artifacts import register
    from ..run_paths import guarded, sha256
    from ..scientific.edit_catalog import catalog_hash
    path = guarded(Path(report_path)).resolve(strict=True)
    need(path.name == 'QUALIFIED_EDIT_CATALOG_REPORT.json','FIXED_CATALOG_REPORT_REQUIRED')
    catalog = json.loads(path.read_text(encoding='utf8'))
    need(catalog.get('schema_version')=='assign.syncraft_edit_catalog.v1'
         and catalog.get('catalog_sha256')==catalog_hash(catalog),'CATALOG_PACKAGE_HASH_INVALID')
    conn.execute('SELECT id FROM researches WHERE id=%s FOR UPDATE',(research_id,))
    old = conn.execute("SELECT a.id FROM artifacts a JOIN runs r ON r.id=a.run_id WHERE r.research_id=%s AND a.kind=%s AND a.sha256=%s",(research_id,CATALOG_KIND,sha256(path))).fetchone()
    if old:
        return catalog_dto(conn,*registered_catalog(conn,old['id'],research_id))
    run_id,execution_id=new_id(),new_id()
    params={'catalog_only':True,'new_model_generation':False,'new_derivative_registered':False,
        'source_binding':catalog['source_binding'],'external_submission_authorized':False}
    run=conn.execute('''INSERT INTO runs(id,research_id,target_policy_id,recipe,evidence_scope,status,execution_id,source_manifest_sha256,parameters)
        VALUES(%s,%s,'syncraft-offline-catalog-v1','SYNCRAFT_CATALOG','GENERATION_PROPOSAL','COMPLETED',%s,%s,%s) RETURNING *''',
        (run_id,research_id,execution_id,source_manifest_hash(),json_value(params))).fetchone()
    from ..execution_context import execution_context
    context=execution_context(run_id,execution_id)
    context.bind()
    register(conn,run_id,execution_id,context.root/'PLATFORM_SOURCE_MANIFEST.json','SOURCE_MANIFEST')
    conn.execute("INSERT INTO tasks(id,run_id,kind,status,execution_id,result) VALUES(%s,%s,'SYNCRAFT_CATALOG','COMPLETED',%s,%s)",
        (new_id(),run_id,execution_id,json_value({'catalog_only':True,'new_model_calls':0})))
    raw=register(conn,run_id,execution_id,path,CATALOG_KIND)
    def ref(file,kind,expected=None):
        file=guarded(Path(file)).resolve(strict=True)
        need(file.parent==path.parent and (expected is None or sha256(file)==expected),'CATALOG_PACKAGE_FILE_HASH_OR_LOCATION_INVALID')
        item=register(conn,run_id,execution_id,file,kind)
        return {'artifact_id':str(item['id']),'sha256':item['sha256'],'url':f"/api/v1/artifacts/{item['id']}/download"}
    def images(artifact):
        result={}
        for suffix in ('svg','sdf'):
            if artifact.get(suffix+'_path'):
                need(is_sha256(artifact.get(suffix+'_sha256')),'CATALOG_STRUCTURE_HASH_REQUIRED')
                result[suffix]=ref(artifact[suffix+'_path'],'SYNCRAFT_CATALOG_'+suffix.upper(),artifact.get(suffix+'_sha256'))
        return result
    view={'schema_version':'assign.syncraft_catalog_view.v1','catalog_artifact_id':str(raw['id']),
        'raw_catalog_sha256':raw['sha256'],'parent':images(catalog['parent']['artifacts']),
        'entries':{e['catalog_entry_id']:images(e['artifacts']) for e in catalog['entries']},
        'downloads':{'json':{'artifact_id':str(raw['id']),'sha256':raw['sha256'],'url':f"/api/v1/artifacts/{raw['id']}/download"}}}
    for suffix in ('csv','html'):
        report=path.with_suffix('.'+suffix)
        if report.exists():view['downloads'][suffix]=ref(report,'SYNCRAFT_CATALOG_REPORT')
    # The raw HTML deliberately keeps its relative links; a single package
    # preserves those links for offline review without rewriting scientific data.
    from zipfile import ZipFile,ZIP_DEFLATED
    bundle=path.parent/'QUALIFIED_EDIT_CATALOG_PACKAGE.zip'
    package_files={path,path.with_suffix('.csv'),path.with_suffix('.html')}
    for item in [catalog['parent'],*catalog['entries']]:
        package_files.update(Path(v) for k,v in item['artifacts'].items() if k in {'svg_path','sdf_path'})
    package_files={p for p in package_files if p.is_file()}
    if not bundle.exists():
        with ZipFile(bundle,'x',ZIP_DEFLATED) as archive:
            for file in sorted(package_files):archive.write(file,file.name)
    else:
        import hashlib
        with ZipFile(bundle) as archive:
            need(set(archive.namelist())=={p.name for p in package_files}
                and all(hashlib.sha256(archive.read(p.name)).hexdigest()==sha256(p) for p in package_files),'CATALOG_PACKAGE_ZIP_DRIFT')
    view['downloads']['zip']=ref(bundle,'SYNCRAFT_CATALOG_PACKAGE')
    drafts._persist(conn,run,view,'SYNCRAFT_CATALOG_VIEW')
    event(conn,run_id,'OFFLINE_CATALOG_REGISTERED',{'catalog_artifact_id':str(raw['id']),'model_calls':0,'new_derivatives':0})
    return catalog_dto(conn,*registered_catalog(conn,raw['id'],research_id))


def _profile_parent_id(catalog):
    if catalog.get('schema_version') == 'assign.syncraft_edit_catalog.v1':
        return 'CATALOG-PARENT-008'
    return 'CATALOG-PARENT-' + catalog['source_binding_sha256'][:12]


def enqueue_catalog_profile(conn, research_id, catalog_artifact_id):
    """Explicit local-profile study of catalog candidates, never model selection."""
    from .inputs import create_input
    from .models import InputCreate,RunRequest
    from .preflight import profile_preflight
    row,catalog=registered_catalog(conn,catalog_artifact_id,research_id)
    conn.execute('SELECT id FROM researches WHERE id=%s FOR UPDATE',(research_id,))
    old=conn.execute("SELECT * FROM runs WHERE research_id=%s AND recipe='LOCAL_PROFILE' AND parameters->>'catalog_artifact_id'=%s",(research_id,str(catalog_artifact_id))).fetchone()
    if old:return old
    records=[{'external_id':_profile_parent_id(catalog),'smiles':catalog['parent']['identity']['canonical_isomeric_smiles']}]
    records.extend({'external_id':e['catalog_entry_id'],'smiles':e['identity']['canonical_isomeric_smiles']} for e in catalog['entries'])
    imported=create_input(conn,InputCreate(research_id=research_id,records=records))
    request=RunRequest(research_id=research_id,input_batch_id=imported['id'],recipe='LOCAL_PROFILE',target_policy_id='local-properties-v1')
    checks=profile_preflight(conn,request)
    need(checks['ready'],'CATALOG_LOCAL_PROFILE_PREFLIGHT_NOT_READY')
    run_id,execution_id=new_id(),new_id()
    params={'catalog_artifact_id':str(catalog_artifact_id),'catalog_sha256':row['sha256'],'catalog_candidates_only':True,
        'new_model_selection':False,'new_derivative_registered':False,'parent_run_id':str(row['run_id']),'external_submission_authorized':False}
    run=conn.execute('''INSERT INTO runs(id,research_id,input_batch_id,target_policy_id,recipe,evidence_scope,status,execution_id,source_manifest_sha256,parameters)
        VALUES(%s,%s,%s,'local-properties-v1','LOCAL_PROFILE','NEW_LOCAL_CPU','QUEUED',%s,%s,%s) RETURNING *''',
        (run_id,research_id,imported['id'],execution_id,checks['source_manifest_sha256'],json_value(params))).fetchone()
    conn.execute("INSERT INTO tasks(id,run_id,kind,status,execution_id) VALUES(%s,%s,'LOCAL_PROFILE','QUEUED',%s)",(new_id(),run_id,execution_id))
    return run


def register_c_qualification(conn, catalog_artifact_id, report_path):
    """Verify the independent offline report and wrap it for the frozen platform.

    Publication of this evidence grants neither a mode nor Provider permission.
    The original chemistry report retains its own narrower code-manifest hash.
    """
    from pathlib import Path
    from .artifacts import register
    from ..run_paths import guarded,sha256
    from ..scientific.edit_catalog import code_manifest
    from ..scientific.contracts import file_hash
    from ..scientific.controlled_editing import controlled_schema
    row,catalog=registered_catalog(conn,catalog_artifact_id)
    path=guarded(Path(report_path)).resolve(strict=True)
    need(path.name=='QUALIFICATION_REPORT.json','FIXED_C_QUALIFICATION_REPORT_REQUIRED')
    report=json.loads(path.read_text(encoding='utf8'))
    expected_code=code_manifest()
    counts=report.get('counts',{})
    tests=report.get('tests',[])
    need(report.get('schema_version')=='assign.syncraft_c_qualification.v1'
        and report.get('report_type')=='QUALIFICATION_REPORT' and report.get('passed') is True
        and report.get('qualification_scope')=='LOCAL_OFFLINE_GRAMMAR_COMPILER_AND_CHEMICAL_QC_ONLY'
        and report.get('real_llm_qualification') is False and report.get('exit_code')==0
        and all(report.get(k)==0 for k in ('deepseek_calls','gpu_jobs','ssh_calls'))
        and type(counts.get('tests_run')) is int and counts['tests_run']>=49
        and counts.get('passed')==counts['tests_run']
        and all(counts.get(k)==0 for k in ('failures','errors','skipped'))
        and len(tests)==counts['tests_run'] and len({t.get('test') for t in tests})==len(tests)
        and all(t.get('status')=='PASS' for t in tests)
        and report.get('code_manifest')==expected_code
        and report.get('code_manifest_sha256')==digest(expected_code)
        and report.get('source_binding')==catalog['source_binding']
        and report.get('source_binding_sha256')==digest(catalog['source_binding'])
        and report.get('grammar')==controlled_schema()
        and report.get('report_sha256')==digest({k:v for k,v in report.items() if k!='report_sha256'})
        and report.get('test_source_sha256')==file_hash(drafts.PROJECT/'skill_agent_phase1_2/tests/scientific/test_edit_catalog_rdkit.py')
        and report.get('report_runner_sha256')==file_hash(drafts.PROJECT/'skill_agent_phase1_2/tests/scientific/test_edit_catalog_qualification.py'),
        'C_INDEPENDENT_REPORT_CODE_SOURCE_OR_TEST_BINDING_INVALID')
    run=drafts._run(conn,row['run_id'])
    raw=register(conn,run['id'],run['execution_id'],path,'SYNCRAFT_C_QUALIFICATION_RAW')
    payload={'schema_version':'assign.syncraft_c_qualification.v1','mode':C,'passed':True,
        'source_binding':catalog['source_binding'],'source_snapshot_sha256':digest(catalog['source_binding']),
        'source_manifest_sha256':source_manifest_hash(),'code_manifest_sha256':digest(expected_code),
        'raw_report_artifact_id':str(raw['id']),'raw_report_sha256':raw['sha256'],
        'catalog_artifact_id':str(row['id']),'catalog_sha256':row['sha256'],
        'qualification_scope':report['qualification_scope'],'real_llm_qualification':False,
        'counts':counts,'paid_execution_enabled':False,'approval_created':False}
    return drafts._persist(conn,run,payload,QUALIFICATION_KIND)
