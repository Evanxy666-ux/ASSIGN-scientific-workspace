"""Same-origin local research API. Start only on 127.0.0.1."""
import asyncio
import hashlib
import json
from pathlib import Path
import re
from uuid import UUID

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
import psycopg

from .config import Settings, BASE
from .models import SdfUpload
from .db import Database, DatabaseBusy, new_id, json_value, serializable, event
from .security import LocalBoundary, Sessions, COOKIE
from .models import ResearchCreate, RunRequest, InputCreate, CsvUpload, CsvBinaryUpload, DrugclipImport, ReasonRequest, RetryRequest, ApprovalDecision, ExportRequest,ToolReconcileRequest
from .preflight import CAPABILITIES
from .workflows import SCIENCE_RECIPE, preflight, build_scientific_graph, enqueue_scientific_graph, describe_graph
from .inputs import create_input, upload_csv, upload_csv_bytes, import_drugclip as persist_drugclip
from .screening_csv import ScreeningIntake, read_source, screen, structure_options
from .artifacts import verified_bytes, create_exports
from .queue import external_submission_allowed, control_run, unblock_retry_dependents
from .app_drain import ApplicationDraining, require_shared
from .runtime_recovery import RuntimeRecovering, require_ready
from ..execution_context import source_manifest_hash, execution_context
from ..scientific.incident_knowledge import api_failure


