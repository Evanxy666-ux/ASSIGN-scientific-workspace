"""Study-scoped, durable CPU preparation on the original task queue."""
from decimal import Decimal
from typing import Literal
from uuid import NAMESPACE_URL, UUID, uuid5

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field

from . import queue
from .db import event, json_value, new_id
from .models import StrictModel
from .screening_csv import ScreeningIntake, screen
from ..execution_context import source_manifest_hash
from ..scientific.contracts import digest
from ..scientific.public_target import canonical_accession, literature_policy_id


KIND = 'SCIENTIFIC_PREFLIGHT'
VERSION = 'ScientificPreflight.v1'


class CalculationSelection(StrictModel):
    batch_id: UUID
    molecule_ids: list[UUID] = Field(max_length=100)
    mode: Literal['RESEARCH', 'VALIDATION'] = 'RESEARCH'
    expected_revision: str | None = Field(default=None, pattern=r'^[a-f0-9]{64}$')


class FilterVersion(ScreeningIntake):
    expected_revision: str | None = Field(default=None, pattern=r'^[a-f0-9]{64}$')


class Revision(StrictModel):
    revision: str = Field(pattern=r'^[a-f0-9]{64}$')


def latest(conn, rid):
    return conn.execute("""SELECT t.*,r.target_policy_id FROM tasks t JOIN runs r ON r.id=t.run_id
        WHERE r.research_id=%s AND t.kind=%s AND t.parameters->>'schema'=%s
        ORDER BY (t.parameters->>'sequence')::bigint DESC,
        coalesce((t.parameters->>'checkpoint')::bigint,0) DESC LIMIT 1""", (rid, KIND, VERSION)).fetchone()


def current_revision(conn, rid):
    record = latest(conn, rid)
    return record['parameters']['revision'] if record else None


def _lock_study(conn, rid):
    study = conn.execute('SELECT id,target_accession FROM researches WHERE id=%s FOR UPDATE', (rid,)).fetchone()
    if not study:
        raise HTTPException(404, 'RESEARCH_NOT_FOUND')
    return study


def validate_selection(conn, rid, revision, molecule_ids, mode, target, batch_id=None, *, lock=True):
    if lock:
        _lock_study(conn, rid)
    record = latest(conn, rid)
    p = record['parameters'] if record else {}
    if (not molecule_ids or revision != p.get('revision') or mode != p.get('mode')
            or target != p.get('target_accession') or (batch_id and str(batch_id) != p.get('batch_id'))
            or sorted(map(str, molecule_ids)) != p.get('molecule_ids')):
        raise HTTPException(409, 'PREPARATION_REVISION_CHANGED')


def require_current_scope(conn, rid, run_id, scope_revision):
    row = conn.execute("""SELECT a.scope,p.policy FROM approvals a JOIN runs r ON r.id=a.run_id
        JOIN target_policies p ON p.id=r.target_policy_id WHERE a.kind='PROSPECTIVE_EXECUTION_SCOPE'
        AND r.id=%s AND r.research_id=%s""", (run_id, rid)).fetchone()
    if not row or not scope_revision or row['scope'].get('preflight_revision') != scope_revision:
        raise HTTPException(409, 'PREPARATION_REVISION_CHANGED')
    scope, policy = row['scope'], row['policy']
    validate_selection(conn, rid, scope_revision, {slot['molecule_id'] for slot in scope['slots']},
                       policy['mode'], policy['accession'], scope['input_batch_id'], lock=False)


