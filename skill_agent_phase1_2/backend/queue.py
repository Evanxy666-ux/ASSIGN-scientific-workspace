"""PostgreSQL DAG queue with fenced leases and explicit scientific retries."""
from .db import new_id, json_value, event
from fastapi import HTTPException
from .runtime_recovery import gate_status
from .independent_msa_validation import scoped_validation

SUCCESS = {'COMPLETED'}
FAILED = {'NEEDS_REVIEW', 'FAILED', 'HOLD', 'BLOCKED', 'CANCELLED'}
TERMINAL = SUCCESS | FAILED


def external_states(conn, task_id):
    """The platform row is an association; cloud attempt states stay authoritative.

    A durable association preceding ledger intent is deliberately UNKNOWN. A
    crash in that gap cannot turn a possibly submitted job into a local retry.
    """
    rows = conn.execute('''SELECT e.provider,e.status,a.state AS cloud_state FROM external_jobs e
        LEFT JOIN assign_cloud_attempts a ON e.provider='CLOUD_BOLTZ' AND a.job_id=e.remote_id
        WHERE e.task_id=%s''', (task_id,)).fetchall()
    return [row['cloud_state'] or 'EXTERNAL_JOB_UNKNOWN' if row['provider'] == 'CLOUD_BOLTZ' else row['status'] for row in rows]


def unresolved_external(conn, task_id):
    return any(state not in {'COMPLETED', 'FAILED', 'CANCELLED'} for state in external_states(conn, task_id))


def bind_cloud_intent(conn, task, spec):
    """Commit this fenced relation before calling the adapter's submit method."""
    from ..scientific.cloud_identity import execution_identity, execution_key
    from ..scientific.contracts import digest
    fenced(conn, task)
    from .historical_evidence_import import require_not_reused
    if task.get('parameters', {}).get('research_root_id'):
        from .research_execution import get_root
        root=get_root(conn, task['parameters']['research_root_id'], lock=True)
        from .independent_input_amendment import require_budget
        require_budget(conn,root,spec)
    require_not_reused(conn, task=task)
    key = execution_key(spec)
    remote_id = execution_identity(spec)['job_id']
    old = conn.execute("SELECT * FROM external_jobs WHERE provider='CLOUD_BOLTZ' AND request_hash=%s", (key,)).fetchone()
    if old:
        if old['task_id'] != task['id'] or old['remote_id'] != remote_id:
            raise ValueError('CLOUD_JOB_ALREADY_BOUND_TO_ANOTHER_TASK')
        return old
    if conn.execute('SELECT id FROM external_jobs WHERE task_id=%s', (task['id'],)).fetchone():
        raise ValueError('TASK_CANNOT_SWITCH_CLOUD_JOB')
    row = conn.execute("""INSERT INTO external_jobs(id,task_id,provider,request_hash,status,remote_id)
        VALUES(%s,%s,'CLOUD_BOLTZ',%s,'AUTHORITATIVE_LEDGER_REFERENCE',%s) RETURNING *""",
        (new_id(), task['id'], key, remote_id)).fetchone()
    conn.execute("UPDATE tasks SET lease_mode='RECONCILE' WHERE id=%s", (task['id'],))
    event(conn, task['run_id'], 'CLOUD_INTENT_ASSOCIATION', {'node_key': task['node_key'], 'job_id': remote_id, 'spec_sha256': digest(spec)})
    return row


class LostLease(RuntimeError):
    pass


def register_worker(db, capabilities=None):
    worker_id = new_id()
    if capabilities is None:
        capabilities = ['REPLAY_A', 'LOCAL_PROFILE', 'LITERATURE_SEARCH', 'CONTACT_RECHECK', 'SCIENCE_EVALUATION_V1', 'HANDOFF_LOCAL_PREFLIGHT', 'HISTORICAL_EVIDENCE_REVALIDATION']
    with db.transaction() as conn:
        conn.execute('INSERT INTO workers(id,kind,status,capabilities) VALUES(%s,%s,%s,%s)',
                     (worker_id, 'LOCAL_CPU', 'IDLE', json_value(capabilities)))
    return worker_id


