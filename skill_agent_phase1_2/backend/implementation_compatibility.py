"""Narrow, reviewed implementation changes for one already-approved cloud child.

Run creation provenance and completed contexts are immutable. This exception
does not authorize another task, model request, scientific change or resource.
"""
import hashlib
import json
from pathlib import Path
from uuid import UUID
import xml.etree.ElementTree as ET

from fastapi import HTTPException
from .artifacts import verified_bytes
from .config import BASE
from .db import json_value, new_id, serializable
from ..execution_context import platform_sources, source_manifest_hash, execution_context
from ..scientific.contracts import digest

KIND='ROOT_IMPLEMENTATION_COMPATIBILITY_REVIEW'
PROOF_KIND='IMPLEMENTATION_COMPATIBILITY_PROOF'
# Only this maintenance implementation can be reviewed through this endpoint.
# Scientific protocol, weights, target policies, providers and remote wrapper
# are deliberately absent. An unrelated revision needs its own reviewed path.
FILES={
    'backend/implementation_compatibility.py','backend/launch_readiness.py',
    'backend/cloud_bootstrap.py','backend/cloud_nodes.py','backend/cloud_seed_reuse.py','backend/cloud_runtime.py',
    'backend/research_execution.py','backend/research_compiler.py','backend/science_nodes.py',
    'backend/worker.py','backend/app.py','backend/migrations/versions/0025_launch_readiness.py',
    'scientific/launch_observation.py','scientific/cloud_preflight.py','scientific/cloud_ssh.py',
    'scientific/cloud_boltz.py','scientific/cloud_attestation.py',
    'tests/platform/test_launch_readiness.py','tests/scientific/test_launch_observation.py',
    # Explicit second maintenance scope: frozen pending-slot derivation only.
    'backend/cloud_approvals.py','backend/artifacts.py','tests/platform/test_pending_slot_maintenance.py',
    'tests/platform/test_cloud_reuse_runtime.py',
    # Read-only per-Run observations and per-seed presentation; no producer changes.
    'backend/cloud_status.py','backend/new_prediction_views.py','backend/research_views.py','backend/molecular_exports.py',
    'web/lib/new-prediction.ts','web/lib/molecular-export.ts','web/lib/platform-api.ts','web/lib/research-workspace.ts',
    'web/components/platform-workspace.tsx','web/components/new-prediction-panel.tsx','web/components/research-workspace.tsx',
    'tests/platform/test_new_prediction_views.py','tests/platform/test_prediction_seed_chains.py',
    'tests/platform/test_completed_reuse_projection.py','tests/platform/test_cloud_status.py',
    'tests/platform/test_new_prediction_molecular_exports.py','web/tests/prediction-seed-chains.test.mjs',
    # Next generates only the selected staging build's route-type import here.
    'web/next-env.d.ts',
    # Read-only chart serialization of the same verified per-seed collection.
    'scientific/prediction_charts.py','scientific/chart_specs.py','tests/scientific/test_prediction_charts.py',
    # Exact remaining G-A first-seed admission and immutable later phase only.
    'backend/remaining_ga_admission.py','scientific/resource_policy.py','scientific/research_package.py',
    'tests/platform/test_remaining_ga_admission.py',
    'tests/platform/test_remaining_ga_postgres.py',
}


def need(ok,reason):
    if not ok:raise HTTPException(409,reason)


def artifact(conn,research_id,identifier,kind):
    row=conn.execute('''SELECT a.* FROM artifacts a JOIN runs r ON r.id=a.run_id
        WHERE a.id=%s AND r.research_id=%s AND a.kind=%s''',(identifier,research_id,kind)).fetchone()
    need(row is not None,'IMPLEMENTATION_REGISTERED_EVIDENCE_REQUIRED')
    return row,verified_bytes(row)


def source_hash(rows):
    return hashlib.sha256(json.dumps(rows,sort_keys=True,ensure_ascii=False).encode('utf8')).hexdigest()


def changed_sources(before,after):
    def index(rows):
        need(isinstance(rows,list) and all(isinstance(r,dict) and set(r)=={'path','sha256'} for r in rows),
             'IMPLEMENTATION_SOURCE_MANIFEST_SCHEMA')
        result={r['path']:r['sha256'] for r in rows}
        need(len(result)==len(rows),'IMPLEMENTATION_DUPLICATE_SOURCE')
        return result
    old,new=index(before),index(after)
    return [{'path':p,'before_sha256':old.get(p),'after_sha256':new.get(p)}
            for p in sorted(old.keys()|new.keys()) if old.get(p)!=new.get(p)]


