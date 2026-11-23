"""Signed research-batch delegation for the existing PostgreSQL Worker.

The signers freeze the actual scientific file inventory and the input/control paths
before any transfer. Only registration.json is generated later from registered
device, grant and qualified first-seed evidence. No browser-supplied job specs.
"""
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
from uuid import UUID, uuid5

from fastapi import APIRouter, HTTPException, Request
from pydantic import AwareDatetime, Field

from . import queue
from .artifacts import artifact_path, verified_bytes
from .candidate_selection import require
from .db import event, json_value
from .external_handoffs import Strict
from .prospective_activation import ActivationInputs, prepare_activation
from .prospective_inputs import scientific_json
from .prospective_package import PackageInputs, compile_local, package_inputs
from .prospective_protocols import input_error, load_frozen
from .prospective_review_import import _enrollment, _review_key, verify_signatures
from . import prospective_runtime_review as runtime
from .research_compiler import _artifact
from ..execution_context import source_manifest_hash
from ..scientific import cloud_job_contract, remote_boltz_wrapper
from ..scientific.cloud_deployment import DEPLOYMENT
from ..scientific.contracts import digest, file_hash
from ..scientific.research_package import VALIDATION, planned_identity

KIND = 'PROSPECTIVE_SIGNED_RESEARCH_BATCH'
NAMESPACE = 'assign-prospective-research-batch-v2'
ROLES = ('preparer', 'resource_reviewer', 'resource_authorizer', 'transfer_authorizer')
SCHEMA = 'ProspectiveResearchBatch.v2'
LEGACY_SCHEMA = 'ProspectiveResearchBatch.v1'
LAUNCH_KIND = 'PROSPECTIVE_USER_PREDICTION_LAUNCH'
MAX_BYTES = 2 * 1024 * 1024


def registration_base():
    # Only these installed capability fields may flow from the prior deployment into
    # a new study. Previous run metadata, operator notes and arbitrary new fields stay local.
    fields = (
        'authentication_reference', 'capability_approval_id', 'chemistry_cache_evidence_sha256',
        'chemistry_cache_files', 'chemistry_cache_status', 'deployment_manifest_sha256',
        'environment_scientific_fingerprint_sha256', 'existing_gpu_uuids', 'msa_constants_sha256',
        'msa_parser_sha256', 'msa_parser_status', 'prediction_acceptance',
        'process_control_qualification_evidence_sha256', 'process_control_qualification_scope',
        'production_enabled', 'read_only_verification_status', 'registered_host', 'registered_python',
        'remote_deployment_manifest_status', 'remote_wrapper_status', 'single_job_consumer_evidence_sha256',
        'single_job_consumer_qualification_scope', 'single_job_consumer_status', 'single_writer_status',
        'staged_input_status', 'tariff', 'tariff_status', 'transport_qualified', 'wrapper_sha256',
    )
    registered=runtime.registration_template()
    return {name:registered[name] for name in fields if name in registered}


class ParentInputs(PackageInputs):
    molecule_id: UUID
    measured_telemetry_artifact_id: UUID


class BatchInputs(Strict):
    parents: list[ParentInputs] = Field(min_length=1, max_length=150)
    expires_at: AwareDatetime
    applicability_rationale: str = Field(min_length=16, max_length=3000)
    preparer_id: str = Field(min_length=1, max_length=100)
    resource_reviewer_id: str = Field(min_length=1, max_length=100)
    resource_authorizer_id: str = Field(min_length=1, max_length=100)
    transfer_authorizer_id: str = Field(min_length=1, max_length=100)


class SignedBatch(Strict):
    original_json: str = Field(min_length=2, max_length=MAX_BYTES)
    preparer_signature: str = Field(min_length=1,max_length=8192)
    resource_reviewer_signature: str = Field(min_length=1,max_length=8192)
    resource_authorizer_signature: str = Field(min_length=1,max_length=8192)
    transfer_authorizer_signature: str = Field(min_length=1,max_length=8192)


class PredictionLaunch(Strict):
    run_id: UUID
    policy_id: str = Field(min_length=1,max_length=160)
    batch_approval_id: UUID
    scope_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    signed_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')


def _key(identifier):
    return uuid5(UUID(str(identifier)), KIND)


def _scope(conn, rid, pid, run_id):
    from .prospective_execution import _scope as execution_scope
    root = execution_scope(conn, rid, pid, run_id)
    frozen = load_frozen(conn, rid, pid)
    require(frozen['seeds']=={'VALIDATION':[17],'RESEARCH':[17,29,43]}.get(frozen['mode'])
            and not root['scope'].get('lineage'),'FROZEN_PARENT_PREDICTION_SCOPE_REQUIRED')
    return root


def _tasks(conn, run_id):
    return conn.execute("""SELECT * FROM tasks WHERE run_id=%s AND kind='d2'
        ORDER BY parameters->>'registry_molecule_id',(parameters->>'seed')::integer""",(run_id,)).fetchall()


