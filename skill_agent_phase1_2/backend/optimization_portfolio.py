"""Freeze parent selection (H), verify generated children (I), bind existing tasks (J).

Portfolio records carry scientific scope and lineage. Costs, external state and
submissions remain owned by the existing provider and cloud execution paths.
"""
import json
from decimal import Decimal, InvalidOperation
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field, model_validator

from .candidate_selection import collection, require
from .db import json_value, new_id, serializable
from .external_handoffs import Strict, assert_research
from .syncraft_batch import B, C, catalog_profile_dto, get_batch, registered_catalog
from ..scientific.contracts import digest, is_sha256
from ..scientific.optimization_capabilities import ENDPOINTS, assess_registered_derivative, derivative_tradeoffs, freeze_parent_objectives

Mode = Literal['RULE_ENUMERATED_MODEL_SELECTED', 'LLM_PROPOSED_BOUNDED_EDIT']

class Objective(Strict):
    objective: str
    role: Literal['EDIT_GOAL','EVALUATE_ONLY','HARD_CONSTRAINT']
    minimum_improvement: float = Field(ge=0, allow_inf_nan=False)


class ParentRequest(Strict):
    molecule_id: UUID
    catalog_artifact_id: UUID
    batch_id: UUID | None = None
    allowed_edit_maps: list[int] = Field(min_length=1, max_length=256)
    modes: list[Mode] = Field(min_length=1, max_length=2)
    objectives: list[str | Objective] = Field(default_factory=list, max_length=12)
    max_generated: int = Field(ge=1, le=1000, strict=True)
    max_accepted: int = Field(ge=0, le=1000, strict=True)
    max_evaluated: int = Field(ge=0, le=1000, strict=True)
    target_policy_ids: list[str] = Field(default_factory=list, max_length=32)

    @model_validator(mode='after')
    def scoped_limits(self):
        if not self.max_evaluated <= self.max_accepted <= self.max_generated:
            raise ValueError('GENERATED_ACCEPTED_EVALUATED_CAPS_INVALID')
        for items in (self.allowed_edit_maps, self.modes, self.target_policy_ids):
            if len(set(items)) != len(items):
                raise ValueError('PORTFOLIO_DUPLICATE_SELECTORS')
        if any(i < 1 for i in self.allowed_edit_maps):
            raise ValueError('POSITIVE_ATOM_MAP_REQUIRED')
        if bool(self.max_evaluated) != bool(self.target_policy_ids):
            raise ValueError('EVALUATED_CHILDREN_REQUIRE_FROZEN_TARGET_POLICIES')
        return self


class PortfolioLimits(Strict):
    max_candidates: int = Field(ge=0, le=100000, strict=True)
    gpu_jobs: int = Field(ge=0, le=100000, strict=True)
    gpu_seconds: int = Field(ge=0, strict=True)
    per_job_seconds: int = Field(ge=0, strict=True)
    gpu_concurrency: Literal[1] = 1
    provider_calls: int = Field(ge=0, le=100000, strict=True)
    provider_usd: Decimal = Field(ge=0, max_digits=16, decimal_places=10)


class PortfolioRequest(Strict):
    selection_decision_id: UUID
    supersedes_id: UUID | None = None
    parents: list[ParentRequest] = Field(min_length=1, max_length=100)
    global_objectives: list[str | Objective] = Field(default_factory=list, max_length=12)
    seeds: list[int] = Field(min_length=1, max_length=3)
    limits: PortfolioLimits

    @model_validator(mode='after')
    def unique(self):
        if self.seeds not in ([17], [17, 29, 43]) or len({p.molecule_id for p in self.parents}) != len(self.parents):
            raise ValueError('REGISTERED_SEED_SET_AND_UNIQUE_PARENTS_REQUIRED')
        if bool(self.limits.provider_calls) != bool(self.limits.provider_usd):
            raise ValueError('POSITIVE_PROVIDER_LIMIT_PAIR_REQUIRED')
        if bool(self.limits.gpu_jobs) != bool(self.limits.gpu_seconds and self.limits.per_job_seconds):
            raise ValueError('GPU_JOB_AND_TIME_LIMITS_MUST_AGREE')
        if any(p.max_evaluated for p in self.parents) and not self.limits.gpu_jobs:
            raise ValueError('GPU_SCOPE_REQUIRED_FOR_REAL_EVALUATION')
        if self.limits.gpu_seconds < self.limits.per_job_seconds:
            raise ValueError('PER_JOB_TIME_EXCEEDS_TOTAL')
        return self


class Confirm(Strict):
    contract_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')


def _get(conn, research_id, portfolio_id, *, lock=False):
    sql = 'SELECT * FROM optimization_portfolios WHERE id=%s AND research_id=%s' + (' FOR UPDATE' if lock else '')
    row = conn.execute(sql, (portfolio_id, research_id)).fetchone()
    require(row, 'PORTFOLIO_NOT_IN_RESEARCH', 404)
    require(digest(row['contract']) == row['sha256'], 'PORTFOLIO_HASH_DRIFT')
    return row


def _approval(conn, portfolio, *, approved=False):
    row = conn.execute('SELECT * FROM approvals WHERE id=%s', (portfolio['approval_id'],)).fetchone()
    require(row and row['kind'] == 'OPTIMIZATION_PORTFOLIO'
            and row['scope'] == {'portfolio_id': str(portfolio['id']), 'research_id': str(portfolio['research_id']),
                                 'contract_sha256': portfolio['sha256'], 'resource_grant': False},
            'PORTFOLIO_APPROVAL_BINDING_DRIFT')
    if approved:
        require(row['status'] == 'APPROVED' and row['decision'].get('approved_contract_sha256') == portfolio['sha256'],
                'PORTFOLIO_APPROVAL_REQUIRED')
    return row


