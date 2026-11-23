"""Registered, append-only current observations for an existing exact child.

No caller telemetry, arbitrary paths/commands, grant replacement or retry. The
ticket and durable external intent are consumed in the same fenced transaction.
"""
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime,timezone
import json
from pathlib import Path
from uuid import UUID
from typing import Literal

from fastapi import Request
from pydantic import BaseModel,ConfigDict
from .db import json_value,new_id,serializable,event
from .implementation_compatibility import artifact,need,require_task_source
from . import queue
from .independent_msa_validation import scoped_validation
from ..scientific.contracts import digest,canonical_json
from ..scientific.cloud_identity import execution_identity
from ..scientific.cloud_deployment import DEPLOYMENT
from ..scientific.launch_observation import RegisteredLaunchObservation,registration_digest


class ArtifactSelector(BaseModel):
    model_config=ConfigDict(extra='forbid')
    artifact_id:UUID


class ReadinessPrepare(BaseModel):
    model_config=ConfigDict(extra='forbid')
    attestation_artifact_id:UUID
    staging_receipt_artifact_id:UUID


class ReviewDecision(BaseModel):
    model_config=ConfigDict(extra='forbid')
    decision:Literal['APPROVE','REJECT']
    reason:str


class ConnectionView:
    def __init__(self,conn):self.conn=conn
    @contextmanager
    def transaction(self):yield self.conn


def _job(conn,task):
    from . import cloud_bootstrap as boot
    view=ConnectionView(conn);bundle=boot._load(db=view)
    need(isinstance(bundle,boot._BatchBundle),'LAUNCH_EXACT_BATCH_REQUIRED')
    jobs=[j for j in bundle.jobs if j.document['task_id']==str(task['id']) and not j.document.get('management_only')]
    need(len(jobs)==1,'LAUNCH_EXACT_ACTIVATED_TASK_REQUIRED')
    job=jobs[0];boot._database_binding(view,job)
    return job


def _child(conn,task,*,lock=False):
    root_id=task['parameters'].get('research_root_id')
    need(root_id and task['kind']=='d2','LAUNCH_ROOT_D2_REQUIRED')
    from .research_execution import get_root,_approval,_source_guard
    root=get_root(conn,root_id,lock=lock);_approval(conn,root,require_approved=True)
    _source_guard(conn,root,task=task)
    from .independent_input_amendment import child as root_child
    child=root_child(conn,root_id=root_id,task_id=task['id'])
    need(child is not None and digest(child['binding'])==child['binding_sha256'],'LAUNCH_APPROVED_CHILD_REQUIRED')
    return root,child


def _unsubmitted(conn,task,spec):
    from .historical_evidence_import import require_not_reused
    require_not_reused(conn, task=task)
    identity=execution_identity(spec)
    need(not conn.execute('SELECT id FROM external_jobs WHERE task_id=%s',(task['id'],)).fetchone()
         and not conn.execute('SELECT job_id FROM assign_cloud_jobs WHERE job_id=%s',(identity['job_id'],)).fetchone()
         and not conn.execute('SELECT job_id FROM assign_cloud_attempts WHERE job_id=%s',(identity['job_id'],)).fetchone()
         and not conn.execute('SELECT ticket_id FROM research_launch_consumptions WHERE task_id=%s',(task['id'],)).fetchone(),
         'LAUNCH_EXISTING_INTENT_OR_CONSUMPTION_NO_RETRY')


