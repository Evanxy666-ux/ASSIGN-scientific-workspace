"""Read-only accepted-identity display plus explicit append-only publication."""
import json
import re
from datetime import datetime,timezone
from pathlib import Path
from uuid import UUID,uuid5,NAMESPACE_URL
from fastapi import APIRouter,HTTPException
from .artifacts import register,verified_bytes
from .db import json_value,serializable
from ..execution_context import source_manifest_hash,PLATFORM_ROOT
from ..scientific.contracts import digest,file_hash
from ..scientific.accepted_derivative_display import SCHEMA,KIND,STAGE,check

def validate_manifest(value):
    check(value.get('schema_version')==SCHEMA and value.get('mapping_qc')=='PASS'
        and value.get('preparation')=='LOCAL_DISPLAY_ONLY_EXISTING_MAPS_AND_PROPERTIES'
        and digest({k:v for k,v in value.items() if k!='snapshot_id'})==value.get('snapshot_id'),'DISPLAY_MANIFEST_INVALID')
    for name,item in value['assets'].items():
        check(Path(name).name==name and '/' not in name and '\\' not in name and ':' not in name and item['file']==name,'DISPLAY_ASSET_PATH_INVALID')
    return value

def validate_binding(conn,value):
    row=conn.execute('SELECT * FROM derivative_records WHERE id=%s AND research_id=%s',(value['derivative_record_id'],value['research_id'])).fetchone()
    check(row and digest(row['payload'])==value['derivative_payload_sha256'],'DISPLAY_DERIVATIVE_BINDING_DRIFT')
    payload=row['payload']
    check(payload['status']=='QUALIFIED_FOR_EVALUATION' and payload['mode']=='REGISTERED_PRODUCTION' and payload.get('identity_novel') is True
        and payload['product_identity']==value['product_identity'] and payload['parent_identity_hash']==value['parent_identity_hash'],'DISPLAY_PRODUCTION_IDENTITY_REQUIRED')
    batch=conn.execute('SELECT * FROM syncraft_batches WHERE id=%s AND research_id=%s',(value['batch_id'],value['research_id'])).fetchone()
    check(batch and batch['contract_sha256']==value['batch_contract_sha256'] and payload['batch_id']==str(batch['id']),'DISPLAY_BATCH_BINDING_DRIFT')
    attempts=conn.execute('SELECT outcome FROM syncraft_batch_attempts WHERE batch_id=%s AND status=%s',(batch['id'],'PROCESSED')).fetchall()
    accepted=[r['outcome'] for r in attempts if r['outcome'] and r['outcome'].get('accepted') is True and r['outcome'].get('derivative_record_id')==value['derivative_record_id']]
    check(len(accepted)==1 and accepted[0]['catalog_entry_id']==value['catalog_entry_id'],'DISPLAY_ACCEPTANCE_BINDING_REQUIRED')
    catalog=conn.execute('SELECT * FROM artifacts WHERE id=%s',(value['catalog_artifact_id'],)).fetchone()
    check(catalog and catalog['sha256']==value['catalog_artifact_sha256'],'DISPLAY_CATALOG_HASH_DRIFT')
    data=json.loads(verified_bytes(catalog))
    entry=next((r for r in data['entries'] if r['catalog_entry_id']==value['catalog_entry_id']),None)
    check(entry and entry['entry_sha256']==value['entry_sha256'] and entry['identity']==payload['product_identity'],'DISPLAY_CATALOG_IDENTITY_DRIFT')
    for item in value['sources'].values():check(file_hash(Path(item['path']))==item['sha256'],'DISPLAY_SOURCE_HASH_DRIFT')