def _proof(conn,root,identifier):
    row,raw=artifact(conn,root['research_id'],identifier,PROOF_KIND);p=json.loads(raw)
    pending=p.get('schema_version')=='assign.implementation_compatibility.v2' and p.get('review_scope')=='FROZEN_PENDING_SLOT'
    assembly=p.get('schema_version')=='assign.implementation_compatibility.v2' and p.get('review_scope')=='FROZEN_ASSEMBLY_NODE'
    need((p.get('schema_version')=='assign.implementation_compatibility.v1' or pending or assembly)
         and p.get('root_id')==str(root['id']) and p.get('root_contract_sha256')==root['contract_sha256']
         and p.get('old_source_sha256')==root['contract']['source_manifest_sha256']
         and p.get('new_source_sha256')==source_manifest_hash()
         and p['old_source_sha256']!=p['new_source_sha256'],'IMPLEMENTATION_EXACT_SOURCE_TRANSITION_REQUIRED')
    sources=[];pins={}
    for key,kind in [('old_manifest','IMPLEMENTATION_SOURCE_MANIFEST'),('new_manifest','IMPLEMENTATION_SOURCE_MANIFEST'),
                     ('diff','IMPLEMENTATION_SOURCE_DIFF'),('tests','IMPLEMENTATION_TEST_REPORT'),
                     ('independent_review','IMPLEMENTATION_INDEPENDENT_REVIEW')]:
        r,data=artifact(conn,root['research_id'],p[key]['artifact_id'],kind)
        need(r['sha256']==p[key]['sha256'],'IMPLEMENTATION_EVIDENCE_HASH_DRIFT')
        pins[key]={'artifact_id':str(r['id']),'sha256':r['sha256']}
        sources.append(data)
    before,after,diff=[json.loads(data) for data in sources[:3]]
    need(source_hash(before)==p['old_source_sha256'] and source_hash(after)==p['new_source_sha256']
         and after==platform_sources(),'IMPLEMENTATION_MANIFEST_CONTENT_DRIFT')
    actual=changed_sources(before,after)
    need(actual and diff==actual,'IMPLEMENTATION_EXACT_DIFF_REQUIRED')
    for item in actual:
        try:relative=Path(item['path']).relative_to(BASE).as_posix()
        except ValueError:relative='OUTSIDE_MAINTENANCE_SOURCE'
        need(relative in FILES,'IMPLEMENTATION_DIFF_OUTSIDE_LAUNCH_MAINTENANCE')
    try:
        xml=ET.fromstring(sources[3]);cases=list(xml.iter('testcase'))
        need(cases and not list(xml.iter('failure')) and not list(xml.iter('error'))
             and any(not list(c.iter('skipped')) for c in cases),'IMPLEMENTATION_PASSING_TEST_EVIDENCE_REQUIRED')
    except ET.ParseError:raise HTTPException(409,'IMPLEMENTATION_JUNIT_REPORT_REQUIRED') from None
    review=json.loads(sources[4])
    need(review.get('schema_version')=='assign.independent_implementation_review.v1'
         and review.get('decision')=='APPROVE' and review.get('root_id')==str(root['id'])
         and review.get('old_source_sha256')==p['old_source_sha256']
         and review.get('new_source_sha256')==p['new_source_sha256']
         and review.get('diff_sha256')==pins['diff']['sha256']
         and review.get('test_report_sha256')==pins['tests']['sha256']
         and review.get('reviewer') and review.get('implementation_author')
         and review['reviewer']!=review['implementation_author'], 'IMPLEMENTATION_INDEPENDENT_REVIEW_REQUIRED')
    if pending or assembly:
        need(review.get('review_scope')==p['review_scope'] and review.get('slot_id')==p.get('slot_id')
             and review.get('compiler_branch_sha256')==p.get('compiler_branch_sha256'),
             'IMPLEMENTATION_REVIEW_EXACT_SCOPE_REQUIRED')
    ids=p.get('task_ids',[])
    need(isinstance(ids,list) and 1<=len(ids)<=3 and len(set(ids))==len(ids)
         and review.get('task_ids')==ids,'IMPLEMENTATION_EXACT_PENDING_NODE_SCOPE_REQUIRED')
    tasks=conn.execute('SELECT * FROM tasks WHERE id=ANY(%s::uuid[]) ORDER BY id',(ids,)).fetchall()
    if assembly:
        from .research_compiler import frozen_branch
        need(len(tasks)==len(ids)==1 and tasks[0]['kind']=='evidence_assembly','IMPLEMENTATION_ONE_ASSEMBLER_ONLY')
        task=tasks[0];run,branch=frozen_branch(conn,root,task)
        need(p.get('compiler_branch_sha256')==branch['binding_sha256'],'IMPLEMENTATION_ASSEMBLY_BRANCH_PIN_REQUIRED')
        pin={'task_id':str(task['id']),'run_id':str(run['id']),'execution_id':str(task['execution_id']),
             'node_key':task['node_key'],'kind':task['kind'],'parameters_sha256':digest(task['parameters'])}
        return row,{'proof_sha256':row['sha256'],'root_id':str(root['id']),'root_contract_sha256':root['contract_sha256'],
            'old_source_sha256':p['old_source_sha256'],'new_source_sha256':p['new_source_sha256'],
            'tasks':[pin],'evidence':pins,'child_approval_id':None,'scope':'FROZEN_ASSEMBLY_NODE',
            'compiler_branch_sha256':branch['binding_sha256'],'resource_authorization_created':False},tasks
    need(len(tasks)==len(ids) and {t['kind'] for t in tasks}<={'d2','qc','plip'}
         and sum(t['kind']=='d2' for t in tasks)==1,'IMPLEMENTATION_ONE_CHILD_AND_ITS_QC_PLIP_ONLY')
    child_task=next(t for t in tasks if t['kind']=='d2')
    child=conn.execute('SELECT * FROM research_gpu_children WHERE root_id=%s AND task_id=%s',
                       (root['id'],child_task['id'])).fetchone()
    child_approval=conn.execute('SELECT * FROM approvals WHERE id=%s',(child['approval_id'],)).fetchone() if child else None
    pending_binding=None
    if pending:
        from .research_compiler import frozen_slot_binding
        pending_binding=frozen_slot_binding(conn,root,child_task,p.get('slot_id'))
        need(p.get('compiler_branch_sha256')==pending_binding['compiler_branch_sha256'],
             'IMPLEMENTATION_PENDING_BRANCH_PIN_REQUIRED')
    need(pending and child is None or child and digest(child['binding'])==child['binding_sha256'] and child_approval
         and child_approval['kind']=='CLOUD_D2_EXECUTION' and child_approval['status']=='APPROVED'
         and child_approval['decision'].get('decision')=='APPROVE'
         and child_approval['decision'].get('explicit_authorization') is True,
         'IMPLEMENTATION_EXISTING_APPROVED_CHILD_REQUIRED')
    by_kind={t['kind']:t for t in tasks}
    need(len(by_kind)==len(tasks),'IMPLEMENTATION_DUPLICATE_NODE_KIND')
    for kind,parent_kind in [('qc','d2'),('plip','qc')]:
        if kind in by_kind:
            need(parent_kind in by_kind and conn.execute('''SELECT 1 FROM task_dependencies
                WHERE run_id=%s AND node_key=%s AND depends_on=%s''',
                (child_task['run_id'],by_kind[kind]['node_key'],by_kind[parent_kind]['node_key'])).fetchone(),
                'IMPLEMENTATION_EXACT_CHILD_DEPENDENCY_REQUIRED')
    scope=[]
    for t in tasks:
        run=conn.execute('SELECT * FROM runs WHERE id=%s',(t['run_id'],)).fetchone()
        need(t['run_id']==child_task['run_id'] and run['research_id']==root['research_id']
             and run['source_manifest_sha256']==p['old_source_sha256']
             and t['parameters'].get('research_root_id')==str(root['id'])
             and all(t['parameters'].get(k)==child_task['parameters'].get(k)
                     for k in ('molecule_id','target_accession','seed','stage')),'IMPLEMENTATION_NODE_SCOPE_DRIFT')
        scope.append({'task_id':str(t['id']),'run_id':str(t['run_id']),'execution_id':str(t['execution_id']),
                      'node_key':t['node_key'],'kind':t['kind'],'parameters_sha256':digest(t['parameters'])})
    result={'proof_sha256':row['sha256'],'root_id':str(root['id']),'root_contract_sha256':root['contract_sha256'],
        'old_source_sha256':p['old_source_sha256'],'new_source_sha256':p['new_source_sha256'],
        'tasks':scope,'evidence':pins,'child_approval_id':None if pending else str(child['approval_id']),
        'resource_authorization_created':False,
        'scope':'FROZEN_PENDING_SLOT' if pending else 'ONE_EXISTING_CHILD_IMPLEMENTATION_MAINTENANCE'}
    if pending:result['pending_slot']=pending_binding
    return row,result,tasks


