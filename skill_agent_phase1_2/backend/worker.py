"""Local worker; fixed launcher, fixed module, UUID arguments, boundary controls."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import time
from datetime import datetime, timezone
import psycopg

from .config import Settings, PROJECT
from .db import Database, event
from .independent_msa_validation import scoped_validation
from . import queue
from ..scientific.incident_knowledge import worker_failure
from .runtime_recovery import gate_status, managed_runtime, runtime_role_lease
from .runtime_health import RuntimeHeartbeat
from ..runtime_windows import LockBusy
from .artifacts import publish_completed, register
from ..execution_context import execution_context, PLATFORM_ROOT, source_manifest_hash
from ..run_paths import guarded
from ..orchestration_runtime.service_executor import NODES

POWERSHELL = Path('C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe')
LAUNCHER = PROJECT / 'scripts/run_rdkit_python.ps1'


def node_command(task, node):
    if node not in NODES:
        raise ValueError('UNKNOWN_NODE')
    context = execution_context(task['run_id'], task['execution_id'])
    return [str(POWERSHELL), '-NoLogo', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
            '-File', str(LAUNCHER), '-m', 'skill_agent_phase1_2.orchestration_runtime.service_executor',
            '--run-id', context.run_id, '--execution-id', context.attempt_id, '--node', node]


def run_node(db, task, node):
    folder = guarded(PLATFORM_ROOT / 'worker_logs' / str(task['run_id']) / str(task['execution_id']))
    folder.mkdir(parents=True, exist_ok=True)
    log = guarded(folder / (f"{task['fence']}_{node}.log"))
    env = dict(os.environ)
    for name in ['ASSIGN_RUN_ID', 'ASSIGN_ATTEMPT_ID', 'ASSIGN_OUTPUT_ROOT']:
        env.pop(name, None)
    env['PYTHONIOENCODING'] = 'utf-8'
    with log.open('xb') as output:
        process = subprocess.Popen(node_command(task, node), cwd=PROJECT, env=env, stdin=subprocess.DEVNULL,
                                   stdout=output, stderr=subprocess.STDOUT, shell=False,
                                   creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        while True:
            try:
                result = process.wait(timeout=db.settings.heartbeat_seconds)
                break
            except subprocess.TimeoutExpired:
                if not queue.heartbeat(db, task):
                    # Old execution directories are isolated and never recycled. A
                    # child that outlives the lease cannot publish or claim new work.
                    process.terminate()
                    raise queue.LostLease('LEASE_LOST_DURING_SUBPROCESS')
    if not queue.heartbeat(db, task):
        raise queue.LostLease('LEASE_LOST_AFTER_SUBPROCESS')
    with db.transaction() as conn:
        queue.fenced(conn, task)
        register(conn, task['run_id'], task['execution_id'], log, 'WORKER_LOG')
    if result:
        raise RuntimeError('SCIENTIFIC_NODE_FAILED_REVIEW_REQUIRED')


def execute(db, task):
    try:
        if task['kind'] == 'EXPLICIT_MSA_PREPARATION':
            from .preflight_msa import execute as prepare_msa
            prepare_msa(db, task)
            return
        if task['kind'] == 'SCIENTIFIC_PREFLIGHT':
            from .scientific_preflight import execute_preflight
            execute_preflight(db,task)
            return
        if task['kind'] == 'cloud_prepare':
            from .prospective_batch_worker import BIND,TRANSFER,CLEANUP,execute_bind
            if task['parameters'].get('schema')==BIND:
                execute_bind(db,task)
                return
            if task['parameters'].get('schema')==CLEANUP:
                from .prospective_batch_lease import execute_close
                from .cloud_preparation import FixedPreparationTransport
                execute_close(db,task,FixedPreparationTransport())
                return
            if task['parameters'].get('schema')=='ProspectiveRuntimeObservation.v1':
                from .prospective_runtime_review import execute as observe_reviewed_runtime
                observe_reviewed_runtime(db,task)
                return
            if task['parameters'].get('schema')=='ProspectiveApprovedActivation.v1':
                from .prospective_worker_activation import execute as activate_approved
                activate_approved(db,task)
                return
            from .cloud_preparation import execute_preparation, FixedPreparationTransport
            if task['parameters'].get('schema') in {'ProspectiveInputTransfer.v1',TRANSFER}:
                from .prospective_staging import execute as stage_prospective
                stage_prospective(db,task,FixedPreparationTransport())
                return
            execute_preparation(db, task, transport=FixedPreparationTransport())
            return
        if task['kind'] == 'HISTORICAL_EVIDENCE_REVALIDATION':
            from .historical_evidence_import import execute_import
            execute_import(db, task)
            return
        if task['kind'] == 'PUBLIC_TARGET_ANNOTATION_V1':
            from .target_annotation_tasks import execute_target_annotation_task
            execute_target_annotation_task(db, task)
            return
        if task['kind'] == 'HANDOFF_LOCAL_PREFLIGHT':
            from .handoff_continuation import execute_local_preflight
            execute_local_preflight(db, task)
            return
        if task['kind'] == 'SYNCRAFT_BATCH':
            from .syncraft_batch import execute_batch_task
            execute_batch_task(db, task)
            return
        if task['kind'] == 'SYNCRAFT_PROPOSAL':
            from .syncraft_queue import execute_generation_task
            execute_generation_task(db, task)
            return
        if task.get('node_key', '__legacy__') != '__legacy__':
            execute_scientific_node(db, task)
            return
        if task['kind']=='CONTACT_RECHECK':
            from .local_contacts import execute_contacts
            execute_contacts(db,task)
            return
        if task['kind'] == 'LOCAL_PROFILE':
            from .local_science import execute_profile
            execute_profile(db, task)
            return
        if task['kind'] == 'LITERATURE_SEARCH':
            from .local_literature import execute_literature
            execute_literature(db,task)
            return
        with db.transaction() as conn:
            queue.fenced(conn, task)
            run = conn.execute('SELECT * FROM runs WHERE id=%s', (task['run_id'],)).fetchone()
        if source_manifest_hash() != run['source_manifest_sha256']:
            raise RuntimeError('SOURCE_MANIFEST_CHANGED_NEW_RUN_REQUIRED')
        context = execution_context(task['run_id'], task['execution_id'])
        root = context.path('integration_runs', str(task['run_id']))
        state_path = guarded(root / 'state.json')
        state = json.loads(state_path.read_text(encoding='utf8')) if state_path.is_file() else {'nodes': {}}
        for node in NODES:
            if node in state.get('nodes', {}):
                continue
            if not queue.boundary(db, task, node):
                return
            run_node(db, task, node)
            with db.transaction() as conn:
                queue.fenced(conn, task)
                event(conn, task['run_id'], 'NODE_COMPLETED', {'node': node})
        if not queue.boundary(db, task, 'publish'):
            return
        publish_completed(db, task)
    except queue.LostLease:
        # Deliberately no task status or artifact mutation from a fenced worker.
        return
    except Exception as exc:
        code = str(exc) if isinstance(exc, RuntimeError) and str(exc).replace('_', '').isalnum() else type(exc).__name__.upper()
        if task.get('kind')=='cloud_prepare' and task['parameters'].get('schema','').startswith('Prospective'):
            diagnostic=getattr(exc,'detail',str(exc))
            if isinstance(diagnostic,str) and len(diagnostic)<=150 and diagnostic.isascii() and diagnostic.isupper() and diagnostic.replace('_','').isalnum():
                code=diagnostic
        try:
            with db.transaction() as conn:
                queue.finish(conn, task, 'NEEDS_REVIEW', code)
                # finish() has fenced this task and keeps its run locked until commit.
                event(conn, task['run_id'], 'TASK_INCIDENT', {
                    'task_id': str(task['id']), 'execution_id': str(task['execution_id']),
                    'attempt': task['attempt_count'], 'fingerprint': worker_failure(task['kind'], code)})
        except queue.LostLease:
            pass


@scoped_validation
def execute_scientific_node(db, task):
    """Only a fixed local adapter module may handle the server-built template."""
    if not queue.boundary(db, task, task['node_key']):
        return
    with db.transaction() as conn:
        queue.fenced(conn, task)
        run = conn.execute('SELECT * FROM runs WHERE id=%s', (task['run_id'],)).fetchone()
    if source_manifest_hash() != run['source_manifest_sha256']:
        from .implementation_compatibility import check_task_source
        check_task_source(db,run,task)
    if task['kind'] == 'evidence_assembly':
        from .artifacts import publish_scientific_assembly
        publish_scientific_assembly(db, task)
        return
    try:
        from .science_nodes import execute_node
    except ModuleNotFoundError as exc:
        if exc.name != __package__ + '.science_nodes':
            raise
        with db.transaction() as conn:
            queue.finish(conn, task, 'HOLD', 'SCIENTIFIC_NODE_HANDLER_UNAVAILABLE')
        return
    execute_node(db, task)
    # Returning without a fenced transition is not successful execution.
    with db.transaction() as conn:
        current = conn.execute('SELECT status,fence,worker_id FROM tasks WHERE id=%s', (task['id'],)).fetchone()
        if current['status'] == 'RUNNING' and current['fence'] == task['fence'] and current['worker_id'] == task['worker_id']:
            queue.finish(conn, task, 'HOLD', 'SCIENTIFIC_HANDLER_DID_NOT_PUBLISH_OUTCOME')


def serve(db, once=False, *, historical_cpu_only=False):
    worker_id = None
    runtime_heartbeat = None
    delay = 2
    next_preparation_check = 0
    try:
        while True:
            try:
                if worker_id is None:
                    if historical_cpu_only:
                        capabilities = ['HISTORICAL_EVIDENCE_REVALIDATION']
                    else:
                        from .syncraft_runtime import get_syncraft_runtime
                        capabilities = ['REPLAY_A', 'LOCAL_PROFILE', 'LITERATURE_SEARCH', 'SCIENTIFIC_PREFLIGHT', 'EXPLICIT_MSA_PREPARATION', 'CONTACT_RECHECK', 'HANDOFF_LOCAL_PREFLIGHT',
                            'SCIENCE_EVALUATION_V1', 'PUBLIC_TARGET_ANNOTATION_V1', 'HISTORICAL_EVIDENCE_REVALIDATION', 'cloud_prepare', *get_syncraft_runtime().capabilities]
                    worker_id = queue.register_worker(db, capabilities=capabilities)
                if managed_runtime():
                    if runtime_heartbeat is None:
                        runtime_heartbeat = RuntimeHeartbeat(db, 'worker', worker_id=worker_id)
                    runtime_heartbeat.start()
                task = None
                if gate_status()['allowed']:
                    queue.reap_expired(db)
                    task = queue.claim(db, worker_id)
                if task:
                    execute(db, task)
                elif not historical_cpu_only and gate_status()['allowed'] and time.monotonic() >= next_preparation_check:
                    next_preparation_check = time.monotonic() + 30
                    from .cloud_preparation import advance_preparation_continuation
                    advance_preparation_continuation(db)
                if delay != 2:
                    print(json.dumps({'time':datetime.now(timezone.utc).isoformat(),'event':'DATABASE_RECONNECTED'}),flush=True)
                delay = 2
            except psycopg.OperationalError as error:
                # Reconnect the poller only. Expired attempts retain their fence,
                # files and NEEDS_REVIEW policy; no scientific task is resubmitted.
                print(json.dumps({'time':datetime.now(timezone.utc).isoformat(),'event':'DATABASE_UNAVAILABLE','error_class':type(error).__name__,'retry_seconds':delay}),flush=True)
                if once:raise
                time.sleep(delay)
                delay = min(30, delay * 2)
                continue
            if once:
                break
            if not task:
                time.sleep(2)
    finally:
        if worker_id is not None:
            try:
                if runtime_heartbeat is not None:
                    runtime_heartbeat.stop()
                else:
                    with db.transaction() as conn:
                        conn.execute("UPDATE workers SET status='STOPPED',heartbeat_at=now() WHERE id=%s", (worker_id,))
            except psycopg.OperationalError:
                print('WORKER_STOPPED_DATABASE_UNAVAILABLE_HEARTBEAT_WILL_EXPIRE',flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--once', action='store_true')
    parser.add_argument('--historical-cpu-only', action='store_true', help='Existing queue worker, fixed historical CPU capability; no cloud/provider bootstrap')
    args = parser.parse_args(argv)
    try:
        with runtime_role_lease('worker'):
            db = Database(Settings.environment())
            if db.settings.instance_mode == 'local-review':
                return 0
            if not args.historical_cpu_only:
                from .cloud_bootstrap import bootstrap_cloud_runtime
                print(json.dumps({'event': 'CLOUD_RUNTIME_BOOTSTRAP', **bootstrap_cloud_runtime(db)}), flush=True)
                from .provider_bootstrap import bootstrap_provider_runtime
                print(json.dumps({'event': 'PROVIDER_RUNTIME_BOOTSTRAP', **bootstrap_provider_runtime(db)}), flush=True)
            serve(db, once=args.once, historical_cpu_only=args.historical_cpu_only)
    except LockBusy:
        print(json.dumps({'event': 'RUNTIME_ROLE_ALREADY_RUNNING', 'role': 'worker'}), flush=True)
    return 0


if __name__ == '__main__':
    main()
