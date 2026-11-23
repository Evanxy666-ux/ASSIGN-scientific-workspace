"""Materialize frozen prospective selectors in the existing scientific queue.

A scope decision permits only its registered slots. Original per-job grants,
production preflight and Worker fencing remain mandatory at submission.
"""
import json
from uuid import UUID, NAMESPACE_URL, uuid5

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field

from .candidate_selection import require
from .cloud_runtime import validate_batch_binding
from .db import event, json_value
from .external_handoffs import Strict, registered_molecule, identity_blockers
from .independent_target_registry import artifact
from .optimization_portfolio import guard_gpu_capacity, qualified_first_seed, validate_child_job
from .prospective_protocols import load_frozen, compile_slots, SlotPreview
from .prospective_package import PackageInputs, package_inputs, compile_local
from .prospective_activation import ActivationInputs,StagedInputs,prepare_activation,prepare_staged_grant
from .workflows import build_scientific_graph, enqueue_scientific_graph
from ..execution_context import source_manifest_hash
from ..scientific.cloud_preflight import scientific_key
from ..scientific.contracts import digest

KIND='PROSPECTIVE_EXECUTION_SCOPE'


class PrepareSlots(SlotPreview):
    maximum_job_seconds: int = Field(gt=10, le=14400, strict=True)
    maximum_jobs: int = Field(gt=0, le=300, strict=True)
    maximum_total_seconds: int = Field(gt=0, strict=True)
    preflight_revision: str | None = Field(default=None,pattern=r'^[a-f0-9]{64}$')


class ConfirmScope(Strict):
    scope_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')


def stable(key):
    return str(uuid5(NAMESPACE_URL,'assign:prospective:'+key))


def parent_launch_fields(conn,rid,protocol,request,ids,input_batch_id):
    from .scientific_preflight import current_revision, validate_selection
    revision=current_revision(conn,rid)
    require(request.preflight_revision==revision,'PREPARATION_REVISION_CHANGED')
    fields={'launch_policy':'EXPLICIT_USER_LAUNCH_V1'}
    if revision:
        validate_selection(conn,rid,revision,ids,protocol['mode'],protocol['accession'],input_batch_id)
        fields['preflight_revision']=revision
    return fields


def prepare_reviewed_selection(conn,rid,selection,reviewed_policy_id):
    """Prepare a budget proposal for this revision without creating GPU authority."""
    from .prospective_protocols import ProtocolFreeze,freeze
    from .scientific_preflight import validate_selection
    ids=selection['molecule_ids']
    validate_selection(conn,rid,selection['revision'],ids,selection['mode'],selection['target_accession'],selection['batch_id'])
    row=conn.execute('SELECT id,version,target_accession,status,policy FROM target_policies WHERE id=%s FOR SHARE',
                     (reviewed_policy_id,)).fetchone()
    require(row and row['policy'].get('independent_review'),'INDEPENDENT_TARGET_REVIEW_REQUIRED')
    frozen=freeze(conn,rid,ProtocolFreeze(reviewed_target_policy_id=reviewed_policy_id,
                                          reviewed_policy_sha256=digest(row),mode=selection['mode']))
    pid=frozen['policy_id']
    # Match the existing per-slot, four-hour ceiling. This is a reviewable
    # proposal. Spending still requires separately enrolled resource signatures.
    maximum_seconds=14400
    preview=compile_slots(conn,rid,pid,SlotPreview(molecule_ids=ids,maximum_job_seconds=maximum_seconds))
    count=preview['remaining_jobs']
    result={'policy_id':pid,'estimated_jobs':count,'reused_count':len(preview['reused_first_seeds']),
            'maximum_total_seconds':count*maximum_seconds,'execution_authorized':False}
    if count:
        from .structure_exports import prepare_selected_ligands
        result['ligand_inputs']=prepare_selected_ligands(conn,rid,[s['molecule_id'] for s in preview['items']])
        if any(item['status'] not in ('QUALIFIED','CHOOSE_SOURCE') for item in result['ligand_inputs']):
            return result
        scope=prepare(conn,rid,pid,PrepareSlots(molecule_ids=ids,maximum_jobs=count,maximum_job_seconds=maximum_seconds,
                      maximum_total_seconds=count*maximum_seconds,preflight_revision=selection['revision']))
        result.update(run_id=scope['run_id'],scope_sha256=scope['scope_sha256'])
    return result


