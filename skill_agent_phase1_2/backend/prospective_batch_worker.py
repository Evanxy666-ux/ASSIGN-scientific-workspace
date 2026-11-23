"""Materialize a signed prospective batch as dependent tasks in the original queue."""
import os
from uuid import UUID, uuid5

from . import queue
from .candidate_selection import require
from .db import event, json_value

BIND = 'ProspectiveBatchBind.v1'
TRANSFER = 'ProspectiveBatchTransfer.v1'
CLEANUP = 'ProspectiveBatchTerminalLease.v1'


def _edge(conn, run_id, node, dependency):
    conn.execute('''INSERT INTO task_dependencies(run_id,node_key,depends_on)
        VALUES(%s,%s,%s) ON CONFLICT DO NOTHING''', (run_id,node,dependency))


def _node(conn, target, schema, prefix, context):
    identifier=uuid5(target['id'],schema)
    key=prefix+'.'+str(target['id'])
    params={**context,'schema':schema,'target_task_id':str(target['id'])}
    conn.execute('''INSERT INTO tasks(id,run_id,kind,status,execution_id,node_key,parameters,required_capability)
        VALUES(%s,%s,'cloud_prepare','QUEUED',%s,%s,%s,'cloud_prepare') ON CONFLICT(id) DO NOTHING''',
        (identifier,target['run_id'],uuid5(identifier,'execution'),key,json_value(params)))
    row=conn.execute('SELECT * FROM tasks WHERE id=%s',(identifier,)).fetchone()
    require(row['parameters']==params and row['kind']=='cloud_prepare' and row['node_key']==key
            and row['run_id']==target['run_id'],'BATCH_PREPARATION_IDENTITY_DRIFT')
    return row


def schedule_batch(conn,rid,pid,run_id,approval_id):
    """Bind signed slots within the transaction that records the user launch."""
    from .prospective_batch import approved_batch
    queue.lock_run(conn,run_id)
    batch=approved_batch(conn,rid,pid,run_id,approval_id)
    slots=batch['scope']['slots']
    ids={slot['task_id'] for slot in slots}
    tasks=conn.execute("""SELECT * FROM tasks WHERE run_id=%s AND kind='d2'
        ORDER BY node_key""",(run_id,)).fetchall()
    require(len(ids)==len(slots)==len(tasks) and ids=={str(t['id']) for t in tasks},
            'BATCH_DECISION_MUST_COVER_EXACT_UNREUSED_SLOTS')
    context={'research_id':str(rid),'policy_id':pid,'batch_approval_id':str(approval_id)}
    previous_cleanup={}
    for t in tasks:
        parent_dependencies=conn.execute("""SELECT depends_on FROM task_dependencies WHERE
            run_id=%s AND node_key=%s AND depends_on NOT LIKE 'batch.%%' AND depends_on NOT LIKE 'activate.%%'""",
            (run_id,t['node_key'])).fetchall()
        preparation=_node(conn,t,BIND,'batch.bind',context)
        for dep in parent_dependencies:
            _edge(conn,run_id,preparation['node_key'],dep['depends_on'])
        branch=t['node_key'].split('.d2_seed_')[0]
        if branch in previous_cleanup:
            _edge(conn,run_id,preparation['node_key'],previous_cleanup[branch])
        _edge(conn,run_id,t['node_key'],preparation['node_key'])
        cleanup=_node(conn,t,CLEANUP,'batch.close',context)
        plip=t['node_key'].replace('.d2_seed_','.plip_seed_')
        require(plip!=t['node_key'],'BATCH_D2_NODE_NAME_INVALID')
        _edge(conn,run_id,cleanup['node_key'],plip)
        _edge(conn,run_id,'evidence_assembly',cleanup['node_key'])
        previous_cleanup[branch]=cleanup['node_key']
    return [str(uuid5(t['id'],BIND)) for t in tasks]


def can_start(conn,task):
    """Serialize only physical slot preparation. Other studies remain eligible for CPU work."""
    if task['kind']!='cloud_prepare' or task['parameters'].get('schema')!=BIND:
        return True
    if not conn.execute("SELECT pg_try_advisory_xact_lock(hashtext('assign.prospective.batch.slot')) AS ok").fetchone()['ok']:
        return False
    # A lease is owned through safe close, including UNKNOWN. A failed pre-submit
    # slot with no external identity can release this admission reservation.
    held=conn.execute("""SELECT 1 FROM tasks b JOIN tasks c ON c.run_id=b.run_id
        AND c.parameters->>'target_task_id'=b.parameters->>'target_task_id'
        AND c.parameters->>'schema'=%s
        WHERE b.parameters->>'schema'=%s AND b.id<>%s AND b.attempt_count>0
          AND (c.status NOT IN ('COMPLETED','FAILED','HOLD','BLOCKED','CANCELLED','NEEDS_REVIEW')
            OR (c.status<>'COMPLETED' AND EXISTS(SELECT 1 FROM external_jobs e
                WHERE e.task_id::text=b.parameters->>'target_task_id' AND e.provider='CLOUD_BOLTZ')))
        LIMIT 1""",(CLEANUP,BIND,task['id'])).fetchone()
    if held:
        return False
    from .cloud_preparation import _production_busy
    return _production_busy(conn) is None