def register_display(conn,manifest_path):
    path=Path(manifest_path).resolve();check(path.is_relative_to(STAGE.resolve()) and path.name=='display_manifest.json','DISPLAY_OUTSIDE_STAGE')
    value=validate_manifest(json.loads(path.read_text(encoding='utf8')));validate_binding(conn,value)
    run_id=uuid5(NAMESPACE_URL,'assign:accepted-display:'+value['research_id']+':'+value['snapshot_id'])
    execution_id=uuid5(NAMESPACE_URL,'assign:accepted-display-execution:'+str(run_id))
    params={'display_only':True,'dimensionality':'2D','derivative_record_id':value['derivative_record_id'],'snapshot_id':value['snapshot_id'],
        'new_model_calls':0,'new_admet_inference':False,'new_affinity_prediction':False,'external_submission_authorized':False}
    run=conn.execute('SELECT * FROM runs WHERE id=%s',(run_id,)).fetchone()
    if run:check(run['parameters']==params and str(run['execution_id'])==str(execution_id),'DISPLAY_RUN_IMMUTABILITY_CONFLICT')
    else:
        source=conn.execute('SELECT r.target_policy_id FROM runs r JOIN syncraft_batches b ON b.run_id=r.id WHERE b.id=%s',(value['batch_id'],)).fetchone()
        check(source is not None,'DISPLAY_SOURCE_RUN_REQUIRED')
        conn.execute('''INSERT INTO runs(id,research_id,target_policy_id,recipe,evidence_scope,status,execution_id,source_manifest_sha256,parameters)
            VALUES(%s,%s,%s,'STRUCTURE_EXPORT','NEW_LOCAL_CPU','COMPLETED',%s,%s,%s)''',
            (run_id,value['research_id'],source['target_policy_id'],execution_id,source_manifest_hash(),json_value(params)))
    for name,item in value['assets'].items():
        asset=path.parent/name;check(file_hash(asset)==item['sha256'] and asset.stat().st_size==item['size_bytes'],'DISPLAY_ASSET_HASH_DRIFT')
        register(conn,run_id,execution_id,asset,item['kind'],artifact_id=uuid5(NAMESPACE_URL,'assign:accepted-display:'+str(run_id)+':'+name))
    row=register(conn,run_id,execution_id,path,KIND,artifact_id=uuid5(NAMESPACE_URL,'assign:accepted-display:'+str(run_id)+':manifest'))
    return {'run_id':str(run_id),'artifact_id':str(row['id']),'sha256':row['sha256'],'snapshot_id':value['snapshot_id']}

def display_view(conn,research_id,derivative_id):
    rows=conn.execute('SELECT a.* FROM artifacts a JOIN runs r ON r.id=a.run_id WHERE r.research_id=%s AND a.kind=%s',(research_id,KIND)).fetchall()
    matches=[]
    for row in rows:
        value=validate_manifest(json.loads(verified_bytes(row)))
        if value['derivative_record_id']==derivative_id:matches.append((row,value))
    if not matches:raise HTTPException(404,'ACCEPTED_DISPLAY_NOT_REGISTERED')
    check(len(matches)==1,'DISPLAY_SNAPSHOT_AMBIGUOUS');row,value=matches[0];validate_binding(conn,value)
    assets=conn.execute('SELECT * FROM artifacts WHERE run_id=%s AND execution_id=%s',(row['run_id'],row['execution_id'])).fetchall()
    def ref(item):
        expected=value['assets'][item['file']];relative=(Path(row['relative_path']).parent/item['file']).as_posix()
        found=next((a for a in assets if a['relative_path'].replace('\\','/')==relative),None)
        check(found and all(found[k]==expected[k] for k in ('sha256','size_bytes','kind')),'DISPLAY_REGISTERED_ASSET_DRIFT');verified_bytes(found)
        return {'artifact_id':str(found['id']),'sha256':found['sha256'],'url':f"/api/v1/artifacts/{found['id']}/download"}
    return {k:value[k] for k in ('schema_version','research_id','derivative_record_id','derivative_payload_sha256','batch_id','batch_contract_sha256',
        'catalog_artifact_id','catalog_artifact_sha256','catalog_entry_id','entry_sha256','product_identity','parent_identity_hash','mapping','mapping_qc','snapshot_id')}|{
        'run_id':str(row['run_id']),'snapshot_as_of':serializable(row['created_at']),'parent_svg':ref(value['parent_svg']),'product_svg':ref(value['product_svg']),
        'downloads':{k:ref(v) for k,v in value['downloads'].items()}}


