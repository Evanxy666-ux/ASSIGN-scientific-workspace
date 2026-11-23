"""Typed Agent provenance derives from PostgreSQL records and verified bytes."""
import json
import uuid
from .db import new_id
from .artifacts import register,verified_bytes
from ..execution_context import PLATFORM_ROOT
from ..run_paths import guarded,exclusive_json
from ..scientific.contracts import digest
from ..agent.policy_guard import safe_observation
from ..agent.tool_receipts import ArtifactRegistration,RegisteredArtifactResolver

def resolver(db,research_id):
    def lookup(artifact_id):
        with db.transaction() as conn:
            row=conn.execute('''SELECT b.*,a.sha256,a.size_bytes FROM assign_agent_artifact_bindings b
             JOIN artifacts a ON a.id=b.artifact_id WHERE b.id=%s AND b.research_id=%s''',(str(uuid.UUID(artifact_id)),research_id)).fetchone()
            if not row:return None
            return ArtifactRegistration(str(row['id']),str(row['id']),str(row['artifact_id']),row['sha256'],row['size_bytes'],row['artifact_type'],str(row['research_id']),row['call_id'],row['request_sha256'],row['producer_id'],row['mode'],row['execution_status'],row['node_id'],row['node_spec_sha256'])
    def content(storage_key):
        with db.transaction() as conn:
            row=conn.execute('SELECT a.* FROM artifacts a JOIN runs r ON r.id=a.run_id WHERE a.id=%s AND r.research_id=%s',(str(uuid.UUID(storage_key)),research_id)).fetchone()
            if not row:raise ValueError('AGENT_ARTIFACT_OWNERSHIP_MISMATCH')
            return verified_bytes(row)
    return RegisteredArtifactResolver(lookup,content)

def bind(conn,artifact,snapshot,call,kind,execution_status,node_id=None,node_spec_hash=None,binding_id=None):
    binding_id=binding_id or str(uuid.uuid5(uuid.NAMESPACE_URL,str(artifact['id'])+call['call_id']+kind))
    conn.execute('''INSERT INTO assign_agent_artifact_bindings(id,artifact_id,research_id,call_id,request_sha256,producer_id,mode,artifact_type,execution_status,node_id,node_spec_sha256)
      VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING''',
      (binding_id,artifact['id'],snapshot['research_id'],call['call_id'],call['request_sha256'],'ASSIGN_PLATFORM_WORKER_V4',snapshot['mode'],kind,execution_status,node_id,node_spec_hash))
    row=conn.execute('SELECT * FROM assign_agent_artifact_bindings WHERE id=%s',(binding_id,)).fetchone()
    expected={'request_sha256':call['request_sha256'],'artifact_id':artifact['id'],'call_id':call['call_id'],
              'mode':snapshot['mode'],'artifact_type':kind,'execution_status':execution_status,'node_id':node_id,'node_spec_sha256':node_spec_hash}
    if not row or any(row[k]!=v for k,v in expected.items()) or str(row['research_id'])!=snapshot['research_id']:raise ValueError('AGENT_ARTIFACT_BINDING_CONFLICT')
    return binding_id

def assert_node_run_binding(run,snapshot,node_id):
    spec=snapshot['node_specs'].get(node_id)
    if not spec:raise ValueError('UNREGISTERED_AGENT_NODE')
    if (not run or str(run['id'])!=node_id or str(run['research_id'])!=snapshot['research_id']
            or not spec.get('recipe') or not spec.get('source_manifest_sha256')
            or run['recipe']!=spec['recipe'] or run['source_manifest_sha256']!=spec['source_manifest_sha256']
            or (spec.get('execution_id') is not None and str(run['execution_id'])!=spec['execution_id'])):
        raise ValueError('AGENT_NODE_RUN_SOURCE_OR_RECIPE_MISMATCH')

