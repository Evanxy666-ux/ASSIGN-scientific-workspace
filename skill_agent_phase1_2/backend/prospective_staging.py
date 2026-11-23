"""The original cloud_prepare Worker can stage one independently authorized prospective payload."""
import json
from dataclasses import replace
from datetime import datetime, timezone
import os
from uuid import UUID, uuid5

from fastapi import HTTPException, Request
from pydantic import AwareDatetime, Field

from . import cloud_bootstrap, queue
from .artifacts import register, verified_bytes
from .candidate_selection import require
from .cloud_preparation import FixedPreparationTransport, _production_busy, _staging_telemetry, validate_cpu_report
from .cloud_runtime import expected_approval_scope
from .db import event, json_value
from .external_handoffs import Strict
from .launch_readiness import ConnectionView, _observation, _stage, _unsubmitted
from .prospective_activation import StagedInputs, prepare_staged_grant, verify_pending_authority
from .prospective_inputs import scientific_json
from .prospective_package import _context
from .prospective_protocols import input_error
from .prospective_review_import import verify_signatures
from .research_compiler import _artifact
from ..execution_context import PLATFORM_ROOT
from ..run_paths import guarded
from ..scientific.cloud_deployment import DEPLOYMENT
from ..scientific.cloud_stage import StageTransportError, _issue_staging_observation, prepare_batch_job_staging
from ..scientific.contracts import digest
from ..scientific.launch_observation import registration_digest
from ..scientific.research_package import put_json


KIND='PROSPECTIVE_EXACT_INPUT_TRANSFER'
SCHEMA='ProspectiveInputTransfer.v1'
NAMESPACE='assign-prospective-input-transfer-v1'


class TransferRequest(Strict):
    activation_receipt_id: UUID
    expires_at: AwareDatetime
    preparer_id: str = Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_.@-]{0,99}$')
    transfer_authorizer_id: str = Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_.@-]{0,99}$')


class TransferDecision(Strict):
    original_json: str = Field(min_length=2,max_length=262144)
    preparer_signature: str = Field(min_length=1,max_length=8192)
    transfer_authorizer_signature: str = Field(min_length=1,max_length=8192)


def exact_job(conn,rid,pid,run_id,task_id,receipt_id):
    _,run,target,_,_=_context(conn,rid,pid,run_id,task_id)
    row,data=_artifact(conn,rid,receipt_id,'PROSPECTIVE_PENDING_ACTIVATION_RECEIPT')
    receipt=json.loads(data)
    require(row['run_id']==run['id'] and row['execution_id']==target['execution_id']
        and receipt.get('schema_version')=='ProspectiveActivationCandidate.v1','EXACT_TRANSFER_RECEIPT_REQUIRED')
    ref=receipt['bundle']
    bundle=cloud_bootstrap._load_batch(None,ref['sha256'],cloud_bootstrap._reference(ref),db=ConnectionView(conn))
    require(len(bundle.jobs)==1,'SINGLE_TRANSFER_TARGET_REQUIRED')
    job=bundle.jobs[0]
    # The loader adds workstation-only collection paths. Stage the exact registered bytes.
    registration=cloud_bootstrap._reference(job.document['registration'],limit=8*1024*1024)
    require('local_collection_root' not in registration and 'local_input_packages' not in registration
        and digest(registration)==registration_digest(job.registration),'STAGING_REGISTRATION_LOCAL_PATH_OR_DRIFT')
    job=replace(job,registration=registration)
    binding=job.binding
    verify_pending_authority(conn,run,target,binding.spec['grant'],binding.approval_id,
                             expected_approval_scope(run,target,binding),receipt)
    _unsubmitted(conn,target,binding.spec)
    return receipt,job,target