def _locked_proof(conn,root_id,artifact_id):
    # Same run -> task -> root order as worker/ticket mutations. Re-read proof
    # after locks; a task cannot be claimed between the review and its decision.
    from .research_execution import get_root
    root=get_root(conn,root_id)
    _,_,tasks=_proof(conn,root,artifact_id)
    from .queue import lock_run
    for run_id in sorted({str(t['run_id']) for t in tasks}):lock_run(conn,run_id)
    conn.execute('SELECT id FROM tasks WHERE id=ANY(%s::uuid[]) ORDER BY id FOR UPDATE',
                 ([str(t['id']) for t in tasks],)).fetchall()
    root=get_root(conn,root_id,lock=True)
    return root,_proof(conn,root,artifact_id)


def prepare_review(conn,root_id,artifact_id):
    from .research_execution import get_root,_approval
    root,(row,binding,tasks)=_locked_proof(conn,root_id,artifact_id)
    _review_authority(conn,root,binding)
    old=conn.execute('SELECT * FROM implementation_compatibility_reviews WHERE root_id=%s AND artifact_id=%s',
                     (root_id,artifact_id)).fetchone()
    if old:
        need(old['binding']==binding and old['binding_sha256']==digest(binding),'IMPLEMENTATION_REVIEW_DRIFT')
        return serializable(old)
    for task in tasks:
        need(task['attempt_count']==0 and task['status'] in {'PAUSED','QUEUED','HOLD','BLOCKED'}
             and not execution_context(task['run_id'],task['execution_id']).root.exists(),
             'IMPLEMENTATION_ONLY_UNEXECUTED_CONTEXT_ALLOWED')
        need(not conn.execute('SELECT id FROM external_jobs WHERE task_id=%s',(task['id'],)).fetchone(),
             'IMPLEMENTATION_EXISTING_INTENT_FORBIDDEN')
    if binding['scope']=='FROZEN_PENDING_SLOT':
        need(not conn.execute('SELECT task_id FROM research_gpu_children WHERE root_id=%s AND slot_id=%s',
             (root_id,binding['pending_slot']['slot_id'])).fetchone(),'IMPLEMENTATION_PENDING_SLOT_ALREADY_DERIVED')
    identifier=new_id();scope={'root_id':str(root_id),'artifact_id':str(artifact_id),'artifact_sha256':row['sha256'],
                               'binding_sha256':digest(binding),'resource_authorization_created':False}
    conn.execute("INSERT INTO approvals(id,run_id,kind,status,scope,decision) VALUES(%s,%s,%s,'PENDING',%s,'{}')",
                 (identifier,tasks[0]['run_id'],KIND,json_value(scope)))
    return serializable(conn.execute('''INSERT INTO implementation_compatibility_reviews
        (id,root_id,artifact_id,task_ids,binding,binding_sha256) VALUES(%s,%s,%s,%s::uuid[],%s,%s) RETURNING *''',
        (identifier,root_id,artifact_id,[str(t['id']) for t in tasks],json_value(binding),digest(binding))).fetchone())