def lock_run(conn, run_id):
    # All multi-row mutations acquire run then task locks, in that order.
    return conn.execute('SELECT * FROM runs WHERE id=%s FOR UPDATE', (run_id,)).fetchone()


def aggregate(conn, run_id):
    """Called under the run lock in the same transaction as each node change."""
    run = lock_run(conn, run_id)
    while True:
        changed = conn.execute('''UPDATE tasks t SET status='BLOCKED',error_code='DEPENDENCY_NOT_SUCCESSFUL'
            WHERE t.run_id=%s AND t.status='QUEUED' AND EXISTS (
              SELECT 1 FROM task_dependencies d JOIN tasks p ON p.run_id=d.run_id AND p.node_key=d.depends_on
              WHERE d.run_id=t.run_id AND d.node_key=t.node_key AND p.status=ANY(%s)) RETURNING t.id''',
            (run_id, list(FAILED))).fetchall()
        if not changed:
            break
    tasks = conn.execute('SELECT * FROM tasks WHERE run_id=%s ORDER BY created_at,node_key', (run_id,)).fetchall()
    states = {task['status'] for task in tasks}
    runnable = conn.execute('''SELECT t.id FROM tasks t WHERE t.run_id=%s AND t.status='QUEUED'
        AND NOT EXISTS (SELECT 1 FROM task_dependencies d JOIN tasks p ON p.run_id=d.run_id AND p.node_key=d.depends_on
          WHERE d.run_id=t.run_id AND d.node_key=t.node_key AND p.status<>'COMPLETED') LIMIT 1''', (run_id,)).fetchone()
    if run['desired_state'] in {'PAUSED', 'CANCELLED'}:
        pending = any(task['status']=='RUNNING' and not (
            run['desired_state']=='PAUSED' and task['kind']=='d2' and task['lease_mode']=='RECONCILE'
            and external_states(conn,task['id'])) for task in tasks) or (
            run['desired_state']=='CANCELLED' and any(unresolved_external(conn, task['id']) for task in tasks))
        status = run['desired_state'] + ('_REQUESTED' if pending else '')
    elif states and states <= SUCCESS:
        status = 'COMPLETED'
    elif 'RUNNING' in states:
        status = 'RUNNING'
    elif runnable:
        status = 'QUEUED'
    elif 'WAITING_EXTERNAL' in states:
        status = 'WAITING_EXTERNAL'
    elif 'NEEDS_REVIEW' in states or 'FAILED' in states:
        status = 'NEEDS_REVIEW'
    elif 'HOLD' in states:
        status = 'HOLD'
    elif 'BLOCKED' in states:
        status = 'BLOCKED'
    elif 'CANCELLED' in states:
        status = 'NEEDS_REVIEW'
    else:
        status = 'QUEUED' if 'QUEUED' in states else 'PAUSED' if 'PAUSED' in states else 'NEEDS_REVIEW'
    error = next((task['error_code'] for task in tasks if task['error_code'] and task['status'] in FAILED), None)
    conn.execute('UPDATE runs SET status=%s,error_code=%s,updated_at=now() WHERE id=%s', (status, error, run_id))
    return status