def _validate_tasks(root, tasks):
    slots=root['scope']['slots']
    expected={(s['molecule_id'],s['seed']) for s in slots}
    actual={(r['parameters']['registry_molecule_id'],r['parameters']['seed']) for r in tasks}
    require(tasks and len(actual)==len(tasks)==len(slots) and actual==expected,
            'BATCH_EXECUTION_TASKS_DIFFER_FROM_FROZEN_SLOTS')


def inputs(conn,rid,pid,run_id):
    root=_scope(conn,rid,pid,run_id)
    tasks=_tasks(conn,run_id)
    _validate_tasks(root,tasks)
    parents={}
    for t in tasks:
        p=t['parameters']
        mid=p['registry_molecule_id']
        if mid not in parents:
            opts=package_inputs(conn,rid,pid,run_id,t['id'])
            parents[mid]={'molecule_id':mid,'name':p['molecule_id'],'structures':opts['structures'],
                          'constructs':opts['constructs'],'hold_reasons':opts['hold_reasons']}
    measured=conn.execute("""SELECT DISTINCT ar.id, ar.sha256, ar.created_at FROM artifacts ar JOIN tasks t
        ON t.run_id=ar.run_id AND t.execution_id=ar.execution_id AND t.kind='d2' AND t.status='COMPLETED'
        JOIN external_jobs e ON e.task_id=t.id AND e.provider='CLOUD_BOLTZ'
        JOIN assign_cloud_jobs j ON j.job_id=e.remote_id AND j.mode='REGISTERED_PRODUCTION'
        JOIN assign_cloud_attempts a ON a.job_id=j.job_id AND a.state='COMPLETED'
        WHERE ar.kind='CLOUD_COLLECTED_OUTPUT' AND ar.relative_path LIKE %s
        ORDER BY ar.created_at DESC,ar.id LIMIT 100""",('%/logs/gpu_telemetry.jsonl',)).fetchall()
    from fastapi import HTTPException
    try:
        people,_=_enrollment()
    except HTTPException as error:
        if error.detail!='INDEPENDENT_REVIEW_SIGNERS_NOT_CONFIGURED':
            raise
        people={}
    signers=[]
    for principal in sorted(people):
        roles=[]
        for role in ROLES:
            try:
                _review_key(people,principal,role)
                roles.append(role)
            except (KeyError,TypeError,ValueError):
                continue
        if roles:
            signers.append({'id':principal,'roles':roles})
    return {'molecules':list(parents.values()),'measurement_artifacts':[
        {'id':str(m['id']),'name':str(m['created_at'])+' · '+m['sha256'][:12]} for m in measured],
        'signers':signers,'scope_sha256':digest(root['scope']),**launch_readiness(conn,rid,pid,run_id)}


def launch_readiness(conn,rid,pid,run_id):
    row=conn.execute("""SELECT a.id,a.status,a.scope,a.decision FROM approvals a JOIN runs r ON r.id=a.run_id
        WHERE a.id=%s AND r.id=%s AND r.research_id=%s AND r.target_policy_id=%s AND a.kind=%s""",
        (_key(run_id),run_id,rid,pid,KIND)).fetchone()
    launch_state='NOT_SIGNED'
    blocked_reason=None
    if row:
        if _launch_record(conn,run_id) or _legacy_scheduled(conn,row):
            launch_state='LAUNCHED'
        elif row['scope'].get('schema')==SCHEMA:
            try:
                _ready_for_launch(conn,rid,pid,run_id,row['id'])
                launch_state='READY'
            except HTTPException as error:
                launch_state='BLOCKED'
                blocked_reason=error.detail
        else:
            launch_state='BLOCKED'
    return {'approval_id':str(row['id']) if row else None,'status':row['status'] if row else 'NOT_REGISTERED',
        'launch_state':launch_state,'signed_sha256':row['decision'].get('signed_sha256') if row else None,
        'launch_blocker':blocked_reason}


def _project_files(raw_files, draft_folder, draft_spec, fingerprint):
    """Project the frozen compiler's authorized validation CSV without issuing an authority."""
    original=planned_identity(draft_spec)
    projected=planned_identity({**draft_spec,'environment':{'scientific_fingerprint_sha256':fingerprint}})
    items=[]
    for f in raw_files:
        item=dict(f)
        if item['name']==VALIDATION:
            raw=(draft_folder/'package'/VALIDATION).read_bytes()
            require(sha256(raw).hexdigest()==item['sha256'] and raw.count(b'NO_PENDING_ROOT_APPROVAL')==1,
                    'DRAFT_VALIDATION_FILE_MISMATCH')
            # The planned Job ID is repeated in the remote path, trace fields and argv.
            rewritten=raw.replace(original['job_id'].encode(),projected['job_id'].encode()).replace(
                b'NO_PENDING_ROOT_APPROVAL',b'YES')
            item.update(sha256=sha256(rewritten).hexdigest(),size_bytes=len(rewritten))
        items.append(item)
    return projected,items


