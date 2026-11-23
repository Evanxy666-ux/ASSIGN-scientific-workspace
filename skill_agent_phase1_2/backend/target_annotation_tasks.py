"""One approved public-ID annotation task on the existing durable worker queue.

No molecule, free query, URL, credential or caller-supplied success status crosses
this API. Registered capture replay is local and never claims a new acquisition.
"""
import hashlib
import json
import re
import threading
from pathlib import PurePosixPath
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from . import queue
from .artifacts import register, verified_bytes
from .db import new_id, json_value, event, serializable
from .target_annotation_registry import register_annotation_capture, load_annotation_artifact
from ..execution_context import PLATFORM_ROOT, source_manifest_hash
from ..run_paths import guarded
from ..scientific.contracts import canonical_json, digest
from ..scientific.target_annotation_sources import capture_annotations, validate_capture, public_query, requests_for

RECIPE = CAPABILITY = 'PUBLIC_TARGET_ANNOTATION_V1'
EVIDENCE_SCOPE = 'PUBLIC_TARGET_ANNOTATION'
VERSION = 'PublicTargetAnnotationTask-1.0'


class AnnotationTaskCreate(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)
    target_policy_id: Annotated[str, Field(min_length=1,max_length=160,pattern=r'^[A-Za-z0-9_.:-]+$')]
    source: Literal['UniProt','Reactome']
    approval_id: UUID | None = None


def policy_query(conn, research_id, policy_id, source):
    research = conn.execute('SELECT * FROM researches WHERE id=%s',(research_id,)).fetchone()
    if not research:
        raise HTTPException(404,'RESEARCH_NOT_FOUND')
    policy = conn.execute('SELECT * FROM target_policies WHERE id=%s',(policy_id,)).fetchone()
    if (not policy or policy['status'] != 'APPROVED' or not policy['version']
            or policy['policy'].get('research_id') != str(research_id)):
        raise ValueError('APPROVED_TARGET_POLICY_IN_RESEARCH_REQUIRED')
    query = public_query(source,[policy['target_accession']],species_taxid=policy['policy'].get('species_taxid'),
                         species_name=policy['policy'].get('species_name'))
    policy_hash = digest({k:policy[k] for k in ('id','version','target_accession','status','policy')})
    return query, policy_hash


def approval_scope(research_id, policy_id, policy_sha256, query, *, mode, capture_artifact_id=None, capture_artifact_sha256=None):
    """Trusted preparation helper; does not create or approve anything."""
    if mode not in {'PUBLIC_FETCH','REGISTERED_CAPTURE_REPLAY'}:
        raise ValueError('ANNOTATION_ACQUISITION_MODE_REQUIRED')
    return {'schema_version':VERSION,'research_id':str(research_id),'target_policy_id':policy_id,
        'target_policy_sha256':policy_sha256,'source':query['source'],'query_sha256':digest(query),
        'destinations':sorted({r['url'].split('/')[2] for r in requests_for(query)}),'mode':mode,
        'capture_artifact_id':str(capture_artifact_id) if capture_artifact_id else None,
        'capture_artifact_sha256':capture_artifact_sha256}


def registered_capture(conn, research_id, identifier, expected_hash, query):
    row = conn.execute("""SELECT a.* FROM artifacts a JOIN runs r ON r.id=a.run_id
        WHERE a.id=%s AND r.research_id=%s AND a.kind='TARGET_ANNOTATION_CAPTURE'""",(UUID(identifier),research_id)).fetchone()
    if not row or row['sha256'] != expected_hash:
        raise ValueError('EXACT_REGISTERED_CAPTURE_IN_RESEARCH_REQUIRED')
    capture = validate_capture(json.loads(verified_bytes(row)))
    if capture['query'] != query or capture['snapshot']['manifest']['acquisition_status'] != 'PUBLIC_SOURCE_RESPONSE_CAPTURED':
        raise ValueError('REGISTERED_PUBLIC_CAPTURE_QUERY_REQUIRED')
    prefix = str(PurePosixPath(row['relative_path']).parent)+'/%'
    snapshots = conn.execute("""SELECT id FROM artifacts WHERE run_id=%s AND execution_id=%s
        AND kind='TARGET_ANNOTATION_SNAPSHOT' AND relative_path LIKE %s""",(row['run_id'],row['execution_id'],prefix)).fetchall()
    if len(snapshots) != 1:
        raise ValueError('EXACT_CAPTURE_SNAPSHOT_CHAIN_REQUIRED')
    snapshot, _ = load_annotation_artifact(conn,research_id,snapshots[0]['id'])
    if snapshot != capture['snapshot']:
        raise ValueError('CAPTURE_NORMALIZATION_BINDING_DRIFT')
    return capture


