"""Read an identified parent's mapped preview, then register a reviewed local B catalog."""
import json
import os
from pathlib import Path
import subprocess
import sys
from importlib.util import find_spec
from typing import Literal
from uuid import UUID

from fastapi import HTTPException, Request
from pydantic import Field

from .artifacts import register
from .config import PROJECT
from .db import event, json_value, new_id
from .external_handoffs import Strict, registered_molecule, identity_blockers
from .provider_config import _body, _persist
from ..execution_context import execution_context, source_manifest_hash
from ..scientific.contracts import digest


class ReviewedSites(Strict):
    source_run_id: UUID
    review_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    editable_maps: list[int] = Field(min_length=1, max_length=16)
    protected_maps: list[int] = Field(max_length=512)
    rule: Literal['TERMINAL_HALOGEN_TO_EXPLICIT_H_V1']


def _source(conn, rid, mid, source_run=None):
    m = registered_molecule(conn, rid, mid)
    if identity_blockers(conn, m):
        raise HTTPException(409, 'REGISTERED_PARENT_IDENTITY_QC_REQUIRED')
    params = [rid, m['batch_id']]
    query = 'SELECT id FROM runs WHERE research_id=%s AND input_batch_id=%s'
    if source_run:
        query += ' AND id=%s'
        params.append(source_run)
    r = conn.execute(query+' ORDER BY created_at,id LIMIT 1', params).fetchone()
    if not r:
        raise HTTPException(409, 'PARENT_SOURCE_RUN_AND_INPUT_BATCH_REQUIRED')
    ident = m['identity']
    return {'research_id':str(rid), 'parent_id':str(mid), 'source_run_id':str(r['id']),
            'source_record_id':str(m['source_record_id']), 'input_sha256':m['input_sha256'],
            'registry_identity_hash':ident['identity_hash'],'full_inchikey':ident['full_inchikey'],
            'canonical_isomeric_smiles':ident['canonical_isomeric_smiles']}


def _known(conn):
    rows = conn.execute("""SELECT identity->>'full_inchikey' AS key FROM molecules
        WHERE identity_status='REGISTERED_AS_REPRESENTED' AND identity ? 'full_inchikey'
        AND NOT EXISTS (SELECT 1 FROM runs WHERE input_batch_id=molecules.batch_id
                        AND parameters->>'catalog_candidates_only'='true')
        UNION SELECT payload->'product_identity'->>'full_inchikey' FROM derivative_records
        WHERE payload->>'status' IN ('QUALIFIED_FOR_EVALUATION','DUPLICATE_IDENTITY')""").fetchall()
    return sorted({digest(r['key']) for r in rows if r['key']})