def reap_expired(db):
    if not gate_status()['allowed']:
        return 0
    count = 0
    with db.transaction() as conn:
        from .app_drain import try_shared
        if not try_shared(conn) or not gate_status()['allowed']:
            return 0
        run_ids = conn.execute("SELECT DISTINCT run_id FROM tasks WHERE status='RUNNING' AND lease_until<now()").fetchall()
        for item in run_ids:
            if not gate_status()['allowed']:
                break
            run = conn.execute('SELECT * FROM runs WHERE id=%s FOR UPDATE SKIP LOCKED', (item['run_id'],)).fetchone()
            if not run:
                continue
            expired = conn.execute("SELECT * FROM tasks WHERE run_id=%s AND status='RUNNING' AND lease_until<now() FOR UPDATE", (run['id'],)).fetchall()
            for task in expired:
                reconciliation = task['lease_mode'] == 'RECONCILE' or bool(external_states(conn, task['id']))
                if not reconciliation and task['parameters'].get('schema')=='ProspectiveBatchTerminalLease.v1':
                    reconciliation=bool(conn.execute("""SELECT 1 FROM artifacts WHERE run_id=%s
                        AND execution_id=%s AND kind='CLOUD_TERMINAL_LEASE_INTENT'
                        AND relative_path=%s""",(task['run_id'],task['execution_id'],
                        'prospective_stage/'+str(task['id'])+'/terminal_lease/lease_intent.json')).fetchone())
                if not reconciliation and task['parameters'].get('schema') in {
                        'ProspectiveBatchBind.v1','ProspectiveBatchTransfer.v1','ProspectiveApprovedActivation.v1'}:
                    # Only signed batch preparation can recover the original attempt.
                    # Transfer reconciles its receipt and remote boundary before continuing;
                    # activation accepts only the original or its exact new pointer.
                    target=task['parameters']['target_task_id']
                    reconciliation=bool(conn.execute("""SELECT 1 FROM tasks d WHERE d.id=%s
                        AND d.run_id=%s AND d.kind='d2' AND d.status='QUEUED' AND d.attempt_count=0
                        AND EXISTS (SELECT FROM tasks b WHERE b.run_id=d.run_id
                          AND b.parameters->>'schema'='ProspectiveBatchBind.v1'
                          AND b.parameters->>'target_task_id'=d.id::text)
                        AND NOT EXISTS(SELECT FROM external_jobs e WHERE e.task_id=d.id)""",
                        (target,task['run_id'])).fetchone())
                status = 'WAITING_EXTERNAL' if reconciliation else 'NEEDS_REVIEW'
                code = 'RECONCILIATION_LEASE_EXPIRED' if reconciliation else 'LEASE_EXPIRED_NO_AUTORETRY'
                conn.execute('''UPDATE tasks SET status=%s,fence=fence+1,worker_id=NULL,lease_until=NULL,
                    error_code=%s,next_check_at=CASE WHEN %s THEN now() ELSE NULL END,
                    lease_mode=CASE WHEN %s THEN 'RECONCILE' ELSE lease_mode END WHERE id=%s''',
                    (status, code, reconciliation, reconciliation, task['id']))
                conn.execute('''UPDATE task_attempts SET status=%s,ended_at=CASE WHEN %s THEN NULL ELSE now() END,error_code=%s
                    WHERE task_id=%s AND ordinal=%s''',
                    (status if reconciliation else 'LEASE_LOST', reconciliation, code, task['id'], task['attempt_count']))
                event(conn, task['run_id'], 'LEASE_EXPIRED', {'node_key': task['node_key'], 'auto_retry': False,
                      'reconciliation_only': reconciliation, 'old_outputs_preserved': True})
                count += 1
            aggregate(conn, run['id'])
    return count