def _parent_contract(conn, rid, body, selected, global_objectives, seeds):
    item = body.model_dump(mode='json')
    catalogs = {c['artifact_id']: c for c in selected['catalog_bindings']}
    pin = catalogs.get(str(body.catalog_artifact_id))
    require(pin, 'PORTFOLIO_CATALOG_NOT_BOUND_TO_SELECTED_PARENT')
    row, catalog = registered_catalog(conn, body.catalog_artifact_id, rid)
    require(row['sha256'] == pin['sha256'] and digest(catalog['source_binding']) == pin['source_binding_sha256'],
            'PORTFOLIO_CATALOG_DRIFT')
    allowed = set(body.allowed_edit_maps)
    require(allowed <= set(pin['editable_maps']), 'EDIT_MAP_OUTSIDE_QUALIFIED_PARENT_CATALOG')
    entries = [e for e in catalog['entries'] if e.get('chemical_status') == 'QUALIFIED'
               and e.get('novelty_status') == 'NOT_IN_BOUND_INDEX' and e.get('edited_maps')
               and set(e['edited_maps']) <= allowed and e.get('validation', {}).get('status') == 'PASS'
               and e['validation'].get('source_stereo_preservation', {}).get('status') == 'PASS'
               and e['validation'].get('identity_roundtrip', {}).get('status') == 'PASS']
    require(entries, 'NO_QUALIFIED_EDIT_IN_ALLOWED_REGION')
    targets = []
    for policy_id in sorted(body.target_policy_ids):
        from .prospective_protocols import load_frozen
        protocol = load_frozen(conn, rid, policy_id)
        require(protocol and list(protocol['seeds']) == seeds and str(protocol['research_id']) == str(rid),
                'PORTFOLIO_PROTOCOL_SEED_OR_OWNER_MISMATCH')
        targets.append({'id': policy_id, 'sha256': digest(protocol), **{k: protocol[k] for k in
            ('accession', 'isoform', 'construct_sha256', 'construct_sequence_sha256','msa_sha256', 'mapping_sha256', 'protocol_sha256',
             'sequence_sha256', 'binding_region')}})
    batch_sha = c_qualification = None
    if body.batch_id:
        batch = get_batch(conn, body.batch_id, lock=True)
        frozen = batch['contract']
        require(batch['research_id'] == rid or str(batch['research_id']) == str(rid), 'BATCH_RESEARCH_MISMATCH')
        require(batch['status'] == 'PREPARED' and not batch['run_id'] and not batch['approval_id']
                and not any(frozen.get(k) for k in ('research_root_id', 'conditional_execution', 'minimal_loop'))
                and not conn.execute('SELECT 1 FROM syncraft_batch_attempts WHERE batch_id=%s', (batch['id'],)).fetchone(),
                'PORTFOLIO_REQUIRES_FRESH_UNSTARTED_BATCH')
        require(frozen.get('parent_registered_molecule_id') == str(body.molecule_id)
                and frozen.get('catalog_artifact_id') == str(body.catalog_artifact_id)
                and frozen.get('catalog_sha256') == pin['sha256'] and list(frozen['allowed_modes']) == body.modes
                and (C not in body.modes or frozen.get('c_qualification')), 'BATCH_PARENT_OR_MODE_MISMATCH')
        c_qualification = frozen.get('c_qualification')
        batch_sha = batch['contract_sha256']
    objectives = [x if isinstance(x,str) else x['objective'] for x in global_objectives+item['objectives']]
    needs_profile=any(k in ENDPOINTS and ENDPOINTS[k].evaluator=='ADMET-AI' for k in objectives)
    profile=catalog_profile_dto(conn,row,catalog) if needs_profile else None
    try:
        plan = freeze_parent_objectives(global_objectives,item['objectives'],catalog=catalog,entries=entries,
                                       modes=body.modes,c_qualification=c_qualification,profile=profile)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None
    if body.batch_id:
        require(plan['generation_ready'], 'OBJECTIVE_GENERATION_TOOL_NOT_QUALIFIED')
    return {**item, 'schema': 'PortfolioParent.v1', 'identity_hash': selected['identity_hash'],
        'display_name': selected['display_name'],
        'full_inchikey': selected['full_inchikey'], 'canonical_isomeric_smiles': selected['canonical_isomeric_smiles'],
        'source_record_id': selected['source_record_id'], 'catalog': pin,
        'catalog_parent_identity_hash': catalog['source_binding']['parent_identity_hash'],
        'permitted_catalog_entries':plan['eligible_catalog_entries'],
        'permitted_anchor_maps': sorted({e['anchor_map'] for e in entries if e.get('anchor_map')}),
        'effective_objectives': plan['objectives'], 'objective_plan':plan,'objective_editing_ready':plan['generation_ready'],
        'targets': targets, 'batch_sha256': batch_sha}


def prepare(conn, research_id, body):
    assert_research(conn, research_id)
    decision = conn.execute('SELECT * FROM candidate_selection_decisions WHERE id=%s AND research_id=%s',
                            (body.selection_decision_id, research_id)).fetchone()
    require(decision and digest(decision['payload']) == decision['sha256'], 'PORTFOLIO_SELECTION_NOT_REGISTERED')
    view = collection(conn, research_id, decision['source_id'], decision['stage'])
    require(view['latest_decision']['id'] == str(decision['id'])
            and view['source']['snapshot_id'] == decision['snapshot_id'], 'PORTFOLIO_SELECTION_STALE')
    require(set(decision['payload']['selected_ids']) == {str(p.molecule_id) for p in body.parents},
            'PORTFOLIO_PARENT_SET_MUST_MATCH_FROZEN_SELECTION')
    selected = {r['molecule_id']: r for r in decision['payload']['selected_parents']}
    template = body.model_dump(mode='json')['global_objectives']
    parents = [_parent_contract(conn, research_id, p, selected[str(p.molecule_id)], template, body.seeds)
               for p in sorted(body.parents, key=lambda p: p.molecule_id)]
    if body.supersedes_id:
        _get(conn, research_id, body.supersedes_id)
    planned = sum(len(p['targets']) * len(body.seeds) * p['max_evaluated'] for p in parents)
    limits = body.limits.model_dump(mode='json')
    contract = {'schema': 'OptimizationPortfolio.v1', 'research_id': str(research_id),
                'decision_id': str(decision['id']), 'decision_sha256': decision['sha256'], 'snapshot_id': decision['snapshot_id'],
                'stage': decision['stage'], 'supersedes_id': str(body.supersedes_id) if body.supersedes_id else None,
                'global_objectives': template, 'parents': parents, 'seeds': body.seeds, 'limits': limits,
                'evaluation_upper_bound_before_reuse': planned, 'scientific_retries': 0,
                'evaluation_selection':'FIRST_DISTINCT_QC_ACCEPTED_PER_PARENT_IN_ATTEMPT_ORDER',
                'stop_conditions': ['NO_QUALIFIED_EDITS', 'BUDGET_EXHAUSTED', 'UNKNOWN_RECONCILE', 'SOURCE_OR_QC_HOLD']}
    sha = digest(contract)
    conn.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', ('portfolio:' + sha,))
    old = conn.execute('SELECT * FROM optimization_portfolios WHERE research_id=%s AND sha256=%s', (research_id, sha)).fetchone()
    if old:
        return status(conn, old)
    for p in parents:
        if p['batch_id']:
            require(not conn.execute('SELECT 1 FROM portfolio_parents WHERE batch_id=%s', (p['batch_id'],)).fetchone(),
                    'BATCH_ALREADY_BOUND_TO_PORTFOLIO')
    pid, approval_id = new_id(), new_id()
    scope = {'portfolio_id': pid, 'research_id': str(research_id), 'contract_sha256': sha, 'resource_grant': False}
    conn.execute("INSERT INTO approvals(id,kind,status,scope) VALUES(%s,'OPTIMIZATION_PORTFOLIO','PENDING',%s)",
                 (approval_id, json_value(scope)))
    row = conn.execute('INSERT INTO optimization_portfolios(id,research_id,decision_id,approval_id,supersedes_id,contract,sha256) '
                       'VALUES(%s,%s,%s,%s,%s,%s,%s) RETURNING *',
                       (pid, research_id, decision['id'], approval_id, body.supersedes_id, json_value(contract), sha)).fetchone()
    for p in parents:
        conn.execute('INSERT INTO portfolio_parents(portfolio_id,molecule_id,batch_id,payload,sha256) VALUES(%s,%s,%s,%s,%s)',
                     (pid, p['molecule_id'], p['batch_id'], json_value(p), digest(p)))
    return status(conn, row)


