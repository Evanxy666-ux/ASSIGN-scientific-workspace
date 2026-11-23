"""Prepare a local, inactive exact-batch handoff under separately registered resource authority."""
from datetime import datetime,timezone
import json
from types import SimpleNamespace
from uuid import UUID

from . import cloud_bootstrap
from .artifacts import register
from .external_handoffs import Strict
from .candidate_selection import require
from .cloud_preparation import _fresh_registration,_reference
from .cloud_runtime import expected_approval_scope
from .launch_readiness import ConnectionView
from .prospective_package import PackageInputs,_context,compile_local
from .research_compiler import _artifact,_runtime
from ..execution_context import source_manifest_hash, PLATFORM_ROOT
from ..scientific.cloud_deployment import DEPLOYMENT
from ..scientific.contracts import digest,file_hash,is_sha256
from ..scientific.research_package import finish_batch,put_json,stable


class ActivationInputs(PackageInputs):
    local_package_artifact_id: UUID
    runtime_readiness_artifact_id: UUID
    resource_approval_id: UUID


def prepare_activation(conn,rid,pid,run_id,task_id,body):
    scope,run,task,mol,frozen=_context(conn,rid,pid,run_id,task_id)
    require(scope['status']=='APPROVED' and (scope['decision'] or {}).get('scope_sha256')==digest(scope['scope'])
            and run['source_manifest_sha256']==source_manifest_hash(),'CURRENT_APPROVED_PROSPECTIVE_SCOPE_REQUIRED')
    require(not scope['scope'].get('lineage'),'PORTFOLIO_CHILD_REQUIRES_PORTFOLIO_RESOURCE_AUTHORITY')
    draft_row,raw=_artifact(conn,rid,body.local_package_artifact_id,'PROSPECTIVE_LOCAL_INPUT_PACKAGE')
    draft=json.loads(raw)
    selectors={k:str(getattr(body,k)) for k in ('construct_artifact_id','structure_export_id')}
    require(draft_row['run_id']==run['id'] and draft_row['execution_id']==task['execution_id']
        and draft['inputs']==selectors and draft['task_id']==str(task_id) and draft['status']=='LOCAL_PACKAGE_PREPARED'
        and not draft['execution_authorized'],'RESEARCH_LOCAL_PACKAGE_BINDING_REQUIRED')
    permit=conn.execute("""SELECT * FROM approvals WHERE id=%s AND run_id=%s
        AND status='APPROVED' AND kind='PROSPECTIVE_GPU_RESOURCE_AUTHORIZATION' FOR SHARE""",
        (body.resource_approval_id,run_id)).fetchone()
    require(permit,'SEPARATE_PROSPECTIVE_GPU_RESOURCE_AUTHORIZATION_REQUIRED')
    grant=permit['scope']
    if grant.get('batch_approval_id'):
        from .prospective_batch import approved_batch
        approved_batch(conn,rid,pid,run_id,grant['batch_approval_id'])
        require(grant.get('task_id')==str(task_id),'BATCH_RESOURCE_PERMIT_TASK_DRIFT')
    decision=permit['decision'] or {}
    require(decision.get('decision')=='APPROVE' and decision.get('explicit_resource_authorization') is True
        and decision.get('scope_sha256')==digest(grant) and grant.get('research_id')==str(rid)
        and grant.get('scope_approval_id')==str(scope['id']) and grant.get('scope_sha256')==digest(scope['scope'])
        and grant.get('target_policy_id')==pid and grant.get('limits')==scope['scope']['limits']
        and grant.get('deployment_sha256')==DEPLOYMENT.sha256 and grant.get('source_manifest_sha256')==run['source_manifest_sha256']
        and is_sha256(grant.get('environment_fingerprint_sha256')) and grant.get('gpu_uuid'),
        'RESOURCE_AUTHORIZATION_SCOPE_DEPLOYMENT_OR_BUDGET_DRIFT')
    expires=datetime.fromisoformat(grant['expires_at'].replace('Z','+00:00'))
    require(expires.tzinfo and expires>datetime.now(timezone.utc),'RESOURCE_AUTHORIZATION_EXPIRED')
    runtime_row,raw=_artifact(conn,rid,body.runtime_readiness_artifact_id,'CLOUD_RUNTIME_READINESS_PROOF')
    proof=json.loads(raw)
    # A narrowly pinned permit remains narrow. A study/device/profile permit
    # allows newer independently reviewed observations without widening cost or scope.
    if 'runtime_readiness_artifact_id' in grant or 'runtime_readiness_sha256' in grant:
        require(grant.get('runtime_readiness_artifact_id')==str(body.runtime_readiness_artifact_id)
                and grant.get('runtime_readiness_sha256')==runtime_row['sha256'],'RESOURCE_AUTHORIZATION_RUNTIME_PIN_DRIFT')
    require(runtime_row['run_id']==run['id']
        and str(run_id) in proof.get('allowed_run_ids',[]) and proof.get('allowed_molecule_inchikey')==mol['identity']['full_inchikey']
        and task['parameters']['seed'] in proof.get('allowed_seeds',[]) and proof.get('construct_sha256')==frozen['construct_sha256']
        and proof.get('protocol_sha256')==frozen['protocol_sha256'] and proof.get('msa_sha256')==frozen['msa_sha256'],
        'RESOURCE_REVIEW_TARGET_MOLECULE_PROTOCOL_MISMATCH')
    original={'spec':{'environment':{'scientific_fingerprint_sha256':grant['environment_fingerprint_sha256']}}}
    runtime,pin=_runtime(conn,{'id':scope['id'],'research_id':rid,'contract':scope['scope']},
        SimpleNamespace(runtime_readiness_artifact_id=body.runtime_readiness_artifact_id,independent_execution_id=None),original)
    gpu=grant['gpu_uuid']
    require(runtime['execution_profile'].get('gpu_uuid')==gpu and runtime['execution_profile'].get('validated') is True
        and grant.get('approved_resource_profile_sha256')==digest(runtime['execution_profile']),
        'INDEPENDENTLY_REVIEWED_APPLICABLE_RESOURCE_PROFILE_REQUIRED')
    attestation,data=_artifact(conn,rid,proof['attestation_artifact_id'],'CLOUD_ENVIRONMENT_ATTESTATION')
    clean,telemetry=_fresh_registration(runtime['registration'],json.loads(data),attestation['sha256'],gpu)
    require(telemetry==runtime['resource_telemetry'],'PROSPECTIVE_REGISTERED_TELEMETRY_DRIFT')
    runtime['registration']=clean
    revision={'runtime':pin,'permit_id':str(permit['id']),'permit_scope_sha256':digest(grant),
              'permit_decision_sha256':digest(decision),'local_package_sha256':draft_row['sha256']}
    job=compile_local(conn,rid,pid,run_id,task_id,body,reviewed={
        'runtime':runtime,'pin':revision,'permit':permit,'permit_sha256':digest(grant)})
    phase={}
    if task['parameters']['seed']!=17:
        from .prospective_batch import first_seed_phase
        require(grant.get('batch_approval_id'),'SIGNED_RESEARCH_BATCH_REQUIRED_FOR_LATER_SEED')
        from ..scientific.cloud_job_contract import seed_reuse_sha256
        phase=first_seed_phase(conn,run,task,scope,seed_reuse_sha256(job['spec']))
    report,=finish_batch([job],run=run,batch_id=stable(digest(revision),'batch:'+str(task_id)),
                         verified_offline_observation=bool(grant.get('batch_approval_id')),**phase)
    require(report['status']=='LOCAL_PACKAGE_READY_NOT_ACTIVATED' and not report['hold_reasons']
            and report['staging']['network_performed'] is False,'EXACT_OFFLINE_PACKAGE_PREFLIGHT_REQUIRED')
    folder=job['folder']
    put_json(folder/'NATIVE_TARGET_POLICY.json',job['target_policy'])
    record={'task_id':str(task_id),'execution_id':str(task['execution_id']),'node_key':task['node_key'],
        'molecule_id':task['parameters']['molecule_id'],'approval_id':job['entry']['approval_id'],
        'job_spec':_reference(folder/'JOB_SPEC.json'),'registration':_reference(folder/'REGISTRATION.LOCAL_ONLY.json'),
        'input_manifest':_reference(folder/'INPUT_MANIFEST.json'),'target_policy':_reference(folder/'NATIVE_TARGET_POLICY.json'),
        'input_package':job['package'].relative_to(PLATFORM_ROOT).as_posix()}
    bundle={'schema_version':2,'run_id':str(run_id),'research_id':str(rid),'source_manifest_sha256':run['source_manifest_sha256'],
            'batch_manifest':_reference(folder/'BATCH_MANIFEST.json'),'jobs':[record]}
    put_json(folder/'ACTIVATION_CANDIDATE.json',bundle)
    loaded=cloud_bootstrap._load_batch(None,file_hash(folder/'ACTIVATION_CANDIDATE.json'),bundle,db=ConnectionView(conn))
    binding=loaded.jobs[0].binding
    from .prospective_execution import verify_execution_policy
    verify_execution_policy(conn,run,task,binding,frozen)
    expected=expected_approval_scope(run,task,binding)
    receipt={'schema_version':'ProspectiveActivationCandidate.v1','status':'EXACT_BATCH_PREPARED_NOT_ACTIVATED',
        'research_id':str(rid),'run_id':str(run_id),'task_id':str(task_id),'authority':revision,
        'proposed_exact_approval_id':binding.approval_id,'proposed_exact_approval_scope':expected,
        'staging_payload_sha256':report['staging']['payload_sha256'],'bundle':_reference(folder/'ACTIVATION_CANDIDATE.json'),
        'next_required':['VERIFIED_REMOTE_STAGING','REMOTE_CPU_PREFLIGHT','ORIGINAL_EXACT_GRANT','MANAGEMENT_PRESERVING_ACTIVATION'],
        'remote_staged':False,'execution_authorized':False,'activation_changed':False,'gpu_jobs_created':0}
    put_json(folder/'ACTIVATION_RECEIPT.json',receipt)
    register(conn,run_id,task['execution_id'],folder/'ACTIVATION_CANDIDATE.json','PROSPECTIVE_PENDING_ACTIVATION_BUNDLE')
    row=register(conn,run_id,task['execution_id'],folder/'ACTIVATION_RECEIPT.json','PROSPECTIVE_PENDING_ACTIVATION_RECEIPT')
    return {'status':receipt['status'],'artifact_id':str(row['id']),'proposed_exact_approval_id':binding.approval_id,
            'next_required':receipt['next_required'],'remote_staged':False,'execution_authorized':False,'activation_changed':False}