def acceptance_binding(conn,research_id,derivative_id):
    """Resolve immutable accepted chemistry without depending on a display or D2."""
    from .syncraft_batch import registered_catalog
    row=conn.execute('SELECT * FROM derivative_records WHERE id=%s AND research_id=%s',(derivative_id,research_id)).fetchone()
    if not row:raise HTTPException(404,'ACCEPTED_IDENTITY_NOT_FOUND')
    payload=row['payload'];product=payload.get('product_identity') or {}
    check(payload.get('mode')=='REGISTERED_PRODUCTION' and payload.get('status')=='QUALIFIED_FOR_EVALUATION'
        and payload.get('identity_novel') is True and product.get('identity_hash') and product.get('full_inchikey'),
        'ACCEPTED_PRODUCTION_IDENTITY_REQUIRED')
    batch=conn.execute('SELECT * FROM syncraft_batches WHERE id=%s AND research_id=%s',(payload['batch_id'],research_id)).fetchone()
    check(batch is not None and digest(batch['contract'])==batch['contract_sha256'],'ACCEPTED_BATCH_BINDING_DRIFT')
    attempts=conn.execute("SELECT * FROM syncraft_batch_attempts WHERE batch_id=%s AND status='PROCESSED' AND outcome->>'accepted'='true' AND outcome->>'derivative_record_id'=%s",
        (batch['id'],derivative_id)).fetchall()
    check(len(attempts)==1,'ACCEPTED_RECEIPT_REQUIRED');attempt=attempts[0];outcome=attempt['outcome']
    check(outcome.get('model_selection_status')=='MODEL_RESPONSE_RECEIVED' and outcome.get('identity_hash')==product['identity_hash']
        and outcome.get('validation')==payload.get('validation') and payload.get('validation',{}).get('identity')==product
        and payload.get('operations')==payload.get('validation',{}).get('operations'),'ACCEPTED_CHEMISTRY_BINDING_DRIFT')
    catalog_row,catalog=registered_catalog(conn,batch['contract']['catalog_artifact_id'],research_id)
    check(catalog_row['sha256']==batch['contract']['catalog_sha256']
        and digest(catalog['source_binding'])==batch['contract']['source_snapshot_sha256'],'ACCEPTED_CATALOG_BINDING_DRIFT')
    entry=next((entry for entry in catalog['entries'] if entry['catalog_entry_id']==outcome.get('catalog_entry_id')),None)
    check(entry and entry['identity']==product and catalog['parent']['identity']['identity_hash']==payload['parent_identity_hash'],
        'ACCEPTED_PRODUCT_IDENTITY_DRIFT')
    check(payload.get('conditional_execution')==batch['contract'].get('conditional_execution'),'ACCEPTED_SCOPE_BINDING_DRIFT')
    source={'derivative_record_id':derivative_id,'derivative_payload_sha256':digest(payload),
        'research_id':str(row['research_id']),'parent_id':payload['parent_id'],'parent_identity_hash':payload['parent_identity_hash'],
        'product_identity':product,'batch_id':str(batch['id']),'batch_contract_sha256':batch['contract_sha256'],
        'attempt_ordinal':attempt['ordinal'],'catalog_artifact_id':str(catalog_row['id']),'catalog_artifact_sha256':catalog_row['sha256'],
        'catalog_entry_id':entry['catalog_entry_id'],'entry_sha256':entry['entry_sha256'],
        'source_binding':catalog['source_binding'],'conditional_execution':payload.get('conditional_execution'),
        'execution_track':(payload.get('conditional_execution') or batch['contract'].get('minimal_loop') or {}).get('execution_track','NOT_REPORTED')}
    return row,batch,attempt,catalog_row,catalog,source