@scoped_validation
def claim(db, worker_id):
    if not gate_status()['allowed']:
        return None
    with db.transaction() as conn:
        from .app_drain import try_shared
        if not try_shared(conn) or not gate_status()['allowed']:
            return None
        # Serialize claims for this worker without locking its heartbeat row
        # during potentially slow source/input/preflight verification.
        if not conn.execute("SELECT pg_try_advisory_xact_lock(hashtextextended("
                "'ASSIGN_WORKER_CLAIM_V1:' || current_schema() || ':' || %s,0)) AS allowed",
                (str(worker_id),)).fetchone()['allowed']:
            return None
        worker = conn.execute('SELECT * FROM workers WHERE id=%s', (worker_id,)).fetchone()
        if not worker:
            raise ValueError('WORKER_NOT_REGISTERED')
        ready = '''(r.desired_state='RUNNING' OR (r.desired_state='CANCELLED' AND t.status='WAITING_EXTERNAL')
            OR (r.desired_state='PAUSED' AND t.status='WAITING_EXTERNAL' AND t.kind='d2'
              AND EXISTS (
                SELECT FROM external_jobs x WHERE x.task_id=t.id AND x.provider='CLOUD_BOLTZ'))) AND
            (CASE WHEN t.required_capability='__legacy__' THEN t.kind ELSE t.required_capability END)=ANY(%s) AND
            ((t.status='QUEUED' AND NOT EXISTS (
              SELECT 1 FROM task_dependencies d JOIN tasks p ON p.run_id=d.run_id AND p.node_key=d.depends_on
              WHERE d.run_id=t.run_id AND d.node_key=t.node_key AND p.status<>'COMPLETED'))
             OR (t.status='WAITING_EXTERNAL' AND t.next_check_at<=now()))'''
        deferred=[]
        while True:
            if not gate_status()['allowed']:
                return None
            task = conn.execute('SELECT t.* FROM tasks t JOIN runs r ON r.id=t.run_id WHERE ' + ready +
                ' AND NOT(t.id=ANY(%s)) ORDER BY t.created_at,t.node_key FOR UPDATE OF r SKIP LOCKED LIMIT 1',
                (worker['capabilities'],deferred)).fetchone()
            if not task:
                _idle_worker(conn,worker_id)
                return None
            # Fresh statement after run lock; deferred configuration has no
            # attempt, lease, execution UUID, artifact, or scientific outcome.
            task = conn.execute('SELECT t.* FROM tasks t JOIN runs r ON r.id=t.run_id WHERE r.id=%s AND ' + ready +
                ' AND NOT(t.id=ANY(%s)) ORDER BY t.created_at,t.node_key FOR UPDATE OF t LIMIT 1',
                (task['run_id'],worker['capabilities'],deferred)).fetchone()
            if not task:
                _idle_worker(conn,worker_id)
                return None
            if _exact_batch_claim_ready(conn,task):
                break
            deferred.append(task['id'])
        if not gate_status()['allowed']:
            return None
        capability=task['kind'] if task['required_capability']=='__legacy__' else task['required_capability']
        worker = conn.execute("UPDATE workers SET heartbeat_at=statement_timestamp(),status='BUSY' "
            "WHERE id=%s AND status<>'STOPPED' AND capabilities ? %s RETURNING *",
            (worker_id,capability)).fetchone()
        if not worker:
            return None
        reconciliation = task['status'] == 'WAITING_EXTERNAL' or bool(external_states(conn, task['id']))
        from .independent_no_submit_recovery import pending as pending_no_submit_recovery
        recovery_claim = pending_no_submit_recovery(conn,task)
        from .cloud_nodes import plip_reanalysis_pending, plip_preprocess_recovery_pending
        local_reanalysis = plip_reanalysis_pending(conn, task) or plip_preprocess_recovery_pending(conn, task)
        execution_id = task['execution_id']
        previous_execution = conn.execute('SELECT execution_id FROM task_attempts WHERE task_id=%s ORDER BY ordinal DESC LIMIT 1',
                                           (task['id'],)).fetchone()
        if not reconciliation and not recovery_claim and not local_reanalysis and task['node_key'] != '__legacy__' and previous_execution and previous_execution['execution_id'] == execution_id:
            execution_id = new_id()
        row = conn.execute('''UPDATE tasks SET status='RUNNING',worker_id=%s,fence=fence+1,
            attempt_count=attempt_count+%s,heartbeat_at=statement_timestamp(),lease_until=statement_timestamp()+(%s*interval '1 second'),
            execution_id=%s,lease_mode=%s,next_check_at=NULL,error_code=NULL
            WHERE id=%s RETURNING *''',
            (worker_id, 0 if reconciliation else 1, db.settings.lease_seconds, execution_id,
             'RECONCILE' if reconciliation else 'EXECUTE', task['id'])).fetchone()
        if reconciliation:
            attempt = conn.execute('''UPDATE task_attempts SET status='RUNNING',fence=%s,worker_id=%s,
                reconciliation_count=reconciliation_count+1,ended_at=NULL
                WHERE task_id=%s AND ordinal=%s RETURNING id''',
                (row['fence'], worker_id, row['id'], row['attempt_count'])).fetchone()
            if not attempt:
                raise ValueError('EXTERNAL_RECONCILIATION_ATTEMPT_MISSING')
            attempt_id = str(attempt['id'])
        else:
            attempt_id = new_id()
            conn.execute('''INSERT INTO task_attempts(id,task_id,ordinal,fence,execution_id,worker_id,status)
                VALUES(%s,%s,%s,%s,%s,%s,'RUNNING')''',
                (attempt_id, row['id'], row['attempt_count'], row['fence'], row['execution_id'], worker_id))
        conn.execute("""UPDATE runs SET status=CASE WHEN desired_state='CANCELLED' THEN 'CANCELLED_REQUESTED'
            WHEN desired_state='PAUSED' THEN status ELSE 'RUNNING' END,current_node=%s,updated_at=now()
            WHERE id=%s""", (row['node_key'], row['run_id']))
        event(conn, row['run_id'], 'RECONCILIATION_STARTED' if reconciliation else 'ATTEMPT_STARTED',
              {'attempt_id': attempt_id, 'node_key': row['node_key'], 'fence': row['fence'], 'actor': 'SERVICE_DETERMINISTIC'})
        return row