def approve(conn, research_id, pid, body):
    portfolio = _get(conn, research_id, pid, lock=True)
    row = _approval(conn, portfolio)
    require(portfolio['sha256'] == body.contract_sha256, 'PORTFOLIO_APPROVAL_HASH_MISMATCH')
    if row['status'] == 'PENDING':
        conn.execute("UPDATE approvals SET status='APPROVED',decision=%s WHERE id=%s",
                     (json_value({'decision': 'APPROVE', 'approved_contract_sha256': body.contract_sha256,
                                  'external_resource_grant': False}), row['id']))
    else:
        _approval(conn, portfolio, approved=True)
    return status(conn, portfolio)


def start_approved_parents(conn, db, portfolio):
    """Single activation consumes previously issued exact grants. No new grant is minted."""
    from ..providers.base import ProviderDisabled
    from .syncraft_batch import root_grant, start_batch
    _approval(conn,portfolio,approved=True)
    outcomes=[]
    for parent in sorted(portfolio['contract']['parents'], key=lambda p:p.get('batch_id') or ''):
        bid = parent['batch_id']
        if not bid or not parent['objective_editing_ready']:
            outcomes.append({'parent_id':parent['molecule_id'],'state':'HOLD','reason':'QUALIFIED_BOUND_BATCH_REQUIRED'})
            continue
        try:
            with conn.transaction():
                batch=get_batch(conn,bid)
                ids=conn.execute("""SELECT id FROM approvals WHERE kind='SYNCRAFT_BATCH' AND status='APPROVED'
                    AND run_id=%s AND scope->>'batch_id'=%s AND scope->>'contract_sha256'=%s""",
                    (batch['source_run_id'],bid,batch['contract_sha256'])).fetchall()
                require(len(ids)==1,'UNIQUE_EXISTING_EXACT_PROVIDER_GRANT_REQUIRED')
                grant=root_grant(conn,batch,ids[0]['id'])
                require(portfolio['contract']['limits']['provider_calls']>0,'PORTFOLIO_PROVIDER_BUDGET_EXHAUSTED')
                result=start_batch(conn,db,bid,grant['id'])
            outcomes.append({'parent_id':parent['molecule_id'],'state':result['status'],'batch_id':bid})
        except (ProviderDisabled,HTTPException) as error:
            reason = error.detail if isinstance(error,HTTPException) else str(error)
            outcomes.append({'parent_id':parent['molecule_id'],'state':'HOLD','reason':reason})
    return outcomes


def lock_activation_resources(conn, research_id, portfolio_id):
    # Same ordering as the original Worker: pool, batch, portfolio, run/task.
    # Obtain all member pools first in stable order when activating N parents.
    _get(conn,research_id,portfolio_id)
    conn.execute('''SELECT pool.id FROM provider_budget_pools pool WHERE pool.id IN
       (SELECT b.pool_id FROM syncraft_batches b JOIN portfolio_parents p ON p.batch_id=b.id
        WHERE p.portfolio_id=%s) ORDER BY pool.id FOR UPDATE''',(portfolio_id,)).fetchall()
    conn.execute('''SELECT b.id FROM syncraft_batches b JOIN portfolio_parents p ON p.batch_id=b.id
       WHERE p.portfolio_id=%s ORDER BY b.id FOR UPDATE OF b''',(portfolio_id,)).fetchall()


def status(conn, portfolio):
    approval = _approval(conn, portfolio)
    origins = conn.execute("SELECT parent_id,derivative_record_id,canonical_record_id,identity_hash,ordinal,"
                           "payload->'objective_assessment' AS objective_assessment FROM "
                           'portfolio_child_origins WHERE portfolio_id=%s ORDER BY parent_id,ordinal',
                           (portfolio['id'],)).fetchall()
    evaluations = conn.execute('''SELECT b.parent_id,b.derivative_record_id,b.task_id,b.evaluation_key,t.status
        FROM portfolio_evaluation_bindings b JOIN tasks t ON t.id=b.task_id
        WHERE b.portfolio_id=%s ORDER BY b.parent_id,b.evaluation_key''', (portfolio['id'],)).fetchall()
    parents, holds = [], set()
    for parent in portfolio['contract']['parents']:
        batch = get_batch(conn, parent['batch_id']) if parent['batch_id'] else None
        pid = parent['molecule_id']
        reason = None
        if not parent['objective_editing_ready']:
            reason = 'OBJECTIVE_GENERATION_TOOL_NOT_QUALIFIED'
        elif not batch:
            reason = 'BOUND_GENERATION_BATCH_REQUIRED'
        elif not batch['approval_id']:
            reason = 'SEPARATE_EXACT_PROVIDER_GRANT_REQUIRED'
        elif batch['stop_reason']:
            reason = batch['stop_reason']
        if reason:
            holds.add(reason)
        paired=[o['objective_assessment'] for o in origins if str(o['parent_id'])==pid and o['objective_assessment']]
        candidate_slots = child_evaluation_previews(conn, portfolio, parent, origins)
        parents.append({**parent, 'batch_status':batch['status'] if batch else None, 'hold_reason':reason,
                        'evaluation_previews':candidate_slots,
                        'tradeoffs':derivative_tradeoffs(paired) if paired else None,
                        'registered_origins':sum(str(o['parent_id']) == pid for o in origins),
                        'bound_evaluations':sum(str(e['parent_id']) == pid for e in evaluations)})
    return serializable({'id':portfolio['id'], 'approval_id':approval['id'], 'sha256':portfolio['sha256'],
                         'contract':portfolio['contract'], 'status':approval['status'], 'parents':parents,
                         'lineages':origins, 'evaluations':evaluations, 'resource_holds':sorted(holds)})