def _observation(raw,spec,reg,*,now=None):
    """Derive telemetry from raw fixed-producer output, never from request flags."""
    now=now or datetime.now(timezone.utc)
    observed=datetime.fromtimestamp(raw['observed_at_unix'],timezone.utc)
    need(0 <= (now-observed).total_seconds() <= 300,'LAUNCH_OBSERVATION_STALE')
    fingerprint=digest({'python':raw['python'],'modules':raw['modules'],
        'assets':[{'path':a['path'],'sha256':a['actual_sha256']} for a in raw['assets']]})
    need(raw.get('status')=='READ_ONLY_OBSERVED' and raw.get('host_alias')==DEPLOYMENT.host_alias
         and raw.get('deployment_manifest_sha256')==DEPLOYMENT.sha256
         and raw['assets'] and all(a['status']=='MATCH' for a in raw['assets'])
         and fingerprint==spec['environment']['scientific_fingerprint_sha256']==reg.get('environment_scientific_fingerprint_sha256')
         and raw.get('boot_id')==reg.get('host_boot_id')
         and not raw.get('potential_writers') and not raw.get('other_potential_controllers')
         and raw.get('ownership',{}).get('status')=='QUIESCENT_READ_ONLY_VERIFIED'
         and raw['ownership'].get('assign_lease_absent') is True,'LAUNCH_ENVIRONMENT_OR_OWNERSHIP_NOT_VERIFIED')
    job=raw.get('unsubmitted_job',{})
    need(job.get('identity')==execution_identity(spec) and job.get('status')=='READ_ONLY_NOT_SUBMITTED'
         and job.get('registration_sha256')==registration_digest(reg)
         and job.get('control_files_absent') is True and job.get('no_outputs') is True,
         'LAUNCH_REMOTE_UNSUBMITTED_JOB_PROOF_REQUIRED')
    gpu=raw['gpu'];processes=raw['gpu_processes']
    need(gpu.get('exit_code')==0 and processes.get('exit_code')==0 and not processes.get('data','').strip(),
         'LAUNCH_REAL_GPU_IDLE_OBSERVATION_REQUIRED')
    rows=[line.split(',') for line in gpu['data'].splitlines()]
    rows=[r for r in rows if r[0].strip()==spec['execution_profile']['gpu_uuid']]
    need(len(rows)==1 and len(rows[0])==4,'LAUNCH_GPU_UUID_NOT_OBSERVED')
    total,free=[int(v.strip().removesuffix(' MiB')) for v in rows[0][2:]]
    return {'gpu_uuid':rows[0][0].strip(),'total_mib':total,'free_mib':free,'model_process_count':0,
            'global_model_process_count':0,'external_processes':[],'observed_at':observed.isoformat()},fingerprint


def _stage(raw,job):
    identity=execution_identity(job.binding.spec);reg=job.registration
    prefix=identity['job_id']+'/attempt_0001/';control='_control/jobs/'+identity['job_id']+'/'
    expected={prefix+i['name']:i['sha256'] for i in job.binding.input_files}
    expected.update({control+'remote_boltz_wrapper.py':reg['wrapper_sha256'],
        control+'cloud_deployment_v1.json':reg['deployment_manifest_sha256'],
        control+'cloud_job_contract.py':reg['batch_contract_module_sha256'],
        control+'registration.json':registration_digest(reg)})
    files=raw.get('files',[])
    need(raw.get('status')=='STAGED_HASH_VERIFIED' and raw.get('job_id')==identity['job_id']
         and raw.get('root')==DEPLOYMENT.job_root and raw.get('gpu_jobs_started')==0
         and raw.get('environment_modified') is False and len(files)==len(expected)
         and {r['name']:r['sha256'] for r in files}==expected,'LAUNCH_EXACT_STAGING_RECEIPT_REQUIRED')


def _independent_resume_scope(conn,root,run,task):
    """Bind only this seed's frozen D2/QC/PLIP graph to its purpose authority."""
    if not task['parameters'].get('independent_execution_id'):
        return None
    from .independent_execution import guard_task, task_pins, validate_task
    from ..execution_context import source_manifest_hash
    from .research_compiler import frozen_branch
    effective=guard_task(conn,root,run,task)
    _,branch=frozen_branch(conn,root,task)
    fields=('seed','stage','molecule_id','target_accession','research_root_id')
    rows=conn.execute("SELECT * FROM tasks WHERE run_id=%s AND kind IN ('d2','qc','plip') ORDER BY id",
        (run['id'],)).fetchall()
    nodes=[n for n in rows if all(n['parameters'].get(k)==task['parameters'].get(k) for k in fields)]
    need(len(nodes)==3 and {n['kind'] for n in nodes}=={'d2','qc','plip'}
         and next(n for n in nodes if n['kind']=='d2')['id']==task['id'],
         'LAUNCH_INDEPENDENT_EXACT_SEED_GRAPH_REQUIRED')
    for node in nodes:
        # One live root validation in this call; every actual node still gets
        # the unchanged frozen-task checks and a fresh full source hash.
        validate_task(effective,run,node,current_source=source_manifest_hash())
    return {'scope':'INDEPENDENT_PURPOSE_EXACT_SEED_D2_QC_PLIP',**task_pins(effective),
        'compiler_branch_sha256':branch['binding_sha256'],
        'task_ids':sorted(str(n['id']) for n in nodes),
        'nodes_sha256':digest(sorted([{'task_id':str(n['id']),'execution_id':str(n['execution_id']),
            'node_key':n['node_key'],'kind':n['kind'],'parameters':n['parameters']} for n in nodes],key=lambda n:n['task_id']))}


