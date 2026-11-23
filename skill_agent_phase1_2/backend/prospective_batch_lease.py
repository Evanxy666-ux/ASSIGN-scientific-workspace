"""Release an approved slot's own terminal lease after registered D2, QC and PLIP."""
import json
import os
from uuid import UUID

from . import queue
from .artifacts import register, verified_bytes
from .candidate_selection import require
from .cloud_terminal_lease import run_protocol
from .config import PLATFORM_ROOT
from ..run_paths import guarded
from ..scientific.cloud_identity import execution_identity, execution_key
from ..scientific.contracts import digest
from ..scientific.remote_boltz_wrapper import collection_source_name
from ..scientific.research_package import put_json


def _authority(conn,task,*,fenced=True):
    from .prospective_batch import approved_batch
    if fenced:
        queue.fenced(conn,task)
    p=task['parameters']
    approved=approved_batch(conn,UUID(p['research_id']),p['policy_id'],task['run_id'],
                            UUID(p['batch_approval_id']),require_unexpired=False)
    slots=[s for s in approved['scope']['slots'] if s['task_id']==p['target_task_id']]
    require(approved['scope']['terminal_lease_maintenance']=='ARCHIVE_OWN_COMPLETED_SLOT_AFTER_QC_PLIP'
            and len(slots)==1,'SIGNED_BATCH_OWN_TERMINAL_LEASE_REQUIRED')
    return approved,slots[0]


def material(conn,task):
    from .comparison_registry import artifact_store
    from ..scientific.reference_evaluation import _load_seed
    from .cloud_preparation import _production_busy
    approved,slot=_authority(conn,task,fenced=False)
    require(_production_busy(conn) is None,'ACTIVE_OR_UNKNOWN_JOB_RETAINS_ITS_LEASE')
    graph=conn.execute("""SELECT d.id,d.parameters,d.result AS d2_result,q.result AS qc_result,
        p.result AS plip_result,s.id AS snapshot_id FROM tasks d
        JOIN task_dependencies dq ON dq.run_id=d.run_id AND dq.depends_on=d.node_key
        JOIN tasks q ON q.run_id=d.run_id AND q.node_key=dq.node_key AND q.kind='qc' AND q.status='COMPLETED'
        JOIN task_dependencies qp ON qp.run_id=q.run_id AND qp.depends_on=q.node_key
        JOIN tasks p ON p.run_id=q.run_id AND p.node_key=qp.node_key AND p.kind='plip' AND p.status='COMPLETED'
        JOIN artifacts s ON s.run_id=d.run_id AND s.execution_id=d.execution_id AND s.kind='CLOUD_SCIENTIFIC_PROVENANCE'
          AND right(s.relative_path,length('/CLOUD_SNAPSHOT.json'))='/CLOUD_SNAPSHOT.json'
        WHERE d.kind='d2' AND d.status='COMPLETED' AND d.id=%s AND d.run_id=%s""",
        (slot['task_id'],task['run_id'])).fetchall()
    require(len(graph)==1,'COMPLETED_SLOT_D2_QC_PLIP_EVIDENCE_REQUIRED')
    chain=graph[0]
    snapshot_row=conn.execute('SELECT * FROM artifacts WHERE id=%s',(chain['snapshot_id'],)).fetchone()
    snapshot=json.loads(verified_bytes(snapshot_row))
    ledger=conn.execute("""SELECT j.spec,j.spec_sha256,a.receipt,e.request_hash FROM external_jobs e
        JOIN assign_cloud_jobs j ON j.job_id=e.remote_id JOIN assign_cloud_attempts a USING(job_id)
        WHERE e.task_id=%s AND e.provider='CLOUD_BOLTZ' AND j.job_id=%s AND j.mode='REGISTERED_PRODUCTION'
        AND a.attempt_id='attempt_0001' AND a.state='COMPLETED'""",(slot['task_id'],slot['job_id'])).fetchone()
    require(ledger and snapshot_row['sha256']==chain['d2_result']['snapshot_sha256']
            and snapshot['record']['spec']==ledger['spec'] and snapshot['record']['receipt']==ledger['receipt']
            and ledger['spec_sha256']==digest(ledger['spec'])
            and ledger['request_hash']==execution_key(ledger['spec'])==ledger['receipt']['submission_key']
            and ledger['receipt']['gpu_uuid']==ledger['spec']['execution_profile']['gpu_uuid']
            and ledger['spec']['seed']==slot['seed']==chain['parameters']['seed'],
            'TERMINAL_BATCH_SLOT_LEDGER_DRIFT')
    identity=execution_identity(ledger['spec'])
    require(identity['job_id']==slot['job_id'] and all(chain[k].get('binding')==identity
            for k in ('d2_result','qc_result','plip_result')),'TERMINAL_BATCH_RESULT_IDENTITY_DRIFT')
    entry={'seed':slot['seed'],'snapshot_artifact_id':str(snapshot_row['id']),
           'qc_artifact_id':chain['qc_result']['artifact_id'],'plip_artifact_id':chain['plip_result']['artifact_id']}
    _load_seed(entry,chain['parameters']['molecule_id'],chain['parameters']['target_accession'],
               artifact_store(conn,UUID(task['parameters']['research_id'])))
    manifest=ledger['receipt']['collection_manifest']
    pins={'schema_version':'ProspectiveTerminalLeaseBinding.v1','batch_approval_id':str(approved['id']),
          'scope_sha256':digest(approved['scope']),'target_task_id':slot['task_id'],'binding':identity,
          'spec_sha256':ledger['spec_sha256'],'independent_execution':ledger['spec'].get('independent_execution'),
          'snapshot_sha256':snapshot_row['sha256'],'collection_manifest':manifest,'input_files':snapshot['input_files'],
          'remote_collection_files':[{'name':collection_source_name(item,identity['job_id'],identity['attempt_id']),
             'sha256':item['sha256'],'size_bytes':item['size_bytes']} for item in manifest['files']]}
    return {'pins':pins,'expected':{k:v for k,v in ledger['receipt'].items() if k!='collection_manifest'}}