def child_evaluation_previews(conn, portfolio, parent, origins):
    """Resolve actual cold-start child IDs through the existing LOCAL_PROFILE input.

    Selecting the first N accepted identities (approval-frozen reception order)
    compiles W4's existing zero-reservation slot preview; binding for execution
    still requires the same original approval and admission as any D2 task.
    """
    from .prospective_protocols import SlotPreview, compile_slots
    previews, seen = [], set()
    for origin in origins:
        if str(origin['parent_id'])!=parent['molecule_id'] or origin['identity_hash'] in seen:
            continue
        if len(seen)>=parent['max_evaluated']:
            break
        seen.add(origin['identity_hash'])
        ids = conn.execute('''SELECT m.id FROM molecules m JOIN runs r ON r.input_batch_id=m.batch_id
            JOIN derivative_records d ON d.id=r.parameters->>'derivative_record_id'
            WHERE r.research_id=%s AND d.research_id=r.research_id AND d.id=%s AND r.recipe='LOCAL_PROFILE'
              AND m.identity->>'full_inchikey'=d.payload->'product_identity'->>'full_inchikey'
              AND m.identity->>'canonical_isomeric_smiles'=d.payload->'product_identity'->>'canonical_isomeric_smiles'
            ORDER BY m.id''',(portfolio['research_id'],origin['canonical_record_id'])).fetchall()
        if len(ids)!=1:
            previews.append({'derivative_record_id':origin['derivative_record_id'],'status':'HOLD',
                             'reason':'REGISTERED_UNIQUE_LOCAL_CHILD_INPUT_REQUIRED'})
            continue
        opts=SlotPreview(molecule_ids=[ids[0]['id']],maximum_job_seconds=portfolio['contract']['limits']['per_job_seconds'])
        for target in parent['targets']:
            try:
                compiled=compile_slots(conn,portfolio['research_id'],target['id'],opts)
                entry={'derivative_record_id':origin['derivative_record_id'],'target_policy_id':target['id'],'status':'INPUTS_COMPILED',
                       'preview':compiled,'execution_authorized':False}
                run=conn.execute("""SELECT id,status FROM runs WHERE research_id=%s AND target_policy_id=%s
                      AND parameters->>'portfolio_id'=%s AND parameters->>'portfolio_child_hash'=%s""",
                      (portfolio['research_id'],target['id'],str(portfolio['id']),origin['identity_hash'])).fetchone()
                if run:
                    entry.update(evaluation_run_id=str(run['id']),worker_run_status=run['status'])
                previews.append(entry)
            except HTTPException as error:
                previews.append({'derivative_record_id':origin['derivative_record_id'],'target_policy_id':target['id'],
                                 'status':'HOLD','reason':error.detail})
    return previews


def scope_for_batch(conn, batch):
    parent = conn.execute('SELECT * FROM portfolio_parents WHERE batch_id=%s', (batch['id'],)).fetchone()
    if parent is None:
        return None
    portfolio = _get(conn, batch['research_id'], parent['portfolio_id'], lock=True)
    _approval(conn, portfolio, approved=True)
    p = parent['payload']
    require(p in portfolio['contract']['parents'] and digest(p) == parent['sha256']
            and p['batch_sha256'] == batch['contract_sha256'] == digest(batch['contract'])
            and p['molecule_id'] == batch['contract']['parent_registered_molecule_id'],
            'PORTFOLIO_BATCH_OR_PARENT_DRIFT')
    return portfolio, p


def advance_profiled_children(conn, research_id, canonical_record_id):
    """After verified local identity publication, compile the original queue once per child and policy."""
    from .prospective_execution import PrepareSlots, prepare as prepare_slots, confirm
    rows=conn.execute("""SELECT DISTINCT o.portfolio_id FROM portfolio_child_origins o
        JOIN optimization_portfolios p ON p.id=o.portfolio_id
        WHERE o.canonical_record_id=%s AND p.research_id=%s ORDER BY o.portfolio_id""",
        (canonical_record_id,research_id)).fetchall()
    for row in rows:
        portfolio=_get(conn,research_id,row['portfolio_id'],lock=True)
        if _approval(conn,portfolio)['status']!='APPROVED':
            continue
        _approval(conn,portfolio,approved=True)
        origins=conn.execute("""SELECT * FROM portfolio_child_origins WHERE portfolio_id=%s
            ORDER BY parent_id,ordinal,derivative_record_id""",(portfolio['id'],)).fetchall()
        limits=portfolio['contract']['limits']
        for parent in portfolio['contract']['parents']:
            for item in child_evaluation_previews(conn,portfolio,parent,origins):
                if item['status']!='INPUTS_COMPILED':
                    continue
                origin=next(o for o in origins if str(o['parent_id'])==parent['molecule_id']
                            and o['derivative_record_id']==item['derivative_record_id'])
                if origin['canonical_record_id']!=canonical_record_id:
                    continue
                pid=item['preview']['policy_id']
                # Two parents can independently support the same child. Execution is shared while all origins remain.
                if conn.execute("""SELECT 1 FROM runs WHERE research_id=%s AND target_policy_id=%s
                    AND parameters->>'portfolio_id'=%s AND parameters->>'portfolio_child_hash'=%s""",
                    (research_id,pid,str(portfolio['id']),origin['identity_hash'])).fetchone():
                    continue
                ids={s['molecule_id'] for s in item['preview']['items']}
                require(len(ids)==1,'PORTFOLIO_REGISTERED_CHILD_AMBIGUOUS')
                if len(item['preview']['items'])>limits['gpu_jobs']:
                    continue
                request=PrepareSlots(molecule_ids=list(ids),maximum_jobs=limits['gpu_jobs'],
                             maximum_job_seconds=limits['per_job_seconds'],maximum_total_seconds=limits['gpu_seconds'])
                linkage={'portfolio_id':str(portfolio['id']),'portfolio_parent_id':parent['molecule_id'],
                         'portfolio_derivative_id':origin['derivative_record_id'],'portfolio_target_policy_id':pid,
                         'portfolio_child_hash':origin['identity_hash']}
                scope=prepare_slots(conn,research_id,pid,request,lineage=linkage)
                confirm(conn,research_id,pid,scope['run_id'],scope['scope_sha256'],from_portfolio=True)


def observe_profiled_children(conn, research_id, canonical_record_id, source_run_id):
    """A downstream scope HOLD must not roll back valid chemistry or a CPU artifact."""
    from .db import event
    try:
        with conn.transaction():
            advance_profiled_children(conn,research_id,canonical_record_id)
    except (HTTPException,ValueError,OSError) as exc:
        reason=exc.detail if isinstance(exc,HTTPException) and isinstance(exc.detail,str) else 'REGISTERED_INPUT_BINDING_UNAVAILABLE'
        event(conn,source_run_id,'PORTFOLIO_CHILD_EVALUATION_HOLD',{'canonical_record_id':canonical_record_id,'reason':reason})