def task_binding(conn, research_id, body):
    query, policy_hash = policy_query(conn,research_id,body.target_policy_id,body.source)
    if body.approval_id is None:
        raise ValueError('EXACT_PUBLIC_TARGET_ANNOTATION_APPROVAL_REQUIRED')
    approval = conn.execute('SELECT a.* FROM approvals a JOIN runs r ON r.id=a.run_id WHERE a.id=%s AND r.research_id=%s',
                            (body.approval_id,research_id)).fetchone()
    if (not approval or approval['kind'] != 'PUBLIC_TARGET_ANNOTATION' or approval['status'] != 'APPROVED'
            or (approval.get('decision') or {}).get('decision') != 'APPROVE'):
        raise ValueError('EXACT_PUBLIC_TARGET_ANNOTATION_APPROVAL_REQUIRED')
    scope = approval['scope']
    expected = approval_scope(research_id,body.target_policy_id,policy_hash,query,mode=scope.get('mode'),
        capture_artifact_id=scope.get('capture_artifact_id'),capture_artifact_sha256=scope.get('capture_artifact_sha256'))
    if scope != expected:
        raise ValueError('EXACT_PUBLIC_TARGET_ANNOTATION_SCOPE_REQUIRED')
    if scope['mode'] == 'PUBLIC_FETCH':
        if scope['capture_artifact_id'] is not None or scope['capture_artifact_sha256'] is not None:
            raise ValueError('FETCH_SCOPE_CANNOT_OVERRIDE_CAPTURE')
    else:
        registered_capture(conn,research_id,scope['capture_artifact_id'],scope['capture_artifact_sha256'],query)
    return {**scope,'approval_id':str(body.approval_id),'query':query,
            'private_material_sent':False,'new_prediction_performed':False,'enrichment_performed':False}


def _reason(error):
    text = str(error)
    return text if re.fullmatch(r'[A-Z][A-Z0-9_]{0,159}',text) else 'ANNOTATION_SOURCE_OR_BINDING_REQUIRES_REVIEW'


def enqueue_target_annotation(conn, research_id, body):
    try:
        binding = task_binding(conn,research_id,body)
    except (ValueError,KeyError,TypeError,OSError,AttributeError) as error:
        return {'status':'HOLD','hold_reasons':[_reason(error)],'task_created':False,'network_request_performed':False}
    conn.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',('target-annotation:'+str(body.approval_id),))
    old = conn.execute('SELECT * FROM target_annotation_tasks WHERE approval_id=%s',(body.approval_id,)).fetchone()
    if old:
        if old['binding_sha256'] != digest(binding) or old['binding'] != binding:
            raise HTTPException(409,'ANNOTATION_APPROVAL_ALREADY_BOUND')
        return public_task(conn,old)
    run_id, task_id, execution_id = new_id(),new_id(),new_id()
    parameters = {'annotation_task_version':VERSION,'binding_sha256':digest(binding),'mode':binding['mode']}
    conn.execute('''INSERT INTO runs(id,research_id,target_policy_id,recipe,evidence_scope,status,execution_id,
        source_manifest_sha256,parameters) VALUES(%s,%s,%s,%s,%s,'QUEUED',%s,%s,%s)''',
        (run_id,research_id,body.target_policy_id,RECIPE,EVIDENCE_SCOPE,execution_id,source_manifest_hash(),json_value(parameters)))
    conn.execute('''INSERT INTO tasks(id,run_id,node_key,kind,status,execution_id,parameters,required_capability)
        VALUES(%s,%s,'target_annotations.acquire',%s,'QUEUED',%s,%s,%s)''',
        (task_id,run_id,RECIPE,execution_id,json_value(parameters),CAPABILITY))
    row = conn.execute('''INSERT INTO target_annotation_tasks(approval_id,research_id,run_id,task_id,binding_sha256,binding)
        VALUES(%s,%s,%s,%s,%s,%s) RETURNING *''',(body.approval_id,research_id,run_id,task_id,digest(binding),json_value(binding))).fetchone()
    event(conn,run_id,'PUBLIC_TARGET_ANNOTATION_QUEUED',{'source':body.source,'mode':binding['mode'],
        'query_sha256':digest(binding['query']),'network_request_performed':False,'new_prediction_performed':False})
    return public_task(conn,row)