class StagedInputs(Strict):
    activation_receipt_id: UUID
    stage_receipt_id: UUID
    cpu_receipt_id: UUID
    observation_id: UUID


def verify_pending_authority(conn,run,task,grant,approval_id,approval_scope,receipt,*,claim=False):
    """Called again inside the original grant transaction; a draft is never a permit."""
    from .prospective_execution import _scope
    scope=_scope(conn,run['research_id'],run['target_policy_id'],run['id'],lock=True)
    revision=receipt['authority']
    permit=conn.execute("""SELECT * FROM approvals WHERE id=%s AND run_id=%s AND status='APPROVED'
        AND kind='PROSPECTIVE_GPU_RESOURCE_AUTHORIZATION' FOR SHARE""",(revision['permit_id'],run['id'])).fetchone()
    pin=revision['runtime']
    review=conn.execute("""SELECT * FROM approvals WHERE id=%s AND kind='ROOT_RUNTIME_READINESS_REVIEW'
        AND status='APPROVED' AND scope->>'root_id'=%s AND scope->>'artifact_id'=%s AND scope->>'artifact_sha256'=%s
        FOR SHARE""",(pin['review_id'],str(scope['id']),pin['artifact_id'],pin['sha256'])).fetchone()
    require(permit and review and review['run_id']==run['id'] and (review['decision'] or {}).get('decision')=='APPROVE'
        and scope['status']=='APPROVED' and scope['decision'].get('scope_sha256')==digest(scope['scope'])
        and digest(permit['scope'])==revision['permit_scope_sha256']==grant['authorization_artifact_sha256']
        and digest(permit['decision'])==revision['permit_decision_sha256'] and permit['scope']['scope_sha256']==digest(scope['scope'])
        and run['source_manifest_sha256']==source_manifest_hash() and run['desired_state']=='RUNNING'
        and receipt['run_id']==str(run['id']) and receipt['task_id']==str(task['id'])
        and receipt['proposed_exact_approval_id']==str(approval_id) and task['attempt_count']==(1 if claim else 0)
        and receipt['proposed_exact_approval_scope']==approval_scope,
        'CURRENT_EXACT_PROSPECTIVE_AUTHORIZATION_REQUIRED')
    if permit['scope'].get('batch_approval_id'):
        from .prospective_batch import approved_batch
        approved_batch(conn,run['research_id'],run['target_policy_id'],run['id'],permit['scope']['batch_approval_id'])