def execute_close(db,task,transport,*,allow_test_double=False):
    from .cloud_nodes import _Heartbeat
    from .cloud_preparation import FixedPreparationTransport
    from .runtime_recovery import gate_status,managed_runtime
    require((type(transport) is FixedPreparationTransport and managed_runtime() and gate_status()['allowed']
             and os.environ.get('ASSIGN_PROCESS_ROLE')=='worker' and db.settings.instance_mode=='research')
            or (allow_test_double and getattr(transport,'kind',None)=='TEST_DOUBLE'),
            'MANAGED_SIGNED_BATCH_LEASE_WORKER_REQUIRED')
    folder=guarded(PLATFORM_ROOT/'prospective_stage'/str(task['id'])/'terminal_lease')
    intent=folder/'lease_intent.json'
    with _Heartbeat(db,task) as beat:
        def boundary():
            beat.check()
            require(queue.boundary(db,task,'prospective.verify_own_terminal_lease'),'LEASE_CLOSE_STOPPED')
            with db.transaction() as conn:
                _authority(conn,task)
        def save(path,kind):
            with db.transaction() as conn:
                queue.fenced(conn,task)
                register(conn,task['run_id'],task['execution_id'],path,kind)
        def read_intent():
            with db.transaction() as conn:
                queue.fenced(conn,task)
                row=conn.execute("""SELECT * FROM artifacts WHERE run_id=%s AND execution_id=%s
                    AND relative_path=%s AND kind='CLOUD_TERMINAL_LEASE_INTENT'""",
                    (task['run_id'],task['execution_id'],intent.relative_to(PLATFORM_ROOT).as_posix())).fetchone()
                require(row,'REGISTERED_BATCH_LEASE_INTENT_REQUIRED')
                return json.loads(verified_bytes(row))
        boundary()
        with db.transaction() as conn:
            evidence=material(conn,task)
        if task['lease_mode']=='RECONCILE':
            # Lost Worker after the original mutation: only the registered, immutable
            # intent can drive a remote read. Never issue a replacement archive.
            require(intent.is_file() and read_intent()['material']==evidence,
                    'REGISTERED_BATCH_LEASE_INTENT_REQUIRED')
            # Bypass the mutating protocol entirely, even if a file goes missing
            # between this check and the read-only remote call.
            prior=read_intent()['prior']
            result=transport.terminal_lease('reconcile',{**evidence,'prior':prior})
            require(result.get('status')=='CONFIRMED_TERMINAL_LEASE_ARCHIVED'
                    and result.get('reconciled_read_only') is True
                    and result.get('binding_sha256')==digest(evidence['pins'])
                    and result.get('job_id')==evidence['expected']['job_id']
                    and all(result.get(k)==prior[k] for k in ('lease_sha256','job_file_hashes')),
                    'TERMINAL_LEASE_READONLY_RECOVERY_UNCONFIRMED')
        else:
            try:
                result=run_protocol(folder,evidence,transport,persist=save,boundary=boundary,read_intent=read_intent)
            except ValueError as error:
                if str(error)!='LEASE_ARCHIVE_OUTCOME_UNKNOWN_READ_ONLY_RECONCILIATION_REQUIRED':
                    raise
                require(read_intent()['material']==evidence,'REGISTERED_BATCH_LEASE_INTENT_REQUIRED')
                with db.transaction() as conn:
                    queue.wait_external(conn,task,result={'status':'TERMINAL_LEASE_READ_ONLY_RECONCILIATION'})
                return
        # A separate read-only verification is required before the next slot is claimable.
        final=transport.terminal_lease('reconcile',{**evidence,'prior':read_intent()['prior']})
        require(final.get('reconciled_read_only') is True and final.get('status')==result['status']
                and all(final.get(k)==result[k] for k in ('job_id','binding_sha256','lease_sha256','job_file_hashes')),
                'TERMINAL_LEASE_POST_ARCHIVE_READBACK_REQUIRED')
        readback=folder/('verified_readback_'+digest(final)[:16]+'.json')
        put_json(readback,final)
        save(readback,'CLOUD_TERMINAL_LEASE_READBACK')
        with db.transaction() as conn:
            _authority(conn,task)
            queue.finish(conn,task,'COMPLETED',result={k:final[k] for k in
                ('job_id','status','binding_sha256','lease_sha256','protected_files_verified')})
