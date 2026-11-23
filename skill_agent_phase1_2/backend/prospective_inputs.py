"""Register original scientific input bytes for independent review on this instance."""
import base64
import hashlib
import json
import math
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal
from uuid import UUID, uuid5, NAMESPACE_URL

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field

from .artifacts import register
from .config import PLATFORM_ROOT
from .db import event, json_value
from .external_handoffs import Strict, assert_research
from ..execution_context import source_manifest_hash
from ..run_paths import guarded


class SourceUpload(Strict):
    role: Literal['uniprot','structure','construct','native_policy','mapping','msa_raw','msa_processed','d2_protocol']
    provenance: str = Field(min_length=1, max_length=512)
    content_base64: str = Field(min_length=4, max_length=8_000_000)


class LiteratureSourcePin(Strict):
    artifact_id: UUID
    sha256: str = Field(pattern=r'^[0-9a-f]{64}$')


def captured_uniprot(payload,target):
    from ..scientific.public_target import public_target_identity
    if payload.get('target_accession')!=target:
        return None
    url=f'https://rest.uniprot.org/uniprotkb/{target}.json'
    originals={}
    for record in payload.get('retrievals',[]):
        if record.get('service')!='uniprot' or record.get('url')!=url or record.get('status_code')!=200:
            continue
        try:
            raw=record['raw_response_text'].encode('utf8')
            sha=hashlib.sha256(raw).hexdigest()
            source=scientific_json(raw)
            identity=public_target_identity(source,target)
        except (KeyError,TypeError,ValueError,AttributeError):
            return None
        if sha!=record.get('sha256') or len(raw)!=record.get('bytes') or identity!=payload.get('public_target_identity'):
            return None
        originals[sha]=raw
    return next(iter(originals.values())) if len(originals)==1 else None


def import_literature_uniprot(conn,rid,body):
    from .independent_target_registry import artifact
    target=assert_research(conn,rid)['target_accession']
    try:
        entry,raw=artifact(conn,rid,body.model_dump(mode='json'),'PUBLIC_METADATA')
    except (ValueError,OSError):
        raise HTTPException(409,'REFERENCE_LITERATURE_RESULT_RECEIPT_REQUIRED') from None
    stored=conn.execute("""SELECT l.* FROM literature_results l JOIN runs r ON r.id=l.run_id
         WHERE l.run_id=%s AND r.research_id=%s AND r.recipe='LITERATURE_SEARCH'
           AND r.target_policy_id=%s AND r.parameters->>'public_target'=%s""",
         (entry['run_id'],rid,f'public-literature-{target}-v2',target)).fetchone()
    if not stored or stored['sha256']!=body.sha256 or scientific_json(raw)!=stored['payload']:
        raise HTTPException(409,'REFERENCE_LITERATURE_RESULT_RECEIPT_REQUIRED')
    original=captured_uniprot(stored['payload'],target)
    if not original:
        raise HTTPException(409,'VERIFIED_UNIPROT_SOURCE_BYTES_REQUIRED')
    return import_source(conn,rid,SourceUpload(role='uniprot',provenance=f'UniProt {target}; literature_result={body.artifact_id}; sha256={body.sha256}',
        content_base64=base64.b64encode(original).decode('ascii')))


EXTENSIONS = {'uniprot':'json','structure':'pdb','construct':'json','mapping':'json',
              'native_policy':'json','msa_raw':'csv','msa_processed':'npz','d2_protocol':'json'}


def unique_fields(pairs):
    record={}
    for key,value in pairs:
        if key in record:
            raise ValueError('Duplicate JSON field')
        record[key]=value
    return record


def invalid_number(_):
    raise ValueError('Non-finite JSON number')


def scientific_json(raw):
    def finite_number(text):
        value=float(text)
        if not math.isfinite(value):
            raise ValueError('Non-finite JSON number')
        return value
    return json.loads(raw,object_pairs_hook=unique_fields,parse_constant=invalid_number,parse_float=finite_number)


def original_bytes(upload):
    try:
        raw = base64.b64decode(upload.content_base64, validate=True)
        if not raw or not upload.provenance.strip():
            raise ValueError()
        extension = EXTENSIONS[upload.role]
        if extension == 'json' and not isinstance(scientific_json(raw), dict):
            raise ValueError()
        if extension in {'pdb','csv'} and '\x00' in raw.decode('utf-8-sig'):
            raise ValueError()
        if extension == 'npz' and not raw.startswith(b'PK\x03\x04'):
            raise ValueError()
    except (ValueError, RecursionError):
        raise HTTPException(422,'INVALID_SCIENTIFIC_INPUT_FILE') from None
    return raw