def public_task(conn, row):
    task = conn.execute('SELECT status,error_code,result FROM tasks WHERE id=%s',(row['task_id'],)).fetchone()
    return serializable({'schema_version':VERSION,'run_id':row['run_id'],'task_id':row['task_id'],
        'approval_id':row['approval_id'],'binding_sha256':row['binding_sha256'],'source':row['binding']['source'],
        'mode':row['binding']['mode'],'query':row['binding']['query'],'status':task['status'],
        'error_code':task['error_code'],'result':task['result'],'task_created':True,
        'automatic_retry':False,'new_prediction_performed':False})


def _save(conn, task, content, kind):
    data = canonical_json(content).encode('utf8')
    folder = guarded(PLATFORM_ROOT/'annotation_tasks'/str(task['run_id']))
    folder.mkdir(parents=True,exist_ok=True)
    path = guarded(folder/(hashlib.sha256(data).hexdigest()+'.json'))
    if path.exists():
        if path.read_bytes() != data:
            raise ValueError('ANNOTATION_TASK_ARTIFACT_IMMUTABILITY_FAILURE')
    else:
        with path.open('xb') as stream:stream.write(data)
    return register(conn,task['run_id'],task['execution_id'],path,kind)


class _Heartbeat:
    """Maintain only active bounded GET work; no transaction spans network I/O."""
    def __init__(self, db, task):
        self.db,self.task = db,task
        self.stop,self.lost = threading.Event(),threading.Event()
    def __enter__(self):
        def beat():
            while not self.stop.wait(self.db.settings.heartbeat_seconds):
                try:
                    if not queue.heartbeat(self.db,self.task):self.lost.set();return
                except Exception:self.lost.set();return
        self.thread=threading.Thread(target=beat,daemon=True);self.thread.start();return self
    def check(self,conn):
        if self.lost.is_set():raise queue.LostLease('ANNOTATION_LEASE_LOST')
        queue.fenced(conn,self.task)
    def __exit__(self,*args):
        self.stop.set();self.thread.join(timeout=2)