def template(conn,rid,pid,run_id,task_id,params):
    receipt,job,_=exact_job(conn,rid,pid,run_id,task_id,params.activation_receipt_id)
    require(params.preparer_id.casefold()!=params.transfer_authorizer_id.casefold(),'INDEPENDENT_TRANSFER_AUTHORIZER_REQUIRED')
    deadline=datetime.fromisoformat(job.binding.spec['grant']['expires_at'].replace('Z','+00:00'))
    require(datetime.now(timezone.utc)<params.expires_at<=deadline,'TRANSFER_WINDOW_OUTSIDE_RESOURCE_PERMIT')
    prepared=prepare_batch_job_staging(job.binding,job.registration)
    require(prepared['payload_sha256']==receipt['staging_payload_sha256'],'PROSPECTIVE_TRANSFER_BYTES_DRIFT')
    payload=json.loads(prepared['payload'])
    return {'schema':SCHEMA,'decision':'PENDING','research_id':str(rid),'target_policy_id':pid,'run_id':str(run_id),
        'target_task_id':str(task_id),**params.model_dump(mode='json'),'job_id':payload['job_id'],
        'destination':{'registered_host':DEPLOYMENT.host_alias,'registered_root':DEPLOYMENT.job_root},
        'bundle_sha256':receipt['bundle']['sha256'],'payload_sha256':prepared['payload_sha256'],
        'files':[{k:item[k] for k in ('name','sha256','size_bytes')} for item in payload['files']]}


def enqueue(conn,rid,pid,run_id,task_id,request):
    raw=request.original_json.encode()
    doc=scientific_json(raw)
    require(isinstance(doc,dict) and doc.get('decision')=='APPROVE','SIGNED_EXACT_TRANSFER_REQUIRED')
    enrollment=verify_signatures(raw,doc,request,roles=('preparer','transfer_authorizer'),namespace=NAMESPACE)
    queue.lock_run(conn,run_id)
    key=uuid5(task_id,'prospective-exact-transfer')
    prepare_id=uuid5(key,'original-cloud-prepare')
    old=conn.execute('SELECT * FROM approvals WHERE id=%s FOR UPDATE',(key,)).fetchone()
    if old:
        require(old['kind']==KIND and old['run_id']==run_id and old['scope']==doc
                and old['status']=='APPROVED' and old['decision']['original_json']==request.original_json,
                'EARLIER_TRANSFER_DECISION_MUST_BE_REVIEWED')
        require(doc['research_id']==str(rid) and doc['target_policy_id']==pid and doc['target_task_id']==str(task_id),
                'TRANSFER_STUDY_DRIFT')
    else:
        params=TransferRequest(**{k:doc[k] for k in TransferRequest.model_fields})
        expected=template(conn,rid,pid,run_id,task_id,params)
        require(doc=={**expected,'decision':'APPROVE'},'SIGNED_TRANSFER_PAYLOAD_OR_DESTINATION_DRIFT')
        decision={**request.model_dump(),'decision':'APPROVE','enrollment':enrollment,'namespace':NAMESPACE}
        conn.execute("INSERT INTO approvals(id,run_id,kind,status,scope,decision) VALUES(%s,%s,%s,'APPROVED',%s,%s)",
                     (key,run_id,KIND,json_value(doc),json_value(decision)))
        task_params={'schema':SCHEMA,'target_task_id':str(task_id),'transfer_approval_id':str(key)}
        conn.execute("""INSERT INTO tasks(id,run_id,kind,status,execution_id,node_key,parameters,required_capability)
            VALUES(%s,%s,'cloud_prepare','QUEUED',%s,%s,%s,'cloud_prepare')""",
            (prepare_id,run_id,uuid5(prepare_id,'execution'),'transfer.'+str(task_id),json_value(task_params)))
        event(conn,run_id,'EXACT_INPUT_TRANSFER_QUEUED',{'task_id':str(prepare_id),'transfer_approval_id':str(key)})
    prep=conn.execute('SELECT status,result FROM tasks WHERE id=%s AND run_id=%s',(prepare_id,run_id)).fetchone()
    require(prep is not None,'TRANSFER_PREPARATION_ROW_MISSING')
    return {'preparation_task_id':str(prepare_id),'status':prep['status'],'result':prep['result'],'transfer_approval_id':str(key)}