def _node_evidence(conn,run,snapshot,call,node_id):
    assert_node_run_binding(run,snapshot,node_id)
    if run['status']!='COMPLETED':return []
    if run['recipe'] == 'SCIENCE_EVALUATION_V1':
        rows=conn.execute("""SELECT a.* FROM artifacts a JOIN tasks t ON t.run_id=a.run_id AND t.execution_id=a.execution_id
            WHERE a.run_id=%s AND t.kind='evidence_assembly' AND t.status='COMPLETED' AND a.relative_path LIKE '%%/EVIDENCE_PACKAGE.json' ORDER BY a.id""", (node_id,)).fetchall()
    else:
        rows=conn.execute("SELECT * FROM artifacts WHERE run_id=%s AND execution_id=%s AND relative_path LIKE '%%/EVIDENCE_PACKAGE.json' ORDER BY id",(node_id,run['execution_id'])).fetchall()
    return [bind(conn,row,snapshot,call,'NODE_EVIDENCE','COMPLETED',node_id,digest(snapshot['node_specs'][node_id])) for row in rows if verified_bytes(row)]

def node_evidence(db,snapshot,call,node_id):
    with db.transaction() as conn:
        run=conn.execute('SELECT * FROM runs WHERE id=%s AND research_id=%s FOR UPDATE',(node_id,snapshot['research_id'])).fetchone()
        return _node_evidence(conn,run,snapshot,call,node_id)

def tool_receipt(db,snapshot,call,result):
    observation=safe_observation(result)
    if call['tool']=='execute_registered_node' and not observation.get('evidence_ids'):return None
    with db.transaction() as conn:
        node_id=call.get('arguments',{}).get('node_id')
        if node_id:
            parent=conn.execute('SELECT * FROM runs WHERE research_id=%s AND id=%s FOR UPDATE',(snapshot['research_id'],node_id)).fetchone()
            assert_node_run_binding(parent,snapshot,node_id)
        else:parent=conn.execute('SELECT * FROM runs WHERE research_id=%s ORDER BY created_at LIMIT 1 FOR UPDATE',(snapshot['research_id'],)).fetchone()
        if not parent:return None
        return _tool_receipt(conn,parent,snapshot,call,observation)

def _tool_receipt(conn,parent,snapshot,call,observation):
    receipt_id=str(uuid.uuid5(uuid.NAMESPACE_URL,snapshot['research_id']+call['call_id']+':receipt'))
    evidence=[]
    for evidence_id in observation.get('evidence_ids',[]):
        row=conn.execute('''SELECT b.*,a.sha256,a.size_bytes,a.relative_path,a.run_id,a.execution_id FROM assign_agent_artifact_bindings b
          JOIN artifacts a ON a.id=b.artifact_id WHERE b.id=%s''',(str(uuid.UUID(evidence_id)),)).fetchone()
        bound_execution = bool(row and (row['execution_id'] == parent['execution_id'] or
            (parent['recipe'] == 'SCIENCE_EVALUATION_V1' and conn.execute("SELECT id FROM tasks WHERE run_id=%s AND execution_id=%s AND kind='evidence_assembly' AND status='COMPLETED'", (parent['id'], row['execution_id'])).fetchone())))
        if (not row or str(row['research_id'])!=snapshot['research_id'] or row['call_id']!=call['call_id']
                or row['request_sha256']!=call['request_sha256'] or row['artifact_type']!='NODE_EVIDENCE'
                or row['execution_status']!='COMPLETED' or row['mode']!=snapshot['mode']
                or row['node_id']!=str(parent['id']) or row['run_id']!=parent['id'] or not bound_execution
                or row['node_spec_sha256']!=digest(snapshot['node_specs'][str(parent['id'])])):
            raise ValueError('AGENT_RECEIPT_EVIDENCE_BINDING_MISMATCH')
        verified_bytes(row)
        evidence.append({'artifact_id':evidence_id,'sha256':row['sha256'],'node_id':row['node_id']})
    # A completed submission/resume request is not completed scientific evidence.
    if call['tool']=='execute_registered_node' and not evidence:
        return None # a queued task has no terminal execution receipt yet
    execution_status='COMPLETED'
    payload={'schema_version':'assign.tool_receipt.v1','receipt_id':receipt_id,'research_id':snapshot['research_id'],'call_id':call['call_id'],
        'request_sha256':call['request_sha256'],'tool':call['tool'],'approval_id':call['approval_id'],'mode':snapshot['mode'],
        'execution_status':execution_status,'observation':observation,'observation_sha256':digest(observation),'evidence':evidence}
    folder=guarded(PLATFORM_ROOT/'agent_receipts'/snapshot['research_id']);folder.mkdir(parents=True,exist_ok=True)
    path=folder/(receipt_id+'.json')
    if path.exists():
        if json.loads(path.read_text(encoding='utf8'))!=payload:raise ValueError('AGENT_TOOL_RECEIPT_CONFLICT')
    else:exclusive_json(path,payload)
    artifact=register(conn,parent['id'],parent['execution_id'],path,'AGENT_TOOL_RECEIPT')
    bind(conn,artifact,snapshot,call,'TOOL_EXECUTION_RECEIPT',execution_status,binding_id=receipt_id)
    return receipt_id

