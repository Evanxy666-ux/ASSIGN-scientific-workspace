"""Read the existing research queue and ledgers, and scope controls to their owning study."""
from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import Field

from . import queue
from .db import event
from .models import ReasonRequest
from .research_management import lookup

STAGES = (
    ('study_created','/'),('molecular_input','/candidates/'),('identity_qc','/candidates/'),
    ('target_preflight','/'),('literature','/literature/'),('on_target','/'),
    ('contact_analysis','/interactions/'),('candidate_screening','/candidates/'),
    ('target_fishing','/target-fishing/'),('off_target','/target-fishing/'),
    ('prioritization','/candidates/'),('optimization','/syncraft/'),
    ('derivative_evaluation','/syncraft/'),('reports','/reports/'),
)
HOLD = {'FAILED','HOLD','BLOCKED','NEEDS_REVIEW'}

# The original ledger guarantees one Job identity; its attempt is taken from
# the bound task result. Legacy rows with no attempt pin can resolve only if
# a single attempt exists. An ambiguous/stale pin remains pending review.
ATTEMPT_JOIN=""" LEFT JOIN LATERAL (
    SELECT ax.* FROM assign_cloud_attempts ax
    WHERE ax.job_id=e.remote_id AND coalesce(t.result->'binding'->>'job_id',t.result->>'job_id',e.remote_id)=e.remote_id
    AND (ax.attempt_id=coalesce(t.result->'binding'->>'attempt_id',t.result->>'attempt_id') OR
        (coalesce(t.result->'binding'->>'attempt_id',t.result->>'attempt_id') IS NULL AND NOT EXISTS
         (SELECT 1 FROM assign_cloud_attempts other WHERE other.job_id=ax.job_id AND other.attempt_id<>ax.attempt_id)))
) a ON true """

