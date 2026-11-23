"""Explicit read-model comparisons of already registered scientific artifacts.

No prediction, PLIP execution or completed task mutation occurs here. This
publishes a new immutable comparison snapshot, never rewrites a Run package.
"""
import json
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid5, NAMESPACE_URL

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .artifacts import register, verified_bytes
from .db import serializable, event
from ..execution_context import PLATFORM_ROOT
from ..run_paths import guarded, exclusive_json
from ..scientific.contracts import digest, file_hash
from ..scientific.reference_evaluation import RegisteredArtifactStore, assess_registered_comparison, REGISTRATION_KIND
from ..scientific.reference_registry import REFERENCES


class StrictModel(BaseModel):
    model_config = ConfigDict(extra='forbid')


class SeedArtifacts(StrictModel):
    evidence_type: Literal['NEW_D2'] = 'NEW_D2'
    seed: Literal[17, 29, 43]
    snapshot_artifact_id: UUID
    qc_artifact_id: UUID
    plip_artifact_id: UUID


class HistoricalSeedArtifacts(StrictModel):
    evidence_type: Literal['HISTORICAL_IMPORT']
    seed: Literal[17, 29, 43]
    import_artifact_id: UUID


class ComparisonSide(StrictModel):
    molecule_id: str = Field(min_length=1, max_length=150)
    target_accession: str = Field(min_length=1, max_length=30, pattern=r'^[A-Za-z0-9_.-]+$')
    seeds: list[SeedArtifacts | HistoricalSeedArtifacts] = Field(min_length=3, max_length=3)

    @model_validator(mode='after')
    def three_unique_seeds(self):
        if sorted(x.seed for x in self.seeds) != [17, 29, 43]:
            raise ValueError('COMPLETE_UNIQUE_SEEDS_REQUIRED')
        return self


class ComparisonRequest(StrictModel):
    run_id: UUID
    comparison: Literal['REFERENCE', 'PARENT_DERIVATIVE']
    subject: ComparisonSide
    baseline: ComparisonSide
    reference_id: str | None = Field(default=None, max_length=100)
    derivative_record_id: str | None = Field(default=None, max_length=100)

    @model_validator(mode='after')
    def role_binding(self):
        if self.comparison == 'REFERENCE':
            if self.reference_id not in REFERENCES or self.derivative_record_id is not None:
                raise ValueError('REGISTERED_REFERENCE_ID_REQUIRED')
        elif not self.derivative_record_id or self.reference_id is not None:
            raise ValueError('REGISTERED_DERIVATIVE_RELATION_REQUIRED')
        return self