def _binding(conn,task,job,attestation_id,stage_id):
    authority = _current_authority(conn, task, job, stage_id)
    a, raw = artifact(conn, authority['research_id'], attestation_id, 'CLOUD_ENVIRONMENT_ATTESTATION')
    return _observed_binding(authority, job, a, json.loads(raw))


def _current_authority(conn, task, job, stage_id):
    root,child=_child(conn,task)
    run=conn.execute('SELECT * FROM runs WHERE id=%s',(task['run_id'],)).fetchone()
    compatibility=require_task_source(conn,run,task)
    from .research_execution import validate_root_cloud_child
    approval=conn.execute('SELECT * FROM approvals WHERE id=%s',(child['approval_id'],)).fetchone()
    validate_root_cloud_child(conn,approval,run,task,job.binding)
    s,stage=artifact(conn,root['research_id'],stage_id,'CLOUD_REMOTE_STAGE_RECEIPT')
    _stage(json.loads(stage),job)
    from .independent_no_submit_recovery import binding as no_submit_binding
    recovery_binding=no_submit_binding(conn,task)
    return {'research_id':root['research_id'], 'schema_version':'assign.launch_readiness.v1','root_id':str(root['id']),
        'root_contract_sha256':root['contract_sha256'],'slot_id':child['slot_id'],'task_id':str(task['id']),
        'execution_id':str(task['execution_id']),'approval_id':str(child['approval_id']),
        'child_binding_sha256':child['binding_sha256'],'job_spec_sha256':digest(job.binding.spec),
        'registration_sha256':registration_digest(job.registration),'identity':execution_identity(job.binding.spec),
        'staging_receipt':{'artifact_id':str(s['id']),'sha256':s['sha256']},
        'host_boot_id':job.registration['host_boot_id'],
        'compatibility':compatibility,'resource_authorization_created':False,
        **({'no_submit_recovery':recovery_binding} if recovery_binding else {}),
        **({'independent_resume':_independent_resume_scope(conn,root,run,task)}
           if task['parameters'].get('independent_execution_id') else {})}


def _observed_binding(authority, job, att, raw):
    telemetry, fingerprint = _observation(raw, job.binding.spec, job.registration)
    return {**{k: v for k, v in authority.items() if k != 'research_id'},
            'attestation': {'artifact_id': str(att['id']), 'sha256': att['sha256']},
            'telemetry': telemetry, 'scientific_fingerprint_sha256': fingerprint}


def _capability(saved):
    binding = saved['binding']
    return RegisteredLaunchObservation(str(saved['id']),saved['binding_sha256'],binding['job_spec_sha256'],
        binding['registration_sha256'],binding['attestation']['sha256'],binding['scientific_fingerprint_sha256'],
        binding['host_boot_id'],canonical_json(binding['telemetry']),binding['telemetry']['observed_at'])


def _worker_observation_path(task, sha256):
    return Path('cprep') / str(task['id']) / str(task['execution_id']) / ('WORKER_LAUNCH_' + sha256 + '.json')