def batch_options(conn, rid, batch_id):
    batch = conn.execute("""SELECT metadata,content_sha256 FROM input_batches
        WHERE id=%s AND research_id=%s AND kind='DRUGCLIP' AND status='IMPORTED'""", (batch_id,rid)).fetchone()
    if not batch or not batch['metadata'].get('source_input_id'):
        raise HTTPException(409,'INITIAL_SCREENING_BATCH_REQUIRED')
    rows = conn.execute("""SELECT m.id,m.external_id,b.identity_hash,s.ordinal,s.raw_record FROM molecules m
        JOIN source_records s ON s.id=m.source_record_id AND s.batch_id=m.batch_id
        JOIN source_chemical_bindings b ON b.source_record_id=s.id AND b.status='REGISTERED'
        JOIN chemical_entities c ON c.identity_hash=b.identity_hash AND c.identity_hash=m.identity->>'identity_hash'
            AND c.full_inchikey=m.identity->>'full_inchikey'
        WHERE m.batch_id=%s AND m.identity_status='REGISTERED_AS_REPRESENTED' ORDER BY s.ordinal,m.id""",
        (batch_id,)).fetchall()
    items = []
    for row in rows:
        cols = {k.strip().lower():v for k,v in row['raw_record']['original_columns'].items()}
        items.append({'id':str(row['id']), 'molecule_id':row['external_id'], 'identity_hash':row['identity_hash'],
                      'ordinal':row['ordinal'], 'vina':cols.get('vina_docking_score') or None})
    items.sort(key=lambda v:(Decimal(v['vina']) if v['vina'] is not None else Decimal('Infinity'),v['ordinal'],v['id']))
    return {'items':items,'batch_id':str(batch_id),'filter_sha256':batch['content_sha256'],
            'source_id':batch['metadata']['source_input_id']}


def active_filter(conn,rid,source):
    return conn.execute("""SELECT content_sha256 FROM input_batches WHERE research_id=%s
        AND kind='SCREENING_FILTER_CHOICE' AND metadata->>'source_input_id'=%s
        ORDER BY created_at DESC,id DESC LIMIT 1""",(rid,str(source))).fetchone()


def _literature_capture(conn,rid,target):
    return conn.execute("""SELECT a.id,a.sha256 FROM literature_results l JOIN runs r ON r.id=l.run_id
        JOIN artifacts a ON a.run_id=r.id AND a.kind='PUBLIC_METADATA' AND a.sha256=l.sha256
        WHERE r.research_id=%s AND r.recipe='LITERATURE_SEARCH' AND r.parameters->>'public_target'=%s
        AND l.payload->'public_target_identity'->>'accession'=%s ORDER BY a.created_at DESC,a.id LIMIT 1""",
        (rid,target,target)).fetchone()


def _host_run(conn,rid,target):
    """All selection revisions for one study share at most one public-ID retrieval."""
    policy_id = literature_policy_id(target)
    policy = {'protocol':'PublicTargetLiterature.v2','species_taxid':9606,'private_inputs_sent':False,
              'automatic_gpu_submission':False}
    conn.execute("""INSERT INTO target_policies(id,version,target_accession,status,policy)
        VALUES(%s,'2.0',%s,'PUBLIC_METADATA_ONLY',%s) ON CONFLICT(id) DO NOTHING""",
        (policy_id,target,json_value(policy)))
    registered=conn.execute('SELECT * FROM target_policies WHERE id=%s',(policy_id,)).fetchone()
    if (registered['policy'] != policy or registered['version'] != '2.0' or
            registered['target_accession'] != target or registered['status'] != 'PUBLIC_METADATA_ONLY'):
        raise HTTPException(409,'PUBLIC_TARGET_POLICY_DRIFT')
    source_sha = source_manifest_hash()
    run_id = uuid5(NAMESPACE_URL,f'assign:public-target-preflight:{rid}:{target}:{source_sha}')
    run = conn.execute("""INSERT INTO runs(id,research_id,target_policy_id,recipe,evidence_scope,status,
        execution_id,source_manifest_sha256,parameters) VALUES(%s,%s,%s,'LITERATURE_SEARCH','PUBLIC_LITERATURE',
        'QUEUED',%s,%s,%s) ON CONFLICT(id) DO NOTHING RETURNING id,execution_id""", (run_id,rid,policy_id,new_id(),
        source_sha,json_value({'public_target':target,'purpose':VERSION}))).fetchone()
    if run and not _literature_capture(conn,rid,target):
        conn.execute("""INSERT INTO tasks(id,run_id,kind,status,execution_id)
            VALUES(%s,%s,'LITERATURE_SEARCH','QUEUED',%s)""",(new_id(),run_id,run['execution_id']))
    return run_id