def workflow(conn,rid):
    # Counts refer to this study's registered outputs. Planned future work has
    # no denominator. Legacy replay and unsigned drafts cannot qualify new work.
    studies=conn.execute("""SELECT r.target_accession,
        (SELECT count(*) FROM input_batches b JOIN input_batches source
          ON source.id::text=b.metadata->>'source_input_id' AND source.research_id=b.research_id
          AND source.kind IN ('RAW_CSV','RAW_CSV_BYTES')
          WHERE b.research_id=r.id AND b.kind='DRUGCLIP') inputs,
        (SELECT count(*) FROM input_batches WHERE research_id=r.id AND kind IN
            ('SCREENING_DRAFT','RAW_CSV_BYTES','RAW_CSV','MOLECULES')) drafts,
        (SELECT count(DISTINCT coalesce(ce.identity_hash,m.id::text)) FROM molecules m JOIN input_batches b ON b.id=m.batch_id
          LEFT JOIN source_chemical_bindings cb ON cb.source_record_id=m.source_record_id AND cb.status='REGISTERED'
          LEFT JOIN chemical_entities ce ON ce.identity_hash=cb.identity_hash AND ce.identity_hash=m.identity->>'identity_hash'
              AND ce.full_inchikey=m.identity->>'full_inchikey' AND m.identity_status='REGISTERED_AS_REPRESENTED'
          WHERE b.research_id=r.id AND b.kind IN ('DRUGCLIP','MOLECULES')) molecules,
        (SELECT count(DISTINCT cb.identity_hash) FROM molecules m JOIN input_batches b ON b.id=m.batch_id
          JOIN source_chemical_bindings cb ON cb.source_record_id=m.source_record_id AND cb.status='REGISTERED'
          JOIN chemical_entities ce ON ce.identity_hash=cb.identity_hash AND ce.identity_hash=m.identity->>'identity_hash'
          AND ce.full_inchikey=m.identity->>'full_inchikey'
          WHERE b.research_id=r.id AND b.kind IN ('DRUGCLIP','MOLECULES')
          AND m.identity_status='REGISTERED_AS_REPRESENTED') identities,
        (SELECT count(*) FROM target_policies WHERE policy->>'research_id'=r.id::text AND target_accession=r.target_accession
          AND status='PROTOCOL_FROZEN') policies,
        (SELECT count(*) FROM (SELECT DISTINCT ON(policy_id,payload->'protocol'->>'run_id') payload FROM candidate_prospective_screenings
          WHERE research_id=r.id ORDER BY policy_id,payload->'protocol'->>'run_id',created_at DESC,id DESC) scoped
          WHERE payload->'result'->>'status'='COMPLETE') screenings,
        (SELECT count(DISTINCT (policy_id,payload->'protocol'->>'run_id')) FROM candidate_prospective_screenings WHERE research_id=r.id) screening_scopes,
        (SELECT count(*) FROM candidate_target_pairs WHERE research_id=r.id) pairs,
        (SELECT bool_and(payload->'result'->>'status'='COMPLETE' AND payload->'result'->>'candidate_count'='0')
         FROM (SELECT DISTINCT ON(policy_id,payload->'protocol'->>'run_id') payload FROM candidate_prospective_screenings
          WHERE research_id=r.id ORDER BY policy_id,payload->'protocol'->>'run_id',created_at DESC,id DESC) scoped) no_candidates,
        (SELECT bool_and(payload->'selected_ids'='[]'::jsonb) FROM candidate_selection_decisions WHERE research_id=r.id) empty_selection,
        (SELECT count(*) FROM candidate_selection_decisions WHERE research_id=r.id) decisions,
        (SELECT count(*) FROM optimization_portfolios WHERE research_id=r.id) portfolios,
        (SELECT count(*) FROM portfolio_child_origins o JOIN optimization_portfolios p ON p.id=o.portfolio_id
          WHERE p.research_id=r.id) accepted_origins,
        (SELECT count(*) FROM portfolio_reports WHERE research_id=r.id) reports,
        (SELECT count(*) FROM external_handoffs WHERE research_id=r.id AND
          manifest->>'contract_version'='2.0' AND coalesce(manifest->>'query_origin','PROSPECTIVE')='PROSPECTIVE') handoffs,
        (SELECT count(*) FROM external_handoffs WHERE research_id=r.id AND state='WAITING_EXTERNAL_DRUGCLIP_RESULT'
          AND manifest->>'contract_version'='2.0' AND coalesce(manifest->>'query_origin','PROSPECTIVE')='PROSPECTIVE') awaiting_returns,
        ARRAY(SELECT id FROM external_handoffs WHERE research_id=r.id AND state IN ('TARGET_QUALIFICATION','READY')
          AND qualification->>'status'='QUALIFIED' AND manifest->>'contract_version'='2.0'
          AND coalesce(manifest->>'query_origin','PROSPECTIVE')='PROSPECTIVE') reviewed_handoffs
        FROM researches r WHERE r.id=%s""",(rid,)).fetchone()
    if not studies:
        raise HTTPException(404,'RESEARCH_NOT_FOUND')
    values=dict(studies)
    from .prospective_returned_target import binding
    qualified_handoffs=0
    for handoff_id in values['reviewed_handoffs']:
        try:
            binding(conn,rid,values['target_accession'],handoff_id)
        except (HTTPException,ValueError,KeyError,OSError,TypeError):
            continue
        qualified_handoffs+=1
    nodes=conn.execute("""SELECT t.kind,CASE
        WHEN e.id IS NOT NULL AND coalesce(a.state,'EXTERNAL_JOB_UNKNOWN') IN ('SUBMIT_INTENT','EXTERNAL_JOB_UNKNOWN','CANCEL_REQUESTED')
             THEN 'RECONCILING'
        WHEN r.desired_state='PAUSED' AND t.status NOT IN ('COMPLETED','FAILED','NEEDS_REVIEW','BLOCKED','HOLD','CANCELLED') THEN 'PAUSED'
        WHEN t.kind='d2' AND t.status IN ('QUEUED','PAUSED') AND e.id IS NULL AND NOT EXISTS
            (SELECT 1 FROM approvals g WHERE g.run_id=r.id AND g.status='APPROVED'
             AND (g.kind='PROSPECTIVE_SIGNED_RESEARCH_BATCH' OR
                 (g.kind='CLOUD_D2_EXECUTION' AND g.scope->>'task_id'=t.id::text))) THEN 'WAITING_APPROVAL'
        WHEN t.kind='LITERATURE_SEARCH' AND t.status='COMPLETED' THEN CASE l.payload->>'retrieval_status'
             WHEN 'COMPLETE' THEN 'COMPLETED' WHEN 'PARTIAL' THEN 'PARTIAL' ELSE 'HOLD' END
        ELSE t.status END status,r.recipe,r.parameters ? 'portfolio_child_hash' derivative,
        p.target_accession,count(*) n FROM runs r JOIN tasks t ON t.run_id=r.id
        LEFT JOIN target_policies p ON p.id=r.target_policy_id LEFT JOIN literature_results l ON l.run_id=r.id
        LEFT JOIN external_jobs e ON e.task_id=t.id AND e.provider='CLOUD_BOLTZ'
        """+ATTEMPT_JOIN+""" WHERE r.research_id=%s AND (r.recipe='LITERATURE_SEARCH' OR
          (r.recipe='SCIENCE_EVALUATION_V1' AND r.parameters ? 'prospective_scope_sha256'))
        GROUP BY 1,2,3,4,5""",(rid,)).fetchall()
    def node_stage(predicate):
        rows=[r for r in nodes if predicate(r)]
        total=sum(r['n'] for r in rows)
        done=sum(r['n'] for r in rows if r['status']=='COMPLETED')
        if not total:
            return 'NOT_STARTED',0,None
        states={r['status'] for r in rows if r['status']!='COMPLETED'}
        status=('COMPLETE' if done==total else 'RECONCILING' if 'RECONCILING' in states else
                'HOLD' if states & HOLD else 'PAUSED' if states=={'PAUSED'} else
                'WAITING_APPROVAL' if 'WAITING_APPROVAL' in states else 'PARTIAL' if 'PARTIAL' in states else
                'CANCELLED' if states=={'CANCELLED'} else 'IN_PROGRESS')
        return status,done,total
    summaries={'study_created':('COMPLETE',1,1)}
    for key,field in [('molecular_input','inputs'),('identity_qc','identities'),('target_preflight','policies'),
                      ('candidate_screening','screenings'),('prioritization','decisions')]:
        count=values[field]
        summaries[key]=('COMPLETE' if count else 'NOT_STARTED',count,None)
    primary=lambda r: not r['derivative'] and r['target_accession']==values['target_accession']
    summaries['literature']=node_stage(lambda r:r['kind']=='LITERATURE_SEARCH')
    summaries['on_target']=node_stage(lambda r:primary(r) and r['kind'] in ('d2','reused_seed_gate'))
    summaries['contact_analysis']=node_stage(lambda r:primary(r) and r['kind'] in ('plip','reused_seed_gate'))
    summaries['target_fishing']=('HOLD' if len(values['reviewed_handoffs'])>qualified_handoffs
                                 else 'COMPLETE' if values['handoffs'] and values['handoffs']==qualified_handoffs
                                 else 'WAITING_EXTERNAL' if values['awaiting_returns']
                                 else 'IN_PROGRESS' if values['handoffs'] else 'NOT_STARTED',
                                 qualified_handoffs,values['handoffs'] or None)
    summaries['off_target']=node_stage(lambda r:not r['derivative'] and r['target_accession']!=values['target_accession'] and r['kind']=='plip')
    if values['pairs'] and summaries['off_target'][0]=='NOT_STARTED':
        summaries['off_target']=('COMPLETE',values['pairs'],None)
    if values['drafts'] and not values['inputs']:
        summaries['molecular_input']=('IN_PROGRESS',0,None)
    if values['molecules']:
        qualified=values['identities']
        summaries['identity_qc']=('COMPLETE' if qualified==values['molecules'] else
            'PARTIAL' if qualified else 'IN_PROGRESS',qualified,values['molecules'])
    if values['screening_scopes']>values['screenings']:
        summaries['candidate_screening']=('PARTIAL',values['screenings'],values['screening_scopes'])
    batches=conn.execute("""SELECT a.status approval_status,b.status batch_status,count(*) n
        FROM optimization_portfolios f JOIN approvals a ON a.id=f.approval_id
        JOIN portfolio_parents p ON p.portfolio_id=f.id LEFT JOIN syncraft_batches b ON b.id=p.batch_id
        WHERE f.research_id=%s GROUP BY 1,2""",(rid,)).fetchall()
    parents=sum(r['n'] for r in batches)
    finished=sum(r['n'] for r in batches if r['batch_status'] in ('COMPLETED','EXHAUSTED'))
    stalled=any(r['batch_status'] in HOLD or
                (r['approval_status']=='APPROVED' and r['batch_status'] is None) for r in batches)
    summaries['optimization']=('COMPLETE' if parents and parents==finished else 'HOLD' if stalled
                               else 'IN_PROGRESS' if parents else 'NOT_STARTED',finished,parents or None)
    summaries['derivative_evaluation']=node_stage(lambda r:r['derivative'] and r['kind']=='plip')
    outputs=conn.execute("""SELECT count(*) n FROM artifacts a JOIN runs r ON r.id=a.run_id
        WHERE r.research_id=%s AND a.kind='PROSPECTIVE_EVIDENCE_PACKAGE'""",(rid,)).fetchone()['n']
    reports=values['reports']+outputs
    summaries['reports']=('COMPLETE' if reports else 'NOT_STARTED',reports,None)
    from .scientific_preflight import latest
    preparation=latest(conn,rid)
    preparation_link=None
    if preparation and preparation['parameters']['molecule_ids']:
        materials=(preparation['result'] or {}).get('materials') or {}
        if materials.get('status')=='SCIENTIFICALLY_REVIEWED':
            summaries['target_preflight']=('COMPLETE',1,1)
        elif preparation['status'] in ('QUEUED','RUNNING') or materials.get('next_action')=='MSA_PREPARATION_QUEUED':
            summaries['target_preflight']=('IN_PROGRESS',0,1)
        else:
            summaries['target_preflight']=('WAITING_APPROVAL' if materials.get('status')=='DRAFT_PREPARED' else 'NEEDS_ACTION',0,1)
        source=conn.execute("SELECT metadata->>'source_input_id' AS source FROM input_batches WHERE id=%s AND research_id=%s",
                            (preparation['parameters']['batch_id'],rid)).fetchone()
        if source:
            preparation_link='&source='+str(UUID(source['source']))+'#scientific-preflight'
    stages=[]
    for n,(key,path) in enumerate(STAGES,1):
        state,done,total=summaries[key]
        args={'molecular_input':'&candidateView=import','identity_qc':'&candidateView=import',
              'prioritization':'&candidateView=selection','optimization':'&portfolioView=portfolio',
              'target_preflight':'#target-protocol','on_target':'#target-protocol'}.get(key,'')
        if preparation_link and key in ('target_preflight','on_target'):
            args=preparation_link
        stages.append(dict(stage=n,key=key,state=state,completed=done,total=total,current=False,
                           action_path=f'{path}?research={rid}{args}'))
    indexed={s['key']:s for s in stages}
    order=['molecular_input','target_preflight','identity_qc','on_target','contact_analysis','candidate_screening',
           'target_fishing','off_target','prioritization','optimization','derivative_evaluation','reports']
    if values['identities'] and summaries['identity_qc'][0]=='PARTIAL':
        order.remove('identity_qc')
    if values['no_candidates'] or values['empty_selection']:
        order=['reports']
    elif values['decisions'] and not values['handoffs']:
        order=[key for key in order if key not in ('target_fishing','off_target')]
    current=next((indexed[key] for key in order if indexed[key]['state']!='COMPLETE'),None)
    if current is None and indexed['literature']['state'] not in ('COMPLETE','NOT_STARTED'):
        current=indexed['literature']
    if current:
        current['current']=True
    return dict(research_id=rid,stages=stages,next_stage=current['key'] if current else None)