def prospective_worker_observation(db,run,task,binding,registration):
    """Fresh observation for an *already registered* prospective exact batch.

    Only the original Worker and its fixed transport call this after static input
    validation. The scope never creates a grant or authorizes a remote upload.
    """
    from .artifacts import register
    from .cloud_runtime import validate_approval, CloudDisabled
    from .config import PLATFORM_ROOT
    from .prospective_execution import _scope
    from ..scientific.cloud_attestation import collect_attestation
    from ..scientific.cloud_identity import execution_key
    from ..scientific.research_package import put_json

    spec=binding.spec
    identity=execution_identity(spec)
    def authority(conn):
        active=queue.lock_run(conn,run['id'])
        queue.fenced(conn,task)
        scope=_scope(conn,run['research_id'],run['target_policy_id'],run['id'])
        signature=task['parameters']['prospective_scope_sha256']
        need(active['desired_state']=='RUNNING' and active['parameters'].get('prospective_scope_sha256')==signature
             and scope['status']=='APPROVED' and (scope['decision'] or {}).get('scope_sha256')==signature
             and str(scope['id'])==task['parameters'].get('scope_approval_id') and task['attempt_count']==1,
             'PROSPECTIVE_FENCED_FIRST_DELIVERY_REQUIRED')
        grant=conn.execute('SELECT * FROM approvals WHERE id=%s',(binding.approval_id,)).fetchone()
        validate_approval(grant,active,task,binding)
        from .prospective_activation import recheck_grant_authority
        recheck_grant_authority(conn,active,task,spec['grant'],grant,claim=True)

    with db.transaction() as conn:
        authority(conn)
        _unsubmitted(conn,task,spec)
    # Reading the remote host never holds a queue lease row or approval lock.
    raw=collect_attestation(job_identity=identity)
    if raw.get('status')!='READ_ONLY_OBSERVED':
        raise CloudDisabled('PROSPECTIVE_LAUNCH_OBSERVATION_UNAVAILABLE')
    telemetry,fp=_observation(raw,spec,registration)
    path=PLATFORM_ROOT/_worker_observation_path(task,digest(raw))
    with db.transaction() as conn:
        authority(conn)
        _unsubmitted(conn,task,spec)
        put_json(path,raw)
        art=register(conn,run['id'],task['execution_id'],path,'CLOUD_ENVIRONMENT_ATTESTATION')
    pin={'task_id':str(task['id']),'execution_id':str(task['execution_id']),'fence':task['fence'],
         'scope':task['parameters']['prospective_scope_sha256'],'approval_id':binding.approval_id,
         'job_spec':digest(spec),'registration':registration_digest(registration),'attestation':art['sha256']}
    ticket=RegisteredLaunchObservation(str(art['id']),digest(pin),pin['job_spec'],pin['registration'],
        pin['attestation'],fp,raw['boot_id'],canonical_json(telemetry),telemetry['observed_at'])
    require_claim_window(ticket)

    def submit_check():
        with db.transaction() as conn:
            authority(conn)
            link=conn.execute("""SELECT e.remote_id,e.request_hash,j.spec_sha256,a.state
                FROM external_jobs e LEFT JOIN assign_cloud_jobs j ON j.job_id=e.remote_id
                LEFT JOIN assign_cloud_attempts a ON a.job_id=j.job_id AND a.attempt_id=%s
                WHERE e.task_id=%s AND e.provider='CLOUD_BOLTZ'""",(identity['attempt_id'],task['id'])).fetchone()
            need(link and link['remote_id']==identity['job_id'] and link['request_hash']==execution_key(spec)
                 and (link['spec_sha256'] is None or link['spec_sha256']==pin['job_spec'] and link['state']=='SUBMIT_INTENT'),
                 'PROSPECTIVE_LAUNCH_REQUIRES_ORIGINAL_UNSENT_INTENT')
            ticket.telemetry(spec,registration)
    return replace(ticket,submit_check=submit_check)