def present(record):
    if not record:
        return {'status':'AWAITING_SELECTION','revision':None,'molecule_ids':[],'execution_authorized':False}
    p, receipt = record['parameters'], record['result'] or {}
    status = ('AWAITING_SELECTION' if not p['molecule_ids'] else
              'PREPARING' if record['status'] in ('QUEUED','RUNNING') else
              'ACTION_REQUIRED' if record['status'] != 'COMPLETED' else receipt.get('status','ACTION_REQUIRED'))
    if record['status']=='COMPLETED' and receipt.get('next_action')=='MSA_PREPARATION_QUEUED':
        status='PREPARING'
    return {**p,'status':status,'task_status':record['status'],'task_id':str(record['id']),
            'run_id':str(record['run_id']),'receipt':receipt,'execution_authorized':False}


def select(conn,rid,body):
    study = _lock_study(conn,rid)
    target = study['target_accession']
    if not canonical_accession(target):
        raise HTTPException(422,'REGISTERED_CANONICAL_PUBLIC_TARGET_REQUIRED')
    options = batch_options(conn,rid,body.batch_id)
    ids = sorted(map(str,body.molecule_ids))
    applied=active_filter(conn,rid,options['source_id'])
    if ids and applied and applied['content_sha256']!=options['filter_sha256']:
        raise HTTPException(409,'SCREENING_FILTER_CHANGED')
    if len(set(ids))!=len(ids) or not set(ids) <= {v['id'] for v in options['items']}:
        raise HTTPException(422,'SELECT_ONLY_REGISTERED_BATCH_IDENTITIES')
    selected = {'batch_id':str(body.batch_id),'molecule_ids':ids,'mode':body.mode,
                'target_accession':target,'filter_sha256':options['filter_sha256']}
    old = latest(conn,rid)
    if old and all(old['parameters'].get(k)==v for k,v in selected.items()):
        return present(old)
    previous = old['parameters']['revision'] if old else None
    if previous != body.expected_revision:
        raise HTTPException(409,'PREPARATION_REVISION_CHANGED')
    if not ids and not old:
        return present(None)
    run_id = _host_run(conn,rid,target)
    queue.lock_run(conn,run_id)
    seq = old['parameters']['sequence']+1 if old else 1
    revision = digest({'schema':VERSION,'study':str(rid),'parent':previous,'selection':selected})
    key = 'scientific.preflight.'+revision
    params = {'schema':VERSION,'sequence':seq,'revision':revision,'seeds':[17,29,43] if body.mode=='RESEARCH' else [17],**selected}
    task = conn.execute("""INSERT INTO tasks(id,run_id,node_key,kind,status,execution_id,parameters,required_capability)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *""",(new_id(),run_id,key,KIND,
        'QUEUED' if ids else 'COMPLETED',new_id(),json_value(params),KIND)).fetchone()
    if ids and conn.execute("SELECT 1 FROM tasks WHERE run_id=%s AND kind='LITERATURE_SEARCH'",(run_id,)).fetchone():
        conn.execute('INSERT INTO task_dependencies(run_id,node_key,depends_on) VALUES(%s,%s,%s)',
                     (run_id,key,'__legacy__'))
    queue.aggregate(conn,run_id)
    event(conn,run_id,'SCIENTIFIC_PREFLIGHT_SELECTION_SAVED',{'revision':revision,'count':len(ids),'gpu_jobs':0})
    return present(task)