def granted(conn,task):
    if task['parameters'].get('schema')=='ProspectiveBatchTransfer.v1':
        from .prospective_batch import transfer_scope
        p=task['parameters']
        result=transfer_scope(conn,task,p['batch_approval_id'],p['activation_receipt_id'])
        require(_production_busy(conn) is None,'UNSETTLED_EXTERNAL_JOB_RETAIN_ORIGINAL_ACTIVATION')
        return result
    row=conn.execute('SELECT * FROM approvals WHERE id=%s AND run_id=%s FOR SHARE',
        (task['parameters']['transfer_approval_id'],task['run_id'])).fetchone()
    require(row and row['kind']==KIND and row['status']=='APPROVED','ACTIVE_USER_TRANSFER_DECISION_REQUIRED')
    doc=row['scope']
    require(row['decision']['decision']=='APPROVE' and json.loads(row['decision']['original_json'])==doc
        and str(task['id'])==str(uuid5(row['id'],'original-cloud-prepare'))
        and doc['target_task_id']==task['parameters']['target_task_id']
        and datetime.fromisoformat(doc['expires_at'].replace('Z','+00:00'))>datetime.now(timezone.utc),
        'EXACT_TRANSFER_EXPIRED_OR_CHANGED')
    receipt,job,target=exact_job(conn,UUID(doc['research_id']),doc['target_policy_id'],task['run_id'],
                                 UUID(doc['target_task_id']),UUID(doc['activation_receipt_id']))
    require(receipt['bundle']['sha256']==doc['bundle_sha256'] and receipt['staging_payload_sha256']==doc['payload_sha256']
        and doc['destination']=={'registered_host':DEPLOYMENT.host_alias,'registered_root':DEPLOYMENT.job_root}
        and _production_busy(conn) is None,'TRANSFER_DESTINATION_CHANGED_OR_REMOTE_BUSY')
    return doc,job,target


def recheck_transfer(conn,task,document,job,target):
    """Last-moment authority/ledger check for the already reconstructed immutable payload."""
    if task['parameters'].get('schema')!='ProspectiveBatchTransfer.v1':
        current,_,_=granted(conn,task)
        require(current==document,'TRANSFER_AUTHORITY_DRIFT')
        return
    from .prospective_batch import approved_batch
    p=task['parameters']
    approved_batch(conn,p['research_id'],p['policy_id'],task['run_id'],p['batch_approval_id'])
    run=conn.execute('SELECT * FROM runs WHERE id=%s',(task['run_id'],)).fetchone()
    fresh=conn.execute('SELECT * FROM tasks WHERE id=%s AND run_id=%s',(target['id'],run['id'])).fetchone()
    row,raw=_artifact(conn,p['research_id'],document['activation_receipt_id'],'PROSPECTIVE_PENDING_ACTIVATION_RECEIPT')
    receipt=json.loads(raw)
    require(row['execution_id']==fresh['execution_id'] and receipt['staging_payload_sha256']==document['payload_sha256']
        and receipt['bundle']['sha256']==document['bundle_sha256'] and str(fresh['id'])==p['target_task_id']
        and _production_busy(conn) is None,'TRANSFER_AUTHORITY_DRIFT')
    binding=job.binding
    verify_pending_authority(conn,run,fresh,binding.spec['grant'],binding.approval_id,
                             expected_approval_scope(run,fresh,binding),receipt)
    _unsubmitted(conn,fresh,binding.spec)