def recheck_grant_authority(conn,run,task,grant,row,*,claim=False):
    if not str(grant.get('grant_id','')).startswith('SCOPE-'):
        return
    pin=(row.get('decision') or {}).get('prospective_activation_receipt')
    require(isinstance(pin,dict),'PROSPECTIVE_EXACT_GRANT_REQUIRES_REGISTERED_ACTIVATION_RECEIPT')
    art,data=_artifact(conn,run['research_id'],pin['artifact_id'],'PROSPECTIVE_PENDING_ACTIVATION_RECEIPT')
    require(art['run_id']==run['id'] and art['execution_id']==task['execution_id'] and art['sha256']==pin['sha256'],
            'PROSPECTIVE_ACTIVATION_RECEIPT_DRIFT')
    verify_pending_authority(conn,run,task,grant,row['id'],row['scope'],json.loads(data),claim=claim)


def prepare_staged_grant(conn,rid,pid,run_id,task_id,body,*,verified_job=None):
    from . import queue
    from .cloud_approvals import _prepare_cloud_approval
    from .cloud_preparation import validate_cpu_report
    from .launch_readiness import _stage,_unsubmitted,_observation,require_claim_window
    from .prospective_execution import verify_execution_policy
    from ..scientific.contracts import canonical_json
    from ..scientific.launch_observation import RegisteredLaunchObservation,registration_digest
    from ..scientific.remote_job_ledger import RemoteJobLedger
    _,run,task,_,frozen=_context(conn,rid,pid,run_id,task_id)
    queue.lock_run(conn,run_id)
    def evidence(identifier,kind):
        row,raw=_artifact(conn,rid,identifier,kind)
        require(row['run_id']==run['id'],'REGISTERED_EVIDENCE_IN_EXACT_RUN_REQUIRED')
        return row,json.loads(raw)
    row,receipt=evidence(body.activation_receipt_id,'PROSPECTIVE_PENDING_ACTIVATION_RECEIPT')
    require(row['execution_id']==task['execution_id'] and receipt['schema_version']=='ProspectiveActivationCandidate.v1',
            'REGISTERED_EXACT_ACTIVATION_CANDIDATE_REQUIRED')
    bundle=receipt['bundle']
    if verified_job is None:
        document=cloud_bootstrap._reference(bundle)
        loaded=cloud_bootstrap._load_batch(None,bundle['sha256'],document,db=ConnectionView(conn))
        require(len(loaded.jobs)==1,'SINGLE_SCOPED_ACTIVATION_CANDIDATE_REQUIRED')
        job,=loaded.jobs
    else:
        # Worker already validated the complete input files and the exact remote CPU report
        # before observing the live device. Keep mutable authority/fence checks at submit.
        job=verified_job
        document=cloud_bootstrap._reference(bundle)
        require(job.bundle_sha256==bundle['sha256'] and len(document['jobs'])==1
                and all(job.document.get(k)==v for k,v in document['jobs'][0].items())
                and document['run_id']==str(run_id) and job.document['task_id']==str(task_id),
                'VERIFIED_STAGED_JOB_DRIFT')
    binding=job.binding
    verify_pending_authority(conn,run,task,binding.spec['grant'],binding.approval_id,expected_approval_scope(run,task,binding),receipt)
    verify_execution_policy(conn,run,task,binding,frozen)
    _unsubmitted(conn,task,binding.spec)
    _,stage=evidence(body.stage_receipt_id,'CLOUD_REMOTE_STAGE_RECEIPT')
    _,cpu=evidence(body.cpu_receipt_id,'CLOUD_PRE_GPU_CONTRACT')
    att,raw=evidence(body.observation_id,'CLOUD_ENVIRONMENT_ATTESTATION')
    _stage(stage,job)
    validate_cpu_report(cpu,binding,job.registration)
    telemetry,fp=_observation(raw,binding.spec,job.registration)
    ticket=RegisteredLaunchObservation(str(att['id']),digest(receipt),digest(binding.spec),registration_digest(job.registration),
        att['sha256'],fp,raw['boot_id'],canonical_json(telemetry),telemetry['observed_at'])
    require_claim_window(ticket)
    def no_remote_ledger_access():
        raise RuntimeError('OFFLINE_GRANT_PREPARATION_CANNOT_OPEN_EXECUTION_LEDGER')
    adapter=cloud_bootstrap._adapter(RemoteJobLedger(no_remote_ledger_access),job)
    pin={'artifact_id':str(row['id']),'sha256':row['sha256']}
    child=_prepare_cloud_approval(conn,run,task,binding,adapter=adapter,launch=ticket,prospective_review=pin)
    require(child['kind']=='CLOUD_D2_EXECUTION' and child['status']=='PENDING','ORIGINAL_EXACT_CLOUD_PREFLIGHT_REQUIRED')
    return {'status':'EXACT_GRANT_PENDING','approval_id':str(child['id']),'run_id':str(run_id),'task_id':str(task_id),
            'activation_changed':False,'submission_performed':False,'execution_authorized':False}