def execute_bind(db,task):
    from .cloud_nodes import _Heartbeat
    from .prospective_batch import bind_slot, approved_batch
    from .runtime_recovery import managed_runtime, gate_status
    require(db.settings.instance_mode=='research' and managed_runtime() and gate_status()['allowed']
            and os.environ.get('ASSIGN_PROCESS_ROLE')=='worker','MANAGED_RESEARCH_WORKER_REQUIRED_FOR_BATCH')
    if not queue.boundary(db,task,'prospective.batch_bind'):
        return
    p=task['parameters']
    with _Heartbeat(db,task) as beat:
        receipt,approval=bind_slot(db,task)
        beat.check()
        with db.transaction() as conn:
            queue.fenced(conn,task)
            require(str(approval)==p['batch_approval_id'],'BATCH_BIND_AUTHORIZATION_DRIFT')
            approved_batch(conn,UUID(p['research_id']),p['policy_id'],task['run_id'],approval)
            target=conn.execute("SELECT * FROM tasks WHERE id=%s AND run_id=%s AND kind='d2'",
                                (p['target_task_id'],task['run_id'])).fetchone()
            require(target and target['attempt_count']==0,'BATCH_TARGET_ALREADY_ATTEMPTED')
            context={key:p[key] for key in ('research_id','policy_id','batch_approval_id')}
            stage=_node(conn,target,TRANSFER,'batch.transfer',{**context,'activation_receipt_id':str(receipt)})
            _edge(conn,task['run_id'],target['node_key'],stage['node_key'])
            _edge(conn,task['run_id'],stage['node_key'],task['node_key'])
            result={'activation_receipt_id':str(receipt),'transfer_task_id':str(stage['id'])}
            queue.finish(conn,task,'COMPLETED',result=result)
            return result


def stage_finished(conn,task,doc,target,result):
    """Called after the transfer task finishes, within its commit, before any D2 claim."""
    from .cloud_approvals import decide_cloud_approval
    from .prospective_batch import approved_batch
    from .prospective_worker_activation import ApprovedActivation,enqueue
    p=task['parameters']
    rid=UUID(p['research_id'])
    batch=approved_batch(conn,rid,p['policy_id'],task['run_id'],UUID(p['batch_approval_id']))
    slots=[s for s in batch['scope']['slots'] if s['task_id']==str(target['id'])]
    require(len(slots)==1 and slots[0]['job_id']==doc['job_id']
            and str(target['id'])==doc['target_task_id']==p['target_task_id']
            and doc['activation_receipt_id']==p['activation_receipt_id'],
            'BATCH_TRANSFER_OR_SLOT_CHANGED_BEFORE_ACTIVATION')
    grant=decide_cloud_approval(conn,UUID(str(result['approval_id'])),decision='APPROVE',
            reason='Exact job derived from signed research batch '+str(batch['id']))
    require(grant['scope']['job_id']==doc['job_id'] and grant['scope']['task_id']==str(target['id']),
            'DERIVED_EXACT_APPROVAL_BINDING_DRIFT')
    body=ApprovedActivation(activation_receipt_id=p['activation_receipt_id'],exact_approval_id=grant['id'],
        **{k:result[k] for k in ('stage_receipt_id','cpu_receipt_id','observation_id')})
    activate=enqueue(conn,rid,p['policy_id'],task['run_id'],target['id'],body)
    child=conn.execute('SELECT node_key FROM tasks WHERE id=%s',(activate['preparation_task_id'],)).fetchone()
    _edge(conn,task['run_id'],target['node_key'],child['node_key'])
    _edge(conn,task['run_id'],child['node_key'],task['node_key'])
    event(conn,task['run_id'],'SIGNED_BATCH_EXACT_SLOT_ACTIVATION_QUEUED',
        {'target_task_id':str(target['id']),'exact_approval_id':str(grant['id']),'batch_approval_id':str(batch['id'])})