def _slot(conn,rid,pid,run_id,task,parent,params):
    selection=PackageInputs(construct_artifact_id=parent.construct_artifact_id,structure_export_id=parent.structure_export_id)
    local=compile_local(conn,rid,pid,run_id,task['id'],selection)
    receipt,_=_artifact(conn,rid,local['artifact_id'],'PROSPECTIVE_LOCAL_INPUT_PACKAGE')
    directory=artifact_path(receipt).parent
    spec_row=conn.execute("""SELECT * FROM artifacts WHERE run_id=%s AND execution_id=%s
        AND kind='PROSPECTIVE_DRAFT_JOB_SPEC' AND relative_path=%s""",
        (run_id,task['execution_id'],str(Path(receipt['relative_path']).with_name('DRAFT_JOB_SPEC.json')).replace('\\','/'))).fetchone()
    spec=json.loads(verified_bytes(spec_row))
    selector=runtime.Inputs(research_id=rid,policy_id=pid,run_id=run_id,task_id=task['id'],
          draft_spec_artifact_id=spec_row['id'],measured_telemetry_artifact_id=parent.measured_telemetry_artifact_id,
          expires_at=params.expires_at,preparer_id=params.preparer_id,resource_reviewer_id=params.resource_reviewer_id,
          applicability_rationale=params.applicability_rationale)
    review=runtime.template(conn,selector,batch_slot=True)
    raw=(directory/'INPUT_MANIFEST.json').read_bytes()
    manifest=json.loads(raw)
    require(digest(manifest)==local['input_manifest_sha256'],'PROSPECTIVE_PACKAGE_MANIFEST_DRIFT')
    identity,files=_project_files(manifest,directory,spec,review['measured_environment_sha256'])
    seed=task['parameters']['seed']
    return {'molecule_id':str(parent.molecule_id),'task_id':str(task['id']),'execution_id':str(task['execution_id']),
        'seed':seed,'job_id':identity['job_id'],'scientific_key':identity['scientific_key'],
        'input_files':files,'construct_artifact_id':str(parent.construct_artifact_id),
        'structure_export_id':str(parent.structure_export_id),'local_package_artifact_id':local['artifact_id'],
        'local_package_sha256':receipt['sha256'],'applicability':review,
        'comparison_sha256':cloud_job_contract.seed_reuse_sha256({**spec,'environment':{
            'scientific_fingerprint_sha256':review['measured_environment_sha256']}})}


def template(conn,rid,pid,run_id,params):
    root=_scope(conn,rid,pid,run_id)
    scope=root['scope']
    require((root['status']=='PENDING' or root['status']=='APPROVED' and root['decision'].get('scope_sha256')==digest(scope))
        and scope['source_manifest_sha256']==source_manifest_hash(),'CURRENT_PROSPECTIVE_SCOPE_REQUIRED')
    require(params.expires_at>datetime.now(timezone.utc),'BATCH_APPROVAL_EXPIRED')
    tasks=_tasks(conn,run_id)
    _validate_tasks(root,tasks)
    parents={str(p.molecule_id):p for p in params.parents}
    require(len(parents)==len(params.parents) and set(parents)=={t['parameters']['registry_molecule_id'] for t in tasks},
            'BATCH_PARENTS_DIFFER_FROM_FROZEN_SCOPE')
    require(all(t['attempt_count']==0 for t in tasks)
            and not conn.execute("""SELECT 1 FROM external_jobs e JOIN tasks t ON t.id=e.task_id
                                    WHERE t.run_id=%s AND t.kind='d2' LIMIT 1""",(run_id,)).fetchone(),
            'EXISTING_OR_UNKNOWN_JOB_REQUIRES_RECONCILIATION')
    require(not conn.execute("SELECT 1 FROM approvals WHERE run_id=%s AND kind IN ('PROSPECTIVE_GPU_RESOURCE_AUTHORIZATION','CLOUD_D2_EXECUTION') LIMIT 1",(run_id,)).fetchone(),
            'BATCH_OVERLAPS_EARLIER_EXACT_AUTHORITY')
    slots=[_slot(conn,rid,pid,run_id,t,parents[t['parameters']['registry_molecule_id']],params) for t in tasks]
    reused=scope.get('reused_first_seeds',[])
    expected_seeds=load_frozen(conn,rid,pid)['seeds']
    for mid in parents:
        group=[s for s in slots if s['molecule_id']==mid]
        require(len({s['comparison_sha256'] for s in group})==1,'BATCH_SCIENTIFIC_INPUT_DIFFERS_BETWEEN_SEEDS')
        saved=[r for r in reused if r['registered_molecule_id']==next(t['parameters']['molecule_id'] for t in tasks
               if t['parameters']['registry_molecule_id']==mid)]
        require(([s['seed'] for s in group]==expected_seeds and not saved)
                or ([s['seed'] for s in group]==[29,43] and len(saved)==1
                and saved[0]['scientific_contract_sha256']==group[0]['comparison_sha256']),
                'BATCH_FIRST_SEED_REUSE_CONTRACT_MISMATCH')
    document={'schema':SCHEMA,'decision':'PENDING','research_id':str(rid),'policy_id':pid,'run_id':str(run_id),
        'source_manifest_sha256':source_manifest_hash(),'scope_sha256':digest(scope),
        'scope_action':'AUTHORIZE_EXACT_SLOTS_PENDING_USER_LAUNCH',
        'limits':scope['limits'],'inputs':params.model_dump(mode='json'),'slots':slots,'reused_first_seeds':reused,
        **{role+'_id':getattr(params,role+'_id') for role in ROLES},
        'expires_at':params.expires_at.astimezone(timezone.utc).isoformat(),'destination':{
            'registered_host':DEPLOYMENT.host_alias,'registered_root':DEPLOYMENT.job_root,'deployment_sha256':DEPLOYMENT.sha256},
        'control_files':{'remote_boltz_wrapper.py':file_hash(remote_boltz_wrapper.__file__),
                         'cloud_job_contract.py':file_hash(cloud_job_contract.__file__),
                         'cloud_deployment_v1.json':sha256(DEPLOYMENT.raw_bytes).hexdigest()},
        'derived_control':{'name':'registration.json','source':'REVIEWED_DEPLOYMENT_EXACT_SLOT_AND_REGISTERED_FIRST_SEED_QC',
                           'registration_base_sha256':digest(registration_base()),
                           'max_bytes':8*1024*1024},
        'terminal_lease_maintenance':'ARCHIVE_OWN_COMPLETED_SLOT_AFTER_QC_PLIP',
        'seed_failure_policy':'STOP_MOLECULE_BRANCH',
        'max_scientific_retries':0}
    # Match the downloadable two-space JSON, including its final newline.
    require(len(json.dumps(document,ensure_ascii=False,indent=2).encode('utf8'))+1<=MAX_BYTES,
            'BATCH_SIGNATURE_INPUT_TOO_LARGE')
    return document