def refresh_worker_ticket(db, task, spec, registration):
    """Refresh a claimed independent job's observation, before its first durable intent."""
    from .artifacts import register
    from .config import PLATFORM_ROOT
    from . import independent_no_submit_recovery as recovery
    from ..scientific.cloud_attestation import collect_attestation
    from ..scientific.research_package import put_json

    def current(conn):
        saved = conn.execute('SELECT * FROM research_launch_readiness WHERE task_id=%s ORDER BY generation DESC LIMIT 1',
                             (task['id'],)).fetchone()
        need(saved and saved['binding'].get('independent_resume')
             and digest(saved['binding']) == saved['binding_sha256'], 'LAUNCH_FIRST_CLAIM_REGISTERED_TICKET_REQUIRED')
        _unsubmitted(conn, task, spec)
        grant = saved['binding'].get('no_submit_recovery')
        if task['attempt_count'] == 2 and str(task['id']) == recovery.SEED29_TASK:
            need(grant and recovery.claimed(conn, task) and grant == recovery.binding(conn, task)
                 and grant['execution_id'] == str(task['execution_id'])
                 and grant['scientific_job_id'] == execution_identity(spec)['job_id']
                 and saved['generation'] >= grant['minimum_ticket_generation'],
                 'LAUNCH_EXACT_REVIEWED_FIRST_SUBMISSION_REQUIRED')
        else:
            need(task['attempt_count'] == 1 and not grant, 'LAUNCH_FIRST_CLAIM_REGISTERED_TICKET_REQUIRED')
        return saved

    with db.transaction() as conn:
        need(queue.lock_run(conn, task['run_id'])['desired_state'] == 'RUNNING', 'LAUNCH_RUN_NO_LONGER_RUNNING')
        old = current(conn)
        job = _job(conn, task)
        need(digest(spec) == digest(job.binding.spec) and registration_digest(registration) == registration_digest(job.registration),
             'LAUNCH_CAPTURED_RUNTIME_DRIFT')
        authority = _current_authority(conn, task, job, old['binding']['staging_receipt']['artifact_id'])
        need(all(v == old['binding'].get(k) for k, v in authority.items() if k != 'research_id'),
             'LAUNCH_CLAIM_AUTHORITY_DRIFT')
        queue.fenced(conn, task)
    # No DB locks or prior ticket timestamps cross this fixed read-only probe.
    raw = collect_attestation(job_identity=execution_identity(spec))
    path = PLATFORM_ROOT / _worker_observation_path(task, digest(raw))
    with db.transaction() as conn:
        need(queue.lock_run(conn, task['run_id'])['desired_state'] == 'RUNNING', 'LAUNCH_RUN_NO_LONGER_RUNNING')
        need(current(conn)['id'] == old['id'], 'LAUNCH_LATEST_FENCED_TICKET_REQUIRED')
        queue.fenced(conn, task)
        _observation(raw, job.binding.spec, job.registration)
        put_json(path, raw)
        att = register(conn, task['run_id'], task['execution_id'], path, 'CLOUD_ENVIRONMENT_ATTESTATION')
        binding = _observed_binding(authority, job, att, raw)
        changed = {'attestation', 'telemetry'}
        need({k:v for k,v in binding.items() if k not in changed} ==
             {k:v for k,v in old['binding'].items() if k not in changed}, 'LAUNCH_CLAIM_AUTHORITY_DRIFT')
        saved = conn.execute('''INSERT INTO research_launch_readiness
            (id,root_id,slot_id,task_id,approval_id,binding,binding_sha256) VALUES(%s,%s,%s,%s,%s,%s,%s) RETURNING *''',
            (new_id(), old['root_id'], old['slot_id'], task['id'], old['approval_id'], json_value(binding), digest(binding))).fetchone()
        ticket = _capability(saved)
        require_claim_window(ticket)
        return ticket


@scoped_validation
def prepare_ticket(conn,root_id,slot_id,body,*,_resume=False):
    from .independent_input_amendment import child as root_child
    child=root_child(conn,root_id=root_id,slot_id=slot_id)
    need(child is not None,'LAUNCH_EXISTING_CHILD_REQUIRED')
    basic=conn.execute('SELECT * FROM tasks WHERE id=%s',(child['task_id'],)).fetchone()
    queue.lock_run(conn,basic['run_id'])
    task=conn.execute('SELECT * FROM tasks WHERE id=%s FOR UPDATE',(basic['id'],)).fetchone()
    _child(conn,task,lock=True)
    from .independent_no_submit_recovery import pending as recovery_pending
    need(recovery_pending(conn,task) or (task['attempt_count']==0 and task['status'] in {'PAUSED','QUEUED','HOLD','BLOCKED'}
         and not conn.execute('SELECT id FROM task_attempts WHERE task_id=%s',(task['id'],)).fetchone()),
         'LAUNCH_ONLY_NEVER_CLAIMED_TASK_ALLOWED')
    job=_job(conn,task);_unsubmitted(conn,task,job.binding.spec)
    binding=_binding(conn,task,job,body.attestation_artifact_id,body.staging_receipt_artifact_id)
    old=conn.execute('SELECT * FROM research_launch_readiness WHERE task_id=%s AND binding_sha256=%s',
                     (task['id'],digest(binding))).fetchone()
    saved = old or conn.execute('''INSERT INTO research_launch_readiness
        (id,root_id,slot_id,task_id,approval_id,binding,binding_sha256) VALUES(%s,%s,%s,%s,%s,%s,%s) RETURNING *''',
        (new_id(),root_id,slot_id,task['id'],child['approval_id'],json_value(binding),digest(binding))).fetchone()
    if _resume:
        # prepare_ticket locked this exact root, run, task and verified the
        # whole job and binding. Resume before releasing that transaction.
        return _resume_ticket(conn, root_id, saved['id'], (job, binding))
    return serializable(saved)