def scoped_choices(conn, batch, catalog, mode):
    scope = scope_for_batch(conn, batch)
    if not scope:
        return catalog, None
    portfolio, parent = scope
    limits = portfolio['contract']['limits']
    stats = conn.execute('''SELECT count(*) AS total,count(*) FILTER (WHERE a.batch_id=%s) AS here
        FROM syncraft_batch_attempts a JOIN portfolio_parents p ON p.batch_id=a.batch_id
        WHERE p.portfolio_id=%s''', (batch['id'], portfolio['id'])).fetchone()
    accepted = conn.execute('SELECT count(DISTINCT identity_hash) AS n FROM portfolio_child_origins '
                            'WHERE portfolio_id=%s AND parent_id=%s', (portfolio['id'], parent['molecule_id'])).fetchone()['n']
    if stats['here'] >= parent['max_generated'] or stats['total'] >= limits['max_candidates']:
        return catalog, 'PORTFOLIO_GENERATION_LIMIT'
    if accepted >= parent['max_accepted']:
        return catalog, 'PORTFOLIO_PARENT_ACCEPTANCE_LIMIT'
    if mode not in parent['modes'] or not parent['objective_editing_ready']:
        return catalog, 'PORTFOLIO_GENERATION_MODE_OR_OBJECTIVE_NOT_QUALIFIED'
    if mode == C:
        # The deployed C adapter reads a pinned historical mapped parent; an
        # independent per-parent region compiler is required for prospective C.
        return catalog, 'PORTFOLIO_C_PARENT_AND_REGION_QUALIFICATION_REQUIRED'
    entries = [e for e in catalog['entries'] if e['catalog_entry_id'] in parent['permitted_catalog_entries']]
    objective={'mode':'PROPERTY','objective_plan_sha256':parent['objective_plan']['sha256'],
               'objectives':[{k:row[k] for k in ('objective','direction','role','minimum_improvement','endpoint','unit')}
                             for row in parent['objective_plan']['capabilities']]}
    return {**catalog, 'entries':entries,'_portfolio_request_objective':objective}, None if entries else 'NO_QUALIFIED_EDITS'


def guard_provider_reservation(conn, batch, amount):
    scope = scope_for_batch(conn, batch)
    if not scope:
        return
    portfolio, _ = scope
    limits = portfolio['contract']['limits']
    # Executed inside SharedBudgetLedger.reserve while its pool row is locked.
    # The portfolio lock serializes requests from different member pools.
    rows = conn.execute('''SELECT c.status,c.actual_usd,c.reserved_usd FROM provider_budget_calls c
        JOIN portfolio_parents p ON p.batch_id=c.batch_id WHERE p.portfolio_id=%s''', (portfolio['id'],)).fetchall()
    require(all(r['status'] == 'CONFIRMED' for r in rows), 'PORTFOLIO_PENDING_RECEIPT_NO_NEW_CALL')
    require(len(rows) < limits['provider_calls']
            and sum((r['actual_usd'] for r in rows), Decimal(0)) + Decimal(str(amount)) <= Decimal(limits['provider_usd']),
            'PORTFOLIO_PROVIDER_BUDGET_EXHAUSTED')


def verify_selection_response(conn, batch, attempt, local):
    scope = scope_for_batch(conn, batch)
    if not scope or (local.get('validation') or {}).get('status') != 'PASS':
        return local
    _, parent = scope
    offered = attempt['binding']['request']['data'].get('catalog_choices', [])
    vid = local.get('catalog_entry_id')
    validation = local['validation']
    exact = (attempt['mode'] == B and vid in parent['permitted_catalog_entries']
             and any(c['catalog_entry_id'] == vid and c['entry_sha256'] == validation.get('entry_sha256') for c in offered)
             and validation.get('source_binding_sha256') == parent['catalog']['source_binding_sha256']
             and local.get('parent_identity_hash') == parent['catalog_parent_identity_hash']
             and local.get('parent_full_inchikey') == parent['full_inchikey'])
    if exact:
        return local
    # Keep the confirmed paid receipt and register its rejected proposal in the
    # existing batch lifecycle. Never give an unoffered edit an accepted ID.
    reason = 'PORTFOLIO_RESPONSE_OUTSIDE_FROZEN_EDIT_SCOPE'
    return {**local,'operations':None, 'reason':reason,'validation':{'status':'HOLD','error_code':reason}}


def bind_child(conn, batch, attempt, outcome):
    scope = scope_for_batch(conn, batch)
    if not scope or outcome.get('status') not in {'QUALIFIED_FOR_EVALUATION','DUPLICATE_IDENTITY'}:
        return None
    portfolio, parent = scope
    old = conn.execute('SELECT * FROM portfolio_child_origins WHERE batch_id=%s AND ordinal=%s',
                       (batch['id'],attempt['ordinal'])).fetchone()
    if old:
        require(old['derivative_record_id'] == outcome['derivative_record_id'] and digest(old['payload']) == old['sha256'],
                'PORTFOLIO_CHILD_BINDING_CONFLICT')
        return old['payload']
    confirmed = conn.execute('''SELECT a.request_sha256,a.status,a.outcome,a.binding,c.receipt,c.status AS cost_status
        FROM syncraft_batch_attempts a JOIN provider_budget_calls c ON c.request_id=a.request_id AND c.batch_id=a.batch_id
        WHERE a.batch_id=%s AND a.ordinal=%s''',(batch['id'],attempt['ordinal'])).fetchone()
    require(confirmed and confirmed['status']=='PROCESSED' and confirmed['cost_status']=='CONFIRMED'
            and confirmed['outcome']['derivative_record_id']==outcome['derivative_record_id']
            and digest(confirmed['binding']['request']) == confirmed['request_sha256'] == attempt['request_sha256'],
            'PORTFOLIO_PROCESSED_CONFIRMED_ATTEMPT_REQUIRED')
    record = conn.execute('SELECT payload FROM derivative_records WHERE id=%s AND research_id=%s',
                          (outcome['derivative_record_id'],portfolio['research_id'])).fetchone()
    require(record, 'PORTFOLIO_REGISTERED_PRODUCT_REQUIRED')
    r = record['payload']
    require(r['derivative_record_id']=='derivative-'+digest({k:v for k,v in r.items() if k!='derivative_record_id'})
            and r['batch_id']==str(batch['id']) and r['parent_id']==parent['molecule_id']
            and r['parent_identity_hash']==parent['catalog_parent_identity_hash']
            and r['mode']=='REGISTERED_PRODUCTION' and r['provider_receipt']=={k:v for k,v in confirmed['receipt'].items() if k!='content'}
            and r['status']==outcome['status'], 'PORTFOLIO_PARENT_OR_RECEIPT_MISMATCH')
    validation, identity = r['validation'], r['product_identity']
    require(validation['status']=='PASS' and validation.get('identity_roundtrip',{}).get('status')=='PASS'
            and validation.get('source_stereo_preservation',{}).get('scope')=='ALL_SOURCE_DEFINED_STEREO_PRESERVED'
            and validation['source_stereo_preservation'].get('status')=='PASS' and validation['identity']==identity
            and validation['operations']==r['operations'] and validation['catalog_entry_id'] in parent['permitted_catalog_entries']
            and is_sha256(identity.get('identity_hash')) and identity.get('full_inchikey') and identity.get('canonical_isomeric_smiles'),
            'PORTFOLIO_CHILD_CHEMICAL_QC_REQUIRED')
    offered=confirmed['binding']['request'].get('data',{}).get('catalog_choices',[])
    require(confirmed['binding']['request'].get('data',{}).get('mode')==B
            and any(e['catalog_entry_id']==validation['catalog_entry_id'] and e['entry_sha256']==validation.get('entry_sha256') for e in offered)
            and validation.get('source_binding_sha256')==parent['catalog']['source_binding_sha256'],
            'PORTFOLIO_ACCEPTED_EDIT_NOT_IN_FROZEN_REQUEST')
    canonical = conn.execute('''SELECT d.* FROM derivative_identity_claims c JOIN derivative_records d ON d.id=c.derivative_record_id
        WHERE c.research_id=%s AND c.identity_hash=%s''',(portfolio['research_id'],identity['identity_hash'])).fetchone()
    if not canonical:
        # Some duplicates match a pre-existing input with no derivative claim.
        # Its original derivative_records row remains a provenance receipt.
        return None
    reference = canonical['payload'].get('product_identity',{})
    require(canonical['payload']['status']=='QUALIFIED_FOR_EVALUATION' and all(reference.get(k)==identity[k] for k in
            ('identity_hash','full_inchikey','canonical_isomeric_smiles')), 'PORTFOLIO_CANONICAL_CHILD_MISMATCH')
    previous = conn.execute('SELECT DISTINCT identity_hash FROM portfolio_child_origins WHERE portfolio_id=%s AND parent_id=%s',
                            (portfolio['id'],parent['molecule_id'])).fetchall()
    require(identity['identity_hash'] in {p['identity_hash'] for p in previous} or len(previous)<parent['max_accepted'],
            'PORTFOLIO_PARENT_ACCEPTANCE_LIMIT')
    payload = {'schema':'PortfolioChildOrigin.v1','parent_id':parent['molecule_id'],'portfolio_sha256':portfolio['sha256'],
               'batch_id':str(batch['id']), 'ordinal':attempt['ordinal'],'derivative_record_id':r['derivative_record_id'],
               'canonical_record_id':canonical['id'],'identity':identity,'request_sha256':attempt['request_sha256'],
               'catalog_entry_id':validation['catalog_entry_id'],'scientific_qc_sha256':digest(validation),
               'objective_assessment':assess_registered_derivative(parent['objective_plan'],r)}
    conn.execute('''INSERT INTO portfolio_child_origins(portfolio_id,parent_id,derivative_record_id,canonical_record_id,
        identity_hash,batch_id,ordinal,payload,sha256) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)''',
        (portfolio['id'],parent['molecule_id'],r['derivative_record_id'],canonical['id'],identity['identity_hash'],
         batch['id'],attempt['ordinal'],json_value(payload),digest(payload)))
    if parent['max_evaluated']:
        observe_profiled_children(conn,batch['research_id'],canonical['id'],batch['run_id'] or batch['source_run_id'])
    return payload