def _launch_record(conn,run_id):
    return conn.execute("SELECT * FROM approvals WHERE id=%s AND run_id=%s AND kind=%s",
        (uuid5(UUID(str(run_id)),LAUNCH_KIND),run_id,LAUNCH_KIND)).fetchone()


def require_launch(conn,run_id,scope_sha256):
    record=_launch_record(conn,run_id)
    require(record and record['status']=='APPROVED' and record['scope'].get('scope_sha256')==scope_sha256,
            'EXPLICIT_USER_PREDICTION_LAUNCH_REQUIRED')
    return record


def _legacy_scheduled(conn,row):
    if row['scope'].get('schema')!=LEGACY_SCHEMA:
        return False
    return bool(conn.execute("""SELECT 1 FROM events WHERE run_id=%s AND kind='SIGNED_RESEARCH_BATCH_SCHEDULED'
        AND payload->>'approval_id'=%s LIMIT 1""",(row['scope']['run_id'],str(row['id']))).fetchone())


def _signed_batch(conn,rid,pid,run_id,approval_id):
    row=conn.execute("SELECT * FROM approvals WHERE id=%s AND run_id=%s AND kind=%s FOR SHARE",
                     (approval_id,run_id,KIND)).fetchone()
    require(row and row['status']=='APPROVED' and str(row['id'])==str(_key(run_id)), 'CURRENT_RESEARCH_BATCH_APPROVAL_REQUIRED')
    doc=row['scope']
    require(doc['decision']=='APPROVE' and row['decision']['signed_sha256']==sha256(row['decision']['original_json'].encode()).hexdigest()
        and scientific_json(row['decision']['original_json'].encode())==doc and doc['run_id']==str(run_id)
        and doc['policy_id']==pid and doc['research_id']==str(rid), 'SIGNED_BATCH_SCOPE_DRIFT')
    return row


def approved_batch(conn,rid,pid,run_id,approval_id,*,require_unexpired=True):
    row=_signed_batch(conn,rid,pid,run_id,approval_id)
    doc=row['scope']
    if not _legacy_scheduled(conn,row):
        record=require_launch(conn,run_id,doc['scope_sha256'])
        require(record['scope']['signed_sha256']==row['decision']['signed_sha256']
                and record['scope']['batch_approval_id']==str(row['id']),'USER_PREDICTION_LAUNCH_DRIFT')
    root=_scope(conn,rid,pid,run_id)
    require(root['status']=='APPROVED' and digest(root['scope'])==doc['scope_sha256']
            and root['decision'].get('scope_sha256')==doc['scope_sha256'],'BATCH_SCOPE_REVOKED_OR_CHANGED')
    if require_unexpired:
        require(datetime.fromisoformat(doc['expires_at'])>datetime.now(timezone.utc)
                and doc['source_manifest_sha256']==source_manifest_hash(),'BATCH_AUTHORITY_EXPIRED_OR_SOURCE_CHANGED')
    return row