def _parent_label(conn,row,catalog):
    parent_id=row['payload']['parent_id']
    parents=conn.execute('''SELECT m.external_id,m.identity FROM molecules m JOIN input_batches b ON b.id=m.batch_id
        WHERE b.research_id=%s AND (m.id::text=%s OR m.external_id=%s)''',(row['research_id'],parent_id,parent_id)).fetchall()
    expected=catalog['parent']['identity']
    labels={p['external_id'] for p in parents if all(p['identity'].get(k)==expected.get(k) and expected.get(k)
        for k in ('full_inchikey','canonical_isomeric_smiles'))}
    # Named parent IDs are already immutable proposal inputs. UUID IDs require
    # the registered molecule lookup above, never a guessed human-readable name.
    label=next(iter(labels)) if len(labels)==1 else parent_id
    check(len(labels)<=1 and re.fullmatch(r'[A-Za-z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)*',label)
        and not re.fullmatch(r'[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}',label),'ACCEPTED_PARENT_DISPLAY_ID_REQUIRED')
    return label


def _display_alias(conn,research_id,derivative_id):
    """Project only this accepted record's provenance with its canonical name."""
    value=conn.execute('''SELECT b.*,a.accepted_ordinal,a.display_alias,
        a.origin_parent_id AS alias_origin_parent_id,
        a.origin_parent_identity_hash AS alias_origin_parent_identity_hash,
        a.product_identity AS canonical_product_identity,a.product_identity_hash AS canonical_product_identity_hash
        FROM derivative_display_aliases b JOIN derivative_identity_aliases a USING(full_inchikey)
        WHERE b.research_id=%s AND b.derivative_record_id=%s''',(research_id,derivative_id)).fetchone()
    if not value:return None
    product=value.pop('canonical_product_identity');identity_hash=value.pop('canonical_product_identity_hash')
    check(product==value['source_binding']['product_identity'] and identity_hash==value['product_identity_hash']
        and value['alias_origin_parent_identity_hash']==value['parent_identity_hash'],'ACCEPTED_ALIAS_BINDING_DRIFT')
    return value


