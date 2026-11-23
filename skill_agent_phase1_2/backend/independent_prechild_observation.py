"""Append-only fresh observations for pre-child preflight, never execution tickets."""
import json
from contextlib import contextmanager
from contextvars import ContextVar
from types import SimpleNamespace
from uuid import uuid5,NAMESPACE_URL

from .artifacts import register,verified_bytes
from .config import PLATFORM_ROOT
from .db import serializable
from .research_execution import need,get_root,_gpu_concurrency_guard
from .independent_execution import guard_task,validate_cloud_binding,require_batch_order,task_pins
from .independent_source_revision import revision_pin,execution_source
from .launch_readiness import ConnectionView,_observation,_stage,_unsubmitted
from ..scientific.contracts import digest,canonical_json
from ..scientific.launch_observation import RegisteredLaunchObservation,registration_digest
from ..scientific.cloud_identity import execution_identity
from ..scientific.research_package import put_json

KIND='INDEPENDENT_PRE_CHILD_OBSERVATION'
BUNDLE_KIND='INDEPENDENT_STAGED_CLOUD_BUNDLE'
_locked_observation = ContextVar('locked_prechild_observation', default=None)


@contextmanager
def _during_child_derivation(conn, task_id, observation):
    """Reuse the just-verified bytes under the same locked run, task and root."""
    token = _locked_observation.set((conn, str(task_id), observation))
    try:
        yield
    finally:
        _locked_observation.reset(token)


def _artifact(conn,run,identifier,kind):
    row=conn.execute('''SELECT a.* FROM artifacts a JOIN runs r ON r.id=a.run_id
        WHERE a.id=%s AND r.research_id=%s AND a.kind=%s''',(identifier,run['research_id'],kind)).fetchone()
    need(row is not None,'INDEPENDENT_PRECHILD_REGISTERED_ARTIFACT_REQUIRED')
    return row,json.loads(verified_bytes(row))


def _job(conn,run,task,bundle_id):
    from . import cloud_bootstrap as boot
    from .cloud_runtime import validate_batch_binding
    from .research_compiler import frozen_slot_binding
    row,doc=_artifact(conn,run,bundle_id,BUNDLE_KIND)
    bundle=boot._load_batch(None,row['sha256'],doc,db=ConnectionView(conn))
    jobs=[j for j in bundle.jobs if j.document.get('task_id')==str(task['id'])
        and not any(j.document.get(k) for k in ('management_only','terminal_management_only','durable_management_only'))]
    need(len(jobs)==1,'INDEPENDENT_PRECHILD_EXACT_STAGED_JOB_REQUIRED')
    job=jobs[0];entry=validate_batch_binding(run,task,job.binding)
    root=get_root(conn,task['parameters']['research_root_id'])
    pinned=frozen_slot_binding(conn,root,task,task['parameters']['research_root_slot_id'])
    need(job.binding.spec['molecule']['sdf_sha256']==pinned['source_input_sha256']
         and job.binding.spec['molecule']['inchikey']==pinned['allocation']['full_inchikey']
         and job.binding.spec['policy_sha256']==pinned['target_policy_sha256'],
         'INDEPENDENT_PRECHILD_EXACT_FROZEN_INPUT_REQUIRED')
    policy=conn.execute('SELECT * FROM target_policies WHERE id=%s',(entry['policy_registration_id'],)).fetchone()
    need(policy and policy['status']=='APPROVED' and str(policy['version'])==entry['policy_version']
         and digest(policy['policy'])==entry['target_policy_sha256'],'INDEPENDENT_PRECHILD_REGISTERED_POLICY_REQUIRED')
    return row,job


def _binding(conn,run,task,job,bundle_row,attestation_id,stage_id):
    root=get_root(conn,task['parameters']['research_root_id'])
    effective=guard_task(conn,root,run,task)
    from .independent_input_amendment import child as root_child
    need(task['kind']=='d2' and task['status']=='PAUSED' and task['attempt_count']==0
         and run['desired_state'] in {'PAUSED','RUNNING'}
         and not conn.execute('SELECT 1 FROM task_attempts WHERE task_id=%s',(task['id'],)).fetchone()
         and not root_child(conn,root_id=root['id'],task_id=task['id']),
         'INDEPENDENT_PRECHILD_UNCLAIMED_NO_CHILD_REQUIRED')
    _unsubmitted(conn,task,job.binding.spec)
    validate_cloud_binding(effective,run,task,job.binding)
    require_batch_order(conn,root,task,effective);_gpu_concurrency_guard(conn,root,task['id'])
    a,raw=_artifact(conn,run,attestation_id,'CLOUD_ENVIRONMENT_ATTESTATION')
    s,stage=_artifact(conn,run,stage_id,'CLOUD_REMOTE_STAGE_RECEIPT')
    telemetry,fingerprint=_observation(raw,job.binding.spec,job.registration)
    _stage(stage,job)
    return {'schema_version':'assign.independent_pre_child_observation.v1','scope':'CURRENT_OBSERVATION_FOR_PREFLIGHT_ONLY',
        'task_id':str(task['id']),'execution_id':str(task['execution_id']),'run_id':str(run['id']),
        'independent_execution':task_pins(effective),'source_revision':revision_pin(effective),
        'current_execution_source_sha256':execution_source(effective),'original_run_source_sha256':run['source_manifest_sha256'],
        'job_spec_sha256':digest(job.binding.spec),'registration_sha256':registration_digest(job.registration),
        'identity':execution_identity(job.binding.spec),
        'bundle':{'artifact_id':str(bundle_row['id']),'sha256':bundle_row['sha256']},
        'attestation':{'artifact_id':str(a['id']),'sha256':a['sha256']},
        'staging_receipt':{'artifact_id':str(s['id']),'sha256':s['sha256']},
        'telemetry':telemetry,'scientific_fingerprint_sha256':fingerprint,'host_boot_id':job.registration['host_boot_id'],
        'resource_authorization_created':False,'execution_authorized':False,'launch_ticket_created':False,
        'submit_authorized':False,'new_prediction_performed':False}