def receive(conn,rid,pid,run_id,request):
    raw=request.original_json.encode()
    require(len(raw)<=MAX_BYTES,'BATCH_SIGNATURE_INPUT_TOO_LARGE')
    doc=scientific_json(raw)
    if isinstance(doc,dict) and doc.get('schema')==LEGACY_SCHEMA:
        old=_signed_batch(conn,rid,pid,run_id,_key(run_id))
        require(_legacy_scheduled(conn,old) and all(old['decision'].get(k)==v for k,v in request.model_dump().items()),
                'HISTORICAL_BATCH_RECEIPT_REQUIRED')
        return {'approval_id':str(old['id']),'status':old['status'],'task_count':len(old['scope']['slots'])}
    require(isinstance(doc,dict) and doc.get('decision')=='APPROVE' and doc.get('schema')==SCHEMA,
            'SIGNED_BATCH_APPROVAL_REQUIRED')
    # Each decision needs its own enrolled role independent of the preparer.
    # A resource reviewer may also hold another authorized role.
    enrollment={role:verify_signatures(raw,doc,request,roles=('preparer',role),namespace=NAMESPACE)
                for role in ROLES[1:]}
    queue.lock_run(conn,run_id)
    key=_key(run_id)
    existing=conn.execute('SELECT * FROM approvals WHERE id=%s FOR UPDATE',(key,)).fetchone()
    if existing:
        old=_signed_batch(conn,rid,pid,run_id,key)
        require(old['decision']['original_json']==request.original_json,'BATCH_ALREADY_APPROVED_WITH_DIFFERENT_BYTES')
    else:
        expected=template(conn,rid,pid,run_id,BatchInputs.model_validate(doc['inputs']))
        require(digest(doc)==digest({**expected,'decision':'APPROVE'}),'BATCH_SIGNED_SCOPE_OR_PAYLOAD_DRIFT')
        decision={'decision':'APPROVE','signed_sha256':sha256(raw).hexdigest(),'enrollment':enrollment,
                  'namespace':NAMESPACE,**request.model_dump()}
        conn.execute("INSERT INTO approvals(id,run_id,kind,status,scope,decision) VALUES(%s,%s,%s,'APPROVED',%s,%s)",
                     (key,run_id,KIND,json_value(doc),json_value(decision)))
        event(conn,run_id,'SIGNED_RESEARCH_BATCH_AWAITING_LAUNCH',{'approval_id':str(key),'slots':len(doc['slots'])})
    return {'approval_id':str(key),'status':'APPROVED','task_count':len(doc['slots'])}


def _ready_for_launch(conn,rid,pid,run_id,approval_id):
    batch=_signed_batch(conn,rid,pid,run_id,approval_id)
    root=_scope(conn,rid,pid,run_id)
    doc=batch['scope']
    require(doc['schema']==SCHEMA and doc['scope_sha256']==digest(root['scope'])
            and (root['status']=='PENDING' or root['status']=='APPROVED'
                 and root['decision'].get('scope_sha256')==doc['scope_sha256']),'SIGNED_LAUNCH_SCOPE_REQUIRED')
    require(datetime.fromisoformat(doc['expires_at'])>datetime.now(timezone.utc)
            and doc['source_manifest_sha256']==source_manifest_hash(),'BATCH_AUTHORITY_EXPIRED_OR_SOURCE_CHANGED')
    _,signer_pin=_enrollment()
    require(all(batch['decision']['enrollment'][role]['signer_manifest_sha256']==signer_pin for role in ROLES[1:]),
            'BATCH_SIGNER_ENROLLMENT_CHANGED')
    limits=root['scope']['limits']
    require(len(doc['slots'])<=limits['gpu_jobs'] and len(doc['slots'])*limits['per_job_seconds']<=limits['gpu_seconds'],
            'SIGNED_SCOPE_CANNOT_COVER_BATCH')
    from .scientific_preflight import current_revision,require_current_scope
    revision=root['scope'].get('preflight_revision')
    require(revision==current_revision(conn,rid),'PREPARATION_REVISION_CHANGED')
    if revision:
        require_current_scope(conn,rid,run_id,revision)
    require(not conn.execute("SELECT 1 FROM external_jobs e JOIN tasks t ON t.id=e.task_id WHERE t.run_id=%s AND t.kind='d2' LIMIT 1",
                             (run_id,)).fetchone(),'EXISTING_OR_UNKNOWN_JOB_REQUIRES_RECONCILIATION')
    from .execution_accounting import other_launched_scientific_key
    require(not other_launched_scientific_key(conn,rid,run_id,[s['scientific_key'] for s in doc['slots']]),
            'MATCHING_SCIENTIFIC_SLOT_REQUIRES_ORIGINAL_RUN')
    return batch


def launch(conn,rid,request):
    from .prospective_batch_worker import schedule_batch
    from .prospective_execution import confirm
    run_id=request.run_id
    conn.execute('SELECT id FROM researches WHERE id=%s FOR UPDATE',(rid,))
    run=queue.lock_run(conn,run_id)
    pid=request.policy_id
    require(run and str(run['research_id'])==str(rid) and run['target_policy_id']==pid,'SCOPE_NOT_IN_RESEARCH',404)
    scope={'research_id':str(rid),**request.model_dump(mode='json')}
    record=_launch_record(conn,run_id)
    key=uuid5(run_id,LAUNCH_KIND)
    if record:
        require(record['status']=='APPROVED' and record['scope']==scope,'USER_PREDICTION_LAUNCH_DRIFT')
    else:
        require(run['desired_state']=='RUNNING','PREDICTION_RUN_STOPPED')
        batch=_ready_for_launch(conn,rid,pid,run_id,request.batch_approval_id)
        require(batch['scope']['scope_sha256']==request.scope_sha256
                and batch['decision']['signed_sha256']==request.signed_sha256,'USER_PREDICTION_LAUNCH_DRIFT')
        conn.execute("""INSERT INTO approvals(id,run_id,kind,status,scope,decision)
            VALUES(%s,%s,%s,'APPROVED',%s,%s)""",(key,run_id,LAUNCH_KIND,json_value(scope),
            json_value({'origin':'EXPLICIT_LOCAL_SESSION_LAUNCH'})))
        confirm(conn,rid,pid,run_id,request.scope_sha256)
        schedule_batch(conn,rid,pid,run_id,request.batch_approval_id)
        event(conn,run_id,'USER_PREDICTION_LAUNCHED',{'receipt_id':str(key),**scope})
    return {'status':'LAUNCHED','receipt_id':str(key),'run_id':str(run_id),'scope_sha256':request.scope_sha256}