def execute_preflight(db,task):
    from .preflight_materials import prepare_review_materials
    with db.transaction() as conn:
        run=conn.execute('SELECT * FROM runs WHERE id=%s',(task['run_id'],)).fetchone()
        rid,target=run['research_id'],task['parameters']['target_accession']
        _lock_study(conn,rid)
        queue.fenced(conn,task)
        if latest(conn,rid)['id']!=task['id']:
            queue.finish(conn,task,'COMPLETED',result={'status':'SUPERSEDED'})
            return
        if run['source_manifest_sha256']!=source_manifest_hash():
            raise RuntimeError('SCIENTIFIC_PREFLIGHT_SOURCE_DRIFT')
        materials=prepare_review_materials(conn,rid,target,task['parameters']['molecule_ids'],
                                           revision=task['parameters']['revision'])
        receipt = {'status':'PREPARING' if materials['next_action']=='MSA_PREPARATION_QUEUED' else 'ACTION_REQUIRED',
                   'materials':materials,'next_action':materials['next_action'],'new_gpu_jobs':0}
        if materials['status']=='SCIENTIFICALLY_REVIEWED':
            from .prospective_execution import prepare_reviewed_selection
            receipt['prediction_scope']=prepare_reviewed_selection(conn,rid,task['parameters'],
                                                                   materials['evidence']['reviewed_policy_id'])
        queue.finish(conn,task,'COMPLETED',result=receipt)


def recheck_materials(conn,rid,revision,evidence_event_key):
    """A new, durable CPU-only stage for a real evidence/decision change."""
    _lock_study(conn,rid)
    record=latest(conn,rid)
    if not record or record['parameters']['revision']!=revision or not record['parameters']['molecule_ids']:
        raise HTTPException(409,'PREPARATION_REVISION_CHANGED')
    run_id=record['run_id']
    queue.lock_run(conn,run_id)
    key='scientific.recheck.'+digest({'revision':revision,'event':evidence_event_key})
    old=conn.execute('SELECT * FROM tasks WHERE run_id=%s AND node_key=%s',(run_id,key)).fetchone()
    if old:
        return present(old)
    params={**record['parameters'],'checkpoint':record['parameters'].get('checkpoint',0)+1}
    task=conn.execute("""INSERT INTO tasks(id,run_id,node_key,kind,status,execution_id,parameters,required_capability)
        VALUES(%s,%s,%s,%s,'QUEUED',%s,%s,%s) RETURNING *""",(new_id(),run_id,key,KIND,new_id(),json_value(params),KIND)).fetchone()
    queue.aggregate(conn,run_id)
    event(conn,run_id,'SCIENTIFIC_PREFLIGHT_EVIDENCE_RECHECK',{'revision':revision,'gpu_jobs':0})
    return present(task)


def record_evidence_change(conn,rid,operation):
    """Serialize an explicit evidence admission with selection changes and CPU work."""
    _lock_study(conn,rid)
    receipt=operation()
    row=latest(conn,rid)
    if row and row['parameters']['molecule_ids']:
        recheck_materials(conn,rid,row['parameters']['revision'],digest(receipt))
    return receipt


def msa_task(conn,row):
    return conn.execute("""SELECT status,error_code,result->>'status' AS remote_state,parameters->>'grant_sha256' AS grant_sha256
        FROM tasks WHERE run_id=%s AND kind='EXPLICIT_MSA_PREPARATION' AND parameters->'scope'->>'revision'=%s
        ORDER BY created_at DESC,id DESC LIMIT 1""",(row['run_id'],row['parameters']['revision'])).fetchone()


MSA_TERMINAL_REVIEW={'NEEDS_REVIEW','FAILED','BLOCKED','HOLD','CANCELLED'}