def execute_target_annotation_task(db, task):
    if not queue.boundary(db,task,'target_annotations.acquire'):
        return
    try:
        with db.transaction() as conn:
            queue.fenced(conn,task)
            run = conn.execute('SELECT * FROM runs WHERE id=%s',(task['run_id'],)).fetchone()
            row = conn.execute('SELECT * FROM target_annotation_tasks WHERE task_id=%s AND run_id=%s',
                               (task['id'],task['run_id'])).fetchone()
            if (not row or run['recipe'] != RECIPE or run['evidence_scope'] != EVIDENCE_SCOPE
                    or row['research_id'] != run['research_id'] or task['kind'] != RECIPE
                    or task['required_capability'] != CAPABILITY or task['node_key'] != 'target_annotations.acquire'
                    or run['target_policy_id'] != row['binding']['target_policy_id']
                    or task['execution_id'] != run['execution_id'] or task['parameters'] != run['parameters']
                    or task['parameters'] != {'annotation_task_version':VERSION,'binding_sha256':row['binding_sha256'],'mode':row['binding']['mode']}
                    or digest(row['binding']) != row['binding_sha256']
                    or task['parameters'].get('binding_sha256') != row['binding_sha256']
                    or source_manifest_hash() != run['source_manifest_sha256']):
                raise ValueError('ANNOTATION_TASK_BINDING_DRIFT')
            try:
                binding = task_binding(conn,row['research_id'],AnnotationTaskCreate(
                    target_policy_id=row['binding']['target_policy_id'],source=row['binding']['source'],approval_id=row['approval_id']))
            except (ValueError,KeyError,TypeError,OSError,AttributeError) as error:
                queue.finish(conn,task,'HOLD',_reason(error),{'stage':'binding','automatic_retry':False,'network_request_performed':False})
                return
            if binding != row['binding']:
                raise ValueError('ANNOTATION_TASK_APPROVAL_OR_POLICY_DRIFT')
            # A consumed approval cannot repeat GET, even after explicit generic retry.
            prior = conn.execute("SELECT id FROM artifacts WHERE run_id=%s AND kind='TARGET_ANNOTATION_TASK_INTENT'",
                                 (task['run_id'],)).fetchone()
            if prior:
                queue.finish(conn,task,'NEEDS_REVIEW','ANNOTATION_PRIOR_INTENT_NO_AUTOMATIC_REFETCH')
                return
            _save(conn,task,{'schema_version':VERSION,'binding_sha256':row['binding_sha256'],
                'mode':binding['mode'],'approval_id':str(row['approval_id']),'automatic_retry':False},'TARGET_ANNOTATION_TASK_INTENT')
        with _Heartbeat(db,task) as lease:
            if binding['mode'] == 'REGISTERED_CAPTURE_REPLAY':
                with db.transaction() as conn:
                    lease.check(conn)
                    capture=registered_capture(conn,row['research_id'],binding['capture_artifact_id'],binding['capture_artifact_sha256'],binding['query'])
            else:
                with db.transaction() as conn:lease.check(conn)
                authorization={'approval_id':str(row['approval_id']),'status':'APPROVED','scope':{
                    'kind':'PUBLIC_TARGET_ANNOTATION_FETCH','query_sha256':digest(binding['query']),'destinations':binding['destinations']}}
                capture=capture_annotations(binding['query'],authorization=authorization)
            with db.transaction() as conn:
                lease.check(conn)
                saved=register_annotation_capture(conn,task['run_id'],capture)
                fetched=binding['mode']=='PUBLIC_FETCH'
                result={'schema_version':VERSION,'status':'PUBLIC_CAPTURE_REGISTERED' if fetched else 'REGISTERED_CAPTURE_REPLAY_COMPLETED',
                    'mode':binding['mode'],'binding_sha256':row['binding_sha256'],'source':binding['source'],
                    'snapshot_artifact_id':saved['snapshot_artifact']['id'],'capture_artifact_id':saved['capture_artifact']['id'],
                    'raw_response_artifact_ids':[a['id'] for a in saved['raw_response_artifacts']],
                    'capture_sha256':saved['capture_sha256'],'original_acquisition_status':saved['acquisition_status'],
                    'source_capture_artifact_id':binding['capture_artifact_id'],
                    'new_annotation_fetched':fetched,'network_request_performed':fetched,'new_prediction_performed':False,
                    'enrichment_performed':False,'new_offtarget_discovery':False,'automatic_retry':False}
                artifact=_save(conn,task,result,'TARGET_ANNOTATION_TASK_RESULT')
                queue.finish(conn,task,'COMPLETED',result={**result,'artifact_id':str(artifact['id'])})
    except queue.LostLease:
        raise
    except (ValueError,KeyError,TypeError,OSError,AttributeError,RuntimeError) as error:
        with db.transaction() as conn:
            queue.finish(conn,task,'NEEDS_REVIEW',_reason(error),{'stage':'capture_or_registration','error_class':type(error).__name__,
                'automatic_retry':False,'new_prediction_performed':False})


def create_target_annotation_task_router(db, mutate):
    router=APIRouter(prefix='/api/v1')
    @router.post('/researches/{research_id}/target-annotation-tasks')
    async def create(research_id:UUID,body:AnnotationTaskCreate,request:Request):
        return await mutate(request,lambda conn:enqueue_target_annotation(conn,research_id,body),offload=True)
    @router.get('/researches/{research_id}/target-annotation-tasks')
    def listing(research_id:UUID):
        with db.transaction() as conn:
            conn.execute('SET TRANSACTION READ ONLY')
            if not conn.execute('SELECT id FROM researches WHERE id=%s',(research_id,)).fetchone():
                raise HTTPException(404,'RESEARCH_NOT_FOUND')
            rows=conn.execute('SELECT * FROM target_annotation_tasks WHERE research_id=%s ORDER BY created_at,run_id',(research_id,)).fetchall()
            return {'items':[public_task(conn,row) for row in rows],'network_request_performed':False}
    return router