@scoped_validation
def load_ticket(conn,task,spec,registration,*,_job_in_transaction=None):
    """Read latest ticket; no stale fallback. Existing unchanged roots may use legacy path."""
    from .historical_evidence_import import require_not_reused
    require_not_reused(conn, task=task)
    saved=conn.execute('SELECT * FROM research_launch_readiness WHERE task_id=%s ORDER BY generation DESC LIMIT 1',
                       (task['id'],)).fetchone()
    if saved is None:return None
    job=_job_in_transaction or _job(conn,task)
    need(digest(spec)==digest(job.binding.spec) and registration_digest(registration)==registration_digest(job.registration),
         'LAUNCH_CAPTURED_RUNTIME_DRIFT')
    binding=saved['binding']
    if binding.get('no_submit_recovery'):
        need(saved['generation']>=binding['no_submit_recovery']['minimum_ticket_generation'],'RECOVERY_FRESH_TICKET_GENERATION_REQUIRED')
    actual=_binding(conn,task,job,binding['attestation']['artifact_id'],binding['staging_receipt']['artifact_id'])
    need(actual==binding and digest(binding)==saved['binding_sha256'],'LAUNCH_REGISTERED_TICKET_DRIFT')
    return _capability(saved)


@scoped_validation
def consume_ticket(conn,db,task,spec,registration,ticket):
    queue.lock_run(conn,task['run_id'])
    _unsubmitted(conn,task,spec)
    current=load_ticket(conn,task,spec,registration)
    from . import independent_no_submit_recovery as recovery
    recovered=recovery.claimed(conn,task)
    need(current is not None and current==ticket and (task['attempt_count']==1 or recovered),'LAUNCH_LATEST_FENCED_TICKET_REQUIRED')
    if recovered and str(task['id']) == recovery.SEED29_TASK:
        observed = conn.execute("""SELECT a.relative_path FROM research_launch_readiness t
            JOIN artifacts a ON a.id::text=t.binding->'attestation'->>'artifact_id'
            WHERE t.id=%s AND t.task_id=%s AND a.run_id=%s AND a.execution_id=%s
            AND a.kind='CLOUD_ENVIRONMENT_ATTESTATION' AND a.sha256=%s""",
            (ticket.ticket_id,task['id'],task['run_id'],task['execution_id'],ticket.attestation_sha256)).fetchone()
        need(observed and observed['relative_path'] == _worker_observation_path(task,ticket.attestation_sha256).as_posix(),
             'LAUNCH_RECOVERED_WORKER_OBSERVATION_REQUIRED')
    queue.fenced(conn,task)
    _unsubmitted(conn,task,spec)
    current.telemetry(spec,registration)
    binding={'ticket_id':ticket.ticket_id,'ticket_binding_sha256':ticket.binding_sha256,
             'task_id':str(task['id']),'execution_id':str(task['execution_id']),
             'worker_id':str(task['worker_id']),'fence':task['fence'],'job_spec_sha256':digest(spec)}
    conn.execute('''INSERT INTO research_launch_consumptions
        (ticket_id,task_id,execution_id,worker_id,fence,binding,binding_sha256) VALUES(%s,%s,%s,%s,%s,%s,%s)''',
        (ticket.ticket_id,task['id'],task['execution_id'],task['worker_id'],task['fence'],json_value(binding),digest(binding)))
    def submit_check():
        with db.transaction() as check:
            need(queue.lock_run(check,task['run_id'])['desired_state']=='RUNNING','LAUNCH_RUN_NO_LONGER_RUNNING')
            row=check.execute('SELECT * FROM research_launch_consumptions WHERE ticket_id=%s',(ticket.ticket_id,)).fetchone()
            need(row and row['binding']==binding and row['binding_sha256']==digest(binding),'LAUNCH_CONSUMPTION_FENCE_DRIFT')
            fresh=load_ticket(check,task,spec,registration)
            need(fresh==ticket,'LAUNCH_CONSUMED_OBSERVATION_CHANGED')
            queue.fenced(check,task)
            association=check.execute('SELECT * FROM external_jobs WHERE task_id=%s',(task['id'],)).fetchone()
            need(association and association['remote_id']==execution_identity(spec)['job_id'],
                 'LAUNCH_EXACT_DURABLE_ASSOCIATION_REQUIRED')
            ledger=check.execute('''SELECT j.spec_sha256,a.state FROM assign_cloud_jobs j
                JOIN assign_cloud_attempts a USING(job_id) WHERE j.job_id=%s AND a.attempt_id='attempt_0001' ''',
                (association['remote_id'],)).fetchone()
            need(ledger is None or ledger['state']=='SUBMIT_INTENT' and ledger['spec_sha256']==digest(spec),
                 'LAUNCH_EXISTING_OUTCOME_FORBIDS_SUBMIT')
            fresh.telemetry(spec,registration)
    return replace(ticket,submit_check=submit_check)