def materialize_pending_receipt(db,research_id,call_id):
    """Derive a receipt from persisted local execution; no caller result or replay.

    The resume event commits with the queue transition. Its exact execution and
    source bindings distinguish this call from a later retry of the same Run.
    """
    with db.transaction() as conn:
        checkpoint=conn.execute('SELECT snapshot,snapshot_sha256 FROM assign_agent_checkpoints WHERE research_id=%s FOR SHARE',(research_id,)).fetchone()
        if not checkpoint or digest(checkpoint['snapshot'])!=checkpoint['snapshot_sha256']:raise ValueError('AGENT_CHECKPOINT_NOT_VERIFIED')
        snapshot=checkpoint['snapshot']
        calls=[c for c in snapshot['calls'] if c['call_id']==call_id and c['kind']=='TOOL']
        if len(calls)!=1:raise ValueError('AGENT_PENDING_CALL_NOT_FOUND')
        call=calls[0]
        if call['tool']!='execute_registered_node' or call['status'] not in {'INTENT','UNKNOWN'}:return None
        record=conn.execute('SELECT record,request_sha256 FROM assign_agent_calls WHERE research_id=%s AND call_id=%s',(research_id,call_id)).fetchone()
        if (not record or record['record']!=call or record['request_sha256']!=call['request_sha256']
                or call['request_sha256']!=digest({'tool':call['tool'],'arguments':call['arguments']})):
            raise ValueError('AGENT_PENDING_CALL_IDENTITY_MISMATCH')
        node_id=call['arguments']['node_id']
        run=conn.execute('SELECT * FROM runs WHERE id=%s AND research_id=%s FOR UPDATE',(node_id,research_id)).fetchone()
        assert_node_run_binding(run,snapshot,node_id)
        events=conn.execute("SELECT payload FROM events WHERE run_id=%s AND kind='AGENT_REQUESTED_LOCAL_RESUME' AND payload->>'call_id'=%s ORDER BY id",(node_id,call_id)).fetchall()
        expected={'research_id':research_id,'call_id':call_id,'request_sha256':call['request_sha256'],'node_id':node_id,
                  'execution_id':str(run['execution_id']),'recipe':run['recipe'],'source_manifest_sha256':run['source_manifest_sha256'],
                  'node_spec_sha256':digest(snapshot['node_specs'][node_id]),'approval_id':call['approval_id']}
        if not events:return None # No persisted side effect attributable to this call.
        if len(events)!=1 or any(events[0]['payload'].get(k)!=v for k,v in expected.items()):raise ValueError('AGENT_RESUME_EVENT_BINDING_MISMATCH')
        task=conn.execute('SELECT * FROM tasks WHERE run_id=%s',(node_id,)).fetchone()
        if not task or task['execution_id']!=run['execution_id'] or task['kind']!=run['recipe']:raise ValueError('AGENT_RESUME_TASK_BINDING_MISMATCH')
        if run['status']!='COMPLETED' or task['status']!='COMPLETED':return None
        evidence=_node_evidence(conn,run,snapshot,call,node_id)
        if not evidence:return None
        observation=safe_observation({'status':'COMPLETED','node_id':node_id,'evidence_ids':evidence,
            'message':'Existing registered local execution completed; receipt recovered without re-execution'})
        return _tool_receipt(conn,run,snapshot,call,observation)