def actions(run):
    if run['recipe']=='SYNCRAFT_BATCH' or run['status'] in ('COMPLETED','CANCELLED') or run['desired_state']=='CANCELLED':
        return []
    if run['desired_state']=='PAUSED':
        return (['resume'] if run['status']=='PAUSED' else [])+['cancel']
    return ([] if run['status']=='NEEDS_REVIEW' else ['pause'])+['cancel']


RUN_COLUMNS="""r.id,r.id run_id,r.research_id,coalesce(m.display_name,s.name) research_name,
    coalesce(m.archived,false) archived,r.recipe,r.status,r.desired_state,r.evidence_scope,
    r.current_node,r.created_at,r.updated_at,r.error_code"""


def run_list(conn,rid,state,limit,offset):
    if rid:
        lookup(conn,rid)
    where=[]
    params=[]
    if rid:
        where.append('r.research_id=%s')
        params.append(rid)
    if state:
        where.append('r.status=%s')
        params.append(state)
    condition=' WHERE '+' AND '.join(where) if where else ''
    total=conn.execute('SELECT count(*) n FROM runs r'+condition,params).fetchone()['n']
    rows=conn.execute('SELECT '+RUN_COLUMNS+""",stats.*,ext.external_pending_count
        FROM runs r JOIN researches s ON s.id=r.research_id LEFT JOIN research_metadata m ON m.research_id=s.id
        CROSS JOIN LATERAL(SELECT count(*) task_count,count(*) FILTER(WHERE t.status='COMPLETED') completed_tasks,
            count(*) FILTER(WHERE t.status IN ('HOLD','FAILED','BLOCKED','NEEDS_REVIEW')) hold_count
            FROM tasks t WHERE t.run_id=r.id) stats
        CROSS JOIN LATERAL(SELECT count(*) external_pending_count FROM tasks t JOIN external_jobs e ON e.task_id=t.id
            """+ATTEMPT_JOIN+""" WHERE t.run_id=r.id AND e.provider='CLOUD_BOLTZ' AND
            coalesce(a.state,'EXTERNAL_JOB_UNKNOWN') NOT IN ('COMPLETED','FAILED','CANCELLED')) ext
        """+condition+' ORDER BY r.created_at DESC,r.id DESC LIMIT %s OFFSET %s',(*params,limit,offset)).fetchall()
    return dict(research_id=rid,items=[dict(r,allowed_actions=actions(r)) for r in rows],total=total,limit=limit,offset=offset)