def _invoke(request):
    runtime = os.environ.get('ASSIGN_RDKIT_PYTHON') or (
        sys.executable if find_spec('rdkit') else os.environ.get('ASSIGN_RDKIT_PYTHON', ''))
    path = Path(runtime)
    if not path.is_absolute() or not path.is_file():
        raise HTTPException(409, 'LOCAL_RDKIT_ENVIRONMENT_REQUIRED')
    try:
        p = subprocess.run([str(path), '-B', '-m', 'skill_agent_phase1_2.scientific.parent_edit_catalog'],
                           input=json.dumps(request, allow_nan=False).encode('utf8'), cwd=PROJECT,
                           capture_output=True, timeout=60, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        output = json.loads(p.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        raise HTTPException(409, 'LOCAL_PARENT_CATALOG_COMPILATION_UNAVAILABLE') from None
    if p.returncode or output.get('error'):
        raise HTTPException(422, output.get('error', 'INVALID_REVIEWED_PARENT_CATALOG'))
    return output


def _publish(conn, source, review):
    from .syncraft_batch import CATALOG_KIND, catalog_dto, registered_catalog
    known = _known(conn)
    request_sha = digest({'source':source, 'review':review, 'registry_index':digest(known)})
    conn.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', ('parent-catalog:'+request_sha,))
    previous = conn.execute("""SELECT a.id FROM runs r JOIN artifacts a ON a.run_id=r.id
        AND a.execution_id=r.execution_id WHERE r.research_id=%s AND r.parameters->>'catalog_request_sha256'=%s
        AND a.kind=%s""", (source['research_id'], request_sha, CATALOG_KIND)).fetchone()
    if previous:
        return catalog_dto(conn, *registered_catalog(conn, previous['id'], source['research_id']))
    result = _invoke({'action':'BUILD','source':source,'review':review,'known_keys':known})
    catalog = result['catalog']
    policy = {'schema':'assign.parent_edit_catalog.v2', 'purpose':'REVIEWED_PARENT_LOCAL_B_ENUMERATION',
              'rule':review['rule'],'external_execution_authorized':False}
    conn.execute("""INSERT INTO target_policies(id,version,target_accession,status,policy) VALUES
        ('parent-edit-catalog-v2','2.0','ANY','LOCAL_CHEMISTRY_ONLY',%s) ON CONFLICT(id) DO NOTHING""",
        (json_value(policy),))
    saved = conn.execute("SELECT * FROM target_policies WHERE id='parent-edit-catalog-v2'").fetchone()
    if (saved['policy'] != policy or saved['target_accession'] != 'ANY' or saved['version'] != '2.0'
            or saved['status'] != 'LOCAL_CHEMISTRY_ONLY'):
        raise HTTPException(409, 'REVIEWED_PARENT_CATALOG_POLICY_CONFLICT')
    run_id, execution_id = new_id(), new_id()
    params = {'catalog_only':True,'new_model_generation':False,'new_derivative_registered':False,
              'catalog_request_sha256':request_sha, 'source_binding':catalog['source_binding'],
              'external_submission_authorized':False}
    run = conn.execute("""INSERT INTO runs(id,research_id,target_policy_id,recipe,evidence_scope,status,execution_id,
        source_manifest_sha256,parameters) VALUES(%s,%s,'parent-edit-catalog-v2','SYNCRAFT_CATALOG',
        'GENERATION_PROPOSAL','COMPLETED',%s,%s,%s) RETURNING *""",
        (run_id, source['research_id'], execution_id, source_manifest_hash(), json_value(params))).fetchone()
    context = execution_context(run_id, execution_id)
    context.bind()
    register(conn, run_id, execution_id, context.root/'PLATFORM_SOURCE_MANIFEST.json', 'SOURCE_MANIFEST')
    raw = _persist(conn, run, catalog, CATALOG_KIND)
    refs = {}
    for key, text in result['structures'].items():
        path = context.root / (digest(key)[:12]+'.svg')
        with path.open('xb') as f:
            f.write(text.encode('utf8'))
        image = register(conn, run_id, execution_id, path, 'SYNCRAFT_CATALOG_SVG')
        refs[key] = {'svg':{'artifact_id':str(image['id']), 'sha256':image['sha256'],
                            'url':f"/api/v1/artifacts/{image['id']}/download"}}
    _persist(conn, run, {'schema_version':'assign.syncraft_catalog_view.v1', 'catalog_artifact_id':raw['artifact_id'],
        'raw_catalog_sha256':raw['sha256'], 'parent':refs.pop('parent'), 'entries':refs,
        'downloads':{'json':{k:raw[k] for k in ('artifact_id','sha256','url')}}}, 'SYNCRAFT_CATALOG_VIEW')
    event(conn, run_id, 'REVIEWED_PARENT_B_CATALOG_REGISTERED',
          {'artifact_id':raw['artifact_id'], 'entries':len(catalog['entries']), 'new_model_calls':0})
    return catalog_dto(conn, *registered_catalog(conn, raw['artifact_id'], source['research_id']))


def mount(app, mutate):
    base = '/api/v1/researches/{research_id}/parents/{molecule_id}/edit-catalog'

    @app.get(base+'/preview')
    def preview(research_id: UUID, molecule_id: UUID, source_run_id: UUID | None = None):
        with app.state.db.transaction() as conn:
            source = _source(conn, research_id, molecule_id, source_run_id)
        return _invoke({'action':'PREVIEW','source':source})

    @app.post(base)
    async def register_review(research_id: UUID, molecule_id: UUID, request: Request):
        body = await _body(request, ReviewedSites)
        review = body.model_dump(exclude={'source_run_id'})
        review.update(editable_maps=sorted(review['editable_maps']), protected_maps=sorted(review['protected_maps']))
        return await mutate(request, lambda conn:_publish(conn,
            _source(conn, research_id, molecule_id, body.source_run_id), review))