def _idle_worker(conn,worker_id):
    # Only after the slow guards have finished; never hold the health row
    # while validating a deferred task or waiting for its lease row.
    conn.execute("UPDATE workers SET status='IDLE' WHERE id=%s AND status<>'STOPPED' "
        "AND NOT EXISTS(SELECT 1 FROM tasks WHERE worker_id=%s AND status='RUNNING')",
        (worker_id,worker_id))


def _exact_batch_claim_ready(conn,task):
    from .prospective_batch_worker import can_start
    if not can_start(conn,task):
        return False
    from .historical_evidence_import import reused_task
    if reused_task(conn, task):
        return False
    # Only newly versioned cloud nodes opt in. Legacy recipes and reconciliation
    # retain their prior behavior, including management of uncertain attempts.
    version=task['parameters'].get('cloud_contract_version')
    if version is None or task['status']!='QUEUED' or task['kind'] not in {'d2','construct_preflight','reused_seed_gate'}:
        return True
    if external_states(conn,task['id']):
        return True
    if task['kind']=='d2' and task['parameters'].get('prospective_scope_sha256'):
        permit=conn.execute("""SELECT a.status,a.decision FROM approvals a
            JOIN runs r ON r.id=a.run_id AND r.parameters->>'scope_approval_id'=a.id::text
            WHERE a.kind='PROSPECTIVE_EXECUTION_SCOPE' AND a.run_id=%s AND a.id::text=%s""",
            (task['run_id'],task['parameters'].get('scope_approval_id'))).fetchone()
        if not (permit and permit['status']=='APPROVED' and (permit['decision'] or {}).get('scope_sha256')
                ==task['parameters']['prospective_scope_sha256']):
            return False
    if version!='assign.cloud_exact_batch.v2':
        return False
    if (task['kind'] in {'construct_preflight','reused_seed_gate'} and task['parameters'].get('prospective_scope_sha256')
            and not task['parameters'].get('research_root_id') and task.get('attempt_count',0)==0):
        return True  # These CPU gates verify registered artifacts without a physical activation.
    if task.get('attempt_count',0)!=0:
        from .independent_no_submit_recovery import pending
        try:
            if not pending(conn,task):return False
        except (ValueError,KeyError,TypeError,OSError,HTTPException):
            return False
    if task['kind'] in {'construct_preflight','reused_seed_gate'} and task['parameters'].get('research_root_id'):
        from .research_compiler import compiled_local_node
        try:
            compiled_local_node(conn,task)
            return True
        except (ValueError,KeyError,TypeError,OSError,HTTPException):
            return False
    from .cloud_runtime import get_cloud_runtime,BatchCloudRuntime
    runtime=get_cloud_runtime()
    return isinstance(runtime,BatchCloudRuntime) and runtime.claim_ready(conn,task)


def heartbeat(db, task):
    with db.transaction() as conn:
        # Wait for a fenced task transaction without blocking process health.
        # Check expiry only after acquiring the row lock: waiting must never
        # renew a lease that has already expired in real time.
        conn.execute('SELECT id FROM tasks WHERE id=%s FOR UPDATE', (task['id'],)).fetchone()
        changed = conn.execute('''UPDATE tasks SET heartbeat_at=clock_timestamp(),lease_until=clock_timestamp()+(%s*interval '1 second')
            WHERE id=%s AND worker_id=%s AND fence=%s AND status='RUNNING' AND lease_until>clock_timestamp() RETURNING id''',
            (db.settings.lease_seconds, task['id'], task['worker_id'], task['fence'])).fetchone()
        if changed:
            conn.execute('UPDATE workers SET heartbeat_at=statement_timestamp() WHERE id=%s', (task['worker_id'],))
        return changed is not None