def owned_run(conn,rid,run_id,lock=False):
    row=conn.execute('SELECT '+RUN_COLUMNS+''' FROM runs r JOIN researches s ON s.id=r.research_id
        LEFT JOIN research_metadata m ON m.research_id=s.id WHERE r.id=%s AND r.research_id=%s'''
        +(' FOR UPDATE OF r' if lock else ''),(run_id,rid)).fetchone()
    if not row:
        raise HTTPException(404,'RUN_NOT_FOUND_IN_RESEARCH')
    return row


def run_detail(conn,rid,run_id):
    run=owned_run(conn,rid,run_id)
    items=conn.execute("""SELECT t.id,t.node_key,t.kind,t.status,t.attempt_count,t.error_code,t.next_check_at,
        t.parameters->>'seed' seed,t.parameters->>'molecule_id' molecule_id,t.parameters->>'target_accession' target_accession,
        CASE WHEN e.id IS NOT NULL THEN coalesce(a.state,'EXTERNAL_JOB_UNKNOWN') END external_state,
        CASE WHEN e.id IS NOT NULL AND a.job_id IS NULL THEN 'ATTEMPT_BINDING_UNRESOLVED' END external_binding_issue,
        a.reserved_seconds,a.cost_mode,
        CASE WHEN a.state IN ('COMPLETED','FAILED','CANCELLED') THEN a.receipt->>'elapsed_seconds' END settled_seconds,
        (SELECT coalesce(jsonb_agg(d.depends_on ORDER BY d.depends_on),'[]') FROM task_dependencies d
         WHERE d.run_id=t.run_id AND d.node_key=t.node_key) dependencies,
        (SELECT coalesce(jsonb_agg(jsonb_build_object('ordinal',x.ordinal,'status',x.status,
          'started_at',x.started_at,'ended_at',x.ended_at,'reconciliation_count',x.reconciliation_count)
          ORDER BY x.ordinal),'[]') FROM task_attempts x WHERE x.task_id=t.id) attempts
        FROM tasks t LEFT JOIN external_jobs e ON e.task_id=t.id AND e.provider='CLOUD_BOLTZ'
        """+ATTEMPT_JOIN+""" WHERE t.run_id=%s ORDER BY t.created_at,t.node_key""",(run_id,)).fetchall()
    from .agent_incidents import attach_incidents
    attach_incidents(conn,rid,run_id,items)
    from .execution_accounting import execution_budget
    return {'research_id':rid,'run':dict(run,allowed_actions=actions(run)),'items':items,
            'gpu_budget':execution_budget(conn,run_id)}


