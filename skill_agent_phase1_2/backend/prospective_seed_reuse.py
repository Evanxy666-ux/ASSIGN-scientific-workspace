"""Reuse the original validated Seed17 under the existing exact-batch reuse contract."""
from .candidate_selection import require
from .candidate_target_pairs import primary_binding
from .external_handoffs import registered_molecule,identity_blockers
from .optimization_portfolio import validate_child_job,qualified_first_seed
from .prospective_protocols import load_frozen
from .db import json_value
from ..scientific.cloud_job_contract import ARTIFACT_FIELDS
from ..scientific.independent_provenance import require_formal_seed
from ..scientific.reference_evaluation import load_registered_seed


def shared_protocol(protocol):
    return {key:value for key,value in protocol.items() if key not in {'mode','seeds'}}


def validation_slots(conn,rid,frozen,mid):
    return conn.execute("""SELECT r.id AS run_id,r.target_policy_id AS policy_id,r.status AS run_status,
        t.id AS task_id,t.node_key,t.status AS task_status,x.remote_id,j.scientific_key,j.mode,a.state
        FROM target_policies p JOIN runs r ON r.target_policy_id=p.id JOIN tasks t ON t.run_id=r.id
        LEFT JOIN external_jobs x ON x.task_id=t.id AND x.provider='CLOUD_BOLTZ'
        LEFT JOIN assign_cloud_jobs j ON j.job_id=x.remote_id LEFT JOIN assign_cloud_attempts a ON a.job_id=j.job_id
        WHERE r.research_id=%s AND p.status='PROTOCOL_FROZEN' AND p.policy->>'mode'='VALIDATION'
        AND (p.policy-'mode'-'seeds')=%s AND r.parameters->>'prospective_scope_sha256' IS NOT NULL
        AND t.kind='d2' AND t.parameters->>'registry_molecule_id'=%s AND t.parameters->>'seed'='17'""",
        (rid,json_value(shared_protocol(frozen)),str(mid))).fetchall()


def original_slot(rows):
    require(len(rows)==1 and rows[0]['run_status']=='COMPLETED' and rows[0]['task_status']=='COMPLETED'
            and rows[0]['mode']=='REGISTERED_PRODUCTION' and rows[0]['state']=='COMPLETED'
            and rows[0]['remote_id'] and rows[0]['scientific_key'],'ORIGINAL_VALIDATION_SEED_RECONCILIATION_REQUIRED')
    return rows[0]


def audit_validation_seed(conn,run,entry,source,store,spec):
    from .prospective_screening import seed_pins
    from .prospective_execution import _scope
    from ..scientific.contracts import digest
    rid=run['research_id']
    require(not store.synthetic,'REUSE_REGISTERED_PRODUCTION_ARTIFACT_STORE_REQUIRED')
    frozen=load_frozen(conn,rid,run['target_policy_id'])
    require(frozen.get('mode')=='VALIDATION' and frozen['seeds']==[17] and spec['target']['accession']==frozen['accession'],
            'REUSE_VALIDATION_SCOPE_REQUIRED')
    molecules=conn.execute('SELECT id FROM molecules WHERE batch_id=%s AND external_id=%s',
        (run['input_batch_id'],source['molecule_id'])).fetchall()
    require(len(molecules)==1,'REUSE_UNIQUE_SOURCE_MOLECULE_REQUIRED')
    mol=registered_molecule(conn,rid,molecules[0]['id'])
    require(not identity_blockers(conn,mol) and source['input_sha256']==spec['molecule']['sdf_sha256'],
            'REUSE_EXACT_SDF_AND_SOURCE_IDENTITY_REQUIRED')
    slot=original_slot(validation_slots(conn,rid,frozen,mol['id']))
    require(str(slot['run_id'])==str(run['id']),'REUSE_VALIDATION_ORIGINAL_RUN_DRIFT')
    approval=_scope(conn,rid,run['target_policy_id'],run['id'])
    require(approval['status']=='APPROVED' and (approval['decision'] or {}).get('scope_sha256')==digest(approval['scope'])
            and any(s.get('seed')==17 and s.get('molecule_id')==str(mol['id'])
                    and s.get('identity_hash')==mol['identity']['identity_hash'] for s in approval['scope']['slots']),
            'REUSE_VALIDATION_SCOPE_APPROVAL_REQUIRED')
    pins=seed_pins(conn,rid,run['target_policy_id'],frozen,mol)
    require(len(pins)==1 and all(str(pins[0][k])==str(entry[f]) for k,f in
            [('snapshot','snapshot_artifact_id'),('qc','qc_artifact_id'),('plip','plip_artifact_id')]),
            'REUSE_VALIDATION_ORIGINAL_DAG_SELECTOR_DRIFT')
    binding=primary_binding(conn,rid,frozen)
    require(spec['policy_sha256']==binding['policy_sha256'],'REUSE_VALIDATION_PHYSICAL_POLICY_DRIFT')
    validate_child_job(spec,mol['identity'],frozen,binding['mapping'],[17],17)
    qualified_first_seed(conn,slot['run_id'],slot['node_key'],slot['remote_id'],slot['scientific_key'])
    seed=load_registered_seed({**entry,'seed':17},mol['external_id'],frozen['accession'],store)
    require_formal_seed(seed)
    require(seed['binding']['job_id']==slot['remote_id'] and seed['binding']['scientific_key']==slot['scientific_key']
            and seed['input_hashes']['sdf_hash']==spec['molecule']['sdf_sha256'],'REUSE_RAW_SELECTED_HEAD_BINDING_DRIFT')
    pins={}
    for field in ARTIFACT_FIELDS:
        kind='CLOUD_SCIENTIFIC_PROVENANCE' if field=='snapshot_artifact_id' else 'SCIENTIFIC_NODE_RESULT'
        row,_=store.read(entry[field],kind=kind)
        pins[field]={'artifact_id':str(row['id']),'sha256':row['sha256'],'original_run_id':str(row['run_id']),
                     'original_execution_id':str(row['execution_id'])}
    return {'status':'ORIGINAL_REGISTERED_EVIDENCE_VERIFIED','reusable':True,'seed_identity':17,
            'original_binding':seed['binding'],'artifacts':pins}