def artifact_store(conn, research_id):
    def by_id(artifact_id):
        return conn.execute('SELECT a.* FROM artifacts a JOIN runs r ON r.id=a.run_id WHERE a.id=%s AND r.research_id=%s',
            (UUID(str(artifact_id)), research_id)).fetchone()

    def by_path(run_id, relative_path):
        rows = conn.execute('SELECT a.* FROM artifacts a JOIN runs r ON r.id=a.run_id WHERE a.run_id=%s AND a.relative_path=%s AND r.research_id=%s',
            (UUID(str(run_id)), relative_path, research_id)).fetchall()
        return rows[0] if len(rows) == 1 else None

    def reviewed_plip_request(qc_row, qc, plip_row, plip):
        from .conditional_execution import need
        from . import cloud_nodes
        # Re-resolve both inputs within this research; caller JSON is never proof.
        for row, payload in ((qc_row, qc), (plip_row, plip)):
            saved = by_id(row['id'])
            need(saved and all(str(saved[k]) == str(row[k]) for k in
                 ('id', 'run_id', 'execution_id', 'kind', 'sha256', 'size_bytes'))
                 and saved['kind'] == 'SCIENTIFIC_NODE_RESULT'
                 and json.loads(verified_bytes(saved)) == payload, 'PLIP_REVIEW_REGISTERED_RESULT_REQUIRED')
        tasks = conn.execute("""SELECT * FROM tasks WHERE run_id=%s AND execution_id=%s
            AND kind='plip' AND result->>'artifact_id'=%s""",
            (plip_row['run_id'], plip_row['execution_id'], str(plip_row['id']))).fetchall()
        need(len(tasks) == 1, 'PLIP_REVIEW_COMPLETED_TASK_REQUIRED')
        task = tasks[0]
        need(str(task['id']) == cloud_nodes.PLIP_REANALYSIS_TASK and task['status'] == 'COMPLETED'
             and task['attempt_count'] in {2, 3}
             and {k: v for k, v in task['result'].items() if k != 'artifact_id'} == plip
             and str(qc_row['run_id']) == str(task['run_id'])
             and plip.get('parent_qc_artifact_id') == str(qc_row['id'])
             and plip.get('scientific_status') == 'CONTACT_MAPPING_ELIGIBLE', 'PLIP_REVIEW_COMPLETED_TASK_REQUIRED')
        attempt = conn.execute('SELECT * FROM task_attempts WHERE task_id=%s AND ordinal=%s',
            (task['id'], task['attempt_count'])).fetchone()
        need(attempt and attempt['status'] == 'COMPLETED' and attempt['ended_at']
             and attempt['execution_id'] == task['execution_id'] and attempt['fence'] == task['fence'],
             'PLIP_REVIEW_COMPLETED_ATTEMPT_REQUIRED')
        # These helpers replay the original approvals, immutable failures and
        # parent QC under guard_task's fully validated current maintenance chain.
        recovery = cloud_nodes.approved_plip_preprocess_recovery(conn, task,
            allow_previous_maintenance=True) if task['attempt_count'] == 3 else None
        proof = recovery['reanalysis'] if recovery else cloud_nodes.approved_plip_reanalysis(conn, task,
            allow_previous_maintenance=True) if task['attempt_count'] == 2 else None
        need(proof and proof['qc_artifact'] == {'artifact_id': str(qc_row['id']), 'sha256': qc_row['sha256']},
             'PLIP_REVIEW_ORIGINAL_QC_REQUIRED')
        need(plip.get('local_reanalysis') == {'scope': 'ATOM_ORDER_ADAPTER_CORRECTION',
            'proof_sha256': digest(proof), 'original_failure_sha256': proof['failed_attempt_sha256'],
            'new_gpu_jobs': 0, 'original_qc_preserved': True, 'selected_coordinates_unchanged': True},
            'PLIP_REVIEW_RESULT_PROOF_DRIFT')
        expected_recovery = {'proof_sha256': digest(recovery['proof']),
            'failed_attempts_sha256': recovery['proof']['failed_attempts_sha256'],
            'local_attempt_ordinal': 3, 'new_gpu_jobs': 0, 'new_model_calls': 0} if recovery else None
        need(plip.get('local_preprocess_recovery') == expected_recovery, 'PLIP_REVIEW_RESULT_PROOF_DRIFT')
        return cloud_nodes.validate_plip_atom_order_correction(proof, qc)

    return RegisteredArtifactStore(PLATFORM_ROOT, by_id, by_path, plip_request_validator=reviewed_plip_request)


def comparison_rows(conn, run_id):
    rows = conn.execute("SELECT * FROM artifacts WHERE run_id=%s AND kind='SCIENTIFIC_COMPARISON_RESULT' ORDER BY created_at,id", (run_id,)).fetchall()
    return [{'artifact_id': str(row['id']), 'sha256': row['sha256'],
        'download_url': f"/api/v1/artifacts/{row['id']}/download", 'result': json.loads(verified_bytes(row))} for row in rows]


def bind_parent_product(report, derivative, parent_identity):
    """Final relationship gate uses server registry records, never request flags."""
    if not (report.get('formal_ranking_eligible') or report.get('provenance_scope')=='INDEPENDENT_EXPLORATORY_D2'
            and report.get('calculation_status')=='COMPLETE'):
        return
    expected = {'subject': derivative.get('product_identity') or {}, 'baseline': parent_identity or {}}
    valid = bool(parent_identity and parent_identity.get('identity_hash') == derivative.get('parent_identity_hash'))
    for side in ('subject', 'baseline'):
        seeds = report.get('seed_evidence', {}).get(side, [])
        ident = expected[side]
        valid = valid and len(seeds) == 3 and bool(ident.get('full_inchikey')) and bool(ident.get('canonical_isomeric_smiles'))
        valid = valid and all(seed.get('ligand_identity', {}).get('inchikey') == ident.get('full_inchikey')
            and seed.get('ligand_identity', {}).get('isomeric_smiles') == ident.get('canonical_isomeric_smiles') for seed in seeds)
    report['relationship_verified'] = bool(valid)
    report['relationship_validation_status'] = 'SERVER_REGISTERED_PARENT_PRODUCT_VERIFIED' if valid else 'REGISTERED_PARENT_PRODUCT_IDENTITY_MISMATCH'
    if not valid:
        report.update(scientific_status='HOLD', formal_ranking_eligible=False,
                      reasons=['REGISTERED_PARENT_PRODUCT_IDENTITY_MISMATCH'])