def ensure_display_alias(conn,research_id,derivative_id):
    """Explicit publication after PROCESSED acceptance, in its write transaction.

    Allocate global identity names in acceptance order, then bind this research.
    Alias publication is serialized separately from scientific identity claims.
    GET paths never call this function or alter the original derivative payload.
    """
    requested=acceptance_binding(conn,research_id,derivative_id)
    parent_hash=requested[0]['payload']['parent_identity_hash']
    conn.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',('derivative-display-alias-publication',))
    rows=conn.execute('''SELECT d.id,d.research_id FROM derivative_records d
        JOIN syncraft_batch_attempts a ON a.outcome->>'derivative_record_id'=d.id
        WHERE d.payload->>'parent_identity_hash'=%s AND d.payload->>'status'='QUALIFIED_FOR_EVALUATION'
          AND d.payload->>'mode'='REGISTERED_PRODUCTION' AND d.payload->>'identity_novel'='true'
          AND a.status='PROCESSED' AND a.outcome->>'accepted'='true'
        ORDER BY COALESCE(a.processed_at,d.created_at),a.ordinal,d.id''',(parent_hash,)).fetchall()
    for candidate in rows:
        row,batch,attempt,catalog_row,catalog,source=acceptance_binding(conn,candidate['research_id'],candidate['id'])
        payload=row['payload'];product=payload['product_identity'];label=_parent_label(conn,row,catalog)
        canonical=conn.execute('SELECT * FROM derivative_identity_aliases WHERE full_inchikey=%s',(product['full_inchikey'],)).fetchone()
        if canonical:
            check(canonical['origin_parent_identity_hash']==parent_hash,'ACCEPTED_ALIAS_ORIGIN_PARENT_CONFLICT')
            check(canonical['product_identity']==product and canonical['product_identity_hash']==product['identity_hash'],
                'ACCEPTED_ALIAS_PRODUCT_IDENTITY_CONFLICT')
        else:
            ordinal=conn.execute('SELECT COALESCE(MAX(accepted_ordinal),0)+1 AS ordinal FROM derivative_identity_aliases WHERE origin_parent_identity_hash=%s',(parent_hash,)).fetchone()['ordinal']
            name=f'{label}-DER-{ordinal:03d}'
            check(not conn.execute('SELECT 1 FROM derivative_identity_aliases WHERE display_alias=%s',(name,)).fetchone(),
                'ACCEPTED_ALIAS_NAME_CONFLICT')
            conn.execute('''INSERT INTO derivative_identity_aliases(full_inchikey,product_identity_hash,product_identity,
                origin_parent_id,origin_parent_identity_hash,accepted_ordinal,display_alias) VALUES(%s,%s,%s,%s,%s,%s,%s)''',
                (product['full_inchikey'],product['identity_hash'],json_value(product),label,parent_hash,ordinal,name))
        # Global names carry no other research's record, batch or source binding.
        # Publication of a name does not publish another research's acceptance.
        if str(row['research_id'])!=str(research_id):continue
        existing=_display_alias(conn,research_id,row['id'])
        if existing:
            check(existing['source_binding']==source and existing['source_binding_sha256']==digest(source),'ACCEPTED_ALIAS_BINDING_DRIFT')
            continue
        conn.execute('''INSERT INTO derivative_display_aliases(derivative_record_id,research_id,parent_id,parent_identity_hash,
            product_identity_hash,full_inchikey,batch_id,accepted_at,source_binding,source_binding_sha256)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)''',
            (row['id'],row['research_id'],label,parent_hash,product['identity_hash'],product['full_inchikey'],
             batch['id'],attempt['processed_at'] or row['created_at'],json_value(source),digest(source)))
    return serializable(_display_alias(conn,research_id,derivative_id))


def evaluation_view(conn,research_id,row):
    """Current state comes from identity-bound compiled runs and actual tasks."""
    product=row['payload']['product_identity']
    rows=conn.execute('''SELECT r.*,b.root_id AS compiled_root_id,b.binding,b.binding_sha256,m.identity FROM research_compiler_branches b
        JOIN runs r ON r.id=b.run_id JOIN molecules m ON m.id::text=b.binding->>'source_molecule_id'
        WHERE r.research_id=%s AND b.binding->'selection'->>'derivative_record_id'=%s
        ORDER BY r.created_at DESC,r.id''',(research_id,row['id'])).fetchall()
    branches=[];seen=set()
    for run in rows:
        check(digest(run['binding'])==run['binding_sha256'] and all(run['identity'].get(k)==product.get(k)
            for k in ('full_inchikey','canonical_isomeric_smiles')),'ACCEPTED_EVALUATION_IDENTITY_DRIFT')
        tasks=conn.execute("""SELECT t.*,EXISTS(SELECT 1 FROM external_jobs e WHERE e.task_id=t.id) AS external_job_exists
            FROM tasks t WHERE t.run_id=%s AND t.kind IN ('d2','plip','qc','comparability') ORDER BY t.node_key""",(run['id'],)).fetchall()
        def task_view(task):
            parameters=task['parameters']
            scope={'root_id':parameters.get('research_root_id'),'slot_id':parameters.get('research_root_slot_id'),
                'independent_execution_id':parameters.get('independent_execution_id')}
            preparable=(task['kind']=='d2' and task['status']=='PAUSED' and task['attempt_count']==0
                and not task['external_job_exists'] and all(isinstance(v,str) and v for v in scope.values())
                and scope['root_id']==str(run['compiled_root_id']) and scope['slot_id'].startswith('G-C:'))
            return {'task_id':str(task['id']),'kind':task['kind'],'status':task['status'],'seed':parameters.get('seed'),
                'updated_at':task.get('updated_at'),'attempt_count':task['attempt_count'],**scope,
                'preparation_action':{**scope,'task_id':str(task['id']),'status':'PAUSED','attempt_count':0} if preparable else None}
        targets={t['parameters'].get('target_accession') for t in tasks if t['parameters'].get('target_accession')}
        for target in sorted(targets):
            selected=[t for t in tasks if t['parameters'].get('target_accession')==target
                and t['parameters'].get('molecule_id')==row['id']]
            current=target not in seen;seen.add(target)
            branches.append({'run_id':str(run['id']),'status':run['status'],'target_accession':target,'current_for_target':current,
                'created_at':run['created_at'],'source_scope':run['parameters'].get('purpose') or run['evidence_scope'],
                'source_manifest_sha256':run['source_manifest_sha256'],'binding_sha256':run['binding_sha256'],
                'derivative_record_id':row['id'],'product_identity_hash':product['identity_hash'],
                 'tasks':[task_view(t) for t in selected]})
    return serializable({'status':'REGISTERED' if branches else 'NOT_REGISTERED','as_of':datetime.now(timezone.utc).isoformat(),'branches':branches})