def prepare(conn, rid, pid, request, *, lineage=None):
    protocol=load_frozen(conn,rid,pid)
    preview=compile_slots(conn,rid,pid,request)
    slots=preview['items']
    require(len(slots)<=request.maximum_jobs and request.maximum_job_seconds<=request.maximum_total_seconds,
            'PROSPECTIVE_REQUEST_EXCEEDS_SCOPE')
    ids=sorted({s['molecule_id'] for s in slots})
    molecules=[registered_molecule(conn,rid,mid) for mid in ids]
    batches={m['batch_id'] for m in molecules}
    require(len(batches)==1 and len(set(m['external_id'] for m in molecules))==len(ids),
            'PROSPECTIVE_ONE_REGISTERED_INPUT_BATCH_PER_BRANCH_REQUIRED')
    selectors={m['external_id']:str(m['id']) for m in molecules}
    source=source_manifest_hash()
    scope={'schema_version':'ProspectiveExecutionScope.v1','research_id':str(rid),'policy_id':pid,
           'input_batch_id':str(batches.pop()),'slots':slots,'source_manifest_sha256':source,
           'limits':{'gpu_jobs':request.maximum_jobs,'gpu_seconds':request.maximum_total_seconds,
                     'per_job_seconds':request.maximum_job_seconds,'gpu_concurrency':1,'scientific_retries':0},
           'lineage':lineage}
    if not lineage:
        scope.update(parent_launch_fields(conn,rid,protocol,request,ids,scope['input_batch_id']))
    reused=preview.get('reused_first_seeds',[])
    if reused:
        scope['reused_first_seeds']=reused
    reused_names={ref['registered_molecule_id'] for ref in reused}
    fingerprint=digest(scope)
    run_id=stable(fingerprint)
    approval_id=stable(fingerprint+':scope')
    conn.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',('prospective:'+run_id,))
    run=conn.execute('SELECT * FROM runs WHERE id=%s',(run_id,)).fetchone()
    if not run:
        opts={'prospective_scope_sha256':fingerprint,'scope_approval_id':approval_id}
        if lineage:
            opts.update(lineage)
        conn.execute("""INSERT INTO runs(id,research_id,input_batch_id,target_policy_id,recipe,evidence_scope,status,
            desired_state,execution_id,source_manifest_sha256,parameters) VALUES(%s,%s,%s,%s,'SCIENCE_EVALUATION_V1',
            'SCIENTIFIC_EVALUATION','QUEUED','RUNNING',%s,%s,%s)""",
            (run_id,rid,scope['input_batch_id'],pid,stable(run_id+':execution'),source,json_value(opts)))
        graph=build_scientific_graph({'science':{'stage':'DERIVATIVE' if lineage else 'PARENT'},
            'selection':{'molecule_ids':sorted(selectors),'target_accessions':[protocol['accession']]},
            'reused_first_seeds':reused})
        nodes=[n for n in graph if 'seed' not in n['parameters'] or n['parameters']['seed'] in protocol['seeds']]
        node_keys={n['node_key'] for n in nodes}
        for n in nodes:
            p=n['parameters']
            p.update(opts)
            if p.get('molecule_id'):
                p['registry_molecule_id']=selectors[p['molecule_id']]
            n['dependencies']=[k for k in n['dependencies'] if k in node_keys]
            if n['kind']=='d2' and p['seed']!=17 and p['molecule_id'] not in reused_names:
                n['dependencies'].append(n['node_key'].rsplit('.',1)[0]+'.plip_seed_17')
        enqueue_scientific_graph(conn,run_id,nodes,identity_factory=lambda k,role:stable(run_id+':'+k+':'+role))
        conn.execute('INSERT INTO approvals(id,run_id,kind,status,scope) VALUES(%s,%s,%s,%s,%s)',
                     (approval_id,run_id,KIND,'PENDING',json_value(scope)))
        event(conn,run_id,'PROSPECTIVE_SCOPE_PREPARED',{'scope_sha256':fingerprint,'slot_count':len(slots)})
    result=scope_status(conn,rid,pid,run_id)
    require(result['scope_sha256']==fingerprint,'PROSPECTIVE_SCOPE_DRIFT')
    return result