def register_comparison(conn, research_id, body):
    if any(seed.evidence_type == 'HISTORICAL_IMPORT' for side in (body.subject, body.baseline) for seed in side.seeds):
        from .historical_evidence_import import queue_comparison
        return queue_comparison(conn, research_id, body)
    run = conn.execute('SELECT * FROM runs WHERE id=%s AND research_id=%s FOR UPDATE', (body.run_id, research_id)).fetchone()
    if (not run or run['recipe'] != 'SCIENCE_EVALUATION_V1'
            or run['status'] not in {'COMPLETED', 'HOLD', 'BLOCKED', 'NEEDS_REVIEW'}):
        raise ValueError('TERMINAL_SCIENTIFIC_SOURCE_RUN_REQUIRED')
    store = artifact_store(conn, research_id)
    from .cloud_seed_reuse import comparison_reuse
    reused,reuse_store=comparison_reuse(conn,run,body.subject)
    from .independent_comparison_reuse import comparison_baseline
    baseline_reuse, baseline_store = comparison_baseline(conn, run, body)
    if baseline_reuse:
        store = baseline_store
    # Validate ownership and kinds before writing any registration. The scientific
    # module then checks all hashes, raw selected/head traces and XML relations.
    roles = {'snapshot_artifact_id': 'CLOUD_SCIENTIFIC_PROVENANCE',
             'qc_artifact_id': 'SCIENTIFIC_NODE_RESULT', 'plip_artifact_id': 'SCIENTIFIC_NODE_RESULT'}
    for label, side in (('subject', body.subject), ('baseline', body.baseline)):
        runs = set()
        for seed in side.seeds:
            original=label=='subject' and seed.seed==17 and reused is not None
            original_baseline=label=='baseline' and baseline_reuse is not None
            for field, kind in roles.items():
                row, _ = (reuse_store if original else store).read(str(getattr(seed, field)), kind=kind)
                if original or original_baseline:
                    pin=(reused['artifacts'][field] if original else next(
                        s for s in baseline_reuse['seeds'] if s['seed']==seed.seed)['artifacts'][field])
                    if any(str(row[k])!=pin[v] for k,v in (
                        ('id','artifact_id'),('run_id','original_run_id'),('execution_id','original_execution_id'),('sha256','sha256'))):
                        raise ValueError('COMPARISON_ORIGINAL_SEED_PIN_DRIFT')
                else:
                    runs.add(str(row['run_id']))
        if not (label=='baseline' and baseline_reuse) and (len(runs) != 1 or label == 'subject' and runs != {str(run['id'])}):
            raise ValueError('EXPLICIT_COMPARISON_SIDE_RUN_BINDING_REQUIRED')
    derivative = None
    if body.comparison == 'PARENT_DERIVATIVE':
        relation = conn.execute('SELECT payload FROM derivative_records WHERE id=%s AND research_id=%s',
            (body.derivative_record_id, research_id)).fetchone()
        derivative = relation['payload'] if relation else None
        if derivative and derivative.get('conditional_execution'):
            from .independent_execution import guard_root
            from .research_execution import get_root
            parameters=run.get('parameters') or {}
            if not parameters.get('independent_execution_id'):
                raise ValueError('CONDITIONAL_DERIVATIVE_REQUIRES_BOUND_EXPLORATORY_COMPARISON')
            root=get_root(conn,parameters.get('research_root_id'))
            effective=guard_root(conn,root,parameters['independent_execution_id'])
            if derivative['conditional_execution'].get('amendment_id')!=effective['contract']['generation_amendment_id']:
                raise ValueError('INDEPENDENT_COMPARISON_DERIVATIVE_LINEAGE_DRIFT')
        if (not derivative or derivative.get('mode') != 'REGISTERED_PRODUCTION'
                or derivative.get('status') != 'QUALIFIED_FOR_EVALUATION'
                or body.subject.molecule_id != body.derivative_record_id):
            raise ValueError('QUALIFIED_REGISTERED_DERIVATIVE_RELATION_REQUIRED')
    payload = {'schema_version': 1, 'evidence_mode': 'REGISTERED_PRODUCTION',
        **body.model_dump(mode='json', exclude={'run_id'}),
        **({'reused_original_seed':reused} if reused else {}),
        **({'reused_original_parent_baseline':baseline_reuse} if baseline_reuse else {}),
        'implementation': {'registry_sha256': file_hash(Path(__file__)),
            'evaluation_sha256': file_hash(Path(__file__).parents[1] / 'scientific/reference_evaluation.py')}}
    for side in ('subject', 'baseline'):
        payload[side]['seeds'].sort(key=lambda item: item['seed'])
    folder = guarded(PLATFORM_ROOT / 'comparisons' / str(run['id']) / digest(payload)[:24])
    folder.mkdir(parents=True, exist_ok=True)
    registration = folder / 'registration.json'
    if not registration.exists(): exclusive_json(registration, payload)
    elif json.loads(registration.read_text(encoding='utf8')) != payload:
        raise ValueError('IMMUTABLE_COMPARISON_REGISTRATION_CONFLICT')
    # File publication may survive a DB rollback. A stable registration identity
    # keeps an identical retry's result bytes identical as well.
    registration_id = uuid5(NAMESPACE_URL, 'assign:comparison:' + str(run['id']) + ':' + digest(payload))
    bound = register(conn, run['id'], run['execution_id'], registration, REGISTRATION_KIND, artifact_id=registration_id)
    existing = conn.execute("SELECT * FROM artifacts WHERE run_id=%s AND relative_path=%s AND kind='SCIENTIFIC_COMPARISON_RESULT'",
        (run['id'], (folder / 'result.json').relative_to(PLATFORM_ROOT).as_posix())).fetchone()
    if existing:
        return {'registration_artifact_id': str(bound['id']), 'artifact_id': str(existing['id']),
            'sha256': existing['sha256'], 'result': json.loads(verified_bytes(existing))}
    # Every cross-Run artifact is pinned above through its original read grant.
    report = assess_registered_comparison(str(bound['id']), reuse_store if reused else store)
    if derivative and (report.get('formal_ranking_eligible') or report.get('provenance_scope')=='INDEPENDENT_EXPLORATORY_D2'):
        # Parent/product graph identity must agree with the trusted reconstruction
        # record. A successful unrelated paired prediction is not an edit result.
        parent = conn.execute('SELECT identity FROM molecules WHERE id=%s', (UUID(derivative['parent_id']),)).fetchone()
        bind_parent_product(report, derivative, parent['identity'] if parent else None)
    report.update(run_id=str(run['id']), research_id=str(research_id),
        source_manifest_sha256=run['source_manifest_sha256'],
        source_run_status_unchanged=True, original_evidence_package_unchanged=True,
        snapshot_id=digest({'registration_sha256': bound['sha256'], 'report': report}))
    destination = folder / 'result.json'
    if destination.exists():
        if json.loads(destination.read_text(encoding='utf8')) != report:
            raise ValueError('IMMUTABLE_COMPARISON_RESULT_CONFLICT')
    else: exclusive_json(destination, report)
    result = register(conn, run['id'], run['execution_id'], destination, 'SCIENTIFIC_COMPARISON_RESULT')
    event(conn, run['id'], 'COMPARISON_SNAPSHOT_REGISTERED', {'artifact_id': str(result['id']),
        'scientific_status': report['scientific_status'], 'new_prediction_jobs': 0})
    return {'registration_artifact_id': str(bound['id']), 'artifact_id': str(result['id']),
        'sha256': result['sha256'], 'result': report}


def create_comparison_router(db, mutate):
    router = APIRouter(prefix='/api/v1')

    @router.post('/researches/{research_id}/comparisons')
    async def create(research_id: UUID, body: ComparisonRequest, request: Request):
        try:
            return await mutate(request, lambda conn: register_comparison(conn, research_id, body), offload=True)
        except (ValueError, OSError):
            raise HTTPException(409, 'REGISTERED_COMPARISON_SOURCE_OR_BINDING_INVALID') from None

    @router.get('/researches/{research_id}/comparisons')
    def listing(research_id: UUID):
        with db.transaction() as conn:
            if not conn.execute('SELECT id FROM researches WHERE id=%s', (research_id,)).fetchone():
                raise HTTPException(404, 'RESEARCH_NOT_FOUND')
            runs = conn.execute('SELECT id FROM runs WHERE research_id=%s ORDER BY created_at', (research_id,)).fetchall()
            return serializable({'items': [item for run in runs for item in comparison_rows(conn, run['id'])],
                'new_prediction_performed': False, 'historical_current4_modified': False})

    return router