def decide_review(conn,root_id,review_id,decision,reason):
    from .research_execution import get_root,_approval
    saved=conn.execute('SELECT * FROM implementation_compatibility_reviews WHERE id=%s AND root_id=%s',
                       (review_id,root_id)).fetchone()
    need(saved is not None and decision in {'APPROVE','REJECT'},'IMPLEMENTATION_REGISTERED_REVIEW_REQUIRED')
    root,(_,binding,tasks)=_locked_proof(conn,root_id,saved['artifact_id'])
    _review_authority(conn,root,binding)
    need(binding==saved['binding'] and digest(binding)==saved['binding_sha256'],'IMPLEMENTATION_REVIEW_DRIFT')
    if decision=='APPROVE':
        for task in tasks:
            need(task['attempt_count']==0 and task['status']!='COMPLETED'
                 and not execution_context(task['run_id'],task['execution_id']).root.exists()
                 and not conn.execute('SELECT id FROM external_jobs WHERE task_id=%s',(task['id'],)).fetchone(),
                 'IMPLEMENTATION_ONLY_UNEXECUTED_CONTEXT_ALLOWED')
        if binding['scope']=='FROZEN_PENDING_SLOT':
            need(not conn.execute('SELECT task_id FROM research_gpu_children WHERE root_id=%s AND slot_id=%s',
                (root_id,binding['pending_slot']['slot_id'])).fetchone(),'IMPLEMENTATION_PENDING_SLOT_ALREADY_DERIVED')
    row=conn.execute('SELECT * FROM approvals WHERE id=%s FOR UPDATE',(review_id,)).fetchone()
    if row['status']!='PENDING':
        need(row['decision'].get('decision')==decision,'IMPLEMENTATION_DECISION_IMMUTABLE');return serializable(row)
    payload={'decision':decision,'reason':reason,'binding_sha256':saved['binding_sha256'],
             'resource_authorization_created':False}
    return serializable(conn.execute('UPDATE approvals SET status=%s,decision=%s WHERE id=%s RETURNING *',
        ('APPROVED' if decision=='APPROVE' else 'REJECTED',json_value(payload),review_id)).fetchone())