def _scope(conn,rid,pid,run_id,*,lock=False):
    row=conn.execute("""SELECT a.*,r.parameters AS run_parameters,r.source_manifest_sha256 FROM runs r
            JOIN approvals a ON a.run_id=r.id AND a.id::text=r.parameters->>'scope_approval_id'
            WHERE r.id=%s AND r.research_id=%s AND r.target_policy_id=%s AND a.kind=%s"""+
            (' FOR UPDATE OF a' if lock else ''),(run_id,rid,pid,KIND)).fetchone()
    require(row,'PROSPECTIVE_SCOPE_NOT_IN_RESEARCH',404)
    scope=row['scope']
    require(scope.get('policy_id')==pid and scope.get('research_id')==str(rid)
            and scope.get('source_manifest_sha256')==row['source_manifest_sha256']
            and digest(scope)==row['run_parameters']['prospective_scope_sha256']
            and stable(digest(scope))==str(run_id),'PROSPECTIVE_SCOPE_DRIFT')
    return row


def scope_status(conn,rid,pid,run_id):
    row=_scope(conn,rid,pid,run_id)
    tasks=conn.execute("""SELECT t.id AS task_id,t.node_key,t.status,t.parameters->>'seed' AS seed,
        t.parameters->>'molecule_id' AS molecule_id,e.remote_id,a.state AS external_state,
        g.status AS exact_grant_status,q.status AS qc_status,p.status AS plip_status,
        COALESCE(prep.error_code,q.error_code,p.error_code,t.error_code,cl.error_code) AS hold_reason,
        cl.status AS terminal_lease_status,
        prep.status AS preparation_status,prep.operation AS preparation_stage,
        (SELECT a.id FROM artifacts a WHERE a.run_id=t.run_id AND a.execution_id=t.execution_id
         AND a.kind='PROSPECTIVE_LOCAL_INPUT_PACKAGE' ORDER BY a.created_at DESC,a.id DESC LIMIT 1) AS local_package_artifact_id,
        EXISTS(SELECT FROM task_dependencies d JOIN tasks dep ON dep.run_id=d.run_id AND dep.node_key=d.depends_on
               WHERE d.run_id=t.run_id AND d.node_key=t.node_key AND dep.status<>'COMPLETED') AS waiting_inputs
        FROM tasks t LEFT JOIN external_jobs e ON e.task_id=t.id AND e.provider='CLOUD_BOLTZ'
        LEFT JOIN assign_cloud_attempts a ON a.job_id=e.remote_id AND a.attempt_id='attempt_0001'
        LEFT JOIN LATERAL (SELECT g.status FROM approvals g WHERE g.run_id=t.run_id AND g.kind='CLOUD_D2_EXECUTION'
            AND g.scope->>'task_id'=t.id::text AND (e.remote_id IS NULL OR g.scope->>'job_id'=e.remote_id)
            ORDER BY g.created_at DESC,g.id DESC LIMIT 1) g ON true
        LEFT JOIN task_dependencies dq ON dq.run_id=t.run_id AND dq.depends_on=t.node_key
            AND dq.node_key=regexp_replace(t.node_key,'[.]d2_seed_','.qc_seed_')
        LEFT JOIN tasks q ON q.run_id=t.run_id AND q.node_key=dq.node_key AND q.kind='qc'
        LEFT JOIN task_dependencies dp ON dp.run_id=q.run_id AND dp.depends_on=q.node_key
            AND dp.node_key=regexp_replace(q.node_key,'[.]qc_seed_','.plip_seed_')
        LEFT JOIN tasks p ON p.run_id=q.run_id AND p.node_key=dp.node_key AND p.kind='plip'
        LEFT JOIN tasks cl ON cl.run_id=t.run_id AND cl.parameters->>'target_task_id'=t.id::text
            AND cl.parameters->>'schema'='ProspectiveBatchTerminalLease.v1'
        LEFT JOIN LATERAL (SELECT x.status,x.error_code,x.parameters->>'schema' AS operation FROM tasks x
            WHERE x.run_id=t.run_id AND x.kind='cloud_prepare' AND x.parameters->>'target_task_id'=t.id::text
            AND x.parameters->>'schema'=ANY(%s) AND x.status<>'COMPLETED'
            ORDER BY CASE WHEN x.status='RUNNING' THEN 0
                          WHEN x.status IN ('HOLD','FAILED','NEEDS_REVIEW') THEN 1 ELSE 2 END,
                     x.created_at,x.node_key LIMIT 1) prep ON true
        WHERE t.run_id=%s AND t.kind='d2' ORDER BY t.node_key""",
        (['ProspectiveBatchBind.v1','ProspectiveBatchTransfer.v1','ProspectiveApprovedActivation.v1'],run_id)).fetchall()
    retained=conn.execute("""SELECT 1 FROM tasks c JOIN external_jobs e
        ON e.task_id::text=c.parameters->>'target_task_id' AND e.provider='CLOUD_BOLTZ'
        WHERE c.parameters->>'schema'='ProspectiveBatchTerminalLease.v1'
        AND c.status IN ('HOLD','FAILED','NEEDS_REVIEW','BLOCKED','CANCELLED') LIMIT 1""").fetchone()
    display_status=row['status']
    if display_status=='PENDING' and row['scope'].get('launch_policy')=='EXPLICIT_USER_LAUNCH_V1':
        from .prospective_batch import KIND as BATCH_KIND,SCHEMA as BATCH_SCHEMA
        signed=conn.execute("""SELECT 1 FROM approvals WHERE run_id=%s AND kind=%s AND status='APPROVED'
            AND scope->>'schema'=%s AND scope->>'scope_sha256'=%s""",
            (run_id,BATCH_KIND,BATCH_SCHEMA,row['run_parameters']['prospective_scope_sha256'])).fetchone()
        if signed:
            display_status='SIGNED_PENDING_LAUNCH'
    for task in tasks:
        if retained and task['status']=='QUEUED' and task['preparation_stage']=='ProspectiveBatchBind.v1':
            task['hold_reason']='TERMINAL_GPU_LEASE_REQUIRES_RECONCILIATION'
        task['execution_stage']=execution_stage(task,display_status)
    reuse=conn.execute("""SELECT parameters->>'molecule_id' AS molecule_id,17 AS seed,status,error_code AS hold_reason
        FROM tasks WHERE run_id=%s AND kind='reused_seed_gate' ORDER BY node_key""",(run_id,)).fetchall()
    return {'run_id':str(run_id),'policy_id':pid,'approval_id':str(row['id']),'scope_sha256':digest(row['scope']),
            'launch_policy':row['scope'].get('launch_policy'),
            'scope_status':row['status'],'slots':row['scope']['slots'],'limits':row['scope']['limits'],
            'tasks':tasks,'reuse_tasks':reuse,'reused_first_seeds':row['scope'].get('reused_first_seeds',[]),'requires_exact_job_grants':True}