def fenced(conn, task):
    lock_run(conn, task['run_id'])
    conn.execute('SELECT id FROM tasks WHERE id=%s FOR UPDATE',(task['id'],)).fetchone()
    current = conn.execute('''SELECT * FROM tasks WHERE id=%s AND worker_id=%s AND fence=%s
        AND status='RUNNING' AND lease_until>clock_timestamp() FOR UPDATE''', (task['id'], task['worker_id'], task['fence'])).fetchone()
    if not current:
        raise LostLease('STALE_ATTEMPT_WRITE_DENIED')
    return current


def boundary(db, task, node):
    with db.transaction() as conn:
        fenced(conn, task)
        run = lock_run(conn, task['run_id'])
        if run['desired_state'] in {'PAUSED', 'CANCELLED'}:
            if run['desired_state']=='PAUSED' and task['kind']=='d2' and conn.execute(
                "SELECT 1 FROM external_jobs WHERE task_id=%s AND provider='CLOUD_BOLTZ'",(task['id'],)).fetchone():
                return True  # Only reconcile or collect this already registered Job.
            if run['desired_state'] == 'CANCELLED' and unresolved_external(conn, task['id']):
                # The fixed cloud handler must request/reconcile real stopping.
                # A local boundary cannot manufacture that confirmation.
                return True
            finish(conn, task, run['desired_state'])
            return False
        conn.execute('UPDATE runs SET current_node=%s,updated_at=now() WHERE id=%s', (node, task['run_id']))
        event(conn, task['run_id'], 'NODE_STARTED', {'node': node, 'node_key': task.get('node_key', '__legacy__')})
        return True


def finish(conn, task, status, error_code=None, result=None):
    current = fenced(conn, task)
    if status not in TERMINAL | {'PAUSED'}:
        raise ValueError('INVALID_NODE_FINISH_STATUS')
    states = external_states(conn, task['id'])
    if status == 'COMPLETED' and any(state != 'COMPLETED' for state in states):
        raise ValueError('EXTERNAL_OUTCOME_RECONCILIATION_REQUIRED_ALL_COMPLETED')
    if status == 'CANCELLED' and unresolved_external(conn, task['id']):
        raise ValueError('EXTERNAL_OUTCOME_RECONCILIATION_REQUIRED')
    resume_status = 'WAITING_EXTERNAL' if current['lease_mode'] == 'RECONCILE' or states else 'QUEUED'
    conn.execute('''UPDATE tasks SET status=%s,lease_until=NULL,worker_id=NULL,error_code=%s,
        resume_status=%s,result=%s WHERE id=%s''',
        (status, error_code, resume_status if status == 'PAUSED' else None, json_value(result or {}), task['id']))
    conn.execute('UPDATE task_attempts SET status=%s,ended_at=now(),error_code=%s WHERE task_id=%s AND ordinal=%s',
                 (status, error_code, task['id'], current['attempt_count']))
    run_status = aggregate(conn, task['run_id'])
    event(conn, task['run_id'], status, {'node_key': current['node_key'], 'run_status': run_status,
          'error_code': error_code, 'auto_retry': False})


def wait_external(conn, task, *, delay_seconds=30, result=None):
    """Release local resources; later claims only reconcile the same attempt."""
    if not 0 <= delay_seconds <= 86400:
        raise ValueError('INVALID_RECONCILIATION_DELAY')
    current = fenced(conn, task)
    conn.execute('''UPDATE tasks SET status='WAITING_EXTERNAL',worker_id=NULL,lease_until=NULL,
        lease_mode='RECONCILE',next_check_at=now()+(%s*interval '1 second'),result=%s WHERE id=%s''',
        (delay_seconds, json_value(result or current['result']), task['id']))
    conn.execute("UPDATE task_attempts SET status='WAITING_EXTERNAL',ended_at=NULL WHERE task_id=%s AND ordinal=%s",
                 (task['id'], current['attempt_count']))
    aggregate(conn, task['run_id'])
    event(conn, task['run_id'], 'WAITING_EXTERNAL', {'node_key': current['node_key'], 'next_check_seconds': delay_seconds,
          'new_scientific_attempt': False})


