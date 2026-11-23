"""Immutable plans reference existing evidence; planning never creates a Run."""
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field, model_validator

from .db import json_value, new_id, serializable
from .external_handoffs import Strict, assert_research, registered_molecule, source_artifacts, identity_blockers, get_handoff
from ..scientific.contracts import digest


class EvaluationPlanCreate(Strict):
    kind: Literal['B1_SINGLE_SEED', 'FORMAL_C_THREE_SEED']
    molecule_ids: list[UUID] = Field(min_length=1, max_length=100)
    source_artifact_ids: list[UUID] = Field(default_factory=list, max_length=200)
    target_panel_id: str | None = Field(default=None, min_length=1, max_length=200)
    handoff_id: UUID | None = None
    source_bundle_artifact_id: UUID | None = None

    @model_validator(mode='after')
    def unique_selection(self):
        if len(set(self.molecule_ids)) != len(self.molecule_ids):
            raise ValueError('UNIQUE_REGISTERED_MOLECULES_REQUIRED')
        if self.kind == 'B1_SINGLE_SEED' and len(self.molecule_ids) != 1:
            raise ValueError('B1_REQUIRES_ONE_MOLECULE')
        if self.kind == 'FORMAL_C_THREE_SEED' and len(self.molecule_ids) < 2:
            raise ValueError('FORMAL_C_REQUIRES_AT_LEAST_TWO_SOURCE_MOLECULES')
        return self


class EvaluationEvidence(Strict):
    comparison_artifact_ids: list[UUID] = Field(default_factory=list, max_length=200)
    input_audit_artifact_ids: list[UUID] = Field(default_factory=list, max_length=200)
    property_artifact_ids: list[UUID] = Field(default_factory=list, max_length=200)