def execution_stage(task,scope_status):
    external=task['external_state']
    if task['remote_id'] and external not in {'RUNNING','SUBMITTED','COMPLETED','FAILED','CANCELLED'}:
        return 'RECONCILING'
    if external=='SUBMITTED':
        return 'REMOTE_SUBMITTED'
    if external=='RUNNING':
        return 'REMOTE_RUNNING'
    if external in {'FAILED','CANCELLED'} or task['status'] in {'HOLD','NEEDS_REVIEW','BLOCKED','FAILED','PAUSED','CANCELLED'}:
        return 'HOLD'
    if external=='COMPLETED':
        if task['status']!='COMPLETED':
            return 'REMOTE_FINISHED'
        if any(task[k] in {'HOLD','NEEDS_REVIEW','BLOCKED','FAILED','PAUSED','CANCELLED'} for k in ('qc_status','plip_status')):
            return 'HOLD'
        if task['qc_status']!='COMPLETED':
            return 'STRUCTURE_QC'
        return 'COMPLETE' if task['plip_status']=='COMPLETED' else 'CONTACT_ANALYSIS'
    if scope_status!='APPROVED':
        if scope_status=='SIGNED_PENDING_LAUNCH':
            return 'SIGNED_PENDING_LAUNCH'
        return 'WAITING_SCOPE_APPROVAL' if scope_status=='PENDING' else 'HOLD'
    if task.get('hold_reason')=='TERMINAL_GPU_LEASE_REQUIRES_RECONCILIATION':
        return 'HOLD'
    if task.get('preparation_status') in {'HOLD','NEEDS_REVIEW','BLOCKED','FAILED','PAUSED','CANCELLED'}:
        return 'HOLD'
    if task.get('preparation_status')=='RUNNING':
        return 'PREPARING_INPUTS'
    if task['waiting_inputs']:
        return 'WAITING_INPUTS'
    if task['exact_grant_status']!='APPROVED':
        return 'WAITING_EXACT_GRANT'
    return 'WORKER_PREFLIGHT' if task['status']=='RUNNING' else 'WAITING_WORKER'