def import_source(conn, rid, upload):
    raw = original_bytes(upload)
    sha = hashlib.sha256(raw).hexdigest()
    source = upload.provenance.strip()
    run_id,execution_id,new = source_run(conn,rid,upload.role,sha,source,'UNREVIEWED_INPUT')
    folder = guarded(PLATFORM_ROOT/'prospective_inputs'/str(rid)/str(run_id))
    folder.mkdir(parents=True,exist_ok=True)
    path = guarded(folder/(upload.role+'.'+EXTENSIONS[upload.role]))
    store_bytes(path, raw)
    row = register(conn,run_id,execution_id,path,'PROSPECTIVE_SCIENTIFIC_INPUT')
    if new:
        event(conn,run_id,'UNREVIEWED_SCIENTIFIC_SOURCE_REGISTERED',{'role':upload.role,'sha256':sha})
    return {'artifact_id':str(row['id']),'sha256':sha,'role':upload.role,'size_bytes':len(raw),
            'scientific_status':'UNREVIEWED_INPUT','execution_authorized':False}


def study_input_policy(conn, rid, accession):
    """Scope input and ligand-only runs to their study without granting D2 eligibility."""
    policy='input-only-'+str(rid)
    conn.execute("""INSERT INTO target_policies(id,version,target_accession,status,policy)
        VALUES(%s,'1',%s,'INPUT_ONLY',%s) ON CONFLICT(id) DO NOTHING""",
        (policy,accession,json_value({'research_id':str(rid),'purpose':'SOURCE_REGISTRATION'})))
    return policy


def source_run(conn,rid,role,sha,provenance,status):
    research=assert_research(conn,rid)
    namespace='assign:prospective-input:'+str(rid)
    identity=json.dumps([role,sha,provenance],ensure_ascii=False)
    run_id=uuid5(NAMESPACE_URL,namespace+':'+identity)
    execution_id=uuid5(run_id,'source-registration')
    conn.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',(namespace,))
    policy=study_input_policy(conn,rid,research['target_accession'])
    new=conn.execute("""INSERT INTO runs(id,research_id,target_policy_id,recipe,evidence_scope,status,
        execution_id,source_manifest_sha256,parameters) VALUES(%s,%s,%s,'PROSPECTIVE_INPUT',
        'LOCAL_EVALUATION_PREFLIGHT','COMPLETED',%s,%s,%s) ON CONFLICT(id) DO NOTHING RETURNING id""",
        (run_id,rid,policy,execution_id,source_manifest_hash(),json_value({'role':role,
        'sha256':sha,'provenance':provenance,'scientific_status':status}))).fetchone()
    return run_id,execution_id,bool(new)


def store_bytes(path,raw):
    folder=path.parent
    if not path.exists():
        with NamedTemporaryFile(dir=folder,delete=False) as temp:
            pending = guarded(Path(temp.name))
        try:
            with pending.open('wb') as temp:
                temp.write(raw)
                temp.flush()
                os.fsync(temp.fileno())
            # The study lock serializes writers. Rename exposes only complete input bytes.
            pending.rename(path)
        finally:
            pending.unlink(missing_ok=True)
    if path.read_bytes() != raw:
        raise HTTPException(409,'IMMUTABLE_SCIENTIFIC_SOURCE_DRIFT')


def create_source_router(mutate):
    from .scientific_preflight import record_evidence_change
    router=APIRouter(prefix='/api/v1/researches/{research_id}/prospective-protocols')

    @router.post('/sources')
    async def upload(research_id:UUID,body:SourceUpload,request:Request):
        return await mutate(request,lambda conn:record_evidence_change(conn,research_id,
            lambda:import_source(conn,research_id,body)),offload=True)

    @router.post('/sources/from-literature')
    async def use_registered_source(research_id:UUID,body:LiteratureSourcePin,request:Request):
        return await mutate(request,lambda conn:record_evidence_change(conn,research_id,
            lambda:import_literature_uniprot(conn,research_id,body)),offload=True)

    return router