def execute(db,task,transport,*,allow_test_double=False):
    from .cloud_nodes import _Heartbeat
    from .runtime_recovery import gate_status, managed_runtime
    require(type(transport) is FixedPreparationTransport or
        allow_test_double and getattr(transport,'kind',None)=='TEST_DOUBLE','REGISTERED_PREPARATION_TRANSPORT_REQUIRED')
    if type(transport) is FixedPreparationTransport:
        require(managed_runtime() and os.environ.get('ASSIGN_PROCESS_ROLE')=='worker' and gate_status()['allowed']
            and db.settings.instance_mode!='local-review','MANAGED_RESEARCH_WORKER_REQUIRED_FOR_TRANSFER')
    def save(kind,payload):
        with db.transaction() as conn:
            queue.fenced(conn,task)
            folder=guarded(PLATFORM_ROOT/'prospective_stage'/str(task['id']))
            folder.mkdir(parents=True,exist_ok=True)
            suffix='_'+digest(payload) if task['parameters'].get('schema')=='ProspectiveBatchTransfer.v1' else ''
            path=folder/(kind.lower()+suffix+'.json')
            put_json(path,payload)
            return register(conn,task['run_id'],task['execution_id'],path,kind)
    with _Heartbeat(db,task) as beat:
        if not queue.boundary(db,task,'prospective.verify_transfer'):
            return
        prior_stage=None
        batch_transfer=task['parameters'].get('schema')=='ProspectiveBatchTransfer.v1'
        check_remote_boundary=batch_transfer and bool((task.get('result') or {}).get('reconcile_before_upload'))
        with db.transaction() as conn:
            doc,job,target=granted(conn,task)
            if task['parameters'].get('schema')=='ProspectiveBatchTransfer.v1' and task['lease_mode']=='RECONCILE':
                previous=conn.execute("""SELECT * FROM artifacts WHERE run_id=%s AND execution_id=%s
                    AND kind IN ('CLOUD_PRE_STAGE_OBSERVATION','CLOUD_REMOTE_STAGE_RECEIPT')""",
                    (task['run_id'],task['execution_id'])).fetchall()
                check_remote_boundary=check_remote_boundary or bool(previous) or bool((task.get('result') or {}).get('stage_diagnosis'))
                stages=[r for r in previous if r['kind']=='CLOUD_REMOTE_STAGE_RECEIPT']
                require(len(stages)<=1,'MULTIPLE_STAGING_RECEIPTS_REQUIRE_RECONCILIATION')
                if stages:
                    prior_stage=stages[0]
                    _stage(json.loads(verified_bytes(prior_stage)),job)
            queue.fenced(conn,task)
        binding,reg=job.binding,job.registration
        # Reconstruct once before the fresh observation. Never return the private payload to a client.
        require(prepare_batch_job_staging(binding,reg)['payload_sha256']==doc['payload_sha256'],
                'PROSPECTIVE_TRANSFER_BYTES_DRIFT')
        from .staging_recovery import check_inventory, defer_or_stop, read_observation, StageObservationError
        reader=transport.observe_runtime
        inventory_needed=check_remote_boundary and hasattr(transport,'inspect_staging')
        if inventory_needed:
            reader=lambda:transport.inspect_staging(binding,doc['files'])
        elif check_remote_boundary:
            # Older test doubles can attest only a fully published package.
            _observation(transport.attest(binding),binding.spec,reg)
        diagnosis=None
        try:
            observed,telemetry=read_observation(reader,binding,reg)
            if inventory_needed:
                inventory=check_inventory(observed,binding,doc['files'])
                require(not prior_stage or inventory=='COMPLETE','STAGE_RECEIPT_INVENTORY_MISMATCH')
        except StageObservationError as error:
            diagnosis=error.diagnostic
        except HTTPException as error:
            diagnosis={'code':error.detail,'phase':'STAGING_INVENTORY'}
        if diagnosis:
            if not batch_transfer:
                raise ValueError(diagnosis['code'])
            with db.transaction() as conn:
                defer_or_stop(conn,task,{**diagnosis,'job_id':doc['job_id'],'payload_sha256':doc['payload_sha256']})
            return
        pin=save('CLOUD_PRE_STAGE_OBSERVATION',observed)
        def verify_before_upload():
            beat.check()
            require(queue.boundary(db,task,'prospective.stage_upload'),'TRANSFER_STOPPED')
            with db.transaction() as conn:
                recheck_transfer(conn,task,doc,job,target)
                _,raw=_artifact(conn,UUID(doc['research_id']),pin['id'],'CLOUD_PRE_STAGE_OBSERVATION')
                require(_staging_telemetry(json.loads(raw),binding,reg)==telemetry,'TRANSFER_OBSERVATION_DRIFT')
                queue.fenced(conn,task)
        obs=_issue_staging_observation(binding.spec,reg,artifact_id=pin['id'],attestation_sha256=pin['sha256'],
                                       telemetry=telemetry,authorize=verify_before_upload)
        verify_before_upload()
        stage=prior_stage
        if stage is None:
            try:
                staged=transport.stage(binding,reg,observation=obs)
            except StageTransportError as error:
                if not batch_transfer:
                    raise
                from ..scientific.cloud_identity import execution_identity
                identity=execution_identity(binding.spec)
                diagnosis=error.diagnostic
                require(diagnosis['job_id']==identity['job_id'] and diagnosis['external_attempt_id']==identity['attempt_id']
                        and diagnosis['scientific_key']==identity['scientific_key']
                        and diagnosis['payload_sha256']==doc['payload_sha256'],'STAGE_TRANSPORT_DIAGNOSIS_BINDING_DRIFT')
                with db.transaction() as conn:
                    defer_or_stop(conn,task,diagnosis)
                return
            _stage(staged,job)
            stage=save('CLOUD_REMOTE_STAGE_RECEIPT',staged)
        if not queue.boundary(db,task,'prospective.staged_cpu_check'):
            return
        cpu=transport.validate_cpu(binding,reg)
        validate_cpu_report(cpu,binding,reg)
        cpu_pin=save('CLOUD_PRE_GPU_CONTRACT',cpu)
        observed=transport.attest(binding)
        _observation(observed,binding.spec,reg)
        post=save('CLOUD_ENVIRONMENT_ATTESTATION',observed)
        with db.transaction() as conn:
            recheck_transfer(conn,task,doc,job,target)
            result=prepare_staged_grant(conn,UUID(doc['research_id']),doc['target_policy_id'],task['run_id'],target['id'],
                StagedInputs(activation_receipt_id=doc['activation_receipt_id'],stage_receipt_id=stage['id'],
                             cpu_receipt_id=cpu_pin['id'],observation_id=post['id']),
                verified_job=job if task['parameters'].get('schema')=='ProspectiveBatchTransfer.v1' else None)
            result.update(stage_receipt_id=str(stage['id']),cpu_receipt_id=str(cpu_pin['id']),observation_id=str(post['id']))
            queue.finish(conn,task,'COMPLETED',result=result)
            if task['parameters'].get('schema')=='ProspectiveBatchTransfer.v1':
                from .prospective_worker_activation import stage_finished
                stage_finished(conn,task,doc,target,result)
            return result


def attach_routes(router,mutate):
    route='/executions/{run_id}/tasks/{task_id}/input-transfer'
    def guard(op):
        try:
            return op()
        except (KeyError,TypeError,ValueError,RecursionError) as error:
            raise input_error(error) from None
    @router.post(route+'/template')
    async def preview(research_id:UUID,policy_id:str,run_id:UUID,task_id:UUID,body:TransferRequest,request:Request):
        return await mutate(request,lambda conn:guard(lambda:template(conn,research_id,policy_id,run_id,task_id,body)),offload=True)
    @router.post(route+'/signed-decision')
    async def register_transfer(research_id:UUID,policy_id:str,run_id:UUID,task_id:UUID,body:TransferDecision,request:Request):
        return await mutate(request,lambda conn:guard(lambda:enqueue(conn,research_id,policy_id,run_id,task_id,body)),offload=True)