def confirm(conn,rid,pid,run_id,fingerprint,*,from_portfolio=False):
    row=_scope(conn,rid,pid,run_id,lock=True)
    require(digest(row['scope'])==fingerprint,'PROSPECTIVE_SCOPE_CONFIRMATION_DRIFT')
    require(bool(row['scope'].get('lineage'))==from_portfolio,'PROSPECTIVE_PORTFOLIO_AUTHORITY_REQUIRED')
    if not from_portfolio and (row['scope'].get('launch_policy')=='EXPLICIT_USER_LAUNCH_V1' or row['status']=='PENDING'):
        from .prospective_batch import require_launch
        require_launch(conn,run_id,fingerprint)
    decision={'scope_sha256':fingerprint,'origin':'APPROVED_PORTFOLIO' if from_portfolio else 'EXPLICIT_RESEARCH_SCOPE'}
    if row['status']=='PENDING':
        conn.execute("UPDATE approvals SET status='APPROVED',decision=%s WHERE id=%s",(json_value(decision),row['id']))
        event(conn,run_id,'PROSPECTIVE_SCOPE_CONFIRMED',decision)
    else:
        require(row['status']=='APPROVED' and row['decision']==decision,'PROSPECTIVE_SCOPE_NO_LONGER_ACTIVE')
    return scope_status(conn,rid,pid,run_id)