def ligand_structure_view(conn,research_id,row):
    """Resolve only the accepted record's registered, independently qualified SDF."""
    from .external_handoffs import registered_molecule,identity_blockers
    from .structure_exports import get_export,export_sdf,public_export
    result={'status':'NOT_REGISTERED','molecule_id':None,'export':None}
    molecules=conn.execute('''SELECT m.id FROM molecules m JOIN input_batches b ON b.id=m.batch_id
        WHERE b.research_id=%s AND m.external_id=%s''',(research_id,row['id'])).fetchall()
    if not molecules:return result
    if len(molecules)!=1:return {**result,'status':'AMBIGUOUS_MOLECULE_BINDING'}
    try:
        molecule=registered_molecule(conn,research_id,molecules[0]['id'])
        product=row['payload']['product_identity'];identity=molecule['identity']
        if not all(product.get(k) and identity.get(k)==product[k]
            for k in ('full_inchikey','canonical_isomeric_smiles')):
            return {**result,'status':'IDENTITY_MISMATCH'}
        if identity_blockers(conn,molecule):return {**result,'status':'IDENTITY_NOT_QUALIFIED'}
        result['molecule_id']=str(molecule['id'])
        candidate=conn.execute('''SELECT id FROM structure_exports
            WHERE research_id=%s AND molecule_id=%s AND status='READY_FOR_MANUAL_UPLOAD'
                AND manifest->'molecule_identity'=%s ORDER BY created_at DESC,id DESC LIMIT 1''',
            (research_id,molecule['id'],json_value(identity))).fetchone()
        if not candidate:return result
        export=get_export(conn,candidate['id'],research_id,molecule['id']);manifest=export['manifest'];qc=manifest['qc']
        check(manifest.get('schema_version')=='Drugclip3DExportManifest-2.0'
            and manifest.get('structure_export_id')==str(export['id'])
            and manifest.get('research_id')==str(research_id) and manifest.get('molecule_id')==str(molecule['id'])
            and manifest.get('source_record_id')==str(molecule['source_record_id'])
            and manifest.get('identity_source_input_sha256')==molecule['input_sha256']
            and manifest.get('scientific_qualification')==qc.get('status')=='READY_FOR_MANUAL_UPLOAD'
            and not export['hold_reasons'] and not qc.get('hold_reasons')
            and all(qc.get(k)==identity[k] for k in ('full_inchikey','canonical_isomeric_smiles'))
            and qc.get('coordinate_inferred_inchikey')==identity['full_inchikey'],
            'ACCEPTED_LIGAND_STRUCTURE_BINDING_DRIFT')
        export_sdf(conn,export)
        return {**result,'status':'READY_FOR_MANUAL_UPLOAD','export':public_export(export)}
    except (HTTPException,ValueError,KeyError,OSError):
        return {**result,'status':'INTEGRITY_FAILURE'}