def create_launch_router(db,mutate):
    router=APIRouter()
    @router.post('/api/v1/researches/{research_id}/prediction-launch')
    async def start(research_id:UUID,body:PredictionLaunch,request:Request):
        require(db.settings.instance_mode=='research','RESEARCH_INSTANCE_REQUIRED_FOR_BATCH',403)
        return await mutate(request,lambda conn:launch(conn,research_id,body),offload=True)
    return router


def _signed_slot(doc, task_id):
    matching=[s for s in doc['slots'] if s['task_id']==str(task_id)]
    require(len(matching)==1,'BATCH_SLOT_NOT_APPROVED')
    return matching[0]


def first_seed_phase(conn,run,task,root,comparison_sha256):
    from .optimization_portfolio import qualified_first_seed
    from .prospective_seed_reuse import completed_gates
    mid=task['parameters']['registry_molecule_id']
    refs=[r for r in root['scope'].get('reused_first_seeds',[])
          if r['registered_molecule_id']==task['parameters']['molecule_id']]
    if refs:
        require(len(refs)==1 and refs==completed_gates(conn,run['research_id'],run['target_policy_id'],mid,[run['id']])
                and refs[0]['scientific_contract_sha256']==comparison_sha256,
                'QUALIFIED_MATCHING_VALIDATION_SEED_REQUIRED')
        return {'reused_first_seeds':refs}
    rows=conn.execute("""SELECT t.*,j.spec,j.spec_sha256,j.scientific_key,e.remote_id FROM tasks t
        JOIN external_jobs e ON e.task_id=t.id AND e.provider='CLOUD_BOLTZ'
        JOIN assign_cloud_jobs j ON j.job_id=e.remote_id
        WHERE t.run_id=%s AND t.kind='d2' AND t.status='COMPLETED'
        AND t.parameters->>'registry_molecule_id'=%s AND t.parameters->>'seed'='17'""",(run['id'],mid)).fetchall()
    require(len(rows)==1,'BATCH_QUALIFIED_SEED17_REQUIRED')
    first=rows[0]
    qualified_first_seed(conn,run['id'],first['node_key'],first['remote_id'],first['scientific_key'])
    require(digest(first['spec'])==first['spec_sha256'] and cloud_job_contract.seed_reuse_sha256(first['spec'])
            ==comparison_sha256,'BATCH_QUALIFIED_SEED17_INPUT_DRIFT')
    records=conn.execute("""SELECT * FROM artifacts WHERE run_id=%s AND execution_id=%s
        AND kind='PROSPECTIVE_PENDING_ACTIVATION_BUNDLE'""",(run['id'],first['execution_id'])).fetchall()
    from . import cloud_bootstrap
    matches=[]
    for record in records:
        doc=json.loads(verified_bytes(record))
        batch=cloud_bootstrap._reference(doc['batch_manifest'])
        if digest(batch)==first['spec']['grant']['batch_manifest_sha256']:
            matches.extend(r for r in batch['jobs'] if r['task_id']==str(first['id'])
                           and r['unsigned_spec_sha256']==digest(cloud_job_contract.unsigned_spec(first['spec'])))
    require(matches and all(r==matches[0] for r in matches),'ORIGINAL_BATCH_ENTRY_REQUIRED')
    qc=conn.execute("""SELECT a.sha256 FROM tasks t JOIN artifacts a ON a.id::text=t.result->>'artifact_id'
        AND a.execution_id=t.execution_id AND a.run_id=t.run_id WHERE t.run_id=%s AND t.kind='qc'
        AND t.status='COMPLETED' AND t.parameters->>'seed'='17' AND t.parameters->>'registry_molecule_id'=%s""",
        (run['id'],mid)).fetchall()
    require(len(qc)==1,'ORIGINAL_SEED17_QC_REQUIRED')
    return {'completed_first_seed':{'entry':matches[0],'binding':{'qc':{'sha256':qc[0]['sha256']}}}}


