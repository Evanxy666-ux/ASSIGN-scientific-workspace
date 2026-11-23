"""Persistent local CPU workflow using the existing, separate scientific environments."""
from datetime import datetime,timezone
import hashlib
import json
import os
from .release_config import model_python
from pathlib import Path
import subprocess
import time

from .config import PROJECT, rdkit_command
from .db import json_value,event,new_id
from . import queue
from .artifacts import register
from ..execution_context import execution_context,source_manifest_hash
from ..run_paths import guarded,exclusive_json,sha256


def wsl_path(path):
    path=Path(path).resolve()
    if path.drive.lower()!='c:':raise ValueError('LOCAL_WSL_INPUT_VOLUME_UNSUPPORTED')
    return '/mnt/c/'+path.as_posix()[3:]


def invoke(db,task,command,log,timeout=600):
    started_at = datetime.now(timezone.utc).isoformat()
    start=time.monotonic()
    with guarded(log).open('xb') as handle:
        proc=subprocess.Popen(command,cwd=PROJECT,stdout=handle,stderr=subprocess.STDOUT,stdin=subprocess.DEVNULL,
            env=dict(os.environ,PYTHONIOENCODING='utf-8',PYTHONDONTWRITEBYTECODE='1'),creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        while True:
            try:code=proc.wait(timeout=db.settings.heartbeat_seconds);break
            except subprocess.TimeoutExpired:
                if time.monotonic()-start>timeout or not queue.heartbeat(db,task):
                    proc.terminate();raise RuntimeError('LOCAL_PROCESS_TIMEOUT_OR_LEASE_LOST_RECONCILE_REQUIRED')
    if not queue.heartbeat(db,task):raise queue.LostLease('CPU_RESULT_FENCE_LOST')
    if code:raise RuntimeError('LOCAL_SCIENTIFIC_PROCESS_FAILED_SEE_LOG')
    return {'exit_code':code,'started_at_utc':started_at,'ended_at_utc':datetime.now(timezone.utc).isoformat(),
        'command_sha256':hashlib.sha256(json.dumps(command,ensure_ascii=False).encode('utf8')).hexdigest(),
        'log_sha256':sha256(guarded(log))}


def verify_checkpoint(source,output,receipt):
    bound=json.loads(guarded(receipt).read_text(encoding='utf8'))
    if bound!={'sha256':sha256(guarded(output)),'input_sha256':sha256(guarded(source))}:
        raise RuntimeError('CPU_CHECKPOINT_BINDING_DRIFT')


def write_bound_svg(path,svg):
    path=guarded(path)
    expected=svg.encode('utf8')
    if path.exists():
        if path.read_bytes()!=expected:raise RuntimeError('STRUCTURE_2D_BINDING_DRIFT')
    else:
        with path.open('xb') as f:f.write(expected)


def execute_profile(db,task):
    with db.transaction() as conn:
        queue.fenced(conn,task)
        run=conn.execute('SELECT * FROM runs WHERE id=%s',(task['run_id'],)).fetchone()
        sources=conn.execute('SELECT * FROM source_records WHERE batch_id=%s ORDER BY ordinal',(run['input_batch_id'],)).fetchall()
        selection=conn.execute('SELECT * FROM selection_sets WHERE batch_id=%s ORDER BY created_at',(run['input_batch_id'],)).fetchall()
        molecules=conn.execute('SELECT * FROM molecules WHERE batch_id=%s',(run['input_batch_id'],)).fetchall()
    if source_manifest_hash()!=run['source_manifest_sha256']:raise RuntimeError('SOURCE_MANIFEST_CHANGED_NEW_RUN_REQUIRED')
    context=execution_context(task['run_id'],task['execution_id']);context.bind()
    folder=guarded(context.root/'local_profile');folder.mkdir(exist_ok=True)
    if not queue.boundary(db,task,'identity_and_descriptors'):return
    records=[{'id':str(row['id']),'smiles':row['raw_record'].get('values',row['raw_record'])['smiles']} for row in sources]
    input_file=folder/'input.json';rdkit_file=folder/'rdkit.json'
    if not input_file.exists():exclusive_json(input_file,{'records':records,'scope':'NEW_LOCAL_CPU_ALL_SOURCE_ROWS'})
    elif json.loads(input_file.read_text(encoding='utf8'))['records']!=records:raise RuntimeError('SOURCE_RECORD_DRIFT')
    # Checkpoints are only reused after exact file-hash validation from our own receipt.
    checkpoint=folder/'rdkit.receipt.json'
    if rdkit_file.exists():
        if not checkpoint.exists() or json.loads(checkpoint.read_text())['sha256']!=sha256(rdkit_file):raise RuntimeError('UNCOMMITTED_CPU_OUTPUT_REQUIRES_REVIEW')
    else:
        command=rdkit_command('skill_agent_phase1_2.scientific.rdkit_properties',
                              '--input',str(input_file),'--output',str(rdkit_file))
        invoke(db,task,command,folder/'rdkit.log')
        if not rdkit_file.exists():raise RuntimeError('RDKIT_PROCESS_RETURNED_WITHOUT_OUTPUT')
        exclusive_json(checkpoint,{'sha256':sha256(rdkit_file),'input_sha256':sha256(input_file)})
    descriptor=json.loads(rdkit_file.read_text(encoding='utf8'))
    if descriptor['input_sha256']!=sha256(input_file):raise RuntimeError('RDKIT_INPUT_HASH_MISMATCH')
    by_id={row['id']:row for row in descriptor['records']}
    if len(by_id)!=len(records) or set(by_id)!={r['id'] for r in records}:raise RuntimeError('RDKIT_RECORD_COVERAGE_MISMATCH')
    selected={str(item) for group in selection for item in group['selected_ids']} if selection else set(by_id)
    chosen=[row for row in descriptor['records'] if row['id'] in selected]
    if not chosen:raise RuntimeError('NO_SELECTED_SOURCE_ROWS')
    with db.transaction() as conn:
        queue.fenced(conn,task)
        for record in descriptor['records']:
            ident=record.get('identity'); key=ident['identity_hash'] if ident else None
            if ident:conn.execute('INSERT INTO chemical_entities(identity_hash,full_inchikey,identity) VALUES(%s,%s,%s) ON CONFLICT DO NOTHING',(key,ident['full_inchikey'],json_value(ident)))
            previous=conn.execute('SELECT identity_hash FROM source_chemical_bindings WHERE source_record_id=%s',(record['id'],)).fetchone()
            if previous and previous['identity_hash']!=key:raise RuntimeError('REGISTERED_IDENTITY_DRIFT')
            conn.execute('INSERT INTO source_chemical_bindings(source_record_id,identity_hash,status,detail) VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING',(record['id'],key,'REGISTERED' if ident else 'HOLD',json_value(ident or record)))
            if ident:conn.execute('UPDATE molecules SET identity=%s,identity_status=%s WHERE source_record_id=%s AND identity_status LIKE %s',(json_value(ident),'REGISTERED_AS_REPRESENTED',record['id'],'PENDING%'))
        event(conn,task['run_id'],'IDENTITIES_REGISTERED',{'source_rows':len(by_id),'selected_rows':len(chosen),'unique_full_identities':len({r['identity']['identity_hash'] for r in descriptor['records'] if 'identity' in r})})
    if not queue.boundary(db,task,'admet_cpu'):return
    admet_input=folder/'admet_input.json';admet_file=folder/'admet.json'
    model_rows=[{'id':r['id'],'smiles':r['identity']['canonical_isomeric_smiles'],'expected_inchikey':r['identity']['full_inchikey']} for r in chosen if 'identity' in r]
    if not model_rows:raise RuntimeError('NO_VALID_IDENTITIES_FOR_LOCAL_MODEL')
    if not admet_input.exists():exclusive_json(admet_input,{'records':model_rows})
    elif json.loads(admet_input.read_text(encoding='utf8'))['records'] != model_rows:raise RuntimeError('ADMET_SELECTION_BINDING_DRIFT')
    admet_receipt=folder/'admet.receipt.json'
    if admet_file.exists():
        if not admet_receipt.exists() or json.loads(admet_receipt.read_text())['sha256']!=sha256(admet_file):raise RuntimeError('UNCOMMITTED_ADMET_OUTPUT_REQUIRES_REVIEW')
    else:
        command=[model_python('ADMET'),'-B',str(PROJECT/'skill_agent_phase1_2/scientific/admet_ai.py'),'--input',str(admet_input),'--output',str(admet_file)]
        invoke(db,task,command,folder/'admet.log')
        if not admet_file.exists():raise RuntimeError('ADMET_PROCESS_RETURNED_WITHOUT_OUTPUT')
        exclusive_json(admet_receipt,{'sha256':sha256(admet_file),'input_sha256':sha256(admet_input)})
    learned=json.loads(admet_file.read_text(encoding='utf8'))
    if learned['input_sha256']!=sha256(admet_input):raise RuntimeError('ADMET_INPUT_HASH_MISMATCH')
    predictions={row['id']:row for row in learned['records']}
    if set(predictions)!={row['id'] for row in model_rows}:raise RuntimeError('ADMET_RECORD_COVERAGE_MISMATCH')
    by_source={str(r['id']):r for r in sources};names={str(r['source_record_id']):r['external_id'] for r in molecules}
    output=[]
    for row in chosen:
        source_id=row['id'];ident=row.get('identity');svg=row.pop('svg',None)
        if svg:
            svg_file=folder/(source_id+'.svg')
            write_bound_svg(svg_file,svg)
        output.append({'id':source_id,'display_id':names.get(source_id,source_id),'source_record':by_source[source_id]['raw_record'],
            'identity':ident,'descriptors':row.get('descriptors'),'admet':predictions.get(source_id),
            'eligibility':'PREDICTIVE_PROPERTIES_ONLY' if ident else 'HOLD','error':row.get('error'),
            'predicted_affinity':None,'experimental_validation':'NOT_ESTABLISHED','formal_ranking_eligible':False})
    package={'schema_version':'4.0','run_id':str(task['run_id']),'recipe':'LOCAL_PROFILE','evidence_scope':'NEW_LOCAL_CPU',
        'actor':'SERVICE_DETERMINISTIC','evidence':{'records':output},'new_affinity_jobs':0,
        'new_local_admet_predictions':len(predictions),'all_source_rows':len(by_id),'selected_source_rows':len(chosen),
        'provenance':learned['provenance'],'input_sha256':sha256(input_file),'rdkit_sha256':sha256(rdkit_file),'admet_sha256':sha256(admet_file),
        'limitations':['Predictions and descriptors are not experimental activity or safety.','Out-of-range endpoints retained; applicability not established.','Undefined input stereochemistry was not enumerated or silently resolved.','No D2 affinity or PLIP calculation was run.']}
    if not queue.boundary(db,task,'publish_local_properties'):return
    verify_checkpoint(input_file,rdkit_file,checkpoint)
    verify_checkpoint(admet_input,admet_file,admet_receipt)
    if source_manifest_hash()!=run['source_manifest_sha256']:raise RuntimeError('SOURCE_MANIFEST_CHANGED_BEFORE_PUBLISH')
    context.bind()
    package_file=folder/'EVIDENCE_PACKAGE.json'
    if not package_file.exists():exclusive_json(package_file,package)
    elif json.loads(package_file.read_text(encoding='utf8'))!=package:raise RuntimeError('PROFILE_PACKAGE_DRIFT')
    with db.transaction() as conn:
        queue.fenced(conn,task)
        state=conn.execute('SELECT desired_state FROM runs WHERE id=%s FOR UPDATE',(task['run_id'],)).fetchone()
        if state['desired_state']!='RUNNING':queue.finish(conn,task,state['desired_state']);return
        for path in folder.iterdir():
            if path.is_file():register(conn,task['run_id'],task['execution_id'],path,'STRUCTURE_2D' if path.suffix=='.svg' else 'LOCAL_PROPERTY_EVIDENCE')
        register(conn,task['run_id'],task['execution_id'],context.root/'PLATFORM_SOURCE_MANIFEST.json','SOURCE_MANIFEST')
        for row in output:conn.execute('INSERT INTO evidence(id,run_id,execution_id,molecule_external_id,role,payload,eligibility) VALUES(%s,%s,%s,%s,%s,%s,%s)',(new_id(),task['run_id'],task['execution_id'],row['id'],'CANDIDATE',json_value(row),row['eligibility']))
        event(conn,task['run_id'],'LOCAL_CPU_EVIDENCE_PUBLISHED',{'selected_rows':len(chosen),'new_local_admet_predictions':len(predictions),'new_affinity_jobs':0})
        queue.finish(conn,task,'COMPLETED')
        if run['parameters'].get('derivative_record_id'):
            from .optimization_portfolio import observe_profiled_children
            observe_profiled_children(conn,run['research_id'],run['parameters']['derivative_record_id'],run['id'])