def verify_execution_policy(conn,run,task,binding,frozen):
    row=validate_batch_binding(run,task,binding,verify_files=False)
    reviewed=conn.execute('SELECT * FROM target_policies WHERE id=%s',(frozen['reviewed_policy_id'],)).fetchone()
    require(reviewed and reviewed['status']=='APPROVED' and digest({k:reviewed[k] for k in
        ('id','version','target_accession','status','policy')})==frozen['reviewed_policy_sha256'],
        'PROSPECTIVE_REVIEWED_POLICY_DRIFT')
    # A separately registered native Cloud policy must be pinned by the original scientific review.
    pin=reviewed['policy'].get('cloud_policy_binding') or {'id':reviewed['id'],'sha256':digest(reviewed['policy'])}
    actual=conn.execute('SELECT * FROM target_policies WHERE id=%s',(row['policy_registration_id'],)).fetchone()
    require(isinstance(pin,dict) and actual and actual['status']=='APPROVED' and str(actual['version'])==row['policy_version']
            and pin.get('id')==actual['id'] and pin.get('sha256')==digest(actual['policy'])==row['target_policy_sha256']
            and actual['target_accession']==frozen['accession'],'PROSPECTIVE_PHYSICAL_TARGET_POLICY_MISMATCH')


def admit(conn,run,task,binding,grant,preflight):
    """Runs within the original queue's fenced submission transaction."""
    from .cloud_runtime import validate_approval
    spec=binding.spec
    skey=scientific_key(spec)
    require(preflight.get('status')=='PASS' and preflight.get('mode')=='REGISTERED_PRODUCTION'
            and preflight.get('scientific_key')==skey and preflight.get('job_spec_sha256')==digest(spec),
            'PROSPECTIVE_PRODUCTION_PREFLIGHT_REQUIRED')
    validate_approval(grant,run,task,binding)
    from .prospective_activation import recheck_grant_authority
    recheck_grant_authority(conn,run,task,spec['grant'],grant,claim=True)
    rid,pid=run['research_id'],run['target_policy_id']
    row=_scope(conn,rid,pid,run['id'],lock=True)
    scope=row['scope']
    if scope.get('launch_policy')=='EXPLICIT_USER_LAUNCH_V1':
        from .prospective_batch import require_launch
        require_launch(conn,run['id'],digest(scope))
    p=task['parameters']
    require(row['status']=='APPROVED' and (row['decision'] or {}).get('scope_sha256')==digest(scope)
            and str(row['id'])==p.get('scope_approval_id') and p.get('prospective_scope_sha256')==digest(scope)
            and all(p.get(k)==v for k,v in (scope['lineage'] or {}).items()),'PROSPECTIVE_SCOPE_APPROVAL_REQUIRED')
    frozen=load_frozen(conn,rid,pid)
    verify_execution_policy(conn,run,task,binding,frozen)
    mid=p.get('registry_molecule_id')
    matches=[s for s in scope['slots'] if s['molecule_id']==mid and s['seed']==p['seed']]
    molecule=registered_molecule(conn,rid,mid)
    require(len(matches)==1 and not identity_blockers(conn,molecule) and str(molecule['batch_id'])==scope['input_batch_id']
            and molecule['external_id']==p.get('molecule_id') and matches[0]['identity_hash']==molecule['identity']['identity_hash'],
            'PROSPECTIVE_MOLECULE_SLOT_DRIFT')
    mapping=json.loads(artifact(conn,rid,frozen['source_bindings']['mapping'])[1])
    validate_child_job(spec,molecule['identity'],frozen,mapping,frozen['seeds'],p['seed'])
    saved=[r for r in scope.get('reused_first_seeds',[]) if r['registered_molecule_id']==molecule['external_id']]
    if saved:
        from .prospective_seed_reuse import completed_gates
        from ..scientific.cloud_job_contract import seed_reuse_sha256
        completed=completed_gates(conn,rid,pid,mid,[run['id']])
        registered=[r for r in binding.batch_manifest.get('reused_first_seeds',[]) if r['registered_molecule_id']==molecule['external_id']]
        require(len(saved)==1 and saved==completed==registered and p['seed'] in {29,43}
                and saved[0]['scientific_contract_sha256']==seed_reuse_sha256(spec),
                'PROSPECTIVE_STRICT_ORIGINAL_SEED_REUSE_REQUIRED')
    elif p['seed']!=17:
        first=conn.execute('''SELECT t.run_id,t.node_key,e.remote_id,j.scientific_key FROM tasks t
            JOIN external_jobs e ON e.task_id=t.id AND e.provider='CLOUD_BOLTZ' JOIN assign_cloud_jobs j ON j.job_id=e.remote_id
            WHERE t.run_id=%s AND t.kind='d2' AND t.status='COMPLETED' AND t.parameters->>'registry_molecule_id'=%s
              AND t.parameters->>'seed'='17' ''',(run['id'],mid)).fetchall()
        require(len(first)==1,'PROSPECTIVE_QUALIFIED_FIRST_SEED_REQUIRED')
        qualified_first_seed(conn,**first[0])
    # Re-imports and aliases may use different filenames or an equivalent input
    # representation. An outstanding evaluation of that identity is reviewed
    # for reuse even when the incoming exact scientific key differs.
    identity=molecule['identity']
    from .prospective_seed_reuse import shared_protocol
    common=shared_protocol(frozen)
    logical=digest([common,identity['full_inchikey'],identity['canonical_isomeric_smiles'],p['seed']])
    conn.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',('prospective-slot:'+logical,))
    prior=conn.execute("""SELECT 1 FROM external_jobs e JOIN tasks t ON t.id=e.task_id JOIN runs r ON r.id=t.run_id
        JOIN molecules m ON m.id::text=t.parameters->>'registry_molecule_id' JOIN target_policies policy ON policy.id=r.target_policy_id
        WHERE r.research_id=%s AND (policy.policy-'mode'-'seeds')=%s AND t.parameters->>'seed'=%s AND e.provider='CLOUD_BOLTZ'
          AND m.identity->>'full_inchikey'=%s AND m.identity->>'canonical_isomeric_smiles'=%s""",
        (rid,json_value(common),str(p['seed']),identity['full_inchikey'],identity['canonical_isomeric_smiles'])).fetchone()
    require(not prior,'EXISTING_SCIENTIFIC_JOB_RECONCILE_OR_REUSE')
    conn.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',('scientific:'+skey,))
    # Intent can precede its remote ledger row, including in a different Run namespace.
    existing=conn.execute('''SELECT 1 FROM external_jobs e JOIN tasks t ON t.id=e.task_id JOIN approvals a
        ON a.run_id=t.run_id AND a.scope->>'task_id'=t.id::text WHERE e.provider='CLOUD_BOLTZ'
        AND a.kind='CLOUD_D2_EXECUTION' AND a.scope->>'scientific_key'=%s''',(skey,)).fetchone()
    require(not existing and not conn.execute('SELECT 1 FROM assign_cloud_jobs WHERE scientific_key=%s',(skey,)).fetchone(),
            'EXISTING_SCIENTIFIC_JOB_RECONCILE_OR_REUSE')
    used=conn.execute('''SELECT a.state,a.receipt,%s::integer AS max_seconds FROM tasks t JOIN external_jobs e
        ON e.task_id=t.id AND e.provider='CLOUD_BOLTZ' LEFT JOIN assign_cloud_attempts a ON a.job_id=e.remote_id
        WHERE t.run_id=%s''',(scope['limits']['per_job_seconds'],run['id'])).fetchall()
    guard_gpu_capacity(used,scope['limits'],spec['grant']['max_seconds'])


