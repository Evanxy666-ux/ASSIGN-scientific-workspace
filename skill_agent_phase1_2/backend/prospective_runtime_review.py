"""Operator-only applicability review and read-only capture for a prospective pilot."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
from uuid import UUID, uuid5

from fastapi import Request
from pydantic import AwareDatetime,Field

from . import cloud_bootstrap,queue
from .artifacts import register, verified_bytes
from .candidate_selection import require
from .cloud_preparation import FixedPreparationTransport, _fresh_registration, _write
from .config import PLATFORM_ROOT
from .db import event, json_value
from .external_handoffs import Strict
from .prospective_inputs import scientific_json
from .prospective_package import _context
from .prospective_protocols import input_error
from .prospective_review_import import verify_signatures
from .research_compiler import _artifact
from ..execution_context import source_manifest_hash
from ..scientific.cloud_deployment import DEPLOYMENT
from ..scientific.cloud_identity import execution_identity, execution_key
from ..scientific.cloud_ssh import submission_key
from ..scientific.contracts import digest, file_hash
from ..scientific.research_package import RDKIT
from ..scientific.resource_policy import assess_resources

NAMESPACE = 'assign-prospective-runtime-applicability-v1'


class Selectors(Strict):
    draft_spec_artifact_id: UUID
    measured_telemetry_artifact_id: UUID
    preparer_id: str = Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_.@-]{0,99}$')
    resource_reviewer_id: str = Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_.@-]{0,99}$')
    applicability_rationale: str = Field(min_length=16,max_length=3000)
    expires_at: AwareDatetime


class Inputs(Selectors):
    research_id: UUID
    policy_id: str = Field(min_length=1,max_length=160)
    run_id: UUID
    task_id: UUID


class SignedApplicability(Strict):
    original_json: str = Field(min_length=2,max_length=64000)
    preparer_signature: str = Field(min_length=1,max_length=8192)
    resource_reviewer_signature: str = Field(min_length=1,max_length=8192)


def molecule_sizes(specs):
    executable = Path(os.environ.get('ASSIGN_RDKIT_PYTHON',str(RDKIT)))
    require(executable.is_absolute() and executable.is_file(),'REGISTERED_LOCAL_RDKIT_REQUIRED')
    script = ("import sys,json; from skill_agent_phase1_2.scientific.rdkit_properties import identity; "
              "print(json.dumps([identity(m['isomeric_smiles'],m['inchikey'])[0].GetNumHeavyAtoms() for m in json.load(sys.stdin)]))")
    result = subprocess.run([str(executable),'-B','-c',script],input=json.dumps([s['molecule'] for s in specs]),
                            text=True,capture_output=True,timeout=30,check=False,
                            cwd=Path(__file__).resolve().parents[2])
    require(result.returncode==0,'RESOURCE_COMPARISON_LIGAND_IDENTITY_REQUIRED')
    return json.loads(result.stdout)


def measured_resource(conn, artifact_id):
    row=conn.execute("""SELECT t.run_id,t.execution_id,t.status,t.result,e.request_hash,j.job_id,j.mode,j.spec,
        j.spec_sha256,j.created_at,a.updated_at,a.receipt,a.state,art.id,art.kind,art.relative_path,
        art.sha256,art.size_bytes FROM artifacts art JOIN tasks t ON t.run_id=art.run_id
        AND t.execution_id=art.execution_id AND t.kind='d2' JOIN external_jobs e ON e.task_id=t.id AND e.provider='CLOUD_BOLTZ'
        JOIN assign_cloud_jobs j ON j.job_id=e.remote_id JOIN assign_cloud_attempts a ON a.job_id=j.job_id
        AND a.attempt_id='attempt_0001' WHERE art.id=%s AND art.kind='CLOUD_COLLECTED_OUTPUT'""",(artifact_id,)).fetchall()
    require(len(row)==1,'REGISTERED_PRODUCTION_MEASUREMENT_REQUIRED')
    row,=row
    spec=row['spec']
    identity=execution_identity(spec)
    key=submission_key(identity)
    receipt=row['receipt'] or {}
    manifest=receipt.get('collection_manifest') or {}
    require(row['status']=='COMPLETED' and row['mode']=='REGISTERED_PRODUCTION' and row['state']=='COMPLETED'
            and receipt.get('state')=='COMPLETED' and row['result'].get('binding')==identity
            and row['spec_sha256']==digest(spec) and row['request_hash']==execution_key(spec)
            and identity['job_id']==row['job_id'] and receipt.get('submission_key')==key
            and manifest.get('sha256')==digest(manifest.get('files')),'COMPLETED_MEASURED_PRODUCTION_ATTEMPT_REQUIRED')
    entries=[r for r in manifest['files'] if r['name']=='logs/gpu_telemetry.jsonl']
    require(len(entries)==1 and entries[0]['sha256']==row['sha256'] and entries[0]['size_bytes']==row['size_bytes'],
            'ORIGINAL_COLLECTED_TELEMETRY_BINDING_REQUIRED')
    samples=[json.loads(line) for line in verified_bytes(row).splitlines() if line.strip()]
    gpu=spec['execution_profile']['gpu_uuid']
    total=spec['resource_telemetry']['total_mib']
    require(samples and receipt.get('gpu_uuid')==gpu,'ORIGINAL_DEVICE_SAMPLES_REQUIRED')
    for s in samples:
        stamp=datetime.fromisoformat(s['observed_at'])
        require(s.get('status')=='OBSERVED' and s.get('state') in {'SUBMITTED','RUNNING'} and stamp.tzinfo
                and row['created_at']<=stamp<=row['updated_at'] and s.get('submission_key')==key and s.get('gpu_uuid')==gpu
                and type(s.get('memory_used_mib')) is int and s['memory_total_mib']==total
                and 0<=s['memory_used_mib']<=total and type(s.get('utilization_percent')) is int
                and 0<=s['utilization_percent']<=100,'INVALID_ORIGINAL_GPU_TELEMETRY')
    require(any(s['state']=='RUNNING' for s in samples),'RUNNING_DEVICE_MEASUREMENT_REQUIRED')
    return spec,{'artifact_id':str(row['id']),'sha256':row['sha256'],'spec_sha256':row['spec_sha256'],
                 'gpu_uuid':gpu,'total_mib':total,'sample_count':len(samples),
                 'peak_device_used_mib':max(s['memory_used_mib'] for s in samples)}


def template(conn, inputs, *, batch_slot=False):
    require(inputs.expires_at>datetime.now(timezone.utc),'SIGNED_APPLICABILITY_EXPIRED')
    scope,run,task,mol,frozen=_context(conn,inputs.research_id,inputs.policy_id,inputs.run_id,inputs.task_id)
    reviewed_scope=scope['status']=='APPROVED' and scope['decision'].get('scope_sha256')==digest(scope['scope'])
    # A CPU-only draft for the combined signed packet can precede its one approval.
    require((reviewed_scope or batch_slot and scope['status']=='PENDING')
            and not scope['scope'].get('lineage') and run['source_manifest_sha256']==source_manifest_hash()
            and inputs.preparer_id.casefold()!=inputs.resource_reviewer_id.casefold(),'INDEPENDENT_CURRENT_SCOPED_RUNTIME_REVIEW_REQUIRED')
    row,raw=_artifact(conn,inputs.research_id,inputs.draft_spec_artifact_id,'PROSPECTIVE_DRAFT_JOB_SPEC')
    spec=json.loads(raw)
    require(row['run_id']==run['id'] and row['execution_id']==task['execution_id']
            and spec['molecule']['inchikey']==mol['identity']['full_inchikey'] and spec['seed']==(task['parameters']['seed'] if batch_slot else 17)
            and spec['grant']['explicit_authorization'] is False,'REGISTERED_LOCAL_PILOT_DRAFT_REQUIRED')
    measured,ref=measured_resource(conn,inputs.measured_telemetry_artifact_id)
    require(all(spec[k]==measured[k] for k in ('protocol','model_weights','d2_sources','templates'))
            and all(spec['msa'][k]==measured['msa'][k] for k in ('parser_cap','parser_version'))
            and all(spec['constraints'].get(k)==measured['constraints'].get(k) for k in ('status','user_pocket_contact')),
            'MEASURED_COMPUTATIONAL_PROTOCOL_REQUIRED')
    sizes=molecule_sizes([spec,measured])
    dimensions=[{'residues':len(s['construct']['sequence']),'heavy_atoms':n,'msa_rows':s['msa']['parsed_record_count']}
                for s,n in zip((spec,measured),sizes,strict=True)]
    require(all(0<dimensions[0][k]<=dimensions[1][k] for k in dimensions[0]),'OUTSIDE_MEASURED_INPUT_DIMENSIONS')
    require(0<ref['peak_device_used_mib']<=24000,'OUTSIDE_REGISTERED_DEVICE_MEMORY_ENVELOPE')
    return {'schema':'ProspectiveResourceApplicability.v1','decision':'PENDING','inputs':inputs.model_dump(mode='json'),
            'preparer_id':inputs.preparer_id,'resource_reviewer_id':inputs.resource_reviewer_id,
            'root_id':str(scope['id']),'scope_sha256':digest(scope['scope']),'draft_sha256':row['sha256'],
            'source_manifest_sha256':run['source_manifest_sha256'],'deployment_sha256':DEPLOYMENT.sha256,
            'specimen_identity':mol['identity']['full_inchikey'],
            'construct_sha256':frozen['construct_sha256'],'msa_sha256':frozen['msa_sha256'],'protocol_sha256':frozen['protocol_sha256'],
            'measured_environment_sha256':measured['environment']['scientific_fingerprint_sha256'],
            'pilot_dimensions':dimensions[0],'benchmark_dimensions':dimensions[1],'measurement':ref,
            'required_free_mib':24000,'memory_fit_guaranteed':False,'gpu_authorization_created':False}


def registration_template():
    pointer,_=cloud_bootstrap._json(cloud_bootstrap.ACTIVATION_NAME,limit=16384)
    bundle=cloud_bootstrap._reference(pointer['bundle'])
    ref=(bundle['jobs'][0]['registration'] if bundle.get('schema_version')==2 else bundle['registration'])
    return cloud_bootstrap._reference(ref,limit=8*1024*1024)


def signed_binding(conn, request, location=None):
    raw=request.original_json.encode('utf8')
    doc=scientific_json(raw)
    inputs=Inputs.model_validate(doc['inputs'])
    if location:
        require((inputs.research_id,inputs.policy_id,inputs.run_id,inputs.task_id)==location,'SIGNED_RUNTIME_RESEARCH_TASK_DRIFT')
    signers=verify_signatures(raw,doc,request,roles=('preparer','resource_reviewer'),namespace=NAMESPACE)
    expected=template(conn,inputs)
    require(digest(doc)==digest({**expected,'decision':'APPROVE'}),'SIGNED_APPLICABILITY_SCOPE_DRIFT')
    return inputs,doc,expected,signers


def capture(db,request,*,worker_task=None):
    """Verify locally, release the database transaction, then run the fixed read-only observer."""
    require(db.settings.instance_mode=='research','RUNTIME_OBSERVATION_REQUIRES_RESEARCH_INSTANCE')
    with db.transaction() as conn:
        if worker_task:
            queue.fenced(conn,worker_task)
        inputs,doc,expected,signers=signed_binding(conn,request)
        if worker_task:
            require(str(worker_task['run_id'])==str(inputs.run_id) and
                    worker_task['parameters']['target_task_id']==str(inputs.task_id),'SIGNED_RUNTIME_RESEARCH_TASK_DRIFT')
    observed=FixedPreparationTransport().observe_runtime()
    with db.transaction() as conn:
        if worker_task:
            queue.fenced(conn,worker_task)
        # Derive local registration exclusively from the original registered deployment and fresh fixed observer.
        require(template(conn,inputs)==expected,'SCOPE_CHANGED_DURING_RUNTIME_OBSERVATION')
        _,run,task,_,_=_context(conn,inputs.research_id,inputs.policy_id,inputs.run_id,inputs.task_id)
        from .prospective_execution import _scope
        locked=_scope(conn,inputs.research_id,inputs.policy_id,inputs.run_id,lock=True)
        require(locked['status']=='APPROVED' and digest(locked['scope'])==doc['scope_sha256'],'ROOT_REVIEW_DRIFT')
        result=save_observation(conn,run,task,doc,observed,{'enrollment':signers,'namespace':NAMESPACE,**request.model_dump(mode='json')})
        if worker_task:
            queue.finish(conn,worker_task,'COMPLETED',result=result)
        return result


def save_observation(conn,run,task,doc,observed,signed_source,*,registration_base=None):
    """Bind fixed-device measurements and runtime proof only to the reviewed task and seed."""
    folder=PLATFORM_ROOT/'prospective_runtime'/str(task['id'])/digest([doc,observed])
    def attach(path,kind):
        # For a batch, a rolled-back transaction and identical observer bytes must
        # recreate the same referenced identifiers. Published artifacts are immutable.
        pin=uuid5(task['id'],folder.name+':'+path.name) if registration_base is not None else None
        return register(conn,run['id'],task['execution_id'],path,kind,artifact_id=pin)
    def save(name,kind,value):
        return attach(_write(folder/name,value),kind)
    att_path=_write(folder/'observation.json',observed)
    measured=doc['measurement']
    reg,tel=_fresh_registration(registration_template() if registration_base is None else registration_base,
                                observed,file_hash(att_path),measured['gpu_uuid'])
    require(reg['environment_scientific_fingerprint_sha256']==doc['measured_environment_sha256']
            and tel['total_mib']==measured['total_mib'],'MEASURED_CURRENT_ENVIRONMENT_REQUIRED')
    profile={'validated':True,'gpu_uuid':measured['gpu_uuid'],'global_concurrency':1,'physical_gpu_concurrency':1,
             'required_free_mib':24000,'independent_applicability_sha256':digest(doc),'memory_fit_guaranteed':False}
    require(assess_resources(profile,tel)['status']=='PASS','CURRENT_DEVICE_DOES_NOT_SATISFY_SIGNED_PROFILE')
    att=attach(att_path,'CLOUD_ENVIRONMENT_ATTESTATION')
    current=save('registration.json','CLOUD_BACKEND_REGISTRATION',reg)
    signed=save('signed-applicability.json','PROSPECTIVE_SIGNED_RESOURCE_APPLICABILITY',
                signed_source)
    proof={'schema_version':'assign.root_runtime_readiness.v1','root_id':doc['root_id'],'source_manifest_sha256':doc['source_manifest_sha256'],
           'allowed_run_ids':[str(run['id'])],'allowed_seeds':[task['parameters']['seed']],'allowed_molecule_inchikey':doc['specimen_identity'],
           **{k:doc[k] for k in ('construct_sha256','protocol_sha256','msa_sha256')},
           'resource_telemetry':tel,'execution_profile':profile,'attestation_artifact_id':str(att['id']),'attestation_sha256':att['sha256'],
           'registration_artifact_id':str(current['id']),'registration_sha256':current['sha256'],
           'signed_applicability':{'artifact_id':str(signed['id']),'sha256':signed['sha256']},'resource_authorization_created':False}
    row=save('runtime.json','CLOUD_RUNTIME_READINESS_PROOF',proof)
    key=uuid5(UUID(str(run['id'])),'runtime:'+row['sha256'])
    scope={'root_id':doc['root_id'],'artifact_id':str(row['id']),'artifact_sha256':row['sha256']}
    decision={'decision':'APPROVE','basis':proof['signed_applicability']}
    created=conn.execute("""INSERT INTO approvals(id,run_id,kind,status,scope,decision)
          VALUES(%s,%s,'ROOT_RUNTIME_READINESS_REVIEW','APPROVED',%s,%s) ON CONFLICT(id) DO NOTHING RETURNING id""",
           (key,run['id'],json_value(scope),json_value(decision))).fetchone()
    if created:
        event(conn,run['id'],'PROSPECTIVE_OBSERVED_RUNTIME_REGISTERED',{'readiness_artifact_id':str(row['id'])})
    result={'runtime_readiness_artifact_id':str(row['id']),'runtime_sha256':row['sha256'],'resource_approval_created':False,
            'remote_writes':0,'gpu_jobs_created':0,'observed_at':tel['observed_at']}
    return result


def enqueue(conn,location,request):
    inputs,doc,_,_=signed_binding(conn,request,location)
    queue.lock_run(conn,inputs.run_id)
    signature=digest(doc)
    rows=conn.execute("""SELECT id,status,result FROM tasks WHERE run_id=%s AND parameters->>'schema'='ProspectiveRuntimeObservation.v1'
        AND parameters->>'document_sha256'=%s ORDER BY created_at DESC,id DESC LIMIT 1""",(inputs.run_id,signature)).fetchall()
    previous=rows[0] if rows else None
    # A fresh UI action after observation expiry may start a bounded read-only check.
    # Failed, running or unresolved work keeps its original task.
    stale=False
    if previous and previous['status']=='COMPLETED':
        last=datetime.fromisoformat(previous['result']['observed_at'])
        stale=(datetime.now(timezone.utc)-last).total_seconds()>=270
    if not previous or stale:
        key=uuid5(inputs.task_id,'runtime:'+signature+(':'+str(previous['id']) if previous else ''))
        args={'schema':'ProspectiveRuntimeObservation.v1','target_task_id':str(inputs.task_id),'document_sha256':signature,
              'signed_request':request.model_dump(mode='json')}
        conn.execute("""INSERT INTO tasks(id,run_id,kind,status,execution_id,node_key,parameters,required_capability)
            VALUES(%s,%s,'cloud_prepare','QUEUED',%s,%s,%s,'cloud_prepare')""",
            (key,inputs.run_id,uuid5(key,'observation'),'runtime.'+str(key),json_value(args)))
        event(conn,inputs.run_id,'SIGNED_READ_ONLY_RUNTIME_OBSERVATION_QUEUED',{'task_id':str(key),'target_task_id':str(inputs.task_id)})
        previous={'id':key,'status':'QUEUED','result':{}}
    return {'status':previous['status'],'preparation_task_id':str(previous['id']),
            'runtime_readiness_artifact_id':(previous['result'] or {}).get('runtime_readiness_artifact_id'),
            'remote_writes':0,'gpu_jobs_created':0}


def execute(db,task):
    from .cloud_nodes import _Heartbeat
    from .runtime_recovery import managed_runtime,gate_status
    require(db.settings.instance_mode=='research' and managed_runtime() and os.environ.get('ASSIGN_PROCESS_ROLE')=='worker'
            and gate_status()['allowed'],'MANAGED_RESEARCH_WORKER_REQUIRED_FOR_OBSERVATION')
    with _Heartbeat(db,task):
        if queue.boundary(db,task,'prospective.readonly_observation'):
            return capture(db,SignedApplicability.model_validate(task['parameters']['signed_request']),worker_task=task)


def attach_routes(router,db,mutate):
    base='/executions/{run_id}/tasks/{task_id}/runtime-review'
    def research_only():
        require(db.settings.instance_mode=='research','RUNTIME_OBSERVATION_REQUIRES_RESEARCH_INSTANCE',403)
    def safe(op):
        try:
            return op()
        except (KeyError,ValueError,TypeError,RecursionError) as error:
            raise input_error(error) from None
    @router.get(base+'/options')
    def options(research_id:UUID,policy_id:str,run_id:UUID,task_id:UUID):
        research_only()
        with db.transaction() as conn:
            _,_,target,_,_=_context(conn,research_id,policy_id,run_id,task_id)
            drafts=conn.execute("""SELECT id,sha256 FROM artifacts WHERE run_id=%s AND execution_id=%s
                AND kind='PROSPECTIVE_DRAFT_JOB_SPEC' ORDER BY created_at DESC,id""",(run_id,target['execution_id'])).fetchall()
            measured=conn.execute("""SELECT DISTINCT ar.id,ar.sha256,ar.created_at,j.spec->'target'->>'accession' AS accession,
                j.spec->>'seed' AS seed,j.spec->'molecule'->>'molecule_id' AS molecule FROM artifacts ar JOIN tasks t
                ON ar.run_id=t.run_id AND ar.execution_id=t.execution_id AND t.kind='d2' AND t.status='COMPLETED'
                JOIN external_jobs e ON e.task_id=t.id AND e.provider='CLOUD_BOLTZ' JOIN assign_cloud_jobs j ON j.job_id=e.remote_id
                AND j.mode='REGISTERED_PRODUCTION' JOIN assign_cloud_attempts a ON a.job_id=j.job_id AND a.state='COMPLETED'
                WHERE ar.kind='CLOUD_COLLECTED_OUTPUT' AND ar.relative_path LIKE %s ORDER BY ar.created_at DESC,ar.id LIMIT 100""",
                ('%/logs/gpu_telemetry.jsonl',)).fetchall()
            latest=conn.execute("""SELECT id,status,result,error_code FROM tasks WHERE run_id=%s
                AND parameters->>'target_task_id'=%s AND parameters->>'schema'='ProspectiveRuntimeObservation.v1'
                ORDER BY created_at DESC,id DESC LIMIT 1""",(run_id,str(task_id))).fetchone()
            return {'items':{'draft_spec_artifact_id':[{'id':str(row['id']),'name':row['sha256'][:12]} for row in drafts],
                    'measured_telemetry_artifact_id':[{'id':str(r['id']),'name':' · '.join(
                        [r['molecule'] or '—',r['accession'] or '—',r['seed'] or '—',r['sha256'][:12]])} for r in measured]},
                'observation_task':({'id':str(latest['id']),'status':latest['status'],'error_code':latest['error_code'],
                    'runtime_readiness_artifact_id':(latest['result'] or {}).get('runtime_readiness_artifact_id')} if latest else None)}
    @router.post(base+'/template')
    async def prepare(research_id:UUID,policy_id:str,run_id:UUID,task_id:UUID,body:Selectors,request:Request):
        research_only()
        selector=Inputs(**body.model_dump(),research_id=research_id,policy_id=policy_id,run_id=run_id,task_id=task_id)
        return await mutate(request,lambda conn:safe(lambda:template(conn,selector)),offload=True)
    @router.post(base+'/signed-observe')
    async def register_observation(research_id:UUID,policy_id:str,run_id:UUID,task_id:UUID,body:SignedApplicability,request:Request):
        research_only()
        return await mutate(request,lambda conn:safe(lambda:enqueue(conn,(research_id,policy_id,run_id,task_id),body)),offload=True)
