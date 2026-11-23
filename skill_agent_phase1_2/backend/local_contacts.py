"""New local contact computation from a bound completed historical replay."""
import json
from .release_config import model_python
from . import queue
from .db import json_value,new_id,event
from .artifacts import register
from .structure_views import assert_run_dataset_binding
from .local_science import invoke,wsl_path,verify_checkpoint
from .config import PROJECT
from ..execution_context import execution_context,source_manifest_hash
from ..run_paths import guarded,exclusive_json,sha256
from ..scientific.local_plip_prepare import prepare
from ..scientific.contracts import ResidueMappingManifest
from ..scientific.plip_adapter import parse_plip_xml

def execute_contacts(db,task):
    with db.transaction() as conn:
        queue.fenced(conn,task);run=conn.execute('SELECT * FROM runs WHERE id=%s',(task['run_id'],)).fetchone()
        parent=conn.execute('SELECT * FROM runs WHERE id=%s',(run['parameters']['parent_run_id'],)).fetchone()
        assert_run_dataset_binding(conn,parent)
    if source_manifest_hash()!=run['source_manifest_sha256']:raise RuntimeError('SOURCE_MANIFEST_CHANGED_NEW_RUN_REQUIRED')
    context=execution_context(task['run_id'],task['execution_id']);context.bind()
    folder=guarded(context.root/'local_contacts')
    if not queue.boundary(db,task,'prepare_selected_pose'):return
    prepared=('mapping.json','binding.json','input.json','selected_complex.pdb','authority.sdf','preparation.json')
    if not folder.exists():
        prepare(folder,run['parameters']['molecule_id'],run['parameters']['seed'])
        exclusive_json(folder/'prepare.checkpoint.json',{name:sha256(folder/name) for name in prepared})
    def check_preparation():
        checkpoint_path=folder/'prepare.checkpoint.json'
        if not checkpoint_path.exists() or json.loads(checkpoint_path.read_text(encoding='utf8'))!={name:sha256(folder/name) for name in prepared}:raise RuntimeError('SELECTED_POSE_PREPARATION_CHECKPOINT_DRIFT')
    check_preparation()
    mapping=ResidueMappingManifest(**json.loads((folder/'mapping.json').read_text(encoding='utf8')))
    binding=json.loads((folder/'binding.json').read_text(encoding='utf8'))
    input_file=folder/'input.json';receipt=folder/'receipt.json';checkpoint=folder/'plip.checkpoint.json'
    if not queue.boundary(db,task,'plip_cpu'):return
    if receipt.exists():
        if not checkpoint.exists():raise RuntimeError('UNCOMMITTED_PLIP_OUTPUT_REQUIRES_REVIEW')
        verify_checkpoint(input_file,receipt,checkpoint)
    else:
        invoke(db,task,[model_python('PLIP'),'-B',str(PROJECT/'skill_agent_phase1_2/scientific/local_plip_worker.py'),'--input',str(input_file)],folder/'plip.log')
        exclusive_json(checkpoint,{'sha256':sha256(receipt),'input_sha256':sha256(input_file)})
    result=parse_plip_xml(folder/'report.xml',mapping,binding,execution_receipt=json.loads(receipt.read_text(encoding='utf8')))
    if result['scientific_status']!='CONTACT_MAPPING_ELIGIBLE':raise RuntimeError('PLIP_CONTACT_QUALIFICATION_FAILED')
    package={'schema_version':'4.0','run_id':str(task['run_id']),'recipe':'CONTACT_RECHECK','evidence_scope':'NEW_CONTACTS_HISTORICAL_POSE',
        'parent_run_id':str(parent['id']),'evidence':{'records':[{'id':run['parameters']['molecule_id'],'seed':run['parameters']['seed'],'contacts':result['contacts'],'contact_count':result['contact_count'],'eligibility':'CONTACTS_HISTORICAL_POSE'}]},
        'contact_evidence':result,'new_d2_prediction':False,'historical_stereo_qc_recomputed':False,'limitations':['New PLIP execution on historical selected crop; not a new D2 prediction.','Crop coverage limits comparisons; no validated experimental binding or potency.']}
    package_file=folder/'EVIDENCE_PACKAGE.json'
    if not package_file.exists():exclusive_json(package_file,package)
    elif json.loads(package_file.read_text(encoding='utf8'))!=package:raise RuntimeError('CONTACT_PACKAGE_DRIFT')
    if not queue.boundary(db,task,'publish_contacts'):return
    verify_checkpoint(input_file,receipt,checkpoint);check_preparation();context.bind()
    if sha256(folder/'report.xml')!=result['plip_xml_sha256']:raise RuntimeError('PLIP_XML_CHANGED_BEFORE_PUBLISH')
    if source_manifest_hash()!=run['source_manifest_sha256']:raise RuntimeError('SOURCE_MANIFEST_CHANGED_BEFORE_PUBLISH')
    with db.transaction() as conn:
        queue.fenced(conn,task)
        state=conn.execute('SELECT desired_state FROM runs WHERE id=%s FOR UPDATE',(task['run_id'],)).fetchone()
        if state['desired_state']!='RUNNING':queue.finish(conn,task,state['desired_state']);return
        for path in folder.iterdir():
            if path.is_file():register(conn,task['run_id'],task['execution_id'],path,'CONTACT_EVIDENCE')
        register(conn,task['run_id'],task['execution_id'],context.root/'PLATFORM_SOURCE_MANIFEST.json','SOURCE_MANIFEST')
        row=package['evidence']['records'][0]
        conn.execute("INSERT INTO evidence(id,run_id,execution_id,molecule_external_id,role,payload,eligibility) VALUES(%s,%s,%s,%s,'CONTACT',%s,'CONTACTS_HISTORICAL_POSE')",(new_id(),task['run_id'],task['execution_id'],row['id'],json_value(row)))
        event(conn,task['run_id'],'LOCAL_PLIP_PUBLISHED',{'contacts':result['contact_count'],'new_d2_prediction':False})
        queue.finish(conn,task,'COMPLETED')
