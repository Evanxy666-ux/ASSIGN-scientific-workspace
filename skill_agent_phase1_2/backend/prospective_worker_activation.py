"""Install one explicitly approved study job in the original Worker, retaining old management."""
import json
import os
from uuid import UUID, uuid5

from fastapi import Request

from . import cloud_bootstrap as boot, queue
from .candidate_selection import require
from .cloud_preparation import _production_busy, _publish_activation, _reference, validate_cpu_report
from .cloud_runtime import validate_approval
from .db import event, json_value
from .launch_readiness import ConnectionView, _stage
from .prospective_activation import StagedInputs
from .prospective_package import _context
from .prospective_batch_worker import TRANSFER, schedule_batch, stage_finished
from .research_compiler import _artifact
from ..execution_context import PLATFORM_ROOT
from ..run_paths import guarded
from ..scientific.contracts import file_hash
from ..scientific.research_package import put_json


SCHEMA = 'ProspectiveApprovedActivation.v1'


class ApprovedActivation(StagedInputs):
    exact_approval_id: UUID


def operator_inputs(conn, rid, pid, run_id, task_id):
    _,run,target,mol,frozen = _context(conn,rid,pid,run_id,task_id)
    results = {key:[] for key in ('runtime_readiness_artifact_id','local_package_artifact_id','draft_spec_artifact_id','resource_approval_id','activation_receipt_id',
                                  'stage_receipt_id','cpu_receipt_id','observation_id','exact_approval_id')}
    def append(key, row):
        results[key].append({'id':str(row['id']), 'name':str(row['created_at'])})
    for row in conn.execute("""SELECT * FROM artifacts WHERE run_id=%s AND kind IN
        ('CLOUD_RUNTIME_READINESS_PROOF','PROSPECTIVE_LOCAL_INPUT_PACKAGE','PROSPECTIVE_PENDING_ACTIVATION_RECEIPT','PROSPECTIVE_DRAFT_JOB_SPEC') ORDER BY created_at DESC,id""",(run_id,)):
        if row['execution_id']==target['execution_id'] and row['kind'] in ('PROSPECTIVE_DRAFT_JOB_SPEC','PROSPECTIVE_LOCAL_INPUT_PACKAGE'):
            append('draft_spec_artifact_id' if row['kind']=='PROSPECTIVE_DRAFT_JOB_SPEC' else 'local_package_artifact_id',row)
        if row['kind']=='PROSPECTIVE_PENDING_ACTIVATION_RECEIPT' and row['execution_id']==target['execution_id']:
            append('activation_receipt_id',row)
        if row['kind']=='CLOUD_RUNTIME_READINESS_PROOF':
            _,raw=_artifact(conn,rid,row['id'],row['kind'])
            proof=json.loads(raw)
            if (str(run['id']) in proof.get('allowed_run_ids',[]) and target['parameters']['seed'] in proof.get('allowed_seeds',[])
                and proof.get('allowed_molecule_inchikey')==mol['identity']['full_inchikey']
                and proof.get('construct_sha256')==frozen['construct_sha256']):
                append('runtime_readiness_artifact_id',row)
    for row in conn.execute("""SELECT id,created_at,scope,kind FROM approvals WHERE run_id=%s AND status='APPROVED'
        AND kind IN ('PROSPECTIVE_GPU_RESOURCE_AUTHORIZATION','CLOUD_D2_EXECUTION') ORDER BY created_at DESC,id""",(run_id,)):
        if row['kind']=='PROSPECTIVE_GPU_RESOURCE_AUTHORIZATION':
            append('resource_approval_id',row)
        elif row['scope'].get('task_id')==str(task_id):
            append('exact_approval_id',row)
    for row in conn.execute("""SELECT result,created_at FROM tasks WHERE run_id=%s AND kind='cloud_prepare'
        AND status='COMPLETED' AND parameters->>'schema'='ProspectiveInputTransfer.v1'
        AND parameters->>'target_task_id'=%s ORDER BY created_at DESC,id""",(run_id,str(task_id))):
        for key in ('stage_receipt_id','cpu_receipt_id','observation_id'):
            if row['result'].get(key):
                append(key,{'id':row['result'][key],'created_at':row['created_at']})
    stages=conn.execute("""SELECT id AS preparation_task_id,status,error_code AS hold_reason,parameters->>'schema' AS operation
        FROM tasks WHERE run_id=%s AND kind='cloud_prepare' AND parameters->>'target_task_id'=%s
        AND parameters->>'schema'=ANY(%s) ORDER BY created_at,id""",(run_id,str(task_id),['ProspectiveInputTransfer.v1',SCHEMA])).fetchall()
    return {'items':results,'preparation_tasks':stages,'measurement_selection':'RESOURCE_REVIEWER_ONLY'}