def create_plan(conn, research_id, body):
    research = assert_research(conn, research_id)
    molecules = [registered_molecule(conn, research_id, identifier) for identifier in sorted(body.molecule_ids, key=str)]
    artifacts = source_artifacts(conn, research_id, body.source_artifact_ids)
    reasons = []
    sources = []
    for molecule in molecules:
        blockers = identity_blockers(conn, molecule)
        sources.append(serializable({k: molecule[k] for k in ('id', 'external_id', 'batch_id', 'source_record_id',
            'input_sha256', 'smiles', 'identity_status', 'identity')} | {'identity_blockers': blockers}))
        reasons.extend(blockers)
    handoff_binding = None
    if body.handoff_id:
        handoff = get_handoff(conn, body.handoff_id)
        if handoff['research_id'] != research_id or handoff['molecule_id'] not in body.molecule_ids:
            raise HTTPException(409, 'HANDOFF_RESEARCH_OR_MOLECULE_MISMATCH')
        if handoff['state'] != 'READY':
            reasons.append('HANDOFF_CONTINUATION_NOT_READY')
        qualification = handoff['qualification'] or {}
        if body.target_panel_id != qualification.get('target_panel_id'):
            reasons.append('HANDOFF_TARGET_PANEL_MISMATCH')
        continuation = conn.execute('SELECT * FROM external_handoff_continuations WHERE handoff_id=%s', (body.handoff_id,)).fetchone()
        if not continuation:
            reasons.append('PERSISTENT_LOCAL_CONTINUATION_REQUIRED')
        handoff_binding = {'handoff_id': str(handoff['id']), 'manifest_sha256': handoff['manifest_sha256'],
                           'continuation': handoff['continuation'], 'state_at_plan_creation': handoff['state']}
    panel_binding = None
    if body.target_panel_id:
        panel = conn.execute('SELECT * FROM target_panels WHERE id=%s AND research_id=%s', (body.target_panel_id, research_id)).fetchone()
        if not panel:
            raise HTTPException(404, 'REGISTERED_TARGET_PANEL_NOT_IN_RESEARCH')
        panel_binding = {'target_panel_id': panel['id'], 'sha256': digest(panel['payload']), 'payload': panel['payload']}
        targets = [t['accession'] for t in panel['payload'].get('targets', []) if t.get('accession')]
        if not targets:
            reasons.append('NONEMPTY_QUALIFIED_TARGET_PANEL_REQUIRED')
        if panel['payload'].get('qualification', {}).get('status') != 'ELIGIBLE':
            reasons.append('TARGET_CONSTRUCT_MAPPING_POLICY_NOT_QUALIFIED')
    else:
        targets = [research['target_accession']]
    formal = body.kind == 'FORMAL_C_THREE_SEED'
    if formal and len({m['identity'].get('identity_hash') for m in molecules if m['identity'].get('identity_hash')}) < 2:
        reasons.append('FORMAL_C_REQUIRES_TWO_DISTINCT_VERIFIED_SOURCE_IDENTITIES')
    plan = {'schema_version': 'EvaluationPlan-1.0', 'kind': body.kind, 'research_id': str(research_id),
        'status': 'FROZEN_PLAN', 'execution_status': 'NOT_STARTED', 'seeds': [17, 29, 43] if formal else [17],
        'source_molecules': sources, 'source_artifacts': artifacts, 'target_accessions': targets,
        'target_panel': panel_binding, 'handoff': handoff_binding,
        'required_reference_ids': ['REF-19h-LDR102', 'REF-24d'] if formal else [],
        'required_evidence': ['REGISTERED_IDENTITY', 'PHYSICOCHEMICAL_PROPERTIES', 'FULL_D2_PROVENANCE',
            'SELECTED_POSE_QC', 'SELECTED_POSE_PLIP'] + (['THREE_SEED_CONTACT_CONSENSUS', 'SOURCE_BOUND_REFERENCE_COMPARISON'] if formal else []),
        'selection_policy': 'EXPLICIT_SOURCE_SELECTION_FROZEN_BEFORE_NEW_EXECUTION',
        'reuse_semantics': 'REFERENCES_ONLY_NOT_NEW_COMPUTATION', 'source_artifacts_are_completed_tasks': False,
        'hold_reasons': sorted(set(reasons + ['EXACT_EXECUTION_APPROVAL_AND_REGISTERED_EXECUTOR_REQUIRED'])),
        'formal_ranking_eligible': False, 'allow_zero_selected_candidates': True,
        'new_prediction_performed': False, 'tasks_created': 0, 'external_submit_allowed': False,
        'scientific_scope': 'FORMAL_THREE_SEED_EVALUATION_PLAN' if formal else 'B1_SINGLE_SEED_ENGINEERING_ACCEPTANCE_PLAN',
        'limitations': ['A plan is not computed evidence.', 'Model seeds are not biological replicates.',
            'B1 single-seed acceptance does not satisfy formal three-seed comparison.']}
    if formal:
        from .screening_validation import build_screening_plan
        from .formal_source_bindings import load_source_bundle, source_bundle_store
        if len({m['external_id'] for m in molecules}) != len(molecules):
            raise HTTPException(409, 'AMBIGUOUS_FORMAL_SOURCE_EXTERNAL_IDENTIFIERS')
        bundle, bundle_binding = load_source_bundle(conn, research_id, body.molecule_ids,
                                                    bundle_artifact_id=body.source_bundle_artifact_id)
        if body.source_bundle_artifact_id and not bundle:
            raise HTTPException(409, 'REVIEWED_SOURCE_BUNDLE_NOT_BOUND_TO_SELECTION')
        if bundle:
            protocol = build_screening_plan(bundle['sources'], approved_policy=bundle['approved_policy'],
                reuse_evidence=bundle['reuse_evidence'], artifact_store=source_bundle_store(conn, research_id, bundle),
                selection_ids=[s['molecule_id'] for s in bundle['sources']])
            plan['source_bundle'] = bundle_binding
            plan['selection_manifest_sha256'] = bundle['selection_manifest_sha256']
            plan['source_provenance'] = bundle['source_provenance']
        else:
            # A generic artifact reference is never promoted to an input binding.
            registered_sources = [{'molecule_id': m['external_id'], 'source_id': str(m['source_record_id']),
                'identity_hash': m['identity'].get('identity_hash'), 'full_inchikey': m['identity'].get('full_inchikey'),
                'canonical_isomeric_smiles': m['identity'].get('canonical_isomeric_smiles'),
                'input_artifact_id': None, 'input_sha256': None, 'input_eligibility': 'HOLD'} for m in molecules]
            protocol = build_screening_plan(registered_sources, selection_ids=[m['external_id'] for m in molecules])
            plan['hold_reasons'].append('REGISTERED_SOURCE_SDF_BINDINGS_REQUIRED')
        plan['scientific_protocol'] = protocol
        plan['hold_reasons'] = sorted(set(plan['hold_reasons'] + protocol['reasons']))
    sha = digest(plan)
    conn.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', ('evaluation-plan:' + str(research_id) + sha,))
    old = conn.execute('SELECT * FROM evaluation_plans WHERE research_id=%s AND plan_sha256=%s', (research_id, sha)).fetchone()
    return old or conn.execute('INSERT INTO evaluation_plans(id,research_id,kind,plan,plan_sha256) VALUES(%s,%s,%s,%s,%s) RETURNING *',
        (new_id(), research_id, body.kind, json_value(plan), sha)).fetchone()