def require_task_source(conn,run,task,*,current=None):
    current=current or source_manifest_hash()
    if task['parameters'].get('independent_execution_id'):
        from .research_execution import get_root
        from .independent_execution import guard_task
        from .independent_source_revision import revision_pin,execution_source
        from .production_execution_revision import revision_pin as production_revision_pin
        effective=guard_task(conn,get_root(conn,task['parameters']['research_root_id']),run,task)
        need(execution_source(effective)==current,'INDEPENDENT_STALE_EXECUTION_VERSION')
        return ({'independent_source_revision':revision_pin(effective),'actual_source_sha256':current,
            **({'production_execution_revision':production_revision_pin(effective),'implementation_source_sha256':current}
                if effective.get('production_execution_revision') else {}),
            **({'worker_implementation_patch':{k:effective['worker_implementation_patch'][k] for k in ('id','scope_sha256')}}
                if effective.get('worker_implementation_patch') else {}),
            **({'input_amendment':{k:effective['input_amendment'][k] for k in ('id','scope_sha256','contract_sha256')}}
                if effective.get('input_amendment') else {}),
            'original_source_sha256':run['source_manifest_sha256']} if effective.get('source_revision') else None)
    if run['source_manifest_sha256']==current:return None
    root_id=task['parameters'].get('research_root_id')
    need(root_id and task['kind'] in {'d2','qc','plip','evidence_assembly'},'SOURCE_MANIFEST_CHANGED_NEW_RUN_REQUIRED')
    records=conn.execute('''SELECT c.* FROM implementation_compatibility_reviews c JOIN approvals a ON a.id=c.id
        WHERE c.root_id=%s AND %s=ANY(c.task_ids) AND a.status='APPROVED'
        AND c.binding->>'new_source_sha256'=%s''',(root_id,task['id'],current)).fetchall()
    need(len(records)==1,'EXACT_NODE_IMPLEMENTATION_COMPATIBILITY_REQUIRED')
    saved=records[0]
    from .research_execution import get_root,_approval
    root=get_root(conn,root_id)
    authority,_=_approval(conn,root)
    need(authority['status']=='APPROVED' and authority['decision'].get('decision')=='APPROVE'
         and authority['decision'].get('explicit_resource_authorization') is True
         and authority['decision'].get('approved_contract_sha256')==root['contract_sha256'],
         'IMPLEMENTATION_ORIGINAL_ROOT_APPROVAL_REQUIRED')
    row,binding,_=_proof(conn,root,saved['artifact_id'])
    approval=conn.execute('SELECT * FROM approvals WHERE id=%s',(saved['id'],)).fetchone()
    need(binding==saved['binding'] and digest(binding)==saved['binding_sha256']
         and approval['kind']==KIND and approval['decision'].get('decision')=='APPROVE'
         and approval['decision'].get('binding_sha256')==saved['binding_sha256']
         and approval['scope'].get('artifact_sha256')==row['sha256']
         and run['source_manifest_sha256']==binding['old_source_sha256'],'IMPLEMENTATION_APPROVED_BINDING_DRIFT')
    matches=[t for t in binding['tasks'] if t['task_id']==str(task['id'])]
    need(len(matches)==1 and matches[0]=={'task_id':str(task['id']),'run_id':str(run['id']),
         'execution_id':str(task['execution_id']),'node_key':task['node_key'],'kind':task['kind'],
         'parameters_sha256':digest(task['parameters'])},'IMPLEMENTATION_EXACT_NODE_BINDING_DRIFT')
    return {'review_id':str(saved['id']),'proof_artifact_id':str(saved['artifact_id']),
            'old_source_sha256':binding['old_source_sha256'],'actual_source_sha256':current}