def validated(conn,rid,pid,run_id,task_id,body):
    from .prospective_staging import exact_job
    receipt,job,target=exact_job(conn,rid,pid,run_id,task_id,body.activation_receipt_id)
    row=conn.execute('SELECT * FROM approvals WHERE id=%s AND run_id=%s FOR SHARE',
                     (body.exact_approval_id,run_id)).fetchone()
    run=conn.execute('SELECT * FROM runs WHERE id=%s',(run_id,)).fetchone()
    require(str(body.exact_approval_id)==job.binding.approval_id and row and row['kind']=='CLOUD_D2_EXECUTION'
            and row['status']=='APPROVED','APPROVED_EXACT_GRANT_REQUIRED_FOR_ACTIVATION')
    validate_approval(row,run,target,job.binding)
    prep=conn.execute("""SELECT * FROM tasks WHERE run_id=%s AND kind='cloud_prepare' AND status='COMPLETED'
        AND parameters->>'schema'=ANY(%s) AND parameters->>'target_task_id'=%s""",
        (run_id,['ProspectiveInputTransfer.v1',TRANSFER],str(task_id))).fetchall()
    require(len(prep)==1 and all(prep[0]['result'].get(k)==str(getattr(body,k))
            for k in ('stage_receipt_id','cpu_receipt_id','observation_id'))
            and prep[0]['result'].get('approval_id')==job.binding.approval_id,
            'ORIGINAL_COMPLETED_TRANSFER_AND_EXACT_GRANT_REQUIRED')
    for key,kind in (('stage_receipt_id','CLOUD_REMOTE_STAGE_RECEIPT'),('cpu_receipt_id','CLOUD_PRE_GPU_CONTRACT'),
                     ('observation_id','CLOUD_ENVIRONMENT_ATTESTATION')):
        art,raw=_artifact(conn,rid,getattr(body,key),kind)
        require(art['run_id']==run['id'] and art['execution_id']==prep[0]['execution_id'],'TRANSFER_ARTIFACT_BINDING_DRIFT')
        if key=='stage_receipt_id':
            _stage(json.loads(raw),job)
        elif key=='cpu_receipt_id':
            validate_cpu_report(json.loads(raw),job.binding,job.registration)
    # This only installs a capability. The Worker obtains new hardware and remote-boundary observations before intent.
    return receipt


def current_pointer():
    if not guarded(PLATFORM_ROOT/boot.ACTIVATION_NAME).exists():
        return None
    return boot._json(boot.ACTIVATION_NAME,limit=16384)[0]