def _capability(row,body):
    return RegisteredLaunchObservation(str(row['id']),digest(body),body['job_spec_sha256'],body['registration_sha256'],
        body['attestation']['sha256'],body['scientific_fingerprint_sha256'],body['host_boot_id'],
        canonical_json(body['telemetry']),body['telemetry']['observed_at'])


def prepare_observation(conn,task_id,*,bundle_artifact_id,attestation_artifact_id,staging_receipt_artifact_id):
    saved, _, _ = _prepare_current(conn, task_id, bundle_artifact_id, attestation_artifact_id, staging_receipt_artifact_id)
    return saved


def _prepare_current(conn, task_id, bundle_artifact_id, attestation_artifact_id, staging_receipt_artifact_id):
    from .queue import lock_run
    task=conn.execute('SELECT * FROM tasks WHERE id=%s',(task_id,)).fetchone()
    need(task and task['parameters'].get('independent_execution_id'),'INDEPENDENT_PRECHILD_EXACT_TASK_REQUIRED')
    run=lock_run(conn,task['run_id'])
    task=conn.execute('SELECT * FROM tasks WHERE id=%s FOR UPDATE',(task_id,)).fetchone()
    get_root(conn,task['parameters']['research_root_id'],lock=True)
    bundle,job=_job(conn,run,task,bundle_artifact_id)
    body=_binding(conn,run,task,job,bundle,attestation_artifact_id,staging_receipt_artifact_id)
    identifier=uuid5(NAMESPACE_URL,'assign:independent-prechild:'+digest(body))
    path=PLATFORM_ROOT/'independent_prechild'/str(task['id'])/(digest(body)+'.json')
    put_json(path,body)
    row=register(conn,run['id'],task['execution_id'],path,KIND,artifact_id=identifier)
    saved = {'artifact_id':str(row['id']),'sha256':row['sha256'],'binding_sha256':digest(body),
        'status':'OBSERVATION_REGISTERED_NOT_EXECUTION_APPROVAL','execution_authorized':False,'launch_ticket_created':False}
    return saved, job, _capability(row, body)


def load_observation(conn,run,task,binding,registration):
    """Latest registered bytes only; no stale fallback and no submit callback."""
    rows=conn.execute('''SELECT * FROM artifacts WHERE run_id=%s AND execution_id=%s AND kind=%s
        ORDER BY created_at DESC,id DESC LIMIT 1''',(run['id'],task['execution_id'],KIND)).fetchall()
    if not rows:return None
    row=rows[0];body=json.loads(verified_bytes(row))
    locked = _locked_observation.get()
    if locked is not None and locked[0] is conn and locked[1] == str(task['id']):
        checked = locked[2]
        need(str(row['id']) == checked.ticket_id and digest(body) == checked.binding_sha256
             and body['task_id'] == str(task['id']) and body['execution_id'] == str(task['execution_id']),
             'INDEPENDENT_PRECHILD_OBSERVATION_DRIFT')
        checked.telemetry(binding.spec, registration)
        return checked
    bundle,job=_job(conn,run,task,body['bundle']['artifact_id'])
    need(digest(binding.spec)==digest(job.binding.spec) and registration_digest(registration)==registration_digest(job.registration),
         'INDEPENDENT_PRECHILD_CAPTURED_JOB_DRIFT')
    actual=_binding(conn,run,task,job,bundle,body['attestation']['artifact_id'],body['staging_receipt']['artifact_id'])
    need(actual==body and str(row['execution_id'])==body['execution_id'],'INDEPENDENT_PRECHILD_OBSERVATION_DRIFT')
    value=_capability(row,body)
    value.telemetry(binding.spec,registration)
    return value