def control_run(conn, run_id, action):
    run = lock_run(conn, run_id)
    if run and run['desired_state'] == 'CANCELLED':
        if action != 'cancel':
            raise ValueError('CANCELLATION_CANNOT_BE_REVOKED_BY_PAUSE_OR_RESUME')
        aggregate(conn, run_id)
        return
    if not run or run['status'] in {'COMPLETED', 'CANCELLED'}:
        raise ValueError('TERMINAL_RUN_CANNOT_TRANSITION')
    if action == 'resume':
        if run['status'] != 'PAUSED':
            raise ValueError('ONLY_CLEAN_BOUNDARY_PAUSE_CAN_RESUME')
        from .historical_evidence_import import reused_task
        paused = conn.execute("""SELECT * FROM tasks WHERE run_id=%s AND status='PAUSED'
            AND resume_status IN ('QUEUED','WAITING_EXTERNAL') ORDER BY id FOR UPDATE""",(run_id,)).fetchall()
        resume_ids = [t['id'] for t in paused if not reused_task(conn, t)]
        conn.execute('''UPDATE tasks SET status=resume_status,resume_status=NULL,
            next_check_at=CASE WHEN resume_status='WAITING_EXTERNAL' THEN now() ELSE next_check_at END
            WHERE id=ANY(%s::uuid[]) AND status='PAUSED' ''', (resume_ids,))
        desired = 'RUNNING'
    elif action in {'pause', 'cancel'}:
        if action == 'pause' and run['status'] == 'NEEDS_REVIEW':
            raise ValueError('FAILED_ATTEMPT_REQUIRES_EXPLICIT_RETRY')
        desired = 'PAUSED' if action == 'pause' else 'CANCELLED'
        if action == 'pause':
            conn.execute('''UPDATE tasks t SET resume_status=status,status='PAUSED'
                WHERE run_id=%s AND status IN ('QUEUED','WAITING_EXTERNAL')
                AND NOT (t.status='WAITING_EXTERNAL' AND t.kind='d2'
                  AND EXISTS(SELECT FROM external_jobs e WHERE e.task_id=t.id AND e.provider='CLOUD_BOLTZ'))''',(run_id,))
        else:
            for task in conn.execute('SELECT * FROM tasks WHERE run_id=%s FOR UPDATE', (run_id,)).fetchall():
                from .historical_evidence_import import reused_task
                if reused_task(conn, task):
                    continue
                if unresolved_external(conn, task['id']):
                    if task['status'] != 'RUNNING':
                        conn.execute("UPDATE tasks SET status='WAITING_EXTERNAL',lease_mode='RECONCILE',resume_status=NULL,next_check_at=now() WHERE id=%s", (task['id'],))
                elif task['status'] in {'QUEUED','WAITING_EXTERNAL','PAUSED'}:
                    conn.execute("UPDATE tasks SET status='CANCELLED',resume_status=NULL WHERE id=%s", (task['id'],))
    else:
        raise ValueError('UNKNOWN_RUN_CONTROL')
    conn.execute('UPDATE runs SET desired_state=%s WHERE id=%s', (desired, run_id))
    aggregate(conn, run_id)


def unblock_retry_dependents(conn, run_id):
    conn.execute("UPDATE tasks SET status='QUEUED',error_code=NULL WHERE run_id=%s AND status='BLOCKED' AND error_code='DEPENDENCY_NOT_SUCCESSFUL' AND NOT historical_reused_node(run_id,node_key)", (run_id,))
    aggregate(conn, run_id)


def external_submission_allowed(conn, task_id):
    from .historical_evidence_import import reused_task
    task = conn.execute('SELECT * FROM tasks WHERE id=%s', (task_id,)).fetchone()
    return bool(task and not reused_task(conn, task) and not unresolved_external(conn, task_id))