def create_evaluation_plan_router(db, mutate):
    router = APIRouter(prefix='/api/v1')

    @router.post('/researches/{research_id}/evaluation-plans')
    async def create(research_id: UUID, body: EvaluationPlanCreate, request: Request):
        return await mutate(request, lambda conn: create_plan(conn, research_id, body))

    @router.get('/researches/{research_id}/evaluation-plans')
    def listing(research_id: UUID):
        with db.transaction() as conn:
            assert_research(conn, research_id)
            return {'items': serializable(conn.execute('SELECT * FROM evaluation_plans WHERE research_id=%s ORDER BY created_at,id', (research_id,)).fetchall())}

    @router.get('/evaluation-plans/{plan_id}')
    def detail(plan_id: UUID):
        with db.transaction() as conn:
            row = conn.execute('SELECT * FROM evaluation_plans WHERE id=%s', (plan_id,)).fetchone()
            if not row:
                raise HTTPException(404, 'EVALUATION_PLAN_NOT_FOUND')
            if digest(row['plan']) != row['plan_sha256']:
                raise HTTPException(409, 'EVALUATION_PLAN_INTEGRITY_FAILURE')
            return serializable(row)

    @router.post('/evaluation-plans/{plan_id}/evaluate')
    async def evaluate(plan_id: UUID, body: EvaluationEvidence, request: Request):
        def perform(conn):
            from .comparison_registry import artifact_store
            from .screening_validation import evaluate_registered_screening
            row = conn.execute('SELECT * FROM evaluation_plans WHERE id=%s', (plan_id,)).fetchone()
            if not row:
                raise HTTPException(404, 'EVALUATION_PLAN_NOT_FOUND')
            if digest(row['plan']) != row['plan_sha256']:
                raise HTTPException(409, 'EVALUATION_PLAN_INTEGRITY_FAILURE')
            if row['kind'] != 'FORMAL_C_THREE_SEED':
                raise HTTPException(409, 'FORMAL_C_PLAN_REQUIRED_B1_IS_SEPARATE')
            ids = list(dict.fromkeys(body.comparison_artifact_ids + body.input_audit_artifact_ids + body.property_artifact_ids))
            store = artifact_store(conn, row['research_id'])
            if row['plan'].get('source_bundle'):
                from .formal_source_bindings import load_source_bundle, source_bundle_store
                bundle, binding = load_source_bundle(conn, row['research_id'], [m['id'] for m in row['plan']['source_molecules']],
                    bundle_artifact_id=row['plan']['source_bundle']['bundle_artifact_id'])
                if not bundle or binding != row['plan']['source_bundle']:
                    raise HTTPException(409, 'PLAN_SOURCE_BUNDLE_REVALIDATION_REQUIRED')
                store = source_bundle_store(conn, row['research_id'], bundle)
                for identifier in ids:
                    try:
                        evidence_row = store.lookup_artifact(str(identifier))
                        if not evidence_row:
                            raise ValueError('UNREGISTERED_EVIDENCE')
                        store.read(str(identifier), kind=evidence_row['kind'])
                    except (ValueError, OSError):
                        raise HTTPException(404, 'EVIDENCE_NOT_IN_RESEARCH_OR_EXACT_REGISTERED_REUSE_GRANT') from None
            else:
                source_artifacts(conn, row['research_id'], ids)
            # Historical validation includes real RDKit recomputation. Only the
            # controlled child Run may execute it and recheck final root receipts.
            for identifier in body.comparison_artifact_ids:
                evidence_row = store.lookup_artifact(str(identifier))
                if evidence_row and evidence_row['kind'] == 'SCIENTIFIC_COMPARISON_REGISTRATION':
                    _, registered = store.json(str(identifier), kind='SCIENTIFIC_COMPARISON_REGISTRATION')
                    if any(seed.get('evidence_type') == 'HISTORICAL_IMPORT'
                           for side in ('subject','baseline') for seed in registered.get(side, {}).get('seeds', [])):
                        raise HTTPException(409, 'HISTORICAL_SCREENING_REQUIRES_CONTROLLED_CPU_ANALYSIS_RUN')
            result = evaluate_registered_screening(row['plan']['scientific_protocol'],
                comparison_artifact_ids=[str(x) for x in body.comparison_artifact_ids],
                input_audit_artifact_ids=[str(x) for x in body.input_audit_artifact_ids],
                property_artifact_ids=[str(x) for x in body.property_artifact_ids],
                artifact_store=store)
            from .candidate_selection import save_screening_receipt
            receipt_id = save_screening_receipt(conn, row, result, body.model_dump(mode='json'))
            return {'plan_id': str(row['id']), 'plan_sha256': row['plan_sha256'], 'result': result,
                    'screening_receipt_id': receipt_id,
                    'new_tasks_created': 0, 'new_prediction_performed': False}
        return await mutate(request, perform, offload=True)

    return router