def enqueue(conn,rid,pid,run_id,task_id,body):
    queue.lock_run(conn,run_id)
    key=uuid5(task_id,'publish-approved-prospective-worker-activation')
    requested=body.model_dump(mode='json')
    old=conn.execute('SELECT * FROM tasks WHERE id=%s AND run_id=%s',(key,run_id)).fetchone()
    if old:
        require(old['parameters']['proofs']==requested and old['parameters']['research_id']==str(rid)
                and old['parameters']['policy_id']==pid,'EXISTING_ACTIVATION_PROOFS_DIFFER')
        return {'preparation_task_id':str(key),'execution_task_id':str(task_id),'status':old['status']}
    validated(conn,rid,pid,run_id,task_id,body)
    require(_production_busy(conn) is None,'UNSETTLED_EXTERNAL_JOB_RETAIN_ORIGINAL_ACTIVATION')
    params={'schema':SCHEMA,'research_id':str(rid),'policy_id':pid,'target_task_id':str(task_id),
            'proofs':requested,'previous':current_pointer()}
    conn.execute("""INSERT INTO tasks(id,run_id,kind,status,execution_id,node_key,parameters,required_capability)
        VALUES(%s,%s,'cloud_prepare','QUEUED',%s,%s,%s,'cloud_prepare')""",
        (key,run_id,uuid5(key,'execution'),'activate.'+str(task_id),json_value(params)))
    event(conn,run_id,'APPROVED_PROSPECTIVE_ACTIVATION_QUEUED',{'task_id':str(key),'target_task_id':str(task_id)})
    return {'preparation_task_id':str(key),'execution_task_id':str(task_id),'status':'QUEUED'}


def execute(db,task):
    """Runs only inside the original queue Worker. No SSH, remote write, grant or submit here."""
    from .runtime_recovery import managed_runtime,gate_status
    require(db.settings.instance_mode=='research' and managed_runtime() and os.environ.get('ASSIGN_PROCESS_ROLE')=='worker'
            and gate_status()['allowed'],'MANAGED_RESEARCH_WORKER_REQUIRED_FOR_ACTIVATION')
    if not queue.boundary(db,task,'prospective.approved_activation'):
        return
    from .cloud_nodes import _Heartbeat
    with _Heartbeat(db,task) as heartbeat:
        return _publish_prepared(db,task,heartbeat)