def guard_gpu_capacity(rows, limits, max_seconds):
    require(type(max_seconds) is int and 0 < max_seconds <= limits['per_job_seconds'],
            'PORTFOLIO_SINGLE_JOB_TIME_LIMIT')
    seconds = Decimal(0)
    for row in rows:
        state = row['state']
        # A committed intent may precede adapter registration. This and any
        # unconfirmed outcome consume the existing concurrency position.
        require(state in {'COMPLETED','FAILED','CANCELLED'}, 'PORTFOLIO_PENDING_GPU_INTENT_OR_UNKNOWN')
        elapsed = (row['receipt'] or {}).get('elapsed_seconds')
        try:
            value = Decimal(str(elapsed if elapsed is not None else row['max_seconds']))
        except (InvalidOperation,ValueError):
            raise HTTPException(409,'PORTFOLIO_SETTLEMENT_INVALID') from None
        require(value.is_finite() and value >= 0, 'PORTFOLIO_SETTLEMENT_INVALID')
        seconds += value
    require(len(rows) < limits['gpu_jobs'] and seconds + max_seconds <= limits['gpu_seconds'],
            'PORTFOLIO_GPU_SCOPE_EXHAUSTED')


def validate_child_job(spec, identity, policy, mapping, seeds, requested_seed):
    from ..scientific.contracts import ResidueMappingManifest
    require(spec.get('molecule',{}).get('inchikey')==identity['full_inchikey']
            and spec['molecule'].get('isomeric_smiles')==identity['canonical_isomeric_smiles'],
            'PORTFOLIO_JOB_LIGAND_MISMATCH')
    try:
        region=spec['binding_region']['required_residues']
        msa=spec['msa']
        # The scientific freeze hashes the producer receipt. The original cloud
        # contract additionally pins its one fixed package-relative raw MSA path.
        from ..scientific.cloud_job_contract import RAW_MSA_V2
        staged=msa.get('raw_relative_path')==RAW_MSA_V2
        frozen_msa={k:v for k,v in msa.items() if k!='raw_relative_path'} if staged else msa
        valid=(type(spec['seed']) is int and spec['seed']==requested_seed and requested_seed in seeds
               and all(spec['target'].get(k)==policy[k] for k in ('accession','isoform','sequence_sha256'))
               and digest(spec['construct'])==policy['construct_sha256']
               and spec['construct']['sequence_sha256']==policy['construct_sequence_sha256']
               and digest(frozen_msa)==policy['msa_sha256'] and spec['mapping_manifest']==mapping
               and spec['mapping_sha256']==ResidueMappingManifest(**mapping).sha256
               and sorted(x.get('canonical_position',x.get('canonical')) for x in region)==sorted(policy['binding_region'])
               and digest(spec['protocol'])==policy['protocol_sha256'])
    except (KeyError,TypeError,ValueError):
        valid=False
    require(valid,'PORTFOLIO_JOB_SCIENTIFIC_BINDING_MISMATCH')


def require_first_seed(conn, portfolio_id, identity_hash, policy, seed):
    if seed==17:
        return
    rows=conn.execute('''SELECT b.scientific_key,t.run_id,t.node_key,e.remote_id
        FROM portfolio_evaluation_bindings b JOIN portfolio_child_origins o USING(portfolio_id,parent_id,derivative_record_id)
        JOIN tasks t ON t.id=b.task_id JOIN external_jobs e ON e.task_id=t.id AND e.provider='CLOUD_BOLTZ'
        WHERE b.portfolio_id=%s AND o.identity_hash=%s AND b.payload->>'policy_id'=%s AND b.payload->>'seed'='17'
          AND t.status='COMPLETED' ''',(portfolio_id,identity_hash,policy['id'])).fetchall()
    require(len(rows)==1,'PORTFOLIO_QUALIFIED_FIRST_SEED_REQUIRED')
    qualified_first_seed(conn,**rows[0])