def activity(conn,rid,before,limit):
    lookup(conn,rid)
    params=[rid,rid]
    predicate=''
    if before:
        try:
            when,source,number=before.split('|')
            if source not in ('management','run'):
                raise ValueError()
            params.extend((datetime.fromisoformat(when),source,int(number)))
        except (ValueError,OverflowError):
            raise HTTPException(422,'INVALID_ACTIVITY_CURSOR') from None
        predicate=' WHERE (created_at,source,seq)<(%s,%s,%s)'
    rows=conn.execute("""SELECT * FROM (
        SELECT e.id seq,'run' source,e.run_id,e.kind,e.created_at,e.payload->>'run_status' state,
               e.payload->>'node_key' node_key FROM events e JOIN runs r ON r.id=e.run_id WHERE r.research_id=%s
        UNION ALL SELECT id,'management',NULL,kind,created_at,NULL,NULL
               FROM research_management_events WHERE research_id=%s) data"""+predicate+
        ' ORDER BY created_at DESC,source DESC,seq DESC LIMIT %s',(*params,limit+1)).fetchall()
    items=[dict(row,id=f"{row['source']}-{row['seq']}") for row in rows[:limit]]
    before=None
    if len(rows)>limit:
        last=items[-1]
        before=f"{last['created_at'].isoformat()}|{last['source']}|{last['seq']}"
    return dict(research_id=rid,items=items,next_before=before)