def check_task_source(db,run,task):
    with db.transaction() as conn:return require_task_source(conn,run,task)


def require_pending_slot_review(conn,root,run,task,slot_id):
    proof=require_task_source(conn,run,task)
    need(proof is not None,'IMPLEMENTATION_EXPLICIT_PENDING_SLOT_REVIEW_REQUIRED')
    saved=conn.execute('SELECT * FROM implementation_compatibility_reviews WHERE id=%s',(proof['review_id'],)).fetchone()
    need(saved['binding']['scope']=='FROZEN_PENDING_SLOT'
         and saved['binding']['pending_slot']['slot_id']==slot_id
         and saved['binding']['root_id']==str(root['id']),'IMPLEMENTATION_EXACT_PENDING_SLOT_REVIEW_REQUIRED')
    return proof


def _review_authority(conn,root,binding):
    from .research_execution import _approval
    authority,_=_approval(conn,root,require_approved=binding['scope']!='FROZEN_ASSEMBLY_NODE')
    need(authority['status']=='APPROVED' and authority['decision'].get('decision')=='APPROVE'
         and authority['decision'].get('explicit_resource_authorization') is True,
         'IMPLEMENTATION_ORIGINAL_ROOT_APPROVAL_REQUIRED')


def resume_assembly(conn,root_id,review_id):
    """Local assembly only, after every original dependency really completed."""
    saved=conn.execute('SELECT * FROM implementation_compatibility_reviews WHERE id=%s AND root_id=%s',
                       (review_id,root_id)).fetchone()
    need(saved and saved['binding']['scope']=='FROZEN_ASSEMBLY_NODE','IMPLEMENTATION_ASSEMBLY_REVIEW_REQUIRED')
    root,(_,binding,tasks)=_locked_proof(conn,root_id,saved['artifact_id']);task=tasks[0]
    run=conn.execute('SELECT * FROM runs WHERE id=%s',(task['run_id'],)).fetchone()
    proof=require_task_source(conn,run,task)
    need(proof and proof['review_id']==str(review_id) and task['attempt_count']==0
         and task['status'] in {'PAUSED','QUEUED'} and run['desired_state']!='CANCELLED'
         and not execution_context(task['run_id'],task['execution_id']).root.exists(),
         'IMPLEMENTATION_ASSEMBLY_NOT_UNEXECUTED')
    need(not conn.execute('''SELECT p.id FROM task_dependencies d JOIN tasks p
        ON p.run_id=d.run_id AND p.node_key=d.depends_on
        WHERE d.run_id=%s AND d.node_key=%s AND p.status<>'COMPLETED' ''',
        (run['id'],task['node_key'])).fetchone(),'IMPLEMENTATION_ASSEMBLY_DEPENDENCIES_NOT_COMPLETE')
    from .db import event
    changed=task['status']=='PAUSED'
    conn.execute("UPDATE tasks SET status='QUEUED',resume_status=NULL,error_code=NULL WHERE id=%s",(task['id'],))
    conn.execute("UPDATE runs SET desired_state='RUNNING',status='QUEUED',updated_at=now() WHERE id=%s",(run['id'],))
    if changed:event(conn,run['id'],'IMPLEMENTATION_REVIEWED_ASSEMBLY_RESUMED',{'review_id':str(review_id),
        'task_id':str(task['id']),'new_gpu_jobs':0,'new_resource_authorization':False})
    return {'status':'QUEUED','task_id':str(task['id']),'new_attempts':0,'gpu_tasks_resumed':0}
