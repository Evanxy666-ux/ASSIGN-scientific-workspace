"""Register exact annotation source artifacts; HTTP only reads registered data."""
import base64
import hashlib
import json
from pathlib import PurePosixPath
import re
from uuid import UUID
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from .artifacts import register, verified_bytes
from .db import serializable
from ..execution_context import PLATFORM_ROOT
from ..run_paths import guarded
from ..scientific.contracts import canonical_json, digest
from ..scientific.target_annotation_sources import validate_capture, public_query
from ..scientific.pathway_analysis import load_annotation_snapshot, annotate_targets


def register_annotation_capture(conn, run_id, capture, *, allow_synthetic=False):
    """Trusted caller only; no HTTP caller can self-author an execution receipt."""
    validate_capture(capture)
    if capture['snapshot']['manifest']['acquisition_status']!='PUBLIC_SOURCE_RESPONSE_CAPTURED' and not allow_synthetic:
        raise ValueError('SYNTHETIC_ANNOTATIONS_NOT_PRODUCTION_EVIDENCE')
    run=conn.execute('SELECT * FROM runs WHERE id=%s',(run_id,)).fetchone()
    if not run:
        raise ValueError('REGISTERED_RUN_REQUIRED')
    folder=guarded(PLATFORM_ROOT/'target_annotation_sources'/capture['capture_sha256'])
    folder.mkdir(parents=True,exist_ok=True)
    def save(content,kind):
        sha=hashlib.sha256(content).hexdigest()
        path=guarded(folder/(sha+'.json'))
        if path.exists():
            if path.read_bytes()!=content:
                raise ValueError('IMMUTABLE_ANNOTATION_SOURCE_CONFLICT')
        else:
            with path.open('xb') as stream: stream.write(content)
        return register(conn,run_id,run['execution_id'],path,kind)
    raw=[save(base64.b64decode(r['raw_base64'],validate=True),'TARGET_ANNOTATION_RAW_RESPONSE') for r in capture['responses']]
    snapshot=save(canonical_json({'content_base64':capture['normalized_base64'],
        'manifest':capture['snapshot']['manifest']}).encode('utf8'),'TARGET_ANNOTATION_SNAPSHOT')
    receipt=save(canonical_json(capture).encode('utf8'),'TARGET_ANNOTATION_CAPTURE')
    return serializable({'snapshot_artifact':snapshot,'capture_artifact':receipt,'raw_response_artifacts':raw,
        'capture_sha256':capture['capture_sha256'],'new_prediction_performed':False,
        'acquisition_status':capture['snapshot']['manifest']['acquisition_status']})


def load_annotation_artifact(conn,research_id,artifact_id):
    row=conn.execute('''SELECT a.* FROM artifacts a JOIN runs r ON r.id=a.run_id
        WHERE a.id=%s AND r.research_id=%s AND a.kind='TARGET_ANNOTATION_SNAPSHOT' ''',(artifact_id,research_id)).fetchone()
    if not row:
        raise ValueError('REGISTERED_ANNOTATION_ARTIFACT_IN_RESEARCH_REQUIRED')
    envelope=json.loads(verified_bytes(row))
    if envelope['manifest'].get('acquisition_status')!='PUBLIC_SOURCE_RESPONSE_CAPTURED':
        raise ValueError('SYNTHETIC_ANNOTATIONS_NOT_PRODUCTION_EVIDENCE')
    snapshot=load_annotation_snapshot(base64.b64decode(envelope['content_base64'],validate=True),manifest=envelope['manifest'])
    _registered_capture(conn,row,envelope)
    return snapshot,row


def _registered_capture(conn, snapshot_artifact, envelope):
    """Revalidate the registered raw/capture chain, not only normalized rows."""
    prefix=str(PurePosixPath(snapshot_artifact['relative_path']).parent) + '/%'
    captures=conn.execute('''SELECT * FROM artifacts WHERE run_id=%s AND execution_id=%s
        AND kind='TARGET_ANNOTATION_CAPTURE' AND relative_path LIKE %s ORDER BY id''',
        (snapshot_artifact['run_id'],snapshot_artifact['execution_id'],prefix)).fetchall()
    if len(captures)!=1:
        raise ValueError('ONE_REGISTERED_ANNOTATION_CAPTURE_REQUIRED')
    capture_artifact=captures[0]
    capture=validate_capture(json.loads(verified_bytes(capture_artifact)))
    if (capture['snapshot']['manifest']['acquisition_status']!='PUBLIC_SOURCE_RESPONSE_CAPTURED'
        or not capture['new_annotation_fetched']):
        raise ValueError('SYNTHETIC_ANNOTATIONS_NOT_PRODUCTION_EVIDENCE')
    expected={'content_base64':capture['normalized_base64'],'manifest':capture['snapshot']['manifest']}
    if expected!=envelope:
        raise ValueError('REGISTERED_ANNOTATION_CAPTURE_SNAPSHOT_MISMATCH')
    for response in capture['responses']:
        rows=conn.execute('''SELECT * FROM artifacts WHERE run_id=%s AND execution_id=%s
            AND kind='TARGET_ANNOTATION_RAW_RESPONSE' AND sha256=%s AND relative_path LIKE %s''',
            (snapshot_artifact['run_id'],snapshot_artifact['execution_id'],response['sha256'],prefix)).fetchall()
        if len(rows)!=1 or verified_bytes(rows[0])!=base64.b64decode(response['raw_base64'],validate=True):
            raise ValueError('REGISTERED_ANNOTATION_RAW_RESPONSE_REQUIRED')
    return capture_artifact,capture