def prediction_progress(conn, rid, mode, scope):
    from .prospective_batch import launch_readiness
    from .prospective_execution import scope_status
    if not scope.get('run_id'):
        if scope.get('ligand_inputs'):
            return {'status':'ACTION_REQUIRED','phase':'LIGAND_COORDINATE_REVIEW','user_launched':False}
        if scope.get('estimated_jobs')==0 and scope.get('reused_count',0)>0:
            return {'status':'COMPLETED','phase':'EXISTING_RESULTS','user_launched':False}
        return {'status':'ACTION_REQUIRED','phase':'RESOURCE_AUTHORIZATION','user_launched':False}
    pid, run_id=scope['policy_id'],scope['run_id']
    try:
        launch=launch_readiness(conn,rid,pid,run_id)
        phase=launch['launch_state']
        if phase!='LAUNCHED':
            return {'status':{'READY':'READY','BLOCKED':'BLOCKED','NOT_SIGNED':'ACTION_REQUIRED'}[phase],
                    'phase':'RESOURCE_AUTHORIZATION' if phase=='NOT_SIGNED' else phase,'user_launched':False,
                    'launch_blocker':launch['launch_blocker']}
        ledger=scope_status(conn,rid,pid,run_id)
        stages=[t['execution_stage'] for t in ledger['tasks']]
        reused=ledger['reuse_tasks']
        done=stages.count('COMPLETE')+sum(t['status']=='COMPLETED' for t in reused)
        total=len(stages)+len(reused)
        status,phase='RUNNING','WORKER_QUEUE'
        if 'RECONCILING' in stages:
            status,phase='ACTION_REQUIRED','RECONCILING'
        elif 'HOLD' in stages or any(t['status'] in MSA_TERMINAL_REVIEW for t in reused):
            status,phase='ACTION_REQUIRED','EXECUTION_REQUIRES_REVIEW'
        elif total and done==total:
            status,phase='RUNNING','EVIDENCE_ASSEMBLY'
            if mode=='RESEARCH':
                from .prospective_results import read_summary
                if read_summary(conn,rid,pid,run_id)['status']=='AVAILABLE':
                    status,phase='COMPLETED','EVIDENCE_AVAILABLE'
            else:
                status,phase='COMPLETED','VALIDATION_SEED_COMPLETE'
            if status!='COMPLETED' and conn.execute("""SELECT 1 FROM tasks WHERE run_id=%s
                    AND kind='evidence_assembly' AND status=ANY(%s)""",(run_id,sorted(MSA_TERMINAL_REVIEW))).fetchone():
                status,phase='ACTION_REQUIRED','EVIDENCE_ASSEMBLY_REQUIRES_REVIEW'
        elif 'REMOTE_RUNNING' in stages or 'REMOTE_SUBMITTED' in stages:
            phase='REMOTE_EXECUTION'
        elif any(s in ('REMOTE_FINISHED','STRUCTURE_QC','CONTACT_ANALYSIS') for s in stages):
            phase='ANALYSIS'
        return {'status':status,'phase':phase,'user_launched':True,'completed_seeds':done,'total_seeds':total}
    except HTTPException as exc:
        return {'status':'BLOCKED','phase':'EXECUTION_SCOPE_REVIEW','launch_blocker':exc.detail}