def _bind_inputs(conn,worker_task):
    p=worker_task['parameters']
    row=approved_batch(conn,p['research_id'],p['policy_id'],worker_task['run_id'],p['batch_approval_id'])
    slot=_signed_slot(row['scope'],p['target_task_id'])
    run=conn.execute('SELECT * FROM runs WHERE id=%s',(worker_task['run_id'],)).fetchone()
    target=conn.execute("SELECT * FROM tasks WHERE id=%s AND run_id=%s AND kind='d2'",(slot['task_id'],run['id'])).fetchone()
    require(target and target['attempt_count']==0 and target['parameters']['seed']==slot['seed']
            and target['parameters']['registry_molecule_id']==slot['molecule_id']
            and not conn.execute("SELECT 1 FROM external_jobs WHERE task_id=%s",(target['id'],)).fetchone(),
            'BATCH_ORIGINAL_SLOT_HAS_EXECUTION_OR_DRIFT')
    return row,slot,run,target


def bind_slot(db, task):
    """Worker only. Refresh device after all static scientific eligibility checks."""
    from .cloud_preparation import FixedPreparationTransport
    with db.transaction() as conn:
        queue.fenced(conn,task)
    # Hashing/preparing scientific inputs must not hold the task row against its heartbeat.
    with db.transaction() as conn:
        approval,slot,run,target=_bind_inputs(conn,task)
        previous=[]
        for artifact in conn.execute("""SELECT * FROM artifacts WHERE run_id=%s AND execution_id=%s
                AND kind='PROSPECTIVE_PENDING_ACTIVATION_RECEIPT'""",(run['id'],target['execution_id'])):
            receipt=json.loads(verified_bytes(artifact))
            permit=conn.execute("SELECT scope FROM approvals WHERE id=%s AND run_id=%s AND status='APPROVED'",
                                (receipt['authority']['permit_id'],run['id'])).fetchone()
            if permit and permit['scope'].get('batch_approval_id')==str(approval['id']):
                previous.append(artifact['id'])
        require(len(previous)<=1,'MULTIPLE_EXISTING_BATCH_SLOT_BINDINGS')
        if previous:
            transfer_scope(conn,task,approval['id'],previous[0])
            queue.fenced(conn,task)
            return previous[0],approval['id']
        if slot['seed']!=17:
            first_seed_phase(conn,run,target,_scope(conn,run['research_id'],run['target_policy_id'],run['id']),
                             slot['comparison_sha256'])
        review=slot['applicability']
        require(review==runtime.template(conn,runtime.Inputs.model_validate(review['inputs']),batch_slot=True),
                'BATCH_RESOURCE_EVIDENCE_DRIFT')
    observed=FixedPreparationTransport().observe_runtime()
    with db.transaction() as conn:
        approval,current,run,target=_bind_inputs(conn,task)
        require(slot==current,'BATCH_SLOT_CHANGED_DURING_OBSERVATION')
        source={'batch_approval_id':str(approval['id']),'signed_sha256':approval['decision']['signed_sha256'],
                'namespace':NAMESPACE,'enrollment':approval['decision']['enrollment']}
        registered=registration_base()
        require(digest(registered)==approval['scope']['derived_control']['registration_base_sha256'],
                'BATCH_REVIEWED_REGISTRATION_BASE_DRIFT')
        saved=runtime.save_observation(conn,run,target,{**review,'decision':'APPROVE'},observed,source,
                                       registration_base=registered)
        runtime_id=saved['runtime_readiness_artifact_id']
        proof_row,data=_artifact(conn,run['research_id'],runtime_id,'CLOUD_RUNTIME_READINESS_PROOF')
        proof=json.loads(data)
        root=_scope(conn,run['research_id'],run['target_policy_id'],run['id'])
        doc=approval['scope']
        permit_scope={'batch_approval_id':str(approval['id']),'research_id':str(run['research_id']),
            'scope_approval_id':str(root['id']),'scope_sha256':doc['scope_sha256'],'target_policy_id':run['target_policy_id'],
            'limits':doc['limits'],'deployment_sha256':DEPLOYMENT.sha256,'source_manifest_sha256':run['source_manifest_sha256'],
            'gpu_uuid':review['measurement']['gpu_uuid'],'environment_fingerprint_sha256':review['measured_environment_sha256'],
            'approved_resource_profile_sha256':digest(proof['execution_profile']),'expires_at':doc['expires_at'],
            'runtime_readiness_artifact_id':runtime_id,'runtime_readiness_sha256':proof_row['sha256'],'task_id':slot['task_id']}
        permit=uuid5(approval['id'],slot['task_id']+':'+runtime_id)
        decision={'decision':'APPROVE','explicit_resource_authorization':True,'scope_sha256':digest(permit_scope),
                  'signed_sha256':approval['decision']['signed_sha256'],'enrollment':source['enrollment']}
        conn.execute("""INSERT INTO approvals(id,run_id,kind,status,scope,decision)
            VALUES(%s,%s,'PROSPECTIVE_GPU_RESOURCE_AUTHORIZATION','APPROVED',%s,%s)
            ON CONFLICT (id) DO NOTHING""",(permit,run['id'],json_value(permit_scope),json_value(decision)))
        prepared=prepare_activation(conn,run['research_id'],run['target_policy_id'],run['id'],target['id'],
                    ActivationInputs(local_package_artifact_id=slot['local_package_artifact_id'],
                                     runtime_readiness_artifact_id=runtime_id,resource_approval_id=permit,
                                     construct_artifact_id=slot['construct_artifact_id'],structure_export_id=slot['structure_export_id']))
        # A changed package cannot advance to an external transfer.
        transfer_scope(conn,task,approval['id'],prepared['artifact_id'])
        queue.fenced(conn,task)
        return UUID(str(prepared['artifact_id'])),approval['id']