def annotation_listing(conn,research_id,run_id=None):
    if not conn.execute('SELECT id FROM researches WHERE id=%s',(research_id,)).fetchone():
        raise HTTPException(404,'RESEARCH_NOT_FOUND')
    statement='''SELECT a.* FROM artifacts a JOIN runs r ON r.id=a.run_id
        WHERE r.research_id=%s AND a.kind='TARGET_ANNOTATION_SNAPSHOT' '''
    parameters=[research_id]
    if run_id:
        statement+=' AND a.run_id=%s'
        parameters.append(run_id)
    artifacts=conn.execute(statement+' ORDER BY a.run_id,a.id',parameters).fetchall()
    items=[]
    for artifact in artifacts:
        item={'artifact_id':str(artifact['id']),'run_id':str(artifact['run_id']),
            'artifact_sha256':artifact['sha256'],'capture_artifact_id':None,'status':'HOLD',
            'manifest':None,'query':None,'records':[],'missing_reason':None,
            'scientific_scope':'PUBLIC_TARGET_FUNCTIONAL_BACKGROUND',
            'query_binding_status':'REGISTERED_PUBLIC_ACCESSION_BACKGROUND',
            'new_annotation_fetched':False,'new_offtarget_discovery':False}
        try:
            envelope=json.loads(verified_bytes(artifact))
            capture_artifact,capture=_registered_capture(conn,artifact,envelope)
            item.update(status='SOURCE_BACKED_DESCRIPTIVE_ANNOTATION',manifest=capture['snapshot']['manifest'],
                query=capture['query'],records=capture['snapshot']['records'],
                capture_artifact_id=str(capture_artifact['id']),capture_sha256=capture['capture_sha256'],
                new_annotation_fetched=True)
            task = conn.execute('SELECT binding,binding_sha256 FROM target_annotation_tasks WHERE run_id=%s',(artifact['run_id'],)).fetchone()
            if task:
                mode = task['binding']['mode']
                if (digest(task['binding']) != task['binding_sha256'] or mode not in {'PUBLIC_FETCH','REGISTERED_CAPTURE_REPLAY'}
                    or task['binding']['query'] != capture['query']):
                    raise ValueError('REGISTERED_ANNOTATION_TASK_BINDING_DRIFT')
                item.update(acquisition_mode=mode,original_acquisition_status=capture['snapshot']['manifest']['acquisition_status'],
                    source_capture_artifact_id=task['binding'].get('capture_artifact_id'),
                    new_annotation_fetched=mode=='PUBLIC_FETCH',network_request_performed=mode=='PUBLIC_FETCH')
        except (ValueError,KeyError,TypeError,OSError) as error:
            message=str(error)
            item.update(status='HOLD',records=[],new_annotation_fetched=False,
                missing_reason=message if re.fullmatch(r'[A-Z0-9_]+',message) else 'REGISTERED_ANNOTATION_PROVENANCE_INVALID')
        items.append(item)
    return {'items':items,'merge_policy':'SEPARATE_REGISTERED_RUN_AND_SOURCE_ARTIFACTS',
        'selected_run_id':str(run_id) if run_id else None,'network_request_performed':False,
        'new_offtarget_discovery':False,'enrichment_performed':False,'pathway_activation_established':False,
        'new_prediction_performed':False}


class AnnotationFromArtifact(BaseModel):
    model_config=ConfigDict(extra='forbid')
    snapshot_artifact_id: UUID
    accessions: list[str]=Field(min_length=1,max_length=100)


def create_target_annotation_router(db,mutate):
    router=APIRouter(prefix='/api/v1')

    @router.get('/researches/{research_id}/target-annotations')
    def listing(research_id: UUID,run_id: UUID | None=None):
        with db.transaction() as conn:
            conn.execute('SET TRANSACTION READ ONLY')
            return annotation_listing(conn,research_id,run_id)

    @router.post('/researches/{research_id}/target-annotations/from-artifact')
    async def from_artifact(research_id: UUID,body: AnnotationFromArtifact,request: Request):
        def perform(conn):
            try:
                snapshot,artifact=load_annotation_artifact(conn,research_id,body.snapshot_artifact_id)
                manifest=snapshot['manifest']
                public_query(manifest['source'],body.accessions,species_taxid=manifest['species_taxid'],species_name=manifest['species_name'])
                result=annotate_targets(body.accessions,[snapshot],species_taxid=manifest['species_taxid'])
                return {**result,'source_artifact_id':str(artifact['id']),'source_artifact_sha256':artifact['sha256'],
                    'network_request_performed':False,'new_prediction_performed':False}
            except (ValueError,KeyError,TypeError,OSError) as error:
                raise HTTPException(409,str(error)) from None
        return await mutate(request,perform,offload=True)
    return router