def require_claim_window(ticket):
    age=(datetime.now(timezone.utc)-datetime.fromisoformat(ticket.observed_at)).total_seconds()
    need(0<=age<=270,'LAUNCH_CLAIM_REQUIRES_THIRTY_SECOND_SUBMIT_WINDOW')


@scoped_validation
def resume_ticket(conn,root_id,ticket_id):
    return _resume_ticket(conn, root_id, ticket_id)


def _resume_ticket(conn,root_id,ticket_id,current=None):
    """Resume only the reviewed existing child and its exact QC/PLIP nodes."""
    saved=conn.execute('SELECT * FROM research_launch_readiness WHERE id=%s AND root_id=%s',
                       (ticket_id,root_id)).fetchone()
    need(saved is not None,'LAUNCH_REGISTERED_TICKET_REQUIRED')
    task=conn.execute('SELECT * FROM tasks WHERE id=%s',(saved['task_id'],)).fetchone()
    run=queue.lock_run(conn,task['run_id'])
    task=conn.execute('SELECT * FROM tasks WHERE id=%s FOR UPDATE',(task['id'],)).fetchone()
    root,_=_child(conn,task,lock=True)
    from .independent_no_submit_recovery import pending as recovery_pending
    need(run['desired_state'] in {'PAUSED','RUNNING'}
         and (recovery_pending(conn,task) or (task['attempt_count']==0 and task['status'] in {'PAUSED','QUEUED'}
         and not conn.execute('SELECT id FROM task_attempts WHERE task_id=%s',(task['id'],)).fetchone())),
         'LAUNCH_RESUME_ONLY_NEVER_CLAIMED_TASK')
    if current is None:
        job = _job(conn,task)
        ticket = load_ticket(conn,task,job.binding.spec,job.registration,_job_in_transaction=job)
    else:
        job, binding = current
        latest = conn.execute('SELECT id FROM research_launch_readiness WHERE task_id=%s ORDER BY generation DESC LIMIT 1',
                              (task['id'],)).fetchone()
        need(latest and latest['id'] == saved['id'] and binding == saved['binding']
             and digest(binding) == saved['binding_sha256'], 'LAUNCH_ONLY_LATEST_TICKET_CAN_RESUME')
        ticket = _capability(saved)
    _unsubmitted(conn,task,job.binding.spec)
    need(ticket is not None and ticket.ticket_id==str(ticket_id),'LAUNCH_ONLY_LATEST_TICKET_CAN_RESUME')
    require_claim_window(ticket)
    if task['parameters'].get('independent_execution_id'):
        # load_ticket has just rebuilt the complete binding with the run and
        # task locked in this transaction.
        task_ids=saved['binding']['independent_resume']['task_ids']
    else:
        need(saved['binding'].get('independent_resume') is None,'LAUNCH_UNBOUND_INDEPENDENT_RESUME_SCOPE')
        review=(saved['binding'].get('compatibility') or {}).get('review_id')
        need(review is not None,'LAUNCH_EXACT_NODE_REVIEW_REQUIRED_FOR_RESUME')
        reviewed=conn.execute('SELECT * FROM implementation_compatibility_reviews WHERE id=%s AND root_id=%s',
                              (review,root_id)).fetchone()
        need(reviewed and task['id'] in reviewed['task_ids'],'LAUNCH_RESUME_REVIEW_SCOPE_MISMATCH')
        task_ids=reviewed['task_ids']
    nodes=conn.execute('SELECT * FROM tasks WHERE id=ANY(%s::uuid[]) ORDER BY id FOR UPDATE',
                        (task_ids,)).fetchall()
    never_claimed=[n['id'] for n in nodes if not recovery_pending(conn,n)]
    need(len(nodes)==len(task_ids) and not conn.execute('SELECT id FROM task_attempts WHERE task_id=ANY(%s::uuid[]) LIMIT 1',
        (never_claimed,)).fetchone(),'LAUNCH_RESUME_NODE_PREVIOUSLY_CLAIMED')
    need(not conn.execute('SELECT id FROM external_jobs WHERE task_id=ANY(%s::uuid[]) LIMIT 1',
        (task_ids,)).fetchone(),'LAUNCH_RESUME_NODE_EXISTING_EXTERNAL_INTENT')
    for node in nodes:
        need(node['run_id']==run['id'] and node['kind'] in {'d2','qc','plip'}
             and (recovery_pending(conn,node) or node['attempt_count']==0) and node['status'] in {'PAUSED','QUEUED'},'LAUNCH_RESUME_NODE_NOT_PENDING')
        require_task_source(conn,run,node)
    from . import cloud_bootstrap as boot
    from ..scientific.remote_job_ledger import RemoteJobLedger
    adapter=boot._adapter(RemoteJobLedger(lambda: (_ for _ in ()).throw(ValueError('RESUME_NEVER_OPENS_LEDGER'))),job)
    need(adapter.preflight(job.binding.spec,launch=ticket)['status']=='PASS','LAUNCH_RESUME_FULL_PREFLIGHT_REQUIRED')
    require_claim_window(ticket)
    resumed=[str(n['id']) for n in nodes if n['status']=='PAUSED']
    conn.execute("UPDATE tasks SET status='QUEUED',resume_status=NULL,error_code=NULL WHERE id=ANY(%s::uuid[]) AND status='PAUSED'",
                 (task_ids,))
    conn.execute("UPDATE runs SET desired_state='RUNNING',status='QUEUED',updated_at=now() WHERE id=%s",(run['id'],))
    if resumed:event(conn,run['id'],'LAUNCH_REVIEWED_NODES_RESUMED',{'ticket_id':str(ticket_id),'task_ids':resumed,
        'root_id':str(root_id),'external_submission_performed':False})
    return {'status':'QUEUED','ticket_id':str(ticket_id),'task_ids':[str(n['id']) for n in nodes],
        'resumed_task_ids':resumed,'new_attempts':0,'external_submission_performed':False}