class Control(ReasonRequest):
    expected_status:str=Field(min_length=1,max_length=64)


def router(db,mutate):
    api=APIRouter(prefix='/api/v1')

    @api.get('/tasks')
    def all_tasks(state:str|None=None,limit:int=Query(default=30,ge=1,le=100),offset:int=Query(default=0,ge=0)):
        with db.transaction() as conn:
            return run_list(conn,None,state,limit,offset)

    @api.get('/researches/{rid}/tasks')
    def tasks(rid:UUID,state:str|None=None,limit:int=Query(default=30,ge=1,le=100),offset:int=Query(default=0,ge=0)):
        with db.transaction() as conn:
            return run_list(conn,rid,state,limit,offset)

    @api.get('/researches/{rid}/tasks/{run_id}')
    def detail(rid:UUID,run_id:UUID):
        with db.transaction() as conn:
            return run_detail(conn,rid,run_id)

    @api.post('/researches/{rid}/tasks/{run_id}/{action}')
    async def controls(rid:UUID,run_id:UUID,action:Literal['pause','resume','cancel'],body:Control,request:Request):
        def apply(conn):
            run=owned_run(conn,rid,run_id,lock=True)
            if run['status']!=body.expected_status:
                raise HTTPException(409,'RUN_CONTROL_STATE_CHANGED')
            if action not in actions(run):
                raise HTTPException(409,'RUN_CONTROL_ACTION_UNAVAILABLE')
            try:
                queue.control_run(conn,run_id,action)
            except ValueError as exc:
                raise HTTPException(409,str(exc)) from None
            event(conn,run_id,action.upper()+'_REQUESTED',{'reason':body.reason,'effective_at':'NODE_BOUNDARY'})
            final=owned_run(conn,rid,run_id)
            return dict(final,allowed_actions=actions(final))
        return await mutate(request,apply,recovery_safe=action in ('pause','cancel'))

    @api.get('/researches/{rid}/tasks/{run_id}/{action}/receipt')
    def receipt(rid:UUID,run_id:UUID,action:Literal['pause','resume','cancel'],
                key:str=Query(min_length=8,max_length=120,pattern=r'^[A-Za-z0-9_-]+$')):
        with db.transaction() as conn:
            owned_run(conn,rid,run_id)
            row=conn.execute("""SELECT response->>'status' status,response->>'desired_state' desired_state,
                created_at FROM idempotency_keys WHERE key=%s AND endpoint=%s""",
                (key,f'POST:/api/v1/researches/{rid}/tasks/{run_id}/{action}')).fetchone()
            if not row:
                raise HTTPException(404,'RUN_CONTROL_RECEIPT_NOT_FOUND')
            return dict(row,research_id=rid,run_id=run_id,action=action)

    @api.get('/researches/{rid}/activity')
    def history(rid:UUID,before:str|None=None,limit:int=Query(default=50,ge=1,le=200)):
        with db.transaction() as conn:
            return activity(conn,rid,before,limit)

    @api.get('/researches/{rid}/workflow')
    def stages(rid:UUID):
        with db.transaction() as conn:
            return workflow(conn,rid)

    return api