def router(db,mutate):
    routes=APIRouter(prefix='/api/v1/researches/{rid}')

    @routes.get('/preflight')
    def progress(rid:UUID):
        from .agent_preflight import readiness
        with db.transaction() as conn:
            row=latest(conn,rid)
            state=present(row)
            if row and state['receipt'].get('next_action') in ('MSA_PREPARATION_QUEUED','MSA_RECONCILIATION_REQUIRED'):
                msa=msa_task(conn,row)
                if msa:
                    uncertain=msa['remote_state']=='UNKNOWN' or any(word in (msa['error_code'] or '') for word in ('UNKNOWN','RECONCIL'))
                    state['msa_task_state']='RECONCILING' if uncertain else msa['status']
                    state['msa_can_recheck']=msa['status'] in MSA_TERMINAL_REVIEW
                    state['status']='ACTION_REQUIRED' if (uncertain or state['msa_can_recheck'] or msa['status']=='PAUSED') else 'PREPARING'
                    state['phase']='MSA_'+state['msa_task_state']
            if row:
                receipt=state['receipt']
                if receipt.get('prediction_scope'):
                    state.update(prediction_progress(conn,rid,state['mode'],receipt['prediction_scope']))
                elif receipt.get('materials',{}).get('status')=='DRAFT_PREPARED':
                    state['phase']='SCIENTIFIC_AUTHORIZATION'
            return {**state,'planner_status':readiness(conn,rid,row) if row else None}

    @routes.post('/preflight/recheck-msa-transfer')
    async def recheck_transfer(rid:UUID,body:Revision,request:Request):
        def check(conn):
            from .preflight_msa import grant
            _lock_study(conn,rid)
            current=latest(conn,rid)
            if not current or current['parameters']['revision']!=body.revision:
                raise HTTPException(409,'PREPARATION_REVISION_CHANGED')
            result=current['result'] or {}
            if current['status'] in ('QUEUED','RUNNING'):
                return present(current)
            action=result.get('next_action')
            previous=None
            if action in ('MSA_PREPARATION_QUEUED','MSA_RECONCILIATION_REQUIRED'):
                previous=msa_task(conn,current)
                if not previous or previous['status'] not in MSA_TERMINAL_REVIEW:
                    return present(current)
            elif action!='MSA_TRANSFER_AUTHORIZATION_REQUIRED':
                raise HTTPException(409,'MSA_TRANSFER_NOT_REQUESTED')
            scope=result['materials']['evidence'].get('msa_transfer_scope')
            if not scope or scope.get('research_id')!=str(rid) or scope.get('revision')!=body.revision:
                raise HTTPException(409,'MSA_TRANSFER_NOT_REQUESTED')
            try:
                signed=grant(scope)
            except (ValueError,OSError,KeyError,TypeError):
                signed=None
            if not signed or (previous and previous['grant_sha256']==digest(signed)):
                raise HTTPException(409,'MATCHING_SIGNED_MSA_TRANSFER_REQUIRED')
            return recheck_materials(conn,rid,body.revision,'msa-transfer:'+digest(signed))
        return await mutate(request,check,offload=True)

    @routes.get('/screening-versions/{batch_id}/identities')
    def options(rid:UUID,batch_id:UUID):
        with db.transaction() as conn:
            return batch_options(conn,rid,batch_id)

    @routes.post('/calculation-scope')
    async def selection(rid:UUID,body:CalculationSelection,request:Request):
        return await mutate(request,lambda conn:select(conn,rid,body),offload=True)

    @routes.post('/screening-versions')
    async def apply_filter(rid:UUID,body:FilterVersion,request:Request):
        if (body.research_id!=rid or body.confirm_preview_sha256 or body.vina_below is None
                or not body.vina_below.is_finite()):
            raise HTTPException(422,'VALID_AUTOMATIC_SCREENING_FILTER_REQUIRED')
        def apply(conn):
            _lock_study(conn,rid)
            current=latest(conn,rid)
            rev=current['parameters']['revision'] if current else None
            if body.expected_revision!=rev:
                raise HTTPException(409,'PREPARATION_REVISION_CHANGED')
            intake=ScreeningIntake.model_validate(body.model_dump(exclude={'expected_revision'}))
            result=screen(conn,intake,register_qualified=True)
            applied=active_filter(conn,rid,body.source_input_id)
            if not applied or applied['content_sha256']!=result['preview_sha256']:
                conn.execute("""INSERT INTO input_batches(id,research_id,kind,status,content_sha256,metadata)
                    VALUES(%s,%s,'SCREENING_FILTER_CHOICE','APPLIED',%s,%s)""",
                    (new_id(),rid,result['preview_sha256'],json_value({'source_input_id':str(body.source_input_id)})))
            if current and current['parameters']['molecule_ids'] and current['parameters']['filter_sha256']!=result['preview_sha256']:
                select(conn,rid,CalculationSelection(batch_id=current['parameters']['batch_id'],
                    mode=current['parameters']['mode'],molecule_ids=[],expected_revision=rev))
            return {**result,'scope_revision':current_revision(conn,rid)}
        return await mutate(request,apply,offload=True)
    return routes