def mount_launch_readiness_routes(app,mutate):
    @app.post('/api/v1/research-execution/{root_id}/implementation-reviews/{review_id}/resume-assembly')
    async def assembly(root_id:UUID,review_id:UUID,request:Request):
        from .implementation_compatibility import resume_assembly
        return await mutate(request,lambda conn:resume_assembly(conn,root_id,review_id),offload=True)

    @app.post('/api/v1/research-execution/{root_id}/implementation-reviews/prepare')
    async def prepare_review(root_id:UUID,body:ArtifactSelector,request:Request):
        from .implementation_compatibility import prepare_review as prepare
        return await mutate(request,lambda conn:prepare(conn,root_id,body.artifact_id),offload=True)

    @app.post('/api/v1/research-execution/{root_id}/implementation-reviews/{review_id}/decision')
    async def decide(root_id:UUID,review_id:UUID,body:ReviewDecision,request:Request):
        from .implementation_compatibility import decide_review
        return await mutate(request,lambda conn:decide_review(conn,root_id,review_id,body.decision,body.reason),offload=True)

    @app.post('/api/v1/research-execution/{root_id}/gpu-slots/{slot_id}/launch-readiness')
    async def prepare(root_id:UUID,slot_id:str,body:ReadinessPrepare,request:Request):
        return await mutate(request,lambda conn:prepare_ticket(conn,root_id,slot_id,body),offload=True)

    @app.post('/api/v1/research-execution/{root_id}/launch-readiness/{ticket_id}/resume')
    async def resume(root_id:UUID,ticket_id:UUID,request:Request):
        return await mutate(request,lambda conn:resume_ticket(conn,root_id,ticket_id),offload=True)