def _publish_prepared(db,task,heartbeat):
    p=task['parameters']
    with db.transaction() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('assign.cloud_preparation.activation'))")
        heartbeat.check()
        require(_production_busy(conn) is None,'UNSETTLED_EXTERNAL_JOB_RETAIN_ORIGINAL_ACTIVATION')
        require(not conn.execute("""SELECT 1 FROM tasks WHERE kind='d2' AND status='RUNNING' LIMIT 1""").fetchone(),
                'CLAIMED_SCIENTIFIC_TASK_RETAIN_ORIGINAL_ACTIVATION')
        receipt=validated(conn,UUID(p['research_id']),p['policy_id'],task['run_id'],UUID(p['target_task_id']),
                          ApprovedActivation(**p['proofs']))
        document=dict(boot._reference(receipt['bundle']))
        old=p['previous']
        if old:
            previous=boot._reference(old['bundle'])
            previous_jobs=previous.get('jobs',[])
            signed=None
            if previous.get('schema_version')==2 and len(previous_jobs)==1:
                signed=conn.execute("""SELECT x.parameters->'proofs'->>'activation_receipt_id' AS receipt
                    FROM tasks x JOIN tasks b ON b.run_id=x.run_id
                      AND b.parameters->>'target_task_id'=x.parameters->>'target_task_id'
                    WHERE x.run_id=%s AND x.parameters->>'schema'=%s AND x.status='COMPLETED'
                    AND x.parameters->>'target_task_id'=%s AND b.parameters->>'schema'='ProspectiveBatchBind.v1'""",
                    (previous['run_id'],SCHEMA,previous_jobs[0]['task_id'])).fetchone()
            if signed:
                # Keep historical management references unchanged and pin each new slot's original
                # leaf receipt directly. A multi-parent batch must not grow the legacy recursion depth.
                _,raw=_artifact(conn,previous['research_id'],signed['receipt'],'PROSPECTIVE_PENDING_ACTIVATION_RECEIPT')
                leaf=json.loads(raw)['bundle']
                inherited={'management_bundles','terminal_management_bundles','prospective_terminal_slots'}
                require(boot._reference(leaf)=={k:v for k,v in previous.items() if k not in inherited},
                        'ORIGINAL_COMPLETED_BATCH_SLOT_BUNDLE_DRIFT')
                document.update({k:v for k,v in previous.items() if k in inherited})
                document['prospective_terminal_slots']=[*previous.get('prospective_terminal_slots',[]),leaf]
            else:
                field='terminal_management_bundles' if previous.get('schema_version')==2 else 'management_bundles'
                document[field]=[old['bundle']]
        folder=guarded(PLATFORM_ROOT/'prospective_packages'/'worker_activation'/str(task['id']))
        folder.mkdir(parents=True,exist_ok=True)
        path=folder/'ACTIVE_BATCH_WITH_PRIOR_MANAGEMENT.json'
        put_json(path,document)
        pointer={'schema_version':1,'bundle':_reference(path)}
        require(current_pointer() in (old,pointer),'CONCURRENT_ACTIVATION_CHANGE_REQUIRES_REVIEW')
        view=ConnectionView(conn)
        bundle=boot._load_batch(None,file_hash(path),document,db=view)
        boot._database_binding(view,bundle)
        if old and current_pointer()==old:
            # Read original pinned versions including historical terminal-only records.
            prior=(boot._load_batch(None,old['bundle']['sha256'],previous,db=view,terminal_only=True)
                   if previous.get('schema_version')==2 else boot._load_single(previous,None,old['bundle']['sha256'],management_only=True))
            boot._preserved_management(prior,bundle)
        require(queue.lock_run(conn,task['run_id'])['desired_state']=='RUNNING','ACTIVATION_RESEARCH_STOPPED')
        queue.fenced(conn,task)
        require(_production_busy(conn) is None and not conn.execute(
                "SELECT FROM tasks WHERE kind='d2' AND status='RUNNING' LIMIT 1").fetchone(),
                'UNSETTLED_EXTERNAL_JOB_RETAIN_ORIGINAL_ACTIVATION')
        published=_publish_activation(old,pointer,task['id'])
    # Installing reads and rehashes original artifacts. Keep the queue row free for
    # heartbeat and give long-lived runtime closures a real database connection factory.
    heartbeat.check()
    bound=boot.rebind_prepared_cloud_runtime(db,activation_sha256=published['activation_sha256'])
    with db.transaction() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('assign.cloud_preparation.activation'))")
        queue.fenced(conn,task)
        require(current_pointer()==pointer,'CONCURRENT_ACTIVATION_CHANGE_REQUIRES_REVIEW')
        if not bound['factory_installed'] or not bound['production_enabled']:
            # Restore only our own exact pointer. No replacement can be silently overwritten.
            if old:
                _publish_activation(pointer,old,task['id'])
            else:
                location=guarded(PLATFORM_ROOT/boot.ACTIVATION_NAME)
                require(current_pointer()==pointer,'CONCURRENT_ACTIVATION_CHANGE_REQUIRES_REVIEW')
                location.rename(folder/('UNINSTALLED_POINTER_'+file_hash(location)+'.json'))
            raise RuntimeError('WORKER_REBIND_FAILED_'+bound['reason'])
        result={'status':'EXACT_RUNTIME_ACTIVATED','target_task_id':p['target_task_id'],
                'activation_sha256':published['activation_sha256'],'prior_management_jobs':len(bundle.management),
                'scientific_jobs_submitted':0}
        queue.finish(conn,task,'COMPLETED',result=result)
        return result


def attach_routes(router,db,mutate):
    route='/executions/{run_id}/tasks/{task_id}'
    @router.get(route+'/operator-inputs')
    def registered_options(research_id:UUID,policy_id:str,run_id:UUID,task_id:UUID):
        with db.transaction() as conn:
            return operator_inputs(conn,research_id,policy_id,run_id,task_id)
    @router.post(route+'/activate-approved')
    async def activate(research_id:UUID,policy_id:str,run_id:UUID,task_id:UUID,body:ApprovedActivation,request:Request):
        require(db.settings.instance_mode=='research','RESEARCH_INSTANCE_REQUIRED_FOR_ACTIVATION',403)
        return await mutate(request,lambda conn:enqueue(conn,research_id,policy_id,run_id,task_id,body),offload=True)