def qualified_first_seed(conn, run_id, node_key, remote_id, scientific_key):
    """Read each consumer's own artifact and its exact parent edge."""
    from .artifacts import verified_bytes
    from ..scientific.cloud_identity import execution_identity
    reason='PORTFOLIO_QUALIFIED_FIRST_SEED_REQUIRED'
    state=conn.execute('''SELECT j.mode,j.spec,j.spec_sha256,j.scientific_key,a.state,a.attempt_id
        FROM assign_cloud_jobs j JOIN assign_cloud_attempts a USING(job_id) WHERE j.job_id=%s''',(remote_id,)).fetchall()
    require(len(state)==1 and state[0]['mode']=='REGISTERED_PRODUCTION' and state[0]['state']=='COMPLETED'
            and state[0]['scientific_key']==scientific_key,reason)
    identity={'scientific_key':scientific_key,'job_id':remote_id,'attempt_id':state[0]['attempt_id']}
    original=state[0]['spec']
    require(original.get('seed')==17 and digest(original)==state[0]['spec_sha256']
            and execution_identity(original)==identity,reason)
    previous=None
    for kind,source,status in [('qc','NEW_D2_OUTPUT','ELIGIBLE'),('plip','NEW_D2_SELECTED_POSE_CONTACTS','CONTACT_MAPPING_ELIGIBLE')]:
        rows=conn.execute('''SELECT t.node_key,a.* FROM task_dependencies d
            JOIN tasks t ON t.run_id=d.run_id AND t.node_key=d.node_key
            JOIN artifacts a ON a.run_id=t.run_id AND a.execution_id=t.execution_id AND a.id::text=t.result->>'artifact_id'
            WHERE d.run_id=%s AND d.depends_on=%s AND t.kind=%s AND t.status='COMPLETED'
            AND t.parameters->>'seed'='17' AND a.kind='SCIENTIFIC_NODE_RESULT' ''',(run_id,node_key,kind)).fetchall()
        require(len(rows)==1,reason)
        row=rows[0]
        item=json.loads(verified_bytes(row))
        require(item.get('source_class')==source and item.get('scientific_status')==status and item.get('historical_fallback') is False
                and item.get('binding')==identity and (item.get('new_prediction_claim') is True if kind=='qc'
                else item.get('new_prediction_claim') is False and item.get('parent_qc_artifact_id')==previous),reason)
        previous,node_key=str(row['id']),row['node_key']


def bind_worker_job(conn, run, task, binding, grant_row):
    """Inside the Worker's fenced transaction, before its original network intent."""
    from .cloud_runtime import validate_approval
    from .external_handoffs import registered_molecule, identity_blockers
    from .independent_target_registry import artifact
    from .prospective_protocols import load_frozen
    from ..scientific.cloud_preflight import scientific_key

    params = task['parameters']
    if not params.get('portfolio_id'):
        require(not run.get('parameters',{}).get('portfolio_id') and not any(k.startswith('portfolio_') for k in params), 'PORTFOLIO_WORKER_BINDING_INCOMPLETE')
        return None
    validate_approval(grant_row, run, task, binding)
    rid = run['research_id']
    portfolio = _get(conn,rid,params['portfolio_id'],lock=True)
    _approval(conn, portfolio, approved=True)
    parent = next((p for p in portfolio['contract']['parents'] if p['molecule_id']==params.get('portfolio_parent_id')),None)
    require(parent, 'PORTFOLIO_PARENT_NOT_APPROVED')
    origin = conn.execute('SELECT * FROM portfolio_child_origins WHERE portfolio_id=%s AND parent_id=%s '
                          'AND derivative_record_id=%s',(portfolio['id'],parent['molecule_id'],params.get('portfolio_derivative_id'))).fetchone()
    require(origin and digest(origin['payload'])==origin['sha256'], 'PORTFOLIO_CHILD_NOT_REGISTERED')
    ordered=conn.execute('''SELECT identity_hash,min(ordinal) AS first_ordinal FROM portfolio_child_origins
        WHERE portfolio_id=%s AND parent_id=%s GROUP BY identity_hash ORDER BY first_ordinal,identity_hash LIMIT %s''',
        (portfolio['id'],parent['molecule_id'],parent['max_evaluated'])).fetchall()
    require(origin['identity_hash'] in {r['identity_hash'] for r in ordered},'PORTFOLIO_PARENT_EVALUATION_LIMIT')
    identity = origin['payload']['identity']
    molecule = registered_molecule(conn,rid,params.get('registry_molecule_id',params.get('molecule_id')))
    require(not identity_blockers(conn,molecule) and all(molecule['identity'].get(k)==identity[k] for k in
            ('full_inchikey','canonical_isomeric_smiles')),
            'PORTFOLIO_WORKER_LIGAND_REGISTRY_MISMATCH')
    spec=binding.spec
    policy=next((t for t in parent['targets'] if t['id']==params.get('portfolio_target_policy_id')),None)
    require(policy and run['target_policy_id']==policy['id'], 'PORTFOLIO_TARGET_NOT_APPROVED')
    protocol=load_frozen(conn,rid,policy['id'])
    require(digest(protocol)==policy['sha256'],'PORTFOLIO_FROZEN_POLICY_MISMATCH')
    from .prospective_execution import verify_execution_policy
    verify_execution_policy(conn,run,task,binding,protocol)
    mapping = json.loads(artifact(conn,rid,protocol['source_bindings']['mapping'])[1])
    validate_child_job(spec,identity,policy,mapping,portfolio['contract']['seeds'],params.get('seed'))
    skey=scientific_key(spec)
    selection_key=digest({'full_inchikey':identity['full_inchikey'],'smiles':identity['canonical_isomeric_smiles'],
                          'target_policy_sha256':policy['sha256'],'seed':spec['seed']})
    conn.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', ('scientific:'+skey,))
    existing=conn.execute('SELECT * FROM portfolio_evaluation_bindings WHERE task_id=%s OR scientific_key=%s '
                          'OR (portfolio_id=%s AND evaluation_key=%s)', (task['id'],skey,portfolio['id'],selection_key)).fetchall()
    if existing:
        require(len(existing)==1 and existing[0]['portfolio_id']==portfolio['id']
                and str(existing[0]['task_id'])==str(task['id']) and existing[0]['scientific_key']==skey
                and existing[0]['payload']['job_spec_sha256']==digest(spec),'PORTFOLIO_EXISTING_SLOT_RECONCILE_OR_REUSE')
        return existing[0]['payload']
    if spec['seed']!=17 and binding.batch_manifest.get('reused_first_seeds'):
        from .prospective_seed_reuse import completed_gates
        from ..scientific.cloud_job_contract import seed_reuse_sha256
        refs=[r for r in binding.batch_manifest['reused_first_seeds'] if r['registered_molecule_id']==params['molecule_id']
              and r['target_accession']==spec['target']['accession']]
    else:
        refs=[]
    if refs:
        require(len(refs)==1 and refs==completed_gates(conn,rid,policy['id'],params['registry_molecule_id'],[run['id']])
                and refs[0]['scientific_contract_sha256']==seed_reuse_sha256(spec),'PORTFOLIO_VALIDATION_REUSE_MISMATCH')
    else:
        require_first_seed(conn,portfolio['id'],origin['identity_hash'],policy,spec['seed'])
    require(not conn.execute('SELECT 1 FROM assign_cloud_jobs WHERE scientific_key=%s',(skey,)).fetchone(),
            'EXISTING_SCIENTIFIC_JOB_RECONCILE_OR_REUSE')
    selected = conn.execute('''SELECT DISTINCT o.identity_hash FROM portfolio_evaluation_bindings b
        JOIN portfolio_child_origins o USING(portfolio_id,parent_id,derivative_record_id)
        WHERE b.portfolio_id=%s AND b.parent_id=%s''',(portfolio['id'],parent['molecule_id'])).fetchall()
    require(origin['identity_hash'] in {r['identity_hash'] for r in selected} or len(selected)<parent['max_evaluated'],
            'PORTFOLIO_PARENT_EVALUATION_LIMIT')
    usage = conn.execute('''SELECT b.payload->>'max_seconds' AS max_seconds,a.state,a.receipt
        FROM portfolio_evaluation_bindings b LEFT JOIN external_jobs e ON e.task_id=b.task_id AND e.provider='CLOUD_BOLTZ'
        LEFT JOIN assign_cloud_attempts a ON a.job_id=e.remote_id WHERE b.portfolio_id=%s''',(portfolio['id'],)).fetchall()
    max_seconds=spec['grant']['max_seconds']
    guard_gpu_capacity(usage,portfolio['contract']['limits'],max_seconds)
    payload={'portfolio_sha256':portfolio['sha256'],'child_origin_sha256':origin['sha256'],'policy_id':policy['id'],
             'scientific_key':skey,'evaluation_key':selection_key,'seed':spec['seed'],'job_spec_sha256':digest(spec),
             'existing_approval_id':binding.approval_id,'task_id':str(task['id']),'max_seconds':max_seconds}
    conn.execute('''INSERT INTO portfolio_evaluation_bindings(portfolio_id,parent_id,derivative_record_id,task_id,
        scientific_key,evaluation_key,payload,sha256) VALUES(%s,%s,%s,%s,%s,%s,%s,%s)''',
        (portfolio['id'],parent['molecule_id'],origin['derivative_record_id'],task['id'],skey,selection_key,json_value(payload),digest(payload)))
    return payload