def create_execution_router(db,mutate):
    router=APIRouter(prefix='/api/v1/researches/{research_id}/prospective-protocols/{policy_id}')
    from .prospective_batch import attach_routes as attach_batch_routes
    attach_batch_routes(router,db,mutate)
    from .prospective_resource_authority import attach_routes
    attach_routes(router,mutate)
    from .prospective_runtime_review import attach_routes as attach_runtime_review
    attach_runtime_review(router,db,mutate)
    from .prospective_staging import attach_routes as attach_transfer_routes
    attach_transfer_routes(router,mutate)
    from .prospective_worker_activation import attach_routes as attach_activation_routes
    attach_activation_routes(router,db,mutate)

    @router.post('/prepare')
    async def prepare_registered(research_id:UUID,policy_id:str,body:PrepareSlots,request:Request):
        return await mutate(request,lambda conn:prepare(conn,research_id,policy_id,body))

    @router.get('/executions/{run_id}')
    def get_status(research_id:UUID,policy_id:str,run_id:UUID):
        with db.transaction() as conn:
            return scope_status(conn,research_id,policy_id,run_id)

    @router.get('/executions/{run_id}/tasks/{task_id}/package-inputs')
    def allowed_package_inputs(research_id:UUID,policy_id:str,run_id:UUID,task_id:UUID):
        with db.transaction() as conn:
            return package_inputs(conn,research_id,policy_id,run_id,task_id)

    @router.post('/executions/{run_id}/tasks/{task_id}/package')
    async def prepare_local_package(research_id:UUID,policy_id:str,run_id:UUID,task_id:UUID,body:PackageInputs,request:Request):
        from .prospective_protocols import input_error
        from ..scientific.contracts import ScientificError
        def prepare_files(conn):
            try:
                return compile_local(conn,research_id,policy_id,run_id,task_id,body)
            except (ScientificError,ValueError,KeyError,TypeError,OSError) as exc:
                raise input_error(exc) from None
        return await mutate(request,prepare_files,offload=True)

    @router.post('/executions/{run_id}/tasks/{task_id}/activation-candidate')
    async def preview_activation(research_id:UUID,policy_id:str,run_id:UUID,task_id:UUID,body:ActivationInputs,request:Request):
        from .prospective_protocols import input_error
        from .cloud_runtime import CloudDisabled
        def prepare_candidate(conn):
            try:
                return prepare_activation(conn,research_id,policy_id,run_id,task_id,body)
            except (ValueError,KeyError,TypeError,OSError,CloudDisabled) as exc:
                raise input_error(exc) from None
        return await mutate(request,prepare_candidate,offload=True)

    @router.post('/executions/{run_id}/tasks/{task_id}/prepare-exact-grant')
    async def prepare_exact_grant(research_id:UUID,policy_id:str,run_id:UUID,task_id:UUID,body:StagedInputs,request:Request):
        from .prospective_protocols import input_error
        from .cloud_runtime import CloudDisabled
        def prepare_child(conn):
            try:
                return prepare_staged_grant(conn,research_id,policy_id,run_id,task_id,body)
            except (ValueError,KeyError,TypeError,OSError,CloudDisabled) as exc:
                raise input_error(exc) from None
        return await mutate(request,prepare_child,offload=True)

    @router.get('/executions')
    def list_executions(research_id:UUID,policy_id:str):
        with db.transaction() as conn:
            load_frozen(conn,research_id,policy_id)
            rows=conn.execute("""SELECT r.id AS run_id,r.target_policy_id AS policy_id,r.created_at,
                a.status AS scope_status,r.parameters->>'prospective_scope_sha256' AS scope_sha256
                FROM runs r JOIN approvals a ON a.run_id=r.id AND r.parameters->>'scope_approval_id'=a.id::text
                WHERE r.research_id=%s AND r.target_policy_id=%s AND a.kind=%s
                ORDER BY r.created_at DESC,r.id DESC""",(research_id,policy_id,KIND)).fetchall()
            return {'items':rows}

    @router.post('/executions/{run_id}/approve')
    async def approve(research_id:UUID,policy_id:str,run_id:UUID,body:ConfirmScope,request:Request):
        return await mutate(request,lambda conn:confirm(conn,research_id,policy_id,run_id,body.scope_sha256))

    return router