def accepted_identity_view(conn,research_id,derivative_id):
    from .syncraft_batch import batch_dto,catalog_dto
    row,batch,attempt,catalog_row,catalog,source=acceptance_binding(conn,research_id,derivative_id)
    alias=_display_alias(conn,research_id,derivative_id)
    if not alias:raise HTTPException(404,'ACCEPTED_ALIAS_NOT_PUBLISHED')
    check(alias['source_binding']==source and alias['source_binding_sha256']==digest(source)
        and alias['parent_identity_hash']==row['payload']['parent_identity_hash']
        and alias['product_identity_hash']==row['payload']['product_identity']['identity_hash']
        and alias['full_inchikey']==row['payload']['product_identity']['full_inchikey'],'ACCEPTED_ALIAS_BINDING_DRIFT')
    display=None;display_status='REGISTERED'
    try:display=display_view(conn,research_id,derivative_id)
    except HTTPException as error:
        if error.status_code!=404:raise
        display_status='NOT_REGISTERED'
    except (ValueError,KeyError,OSError):display_status='INTEGRITY_FAILURE'
    catalog_view=catalog_dto(conn,catalog_row,catalog)
    profile=catalog_view.get('local_profile') or {};profile_as_of=None
    if profile.get('evidence_artifact_id'):
        evidence=conn.execute('SELECT created_at FROM artifacts WHERE id=%s AND sha256=%s',
            (profile['evidence_artifact_id'],profile['evidence_sha256'])).fetchone()
        check(evidence is not None,'ACCEPTED_PROPERTY_EVIDENCE_DRIFT');profile_as_of=evidence['created_at']
    return serializable({'schema_version':'assign.accepted_identity.v1','research_id':str(research_id),'record':row,'alias':alias,
        'batch':batch_dto(conn,batch),'catalog':catalog_view,'properties_as_of':profile_as_of,
        'snapshot_as_of':catalog_row['created_at'],'display':display,'display_status':display_status,
        'display_as_of':display.get('snapshot_as_of') if display else None,'evaluation':evaluation_view(conn,research_id,row),
        'ligand_structure':ligand_structure_view(conn,research_id,row)})

def create_accepted_derivative_router(db):
    router=APIRouter(prefix='/api/v1')
    @router.get('/researches/{research_id}/accepted-derivatives')
    def accepted(research_id:UUID):
        try:
            with db.transaction() as conn:
                conn.execute('SET TRANSACTION READ ONLY')
                rows=conn.execute('''SELECT b.derivative_record_id FROM derivative_display_aliases b
                    JOIN derivative_identity_aliases a USING(full_inchikey)
                    WHERE b.research_id=%s ORDER BY b.parent_id,a.accepted_ordinal''',(research_id,)).fetchall()
                return {'items':[accepted_identity_view(conn,research_id,row['derivative_record_id']) for row in rows]}
        except (ValueError,KeyError,OSError) as error:raise HTTPException(409,'ACCEPTED_IDENTITY_INTEGRITY_FAILURE') from error
    @router.get('/researches/{research_id}/accepted-derivatives/{derivative_id}')
    def accepted_detail(research_id:UUID,derivative_id:str):
        try:
            with db.transaction() as conn:
                conn.execute('SET TRANSACTION READ ONLY');return accepted_identity_view(conn,research_id,derivative_id)
        except (ValueError,KeyError,OSError) as error:raise HTTPException(409,'ACCEPTED_IDENTITY_INTEGRITY_FAILURE') from error
    @router.get('/researches/{research_id}/derivatives/{derivative_id}/display')
    def view(research_id:UUID,derivative_id:str):
        try:
            with db.transaction() as conn:
                conn.execute('SET TRANSACTION READ ONLY');return display_view(conn,research_id,derivative_id)
        except (ValueError,KeyError,OSError) as error:raise HTTPException(409,'ACCEPTED_DISPLAY_INTEGRITY_FAILURE') from error
    return router