def create_portfolio_router(db, mutate):
    router = APIRouter(prefix='/api/v1/researches/{research_id}/optimization-portfolios')

    @router.get('')
    def index(research_id: UUID):
        with db.transaction() as conn:
            assert_research(conn, research_id)
            rows=conn.execute('SELECT * FROM optimization_portfolios WHERE research_id=%s ORDER BY created_at DESC,id',
                              (research_id,)).fetchall()
            return {'portfolios':[status(conn,row) for row in rows]}

    @router.get('/parent-resources')
    def resources(research_id: UUID, selection_decision_id: UUID):
        from .prospective_protocols import load_frozen
        with db.transaction() as conn:
            choice=conn.execute('SELECT payload,sha256 FROM candidate_selection_decisions WHERE id=%s AND research_id=%s',
                                (selection_decision_id,research_id)).fetchone()
            require(choice and digest(choice['payload'])==choice['sha256'],'PORTFOLIO_SELECTION_NOT_REGISTERED',404)
            prepared=conn.execute('''SELECT b.id,b.contract,b.contract_sha256 FROM syncraft_batches b
                WHERE b.research_id=%s AND b.status='PREPARED' AND b.run_id IS NULL AND b.approval_id IS NULL
                AND NOT EXISTS(SELECT 1 FROM portfolio_parents p WHERE p.batch_id=b.id)
                AND NOT EXISTS(SELECT 1 FROM syncraft_batch_attempts a WHERE a.batch_id=b.id)
                ORDER BY b.id''',(research_id,)).fetchall()
            available={}
            for p in choice['payload']['selected_parents']:
                allowed={c['artifact_id']:c['sha256'] for c in p['catalog_bindings']}
                available[p['molecule_id']]=[{'batch_id':str(b['id']),'catalog_artifact_id':b['contract']['catalog_artifact_id'],
                        'modes':b['contract']['allowed_modes']} for b in prepared
                    if b['contract_sha256']==digest(b['contract'])
                    and not any(b['contract'].get(k) for k in ('research_root_id','conditional_execution','minimal_loop'))
                    and b['contract'].get('parent_registered_molecule_id')==p['molecule_id']
                    and allowed.get(b['contract'].get('catalog_artifact_id'))==b['contract'].get('catalog_sha256')]
            policies=conn.execute("""SELECT id FROM target_policies WHERE status='PROTOCOL_FROZEN'
                AND policy->>'research_id'=%s ORDER BY id""",(str(research_id),)).fetchall()
            targets=[]
            for row in policies:
                target=load_frozen(conn,research_id,row['id'])
                targets.append({'id':row['id'],'accession':target['accession'],'sha256':digest(target),'seeds':target['seeds']})
            return {'selection_decision_id':str(selection_decision_id),'parents':available,'target_policies':targets,
                    'execution_authorized':False}

    @router.post('')
    async def freeze(research_id: UUID, body: PortfolioRequest, request: Request):
        return await mutate(request,lambda conn:prepare(conn,research_id,body))

    @router.get('/{portfolio_id}')
    def read(research_id: UUID, portfolio_id: UUID):
        with db.transaction() as conn:
            return status(conn,_get(conn,research_id,portfolio_id))

    @router.post('/{portfolio_id}/approve')
    async def confirm(research_id: UUID, portfolio_id: UUID, body: Confirm, request: Request):
        def confirm_and_activate(conn):
            lock_activation_resources(conn,research_id,portfolio_id)
            approve(conn,research_id,portfolio_id,body)
            portfolio=_get(conn,research_id,portfolio_id)
            started=start_approved_parents(conn,db,portfolio)
            return {**status(conn,portfolio),'activation':started}
        return await mutate(request,confirm_and_activate)

    @router.post('/{portfolio_id}/activate')
    async def activate(research_id:UUID,portfolio_id:UUID,body:Confirm,request:Request):
        def activate_existing(conn):
            lock_activation_resources(conn,research_id,portfolio_id)
            portfolio=_get(conn,research_id,portfolio_id,lock=True)
            require(portfolio['sha256']==body.contract_sha256,'PORTFOLIO_APPROVAL_HASH_MISMATCH')
            started=start_approved_parents(conn,db,portfolio)
            return {**status(conn,portfolio),'activation':started}
        return await mutate(request,activate_existing)

    return router