def discover(conn,rid,frozen,molecule):
    from .prospective_screening import seed_pins
    from .cloud_seed_reuse import prepare_registered_seed_reuse
    if frozen.get('mode')!='RESEARCH' or frozen['seeds']!=[17,29,43]:
        return None
    previous=validation_slots(conn,rid,frozen,molecule['id'])
    if not previous:
        return None
    original=original_slot(previous)
    policy=load_frozen(conn,rid,original['policy_id'])
    require(shared_protocol(policy)==shared_protocol(frozen),'REUSE_COMPATIBLE_FROZEN_POLICY_REQUIRED')
    rows=seed_pins(conn,rid,original['policy_id'],policy,molecule)
    require(len(rows)==1 and int(rows[0]['seed'])==17 and rows[0]['run_id']==original['run_id'],
            'REUSE_VALIDATION_ORIGINAL_DAG_SELECTOR_DRIFT')
    selectors={'registered_molecule_id':molecule['external_id'],'snapshot_artifact_id':rows[0]['snapshot'],
               'qc_artifact_id':rows[0]['qc'],'plip_artifact_id':rows[0]['plip']}
    try:
        return prepare_registered_seed_reuse(conn,rid,molecule['batch_id'],[selectors])[0]
    except (ValueError,KeyError,TypeError,OSError,IndexError):
        require(False,'REUSE_VALIDATION_ORIGINAL_EVIDENCE_REQUIRED')


def completed_gates(conn,rid,pid,mid,run_ids):
    from .cloud_seed_reuse import verify_reuse_reference
    from .artifacts import verified_bytes
    import json
    rows=conn.execute("""SELECT t.* FROM tasks t JOIN runs r ON r.id=t.run_id WHERE r.research_id=%s
        AND r.target_policy_id=%s AND t.run_id=ANY(%s::uuid[]) AND t.kind='reused_seed_gate' AND t.status='COMPLETED'
        AND t.parameters->>'registry_molecule_id'=%s AND r.parameters->>'prospective_scope_sha256' IS NOT NULL""",
        (rid,pid,run_ids,str(mid))).fetchall()
    refs=[]
    for task in rows:
        saved=task['parameters']['reuse_reference']
        orig=conn.execute('SELECT target_policy_id FROM runs WHERE research_id=%s AND id=%s',(rid,saved['original_run_id'])).fetchone()
        require(orig and shared_protocol(load_frozen(conn,rid,orig['target_policy_id']))==shared_protocol(load_frozen(conn,rid,pid)),
                'REUSE_COMPATIBLE_FROZEN_POLICY_REQUIRED')
        result=verify_reuse_reference(conn,rid,saved,consumer_task=task)
        row=conn.execute("SELECT * FROM artifacts WHERE run_id=%s AND execution_id=%s AND id=%s AND kind='SCIENTIFIC_NODE_RESULT'",
            (task['run_id'],task['execution_id'],task['result'].get('artifact_id'))).fetchone()
        require(row and result=={k:v for k,v in task['result'].items() if k!='artifact_id'}==json.loads(verified_bytes(row)),
                'REUSE_COMPLETED_CONSUMER_DRIFT')
        refs.append(saved)
    return refs