def create_app(settings=None):
    app = FastAPI(title='ASSIGN Local Research Platform', version='4.0', docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = settings or Settings.environment()
    app.state.db = Database(app.state.settings)
    from .cloud_bootstrap import bootstrap_cloud_runtime
    from .provider_bootstrap import bootstrap_provider_runtime
    if app.state.settings.instance_mode == 'local-review':
        app.state.cloud_bootstrap = app.state.provider_bootstrap = {'status':'DISABLED','reason':'LOCAL_CPU_REVIEW'}
    else:
        app.state.cloud_bootstrap = bootstrap_cloud_runtime(app.state.db)
        app.state.provider_bootstrap = bootstrap_provider_runtime(app.state.db)
    app.state.sessions = Sessions()
    app.add_middleware(LocalBoundary)

    @app.exception_handler(ApplicationDraining)
    async def application_draining(request, exc):
        return JSONResponse({'detail': 'APPLICATION_DRAINING_RETRY_LATER', 'incident': api_failure('APPLICATION_DRAINING')}, status_code=503,
                            headers={'Retry-After': '3'})

    @app.exception_handler(DatabaseBusy)
    async def database_busy(request, exc):
        return JSONResponse({'detail': 'LOCAL_DATABASE_BUSY_RETRY_LATER', 'incident': api_failure('DATABASE_BUSY')}, status_code=503,
                            headers={'Retry-After': '1'})

    @app.exception_handler(RuntimeRecovering)
    async def runtime_recovering(request, exc):
        return JSONResponse({'detail': 'RUNTIME_RECOVERING_RETRY_LATER', 'incident': api_failure('RUNTIME_RECOVERING')}, status_code=503,
                            headers={'Retry-After': '3'})

    @app.exception_handler(psycopg.Error)
    async def database_error(request, exc):
        # Do not return a DSN, SQL statement, filesystem path, or driver traceback.
        return JSONResponse({'detail': 'LOCAL_DATABASE_UNAVAILABLE_OR_CONSTRAINT_FAILED',
                             'incident': api_failure('DATABASE_ERROR')}, status_code=503)

    async def mutate(request, operation, *, offload=False, recovery_safe=False):
        if not recovery_safe:
            require_ready()
        key = request.headers.get('idempotency-key', '')
        if not re.fullmatch(r'[A-Za-z0-9_-]{8,120}', key):
            raise HTTPException(422, 'IDEMPOTENCY_KEY_REQUIRED_8_TO_120_SAFE_CHARACTERS')
        body_hash = hashlib.sha256(await request.body()).hexdigest()
        endpoint = request.method + ':' + request.url.path
        def transaction():
            with app.state.db.transaction() as conn:
                require_shared(conn)
                if not recovery_safe:
                    require_ready()
                conn.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', (endpoint + ':' + key,))
                old = conn.execute('SELECT * FROM idempotency_keys WHERE key=%s AND endpoint=%s', (key, endpoint)).fetchone()
                if old:
                    if old['body_sha256'] != body_hash:
                        raise HTTPException(409, 'IDEMPOTENCY_BODY_CONFLICT')
                    return JSONResponse(old['response'], status_code=old['status_code'], headers={'Idempotent-Replay': 'true'})
                result = serializable(operation(conn))
                conn.execute('INSERT INTO idempotency_keys(key,endpoint,body_sha256,response,status_code) VALUES(%s,%s,%s,%s,200)',
                             (key, endpoint, body_hash, json_value(result)))
                return JSONResponse(result)
        # Explicit read-model artifact validation must not block the ASGI event
        # loop or SSE. Scientific executions continue to use the existing Worker.
        return await asyncio.to_thread(transaction) if offload else transaction()

    def get_run(conn, run_id, lock=False):
        # Run-before-task order is shared by workers, controls and reaper.
        run = conn.execute('SELECT * FROM runs WHERE id=%s' + (' FOR UPDATE' if lock else ''), (run_id,)).fetchone()
        if not run:
            raise HTTPException(404, 'RUN_NOT_FOUND')
        return run

    def list_query(sql, params=()):
        with app.state.db.transaction() as conn:
            return {'items': serializable(conn.execute(sql, params).fetchall())}

    @app.get('/api/v1/session')
    def session(request: Request, response: Response):
        existing = app.state.sessions.get(request.cookies.get(COOKIE))
        if existing:
            return {'csrf_token': existing, 'actor': 'SERVICE_DETERMINISTIC', 'local_only': True}
        token, csrf = app.state.sessions.issue()
        response.set_cookie(COOKIE, token, httponly=True, samesite='strict', secure=False, max_age=43200, path='/')
        return {'csrf_token': csrf, 'actor': 'SERVICE_DETERMINISTIC', 'local_only': True}

    @app.get('/api/v1/health/live')
    def health_live():
        # Liveness deliberately has no database, provider or scientific probe.
        return {'status': 'LIVE', 'local_only': True}

    @app.get('/api/v1/health/local-review')
    def local_review_readiness():
        if app.state.settings.instance_mode != 'local-review':
            raise HTTPException(404, 'LOCAL_REVIEW_PROFILE_INACTIVE')
        from .runtime_health import api_readiness
        from alembic.config import Config
        from alembic.script import ScriptDirectory
        expected=ScriptDirectory.from_config(Config(str(BASE/'backend/alembic-workspace3.ini'))).get_current_head()
        health=api_readiness(app.state.db)
        with app.state.db.transaction() as conn:
            active=conn.execute("""SELECT EXISTS(SELECT 1 FROM workers WHERE status IN ('IDLE','BUSY')
                           AND heartbeat_at>now()-interval '45 seconds') AS present""").fetchone()['present']
        ready=(not active and health['status']=='READY' and health['migration']==[expected] and health['recovery_gate']['allowed'])
        return JSONResponse({'profile':'LOCAL_CPU_REVIEW','database':health['database'],
             'schema':health['migration'][0] if len(health['migration'])==1 else None,
             'local_inputs_ready':ready,'external_execution_enabled':False,
             'worker_status':'UNEXPECTED_ACTIVE_WORKER' if active else 'NOT_STARTED'},
             status_code=200 if ready else 503)

    @app.get('/api/v1/health/ready')
    def health_ready():
        from .runtime_health import api_readiness
        result = api_readiness(app.state.db)
        return JSONResponse(serializable(result), status_code=200 if result['status'] == 'READY' else 503)

    @app.get('/api/v1/capabilities')
    def capabilities():
        from .cloud_bootstrap import cloud_bootstrap_status
        from .cloud_status import read_cloud_status
        from .runtime_status import provider_runtime_status
        cloud = cloud_bootstrap_status(app.state.db)
        provider = provider_runtime_status(app.state.db, app.state.provider_bootstrap)
        observation = read_cloud_status(app.state.db)
        if cloud['reason'] == 'CLOUD_RUNTIME_ACTIVATION_REQUIRES_VALIDATED_STARTUP' and app.state.cloud_bootstrap['status'] == 'BLOCKED':
            cloud = app.state.cloud_bootstrap
        items = [{**item, 'status': cloud['status'], 'reason': cloud['reason']}
                 if item['id'] == 'cloud_d2' else dict(item) for item in CAPABILITIES]
        return {'items': items, 'actor': 'SERVICE_DETERMINISTIC',
                'external_compute_connected': observation['external_compute_connected'],
                'cloud_runtime': cloud, 'cloud_observation': observation, 'provider_runtime': provider}

    @app.get('/api/v1/openapi')
    def openapi_contract():
        return app.openapi()

    @app.get('/api/v1/target-policies')
    def policies():
        from ..scientific.contracts import digest
        result=list_query('SELECT * FROM target_policies ORDER BY id')
        for row in result['items']:
            row['reviewed_policy_sha256']=digest({k:row[k] for k in ('id','version','target_accession','status','policy')})
        return result

    @app.get('/api/v1/provider-budgets')
    def provider_budgets():
        from .provider_budget import status
        from .runtime_status import provider_runtime_status
        with app.state.db.transaction() as conn:
            result = status(conn)
        runtime = provider_runtime_status(app.state.db, app.state.provider_bootstrap)
        result.update(provider_runtime=runtime, paid_execution_enabled=runtime['paid_execution_enabled'],
                      cost_basis=runtime['cost_basis'])
        return result


    @app.get('/api/v1/workers')
    def workers():
        return list_query("SELECT *, (heartbeat_at>now()-interval '45 seconds' AND status<>'STOPPED') AS alive FROM workers ORDER BY heartbeat_at DESC")

    @app.get('/api/v1/researches')
    def researches(view:str|None=None,include_archived:bool=False):
        from . import research_management as manager
        if view not in (None,'summary'):
            raise HTTPException(422,'UNKNOWN_RESEARCH_VIEW')
        with app.state.db.transaction() as conn:
            if not manager.available(conn):
                if view=='summary':
                    raise HTTPException(409,'RESEARCH_MANAGEMENT_MIGRATION_REQUIRED')
                return {'items':conn.execute('SELECT * FROM researches ORDER BY created_at DESC').fetchall()}
            if view=='summary':
                return manager.summary(conn,include_archived)
            return {'items':conn.execute(manager.PROJECTION+" ORDER BY r.created_at DESC,r.id DESC").fetchall()}

    @app.post('/api/v1/researches')
    async def new_research(body: ResearchCreate, request: Request):
        from .research_management import create
        return await mutate(request,lambda conn:create(conn,body))

    @app.get('/api/v1/inputs')
    def inputs(research_id: UUID | None = None):
        return list_query('SELECT * FROM input_batches' + (' WHERE research_id=%s' if research_id else '') + ' ORDER BY created_at DESC',
                          (research_id,) if research_id else ())

    @app.post('/api/v1/inputs')
    async def new_input(body: InputCreate | CsvUpload | CsvBinaryUpload | SdfUpload, request: Request):
        if isinstance(body,SdfUpload):
            from .inputs import upload_sdf
            return await mutate(request,lambda conn:upload_sdf(conn,body),offload=True)
        return await mutate(request, lambda conn: upload_csv_bytes(conn, body) if isinstance(body, CsvBinaryUpload) else upload_csv(conn, body) if isinstance(body, CsvUpload) else create_input(conn, body))

    @app.get('/api/v1/inputs/{batch_id}')
    def input_detail(batch_id: UUID):
        with app.state.db.transaction() as conn:
            batch = conn.execute('SELECT * FROM input_batches WHERE id=%s', (batch_id,)).fetchone()
            if not batch:
                raise HTTPException(404, 'INPUT_BATCH_NOT_FOUND')
            batch['records'] = conn.execute('SELECT * FROM source_records WHERE batch_id=%s ORDER BY ordinal', (batch_id,)).fetchall()
            batch['selection_sets'] = conn.execute('SELECT * FROM selection_sets WHERE batch_id=%s', (batch_id,)).fetchall()
            return serializable(batch)

    @app.post('/api/v1/imports/drugclip')
    async def import_drugclip(body: DrugclipImport, request: Request):
        return await mutate(request, lambda conn: persist_drugclip(conn, body))

    @app.get('/api/v1/researches/{research_id}/screening-sources/{source_id}')
    def screening_source(research_id:UUID,source_id:UUID):
        with app.state.db.transaction() as conn:
            _, headers, rows = read_source(conn,research_id,source_id)
            return {'headers':headers,'row_count':len(rows),'structures':structure_options(conn,research_id)}

    @app.post('/api/v1/imports/drugclip/screening')
    async def register_screening(body:ScreeningIntake,request:Request):
        return await mutate(request,lambda conn:screen(conn,body),offload=True)

    @app.post('/api/v1/runs/preflight')
    def run_preflight(body: RunRequest):
        with app.state.db.transaction() as conn:
            return preflight(conn, body)

    @app.get('/api/v1/runs')
    def runs(research_id: UUID | None = None):
        return list_query('SELECT * FROM runs' + (' WHERE research_id=%s' if research_id else '') + ' ORDER BY created_at DESC',
                          (research_id,) if research_id else ())

    @app.post('/api/v1/runs')
    async def new_run(body: RunRequest, request: Request):
        def operation(conn):
            checks = preflight(conn, body)
            if not checks['ready']:
                raise HTTPException(409, checks)
            run_id, execution_id, task_id = new_id(), new_id(), new_id()
            scope = {'REPLAY_A':'HISTORICAL_REPLAY','LOCAL_PROFILE':'NEW_LOCAL_CPU','LITERATURE_SEARCH':'PUBLIC_LITERATURE','CONTACT_RECHECK':'NEW_CONTACTS_HISTORICAL_POSE',SCIENCE_RECIPE:'SCIENTIFIC_EVALUATION'}[body.recipe]
            public_target=checks.get('public_target')
            if public_target:
                policy={'protocol':'PublicTargetLiterature.v2','species_taxid':9606,'private_inputs_sent':False,'automatic_gpu_submission':False}
                conn.execute("""INSERT INTO target_policies(id,version,target_accession,status,policy)
                    VALUES(%s,'2.0',%s,'PUBLIC_METADATA_ONLY',%s) ON CONFLICT(id) DO NOTHING""",
                    (body.target_policy_id,public_target,json_value(policy)))
                registered=conn.execute('SELECT * FROM target_policies WHERE id=%s',(body.target_policy_id,)).fetchone()
                if (registered['policy'] != policy or registered['version']!='2.0' or registered['target_accession']!=public_target
                        or registered['status']!='PUBLIC_METADATA_ONLY'):
                    raise HTTPException(409,'PUBLIC_TARGET_POLICY_DRIFT')
            run = conn.execute("""INSERT INTO runs(id,research_id,input_batch_id,target_policy_id,recipe,evidence_scope,
                status,execution_id,source_manifest_sha256) VALUES(%s,%s,%s,%s,%s,%s,'QUEUED',%s,%s) RETURNING *""",
                               (run_id, body.research_id, body.input_batch_id, body.target_policy_id, body.recipe,
                                scope, execution_id, checks['source_manifest_sha256'])).fetchone()
            if body.recipe == SCIENCE_RECIPE:
                tasks = enqueue_scientific_graph(conn, run_id, build_scientific_graph(checks))
                task_id = tasks[0]['id']
                run['task_ids'] = [task['id'] for task in tasks]
            else:
                conn.execute("INSERT INTO tasks(id,run_id,kind,status,execution_id) VALUES(%s,%s,%s,'QUEUED',%s)",
                             (task_id, run_id, body.recipe, execution_id))
            parameters=body.model_dump(mode='json',include={'reference_id','parent_run_id','molecule_id','seed','science'})
            if public_target:parameters['public_target']=public_target
            conn.execute('UPDATE runs SET parameters=%s WHERE id=%s',(json_value(parameters),run_id))
            event(conn, run_id, 'RUN_CREATED', {'recipe': body.recipe, 'evidence_scope': scope, 'new_affinity_prediction_jobs': 0})
            run['task_id'] = task_id
            return run
        return await mutate(request, operation)

    @app.get('/api/v1/runs/{run_id}')
    def run_detail(run_id: UUID):
        with app.state.db.transaction() as conn:
            run = get_run(conn, run_id)
            run['tasks'] = describe_graph(conn, run_id)
            from .cloud_status import read_run_cloud_status
            run['cloud_execution'] = read_run_cloud_status(conn, run_id)
            run['attempts'] = conn.execute('SELECT a.* FROM task_attempts a JOIN tasks t ON t.id=a.task_id WHERE t.run_id=%s ORDER BY a.ordinal', (run_id,)).fetchall()
            run['artifacts'] = conn.execute('SELECT id,kind,sha256,size_bytes,media_type,execution_id,created_at FROM artifacts WHERE run_id=%s ORDER BY created_at', (run_id,)).fetchall()
            from .comparison_registry import comparison_rows
            run['registered_comparisons'] = comparison_rows(conn, run_id)
            scopes=conn.execute('''SELECT DISTINCT e.eligibility FROM evidence e WHERE e.run_id=%s AND (e.execution_id=%s OR
                (%s AND EXISTS(SELECT 1 FROM tasks t WHERE t.run_id=e.run_id AND t.execution_id=e.execution_id)))''',
                (run_id,run['execution_id'],run['recipe']==SCIENCE_RECIPE)).fetchall()
            run['scientific_status']=' / '.join(r['eligibility'] for r in scopes) or ('LITERATURE_CONTEXT_REQUIRES_ASSAY_REVIEW' if run['recipe']=='LITERATURE_SEARCH' and run['status']=='COMPLETED' else 'NOT_EVALUATED')
            if run['recipe'] == SCIENCE_RECIPE:
                from ..scientific.evidence_integration import assess_evaluation
                qualification = assess_evaluation(run['tasks'], [])
                run['scientific_status'] = qualification['scientific_status']
                run['scientific_qualification'] = qualification
                run['scientific_qualification_source'] = 'ORIGINAL_NODE_ASSEMBLY_WITHOUT_LATER_COMPARISON'
                run['registered_comparison_qualification'] = {
                    'scope': 'SEPARATE_IMMUTABLE_POST_RUN_COMPARISON_SNAPSHOTS',
                    'original_run_and_evidence_package_unchanged': True,
                    'items': [{'artifact_id': item['artifact_id'], 'sha256': item['sha256'],
                        'comparison': item['result'].get('comparison'),
                        'scientific_status': item['result']['scientific_status'],
                        'formal_ranking_eligible': item['result']['formal_ranking_eligible'],
                        'reasons': item['result']['reasons']} for item in run['registered_comparisons']]}
            if run['recipe'] in {SCIENCE_RECIPE, 'SYNCRAFT_PROPOSAL', 'SYNCRAFT_BATCH', 'SYNCRAFT_CATALOG', 'HANDOFF_LOCAL_PREFLIGHT', 'PUBLIC_TARGET_ANNOTATION_V1', 'HISTORICAL_EVIDENCE_REVALIDATION'}:
                run['workflow_steps'] = [{'id': task['node_key'], 'status': task['status'], 'dependencies': task['dependencies'],
                    'task_id': task['id'], 'error_code': task['error_code'], 'next_check_at': task['next_check_at']} for task in run['tasks']]
                if run['recipe'] == 'SYNCRAFT_PROPOSAL':
                    from .runtime_status import syncraft_run_status
                    run['stage_status'] = syncraft_run_status(conn, run)
                    run['scientific_status'] = run['stage_status']['scientific_status']
                    if run['stage_status']['stages']:
                        run['workflow_steps'] = run['stage_status']['stages']
                return serializable(run)
            from ..orchestration_runtime.service_executor import NODES
            nodes={'REPLAY_A':NODES,'LOCAL_PROFILE':['identity_and_descriptors','admet_cpu','publish_local_properties'],'LITERATURE_SEARCH':['public_metadata_retrieval','publish_public_metadata'],'CONTACT_RECHECK':['prepare_selected_pose','plip_cpu','publish_contacts']}[run['recipe']]
            run['workflow_steps']=[{'id':name,'status':'COMPLETED' if run['status']=='COMPLETED' else run['status'] if name==run['current_node'] else 'NOT_CONFIRMED','dependencies':[] if i==0 else [nodes[i-1]]} for i,name in enumerate(nodes)]
            return serializable(run)

    @app.get('/api/v1/runs/{run_id}/events')
    async def events(run_id: UUID, request: Request, after: int = 0, once: bool = False):
        def check_run():
            with app.state.db.transaction() as conn:
                get_run(conn, run_id)
        await asyncio.to_thread(check_run)
        header = request.headers.get('last-event-id', '')
        if header and not header.isdigit():
            raise HTTPException(422, 'INVALID_EVENT_CURSOR')
        cursor = max(after, int(header or 0), 0)

        def read_events(after_cursor):
            with app.state.db.transaction() as conn:
                return conn.execute('SELECT * FROM events WHERE run_id=%s AND id>%s ORDER BY id LIMIT 1000', (run_id, after_cursor)).fetchall()

        async def stream():
            nonlocal cursor
            while True:
                rows = await asyncio.to_thread(read_events, cursor)
                for row in rows:
                    cursor = row['id']
                    yield f"id: {cursor}\nevent: message\ndata: {json.dumps(serializable(row), ensure_ascii=False)}\n\n"
                if once or await request.is_disconnected():
                    break
                yield ': heartbeat\n\n'
                await asyncio.sleep(2)
        return StreamingResponse(stream(), media_type='text/event-stream', headers={
            'X-Accel-Buffering': 'no', 'Cache-Control': 'no-cache, no-transform'})

    @app.get('/api/v1/runs/{run_id}/literature')
    def literature_result(run_id:UUID):
        with app.state.db.transaction() as conn:
            get_run(conn,run_id)
            row=conn.execute('SELECT * FROM literature_results WHERE run_id=%s',(run_id,)).fetchone()
            return serializable(row) if row else {'status':'NOT_PUBLISHED'}

    def control(conn, run_id, action, reason):
        controlled_run = get_run(conn, run_id, lock=True)
        if controlled_run['recipe'] == 'SYNCRAFT_BATCH':
            raise HTTPException(409,'BATCH_DEDICATED_STOP_OR_LOCAL_RECONCILIATION_REQUIRED')
        try:
            control_run(conn, run_id, action)
        except ValueError as exc:
            raise HTTPException(409, str(exc))
        event(conn, run_id, action.upper() + '_REQUESTED', {'reason': reason, 'effective_at': 'NODE_BOUNDARY'})
        return get_run(conn, run_id)

    @app.post('/api/v1/runs/{run_id}/pause')
    async def pause(run_id: UUID, body: ReasonRequest, request: Request):
        return await mutate(request, lambda conn: control(conn, run_id, 'pause', body.reason), recovery_safe=True)

    @app.post('/api/v1/runs/{run_id}/resume')
    async def resume(run_id: UUID, body: ReasonRequest, request: Request):
        return await mutate(request, lambda conn: control(conn, run_id, 'resume', body.reason))

    @app.post('/api/v1/runs/{run_id}/cancel')
    async def cancel(run_id: UUID, body: ReasonRequest, request: Request):
        return await mutate(request, lambda conn: control(conn, run_id, 'cancel', body.reason), recovery_safe=True)

    @app.post('/api/v1/tasks/{task_id}/retry')
    async def retry(task_id: UUID, body: RetryRequest, request: Request):
        def operation(conn):
            task = conn.execute('SELECT * FROM tasks WHERE id=%s', (task_id,)).fetchone()
            if not task:
                raise HTTPException(404, 'TASK_NOT_FOUND')
            run = get_run(conn, task['run_id'], lock=True)
            task = conn.execute('SELECT * FROM tasks WHERE id=%s FOR UPDATE', (task_id,)).fetchone()
            if run['desired_state'] == 'CANCELLED':
                raise HTTPException(409, 'CANCELLED_RUN_REQUIRES_NEW_RUN')
            if task['status'] != 'NEEDS_REVIEW':
                raise HTTPException(409, 'ONLY_REVIEW_REQUIRED_TASK_CAN_RETRY')
            if run['recipe'] in {'SYNCRAFT_PROPOSAL','SYNCRAFT_BATCH'}:
                raise HTTPException(409, 'MODEL_CALL_REQUIRES_DEDICATED_RECEIPT_RECOVERY_NO_RETRY')
            if run['recipe'] == 'PUBLIC_TARGET_ANNOTATION_V1':
                raise HTTPException(409, 'ANNOTATION_EXACT_APPROVAL_CONSUMED_NEW_APPROVAL_REQUIRED')
            if not external_submission_allowed(conn, task_id):
                raise HTTPException(409, 'EXTERNAL_OUTCOME_RECONCILIATION_REQUIRED_NO_RESUBMIT')
            interrupted = conn.execute("""SELECT * FROM task_attempts WHERE task_id=%s AND execution_id=%s
                AND status='LEASE_LOST' AND error_code='LEASE_EXPIRED_NO_AUTORETRY' ORDER BY ordinal DESC LIMIT 1""",
                                       (task_id, task['execution_id'])).fetchone()
            if task['error_code'] != 'LEASE_EXPIRED_NO_AUTORETRY' or not interrupted:
                raise HTTPException(409, 'SCIENTIFIC_FAILURE_NOT_RETRYABLE_REQUIRES_ROOT_CAUSE_REVIEW')
            if conn.execute('SELECT id FROM external_jobs WHERE task_id=%s LIMIT 1', (task_id,)).fetchone():
                raise HTTPException(409, 'RETRY_REQUIRES_PURE_LOCAL_ATTEMPT')
            prior_root = execution_context(task['run_id'], task['execution_id']).path('integration_runs', str(task['run_id']))
            state_path = prior_root / 'state.json'
            if state_path.exists():
                try:
                    prior_state = json.loads(state_path.read_text(encoding='utf8'))
                except (OSError, ValueError):
                    raise HTTPException(409, 'PRIOR_EXECUTION_STATE_REQUIRES_REVIEW')
                if prior_state.get('status') not in {'READY', 'RUNNING'}:
                    raise HTTPException(409, 'PRIOR_SCIENTIFIC_STATE_REQUIRES_RECONCILIATION')
            from .agent_tools import registered_request
            checks = preflight(conn, registered_request(run))
            if not checks['ready']:
                raise HTTPException(409, checks)
            execution_id = new_id()
            conn.execute("UPDATE tasks SET status='QUEUED',execution_id=%s,worker_id=NULL,lease_until=NULL,fence=fence+1,error_code=NULL WHERE id=%s", (execution_id, task_id))
            if run['recipe'] == SCIENCE_RECIPE:
                conn.execute("UPDATE runs SET desired_state='RUNNING',source_manifest_sha256=%s WHERE id=%s", (checks['source_manifest_sha256'],run['id']))
                unblock_retry_dependents(conn, run['id'])
            else:
                conn.execute("UPDATE runs SET status='QUEUED',desired_state='RUNNING',execution_id=%s,current_node=NULL,error_code=NULL,source_manifest_sha256=%s,updated_at=now() WHERE id=%s",
                             (execution_id, checks['source_manifest_sha256'], run['id']))
            event(conn, run['id'], 'EXPLICIT_RETRY_NEW_EXECUTION', {'reason_code': body.reason_code, 'root_cause': body.root_cause,
                  'prior_failure_code': run['error_code'], 'verified_interrupted_attempt_id': str(interrupted['id']), 'old_execution_id': str(task['execution_id']),
                  'execution_id': execution_id, 'old_outputs_preserved': True, 'replay_from_start': True})
            return get_run(conn, run['id'])
        return await mutate(request, operation)

    @app.get('/api/v1/runs/{run_id}/candidates')
    @app.get('/api/v1/candidates')
    def candidates(run_id: UUID):
        return list_query("""SELECT e.* FROM evidence e JOIN runs r ON r.id=e.run_id WHERE e.run_id=%s
            AND (e.execution_id=r.execution_id OR (r.recipe='SCIENCE_EVALUATION_V1' AND EXISTS
              (SELECT 1 FROM tasks t WHERE t.run_id=e.run_id AND t.execution_id=e.execution_id)))
            AND e.role='CANDIDATE' ORDER BY e.molecule_external_id""", (run_id,))

    @app.get('/api/v1/runs/{run_id}/new-predictions')
    def run_new_predictions(run_id: UUID):
        from .new_prediction_views import new_predictions,with_display_names
        with app.state.db.transaction() as conn:
            conn.execute('SET TRANSACTION READ ONLY')
            run=get_run(conn,run_id)
            return with_display_names(conn,run,new_predictions(conn,run))

    @app.get('/api/v1/molecules')
    def molecules(batch_id: UUID | None = None, research_id: UUID | None = None):
        where, params = [], []
        if batch_id:
            where.append('m.batch_id=%s')
            params.append(batch_id)
        if research_id:
            where.append('b.research_id=%s')
            params.append(research_id)
        return list_query('SELECT m.* FROM molecules m LEFT JOIN input_batches b ON b.id=m.batch_id' +
            (' WHERE ' + ' AND '.join(where) if where else '') + ' ORDER BY m.external_id,m.id', params)

    @app.get('/api/v1/runs/{run_id}/molecules/{molecule_id}')
    def run_molecule(run_id: UUID, molecule_id: str):
        with app.state.db.transaction() as conn:
            get_run(conn, run_id)
            row = conn.execute('''SELECT e.* FROM evidence e JOIN runs r ON r.id=e.run_id WHERE e.run_id=%s
                AND (e.execution_id=r.execution_id OR (r.recipe='SCIENCE_EVALUATION_V1' AND EXISTS
                  (SELECT 1 FROM tasks t WHERE t.run_id=e.run_id AND t.execution_id=e.execution_id)))
                AND e.molecule_external_id=%s ORDER BY e.execution_id''', (run_id, molecule_id)).fetchone()
            if not row:
                raise HTTPException(404, 'MOLECULE_NOT_FOUND_IN_RUN')
            if row['payload'].get('drawing_artifact_id'):
                drawing = conn.execute("SELECT id,sha256 FROM artifacts WHERE id=%s AND run_id=%s AND execution_id=%s AND kind='STRUCTURE_2D'",
                    (row['payload']['drawing_artifact_id'], run_id, row['execution_id'])).fetchone()
            else:
                drawing = conn.execute("""SELECT a.id,a.sha256 FROM artifacts a JOIN runs r ON r.id=a.run_id WHERE a.run_id=%s
                AND (a.execution_id=r.execution_id OR (r.recipe='SCIENCE_EVALUATION_V1' AND EXISTS
                  (SELECT 1 FROM tasks t WHERE t.run_id=a.run_id AND t.execution_id=a.execution_id)))
                AND a.kind='STRUCTURE_2D' AND a.relative_path LIKE %s ORDER BY a.created_at DESC LIMIT 1""", (run_id,'%/'+molecule_id+'.svg')).fetchone()
            if drawing:
                row['drawing']={'artifact_id':str(drawing['id']),'sha256':drawing['sha256'],'url':f"/api/v1/artifacts/{drawing['id']}/download"}
            return serializable(row)

    @app.get('/api/v1/references')
    def references(run_id: UUID | None = None):
        if run_id:
            return list_query("""SELECT e.* FROM evidence e JOIN runs r ON r.id=e.run_id WHERE e.run_id=%s
                AND (e.execution_id=r.execution_id OR (r.recipe='SCIENCE_EVALUATION_V1' AND EXISTS
                  (SELECT 1 FROM tasks t WHERE t.run_id=e.run_id AND t.execution_id=e.execution_id)))
                AND e.role='REFERENCE' ORDER BY e.molecule_external_id""", (run_id,))
        return list_query('SELECT b.*,m.external_id,m.identity_status FROM reference_bindings b JOIN molecules m ON m.id=b.molecule_id ORDER BY m.external_id')

    @app.post('/api/v1/runs/{run_id}/molecules/{molecule_id}/structures')
    async def structure_views(run_id:UUID,molecule_id:str,request:Request):
        from .structure_views import register_frozen_views
        return await mutate(request,lambda conn:register_frozen_views(conn,get_run(conn,run_id),molecule_id))

    @app.get('/api/v1/approvals')
    def approvals(run_id: UUID | None = None):
        return list_query('SELECT * FROM approvals' + (' WHERE run_id=%s' if run_id else '') + ' ORDER BY created_at DESC', (run_id,) if run_id else ())

    @app.get('/api/v1/runs/{run_id}/contacts')
    def contacts(run_id:UUID):
        return list_query("SELECT * FROM evidence WHERE run_id=%s AND role='CONTACT'",(run_id,))

    @app.get('/api/v1/target-panels')
    def target_panels():
        return list_query('SELECT * FROM target_panels ORDER BY created_at DESC')


    @app.get('/api/v1/derivatives')
    def derivatives():
        return list_query('SELECT * FROM derivative_records ORDER BY created_at DESC')

    @app.get('/api/v1/agent/status')
    def agent_status():
        from .runtime_status import agent_runtime_status, provider_runtime_status
        return agent_runtime_status(app.state.db, provider_runtime_status(app.state.db, app.state.provider_bootstrap))

    @app.get('/api/v1/researches/{research_id}/agent/bounded-review-acceptance')
    def bounded_review_acceptance(research_id: UUID):
        from .agent_portfolio_review import bounded_acceptance
        with app.state.db.transaction() as conn:
            return bounded_acceptance(conn, research_id)

    @app.post('/api/v1/researches/{research_id}/agent')
    async def register_agent(research_id:UUID,request:Request):
        # Separate short transaction: deterministic registration only, no model call.
        with app.state.db.transaction() as conn:
            research=conn.execute('SELECT * FROM researches WHERE id=%s',(research_id,)).fetchone()
            if not research:raise HTTPException(404,'RESEARCH_NOT_FOUND')
        from .agent_bridge import register_disabled
        return await mutate(request,lambda conn:register_disabled(app.state.settings,str(research_id),research['name']))

    @app.post('/api/v1/researches/{research_id}/agent/reconcile-tool')
    async def reconcile_agent_tool(research_id:UUID,body:ToolReconcileRequest,request:Request):
        from .agent_bridge import service
        from ..agent.policy_guard import PolicyViolation
        from ..agent.checkpoints import CheckpointError
        def operation(conn):
            try:
                controller=service(app.state.settings,str(research_id))
                controller.reconcile_tool(str(research_id),str(body.receipt_id))
                return controller.inspect(str(research_id))
            except (PolicyViolation,CheckpointError,ValueError):raise HTTPException(409,'REGISTERED_TOOL_RECEIPT_BINDING_NOT_VERIFIED')
        return await mutate(request,operation)

    @app.post('/api/v1/approvals/{approval_id}/decision')
    @app.post('/api/v1/approvals/{approval_id}')
    async def decide_approval(approval_id: UUID, body: ApprovalDecision, request: Request):
        def operation(conn):
            approval = conn.execute('SELECT * FROM approvals WHERE id=%s', (approval_id,)).fetchone()
            if not approval:
                raise HTTPException(404, 'APPROVAL_NOT_FOUND')
            if approval['kind'] == 'OPTIMIZATION_PORTFOLIO':
                raise HTTPException(409,'PORTFOLIO_EXACT_APPROVAL_ENDPOINT_REQUIRED')
            if approval['kind'] == 'PROSPECTIVE_EXECUTION_SCOPE':
                raise HTTPException(409,'PROSPECTIVE_EXACT_SCOPE_CONFIRMATION_REQUIRED')
            if approval['kind'] == 'PROSPECTIVE_GPU_RESOURCE_AUTHORIZATION':
                raise HTTPException(409,'INDEPENDENTLY_SIGNED_RESOURCE_DECISION_REQUIRED')
            if approval['kind'] == 'PROSPECTIVE_SIGNED_RESEARCH_BATCH':
                raise HTTPException(409,'SIGNED_RESEARCH_BATCH_DECISION_REQUIRED')
            if approval['kind'] == 'PROSPECTIVE_USER_PREDICTION_LAUNCH':
                raise HTTPException(409,'IMMUTABLE_PREDICTION_LAUNCH_RECEIPT')
            if approval['kind'] == 'PROSPECTIVE_EXACT_INPUT_TRANSFER':
                raise HTTPException(409,'SIGNED_EXACT_TRANSFER_DECISION_REQUIRED')
            if approval['kind'] == 'PROSPECTIVE_SCIENTIFIC_INPUT_REVIEW':
                raise HTTPException(409,'INDEPENDENT_SCIENTIFIC_REVIEW_REQUIRED')
            if approval['kind'] == 'RESEARCH_EXECUTION_ROOT':
                from .research_execution import decide_research_root_approval
                return decide_research_root_approval(conn, approval_id, decision=body.decision, reason=body.reason)
            if approval['kind'] in {'CLOUD_D2_EXECUTION', 'GPU_RESEARCH_SCOPE'}:
                from .cloud_approvals import decide_cloud_approval
                from .cloud_runtime import CloudDisabled
                try:
                    return decide_cloud_approval(conn, approval_id, decision=body.decision, reason=body.reason)
                except CloudDisabled as error:
                    raise HTTPException(409, str(error)) from None
            approval = conn.execute('SELECT * FROM approvals WHERE id=%s FOR UPDATE', (approval_id,)).fetchone()
            if approval['status'] != 'PENDING':
                raise HTTPException(409, 'APPROVAL_ALREADY_DECIDED')
            # UI approval alone never unlocks an unavailable external adapter.
            return conn.execute('UPDATE approvals SET status=%s,decision=%s WHERE id=%s RETURNING *',
                                ('APPROVED' if body.decision == 'APPROVE' else 'REJECTED', json_value(body.model_dump()), approval_id)).fetchone()
        return await mutate(request, operation)

    @app.get('/api/v1/exports')
    def exports(run_id: UUID | None = None):
        return list_query("SELECT id,run_id,kind,sha256,size_bytes,media_type,created_at FROM artifacts WHERE (kind='EXPORT' OR kind LIKE 'REPORT_%%')" + (' AND run_id=%s' if run_id else '') + ' ORDER BY created_at DESC', (run_id,) if run_id else ())

    @app.post('/api/v1/runs/{run_id}/exports')
    @app.post('/api/v1/exports')
    async def export(body: ExportRequest, request: Request, run_id: UUID | None = None):
        if run_id is not None and run_id != body.run_id:
            raise HTTPException(422, 'RUN_EXPORT_ID_MISMATCH')
        def operation(conn):
            run = get_run(conn, body.run_id, lock=True)
            if run['status'] != 'COMPLETED' and run['recipe'] != SCIENCE_RECIPE:
                raise HTTPException(409, 'COMPLETE_VERIFIED_RUN_REQUIRED')
            try:
                rows = create_exports(conn, run, body.formats)
            except (ValueError, OSError):
                raise HTTPException(409, 'EXPORT_ARTIFACT_INTEGRITY_FAILURE')
            event(conn, run['id'], 'EXPORT_CREATED', {'artifact_ids': [str(row['id']) for row in rows], 'formats': body.formats})
            for row in rows:
                row.pop('relative_path', None)
                row['download_url'] = f"/api/v1/artifacts/{row['id']}/download"
            return {'items': rows, 'package_type': 'WORKFLOW_STATUS_PACKAGE' if run['recipe']==SCIENCE_RECIPE and run['status']!='COMPLETED' else 'EVIDENCE_PACKAGE'}
        return await mutate(request, operation)

    @app.get('/api/v1/artifacts')
    def artifacts(run_id: UUID):
        return list_query('SELECT id,run_id,execution_id,kind,sha256,size_bytes,media_type,created_at FROM artifacts WHERE run_id=%s ORDER BY created_at', (run_id,))

    @app.get('/api/v1/artifacts/{artifact_id}')
    def artifact_detail(artifact_id: UUID):
        with app.state.db.transaction() as conn:
            row = conn.execute('SELECT * FROM artifacts WHERE id=%s', (artifact_id,)).fetchone()
            if not row:
                raise HTTPException(404, 'ARTIFACT_NOT_FOUND')
            row['filename'] = Path(row.pop('relative_path')).name
            row['download_url'] = f'/api/v1/artifacts/{artifact_id}/download'
            return serializable(row)

    @app.get('/api/v1/artifacts/{artifact_id}/download')
    def download(artifact_id: UUID):
        with app.state.db.transaction() as conn:
            row = conn.execute('SELECT * FROM artifacts WHERE id=%s', (artifact_id,)).fetchone()
        if not row:
            raise HTTPException(404, 'ARTIFACT_NOT_FOUND')
        try:
            data = verified_bytes(row)
        except (OSError, ValueError):
            raise HTTPException(409, 'ARTIFACT_INTEGRITY_FAILURE')
        suffix = Path(row['relative_path']).suffix
        return Response(data, media_type=row['media_type'], headers={
            'Content-Disposition': f'attachment; filename="{artifact_id}{suffix}"', 'X-Content-SHA256': row['sha256']})

    from .research_views import create_research_router
    from .research_management import router as management_router
    from .research_task_views import router as research_tasks_router
    from .screening_csv import screening_source_router
    from .scientific_preflight import router as scientific_preflight_router
    app.include_router(scientific_preflight_router(app.state.db,mutate))
    app.include_router(management_router(app.state.db,mutate))
    app.include_router(research_tasks_router(app.state.db,mutate))
    app.include_router(screening_source_router(app.state.db),prefix='/api/v1')
    app.include_router(create_research_router(app.state.db, mutate))
    from .historical_derivative_views import create_historical_derivative_router
    app.include_router(create_historical_derivative_router(app.state.db))
    from .accepted_derivative_views import create_accepted_derivative_router
    app.include_router(create_accepted_derivative_router(app.state.db))
    from .minimal_loop import create_minimal_loop_router
    app.include_router(create_minimal_loop_router(app.state.db))
    from .source_authority_registry import create_source_authority_router
    app.include_router(create_source_authority_router(app.state.db, mutate))
    from .target_annotation_registry import create_target_annotation_router
    app.include_router(create_target_annotation_router(app.state.db, mutate))
    from .target_annotation_tasks import create_target_annotation_task_router
    app.include_router(create_target_annotation_task_router(app.state.db, mutate))
    from .external_handoffs import create_external_handoff_router
    app.include_router(create_external_handoff_router(app.state.db, mutate))
    from .structure_exports import create_structure_export_router
    app.include_router(create_structure_export_router(app.state.db, mutate))
    from .protein_target_registry import create_protein_target_registry_router
    app.include_router(create_protein_target_registry_router(app.state.db, mutate))
    from .research_execution import mount_research_execution_routes
    mount_research_execution_routes(app, mutate)
    from .research_compiler import mount_research_compiler_routes
    from .prospective_protocols import create_protocol_router
    from .prospective_inputs import create_source_router
    from .preflight_structure import structure_router
    from .prospective_review_import import create_signed_review_router
    app.include_router(create_signed_review_router(app.state.db,mutate))
    app.include_router(create_source_router(mutate))
    app.include_router(structure_router(mutate))
    app.include_router(create_protocol_router(app.state.db, mutate))
    from .prospective_execution import create_execution_router
    app.include_router(create_execution_router(app.state.db, mutate))
    from .prospective_batch import create_launch_router
    app.include_router(create_launch_router(app.state.db, mutate))
    from .portfolio_reports import create_reports_router
    app.include_router(create_reports_router(app.state.db, mutate))
    mount_research_compiler_routes(app, mutate)
    from .launch_readiness import mount_launch_readiness_routes
    mount_launch_readiness_routes(app, mutate)
    from .evaluation_plans import create_evaluation_plan_router
    app.include_router(create_evaluation_plan_router(app.state.db, mutate))
    from .candidate_selection import create_selection_router
    from .candidate_target_pairs import create_pair_router
    app.include_router(create_pair_router(app.state.db, mutate))
    from .prospective_screening import create_screening_router
    app.include_router(create_screening_router(app.state.db,mutate))
    app.include_router(create_selection_router(app.state.db, mutate))
    from .optimization_portfolio import create_portfolio_router
    app.include_router(create_portfolio_router(app.state.db, mutate))
    from .provider_config import mount_provider_routes
    mount_provider_routes(app, mutate)
    from .syncraft_dispatch import mount_syncraft_routes
    mount_syncraft_routes(app, mutate)
    from .syncraft_batch import mount_batch_routes
    mount_batch_routes(app, mutate)
    from .molecular_exports import create_molecular_export_router
    app.include_router(create_molecular_export_router(app.state.db, mutate))
    from .comparison_registry import create_comparison_router
    app.include_router(create_comparison_router(app.state.db, mutate))
    from .historical_evidence_import import create_historical_router
    app.include_router(create_historical_router(app.state.db, mutate))
    # Existing Next.js server proxies this API. No second frontend build tree.
    return app


app = create_app()