def verify_staged_files(doc,slot,binding,prepared):
    from ..scientific.cloud_identity import execution_identity
    identity=execution_identity(binding.spec)
    require(identity['job_id']==slot['job_id'] and identity['scientific_key']==slot['scientific_key']
            and cloud_job_contract.seed_reuse_sha256(binding.spec)==slot['comparison_sha256']
            and list(binding.input_files)==slot['input_files'],'BATCH_SCIENTIFIC_BYTES_DRIFT')
    payload=json.loads(prepared['payload'])
    require(sha256(prepared['payload'].encode()).hexdigest()==prepared['payload_sha256']
            and payload['job_id']==identity['job_id'] and payload['deployment_sha256']==doc['destination']['deployment_sha256']
            and payload['scientific_key']==identity['scientific_key'],'BATCH_STAGE_DESTINATION_DRIFT')
    files={r['name']:r for r in payload['files']}
    control=DEPLOYMENT.control_directory(identity)
    prefix=identity['job_id']+'/attempt_0001/'
    expected={prefix+f['name']:f['sha256'] for f in slot['input_files']}
    expected.update({control+'/'+name:h for name,h in doc['control_files'].items()})
    derived=control+'/'+doc['derived_control']['name']
    require(len(files)==len(payload['files']) and set(files)==set(expected)|{derived}
            and all(files[name]['sha256']==h for name,h in expected.items())
            and 0<files[derived]['size_bytes']<=doc['derived_control']['max_bytes'],
            'BATCH_TRANSFER_INCLUDES_UNSIGNED_FILE_OR_DIGEST')
    return [{'name':r['name'],'sha256':r['sha256'],'size_bytes':r['size_bytes']} for r in payload['files']]


def transfer_scope(conn,task,approval_id,receipt_id):
    """Derive one exact transfer from the signed files and registered live control receipt."""
    from .prospective_staging import exact_job
    from ..scientific.cloud_stage import prepare_batch_job_staging
    p=task['parameters']
    rid,pid,run_id=p['research_id'],p['policy_id'],task['run_id']
    approval=approved_batch(conn,rid,pid,run_id,approval_id)
    doc=approval['scope']
    slot=_signed_slot(doc,p['target_task_id'])
    receipt,job,target=exact_job(conn,rid,pid,run_id,p['target_task_id'],receipt_id)
    permit=conn.execute("SELECT scope FROM approvals WHERE id=%s AND run_id=%s AND status='APPROVED'",
                        (receipt['authority']['permit_id'],run_id)).fetchone()
    require(permit and permit['scope'].get('batch_approval_id')==str(approval['id'])
            and permit['scope'].get('task_id')==str(target['id'])
            and doc['destination']=={'registered_host':DEPLOYMENT.host_alias,'registered_root':DEPLOYMENT.job_root,
                                     'deployment_sha256':DEPLOYMENT.sha256},'BATCH_TRANSFER_AUTHORITY_DRIFT')
    prepared=prepare_batch_job_staging(job.binding,job.registration)
    files=verify_staged_files(doc,slot,job.binding,prepared)
    require(prepared['payload_sha256']==receipt['staging_payload_sha256'],'BATCH_CONTROL_RECEIPT_DRIFT')
    return {'schema':'ProspectiveBatchTransfer.v1','research_id':str(rid),'target_policy_id':pid,'run_id':str(run_id),
            'activation_receipt_id':str(receipt_id),'target_task_id':str(target['id']),
            'batch_approval_id':str(approval['id']),'job_id':slot['job_id'],'payload_sha256':prepared['payload_sha256'],
            'bundle_sha256':receipt['bundle']['sha256'],'files':files,'destination':doc['destination']},job,target


def attach_routes(router,db,mutate):
    base='/executions/{run_id}/batch'
    def checked(op):
        try:
            return op()
        except (KeyError,TypeError,ValueError,RecursionError) as error:
            raise input_error(error) from None

    @router.get(base+'/inputs')
    def options(research_id:UUID,policy_id:str,run_id:UUID):
        with db.transaction() as conn:
            return checked(lambda:inputs(conn,research_id,policy_id,run_id))

    @router.post(base+'/template')
    async def preview(research_id:UUID,policy_id:str,run_id:UUID,body:BatchInputs,request:Request):
        require(db.settings.instance_mode=='research','RESEARCH_INSTANCE_REQUIRED_FOR_BATCH',403)
        return await mutate(request,lambda conn:checked(lambda:template(conn,research_id,policy_id,run_id,body)),offload=True)

    @router.post(base+'/signed-decision')
    async def approve(research_id:UUID,policy_id:str,run_id:UUID,body:SignedBatch,request:Request):
        require(db.settings.instance_mode=='research','RESEARCH_INSTANCE_REQUIRED_FOR_BATCH',403)
        return await mutate(request,lambda conn:checked(lambda:receive(conn,research_id,policy_id,run_id,body)),offload=True)
