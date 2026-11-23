"""Reviewed source transitions for the same nine frozen unsubmitted D2 jobs."""
from copy import deepcopy
import hashlib
import json
import xml.etree.ElementTree as ET

from .db import json_value,new_id,serializable
from .conditional_execution import need,_sha,_source_hash,_manifest_index
from .independent_target_registry import artifact
from .independent_content_validation import digest, scoped_static_evidence
from ..execution_context import BASE,platform_sources,source_manifest_hash

KIND='INDEPENDENT_EXECUTION_SOURCE_REVISION'
SCHEMA='assign.independent_execution_source_revision.v1'
REVIEW_SCHEMA='assign.independent_source_revision_review.v1'
KIND_SUCCESSOR='INDEPENDENT_EXECUTION_SOURCE_SUCCESSOR'
SUCCESSOR_SCHEMA='assign.independent_execution_source_revision.v2'
SUCCESSOR_REVIEW_SCHEMA='assign.independent_source_revision_review.v2'
EVIDENCE={'old_manifest':'IMPLEMENTATION_SOURCE_MANIFEST','new_manifest':'IMPLEMENTATION_SOURCE_MANIFEST',
    'diff':'IMPLEMENTATION_SOURCE_DIFF','tests':'IMPLEMENTATION_TEST_REPORT','independent_review':'IMPLEMENTATION_INDEPENDENT_REVIEW'}


def execution_source(effective):
    if effective.get('production_local_output_maintenance'):
        return effective['production_local_output_maintenance']['contract']['new_source_sha256']
    if effective.get('production_execution_revision'):
        return effective['production_execution_revision']['contract']['new_source_sha256']
    if effective.get('input_amendment'):
        return effective['input_amendment']['contract']['new_source_sha256']
    if effective.get('worker_implementation_patch'):
        return effective['worker_implementation_patch']['scope']['new_source_sha256']
    revision=effective.get('source_revision')
    return revision['contract']['new_source_sha256'] if revision else effective['contract']['execution_source_manifest_sha256']


def revision_pin(effective):
    revision=effective.get('source_revision')
    return {k:revision[k] for k in ('id','artifact_id','artifact_sha256','contract_sha256')} if revision else None


def task_pin(run,task):
    return {'task_id':str(task['id']),'run_id':str(run['id']),'execution_id':str(task['execution_id']),
        'run_source_sha256':run['source_manifest_sha256'],'node_key':task['node_key'],'kind':task['kind'],
        'parameters_sha256':digest(task['parameters'])}


def frozen_tasks(conn,root,effective):
    # Existing revisions keep checking their exact original 39 identities.
    originals=conn.execute("SELECT * FROM approvals WHERE kind=%s AND scope->>'independent_execution_id'=%s AND status='APPROVED'",
        (KIND,effective['id'])).fetchall()
    need(len(originals)<=1,'INDEPENDENT_SINGLE_SOURCE_REVISION_ONLY')
    if originals:
        scope=originals[0]['scope']
        _,raw=artifact(conn,root['research_id'],{'artifact_id':scope['artifact_id'],'sha256':scope['artifact_sha256']},KIND)
        original=json.loads(raw)
        need(digest(original)==scope['contract_sha256'],'INDEPENDENT_REVISION_ORIGINAL_PIN_ARTIFACT_DRIFT')
        ids=[p['task_id'] for p in original['tasks']]
        rows=conn.execute('SELECT * FROM tasks WHERE id=ANY(%s::uuid[]) ORDER BY id',(ids,)).fetchall()
        need(len(rows)==len(ids),'INDEPENDENT_REVISION_ORIGINAL_TASKS_REQUIRED')
    else:
        rows=conn.execute("SELECT * FROM tasks WHERE parameters->>'independent_execution_id'=%s ORDER BY id",(effective['id'],)).fetchall()
    pins=[];d2=[];branches=[]
    for task in rows:
        run=conn.execute('SELECT * FROM runs WHERE id=%s',(task['run_id'],)).fetchone()
        need(run and run['research_id']==root['research_id']
             and run['source_manifest_sha256']==effective['contract']['execution_source_manifest_sha256']
             and task['parameters'].get('research_root_id')==str(root['id']), 'INDEPENDENT_REVISION_FROZEN_RUN_REQUIRED')
        pins.append(task_pin(run,task))
        if task['kind']=='d2':d2.append(task)
        if str(run['id']) not in {b['run_id'] for b in branches}:
            b=conn.execute('SELECT * FROM research_compiler_branches WHERE root_id=%s AND run_id=%s',(root['id'],run['id'])).fetchone()
            need(b and digest(b['binding'])==b['binding_sha256'],'INDEPENDENT_REVISION_FROZEN_BRANCH_REQUIRED')
            branches.append({'run_id':str(run['id']),'branch_key':b['branch_key'],'binding_sha256':b['binding_sha256']})
    need(len(d2)==9 and len(branches)==3 and sorted(t['parameters'].get('research_root_slot_id') for t in d2)
         ==sorted(s['slot_id'] for s in effective['contract']['slots']), 'INDEPENDENT_REVISION_EXACT_NINE_DRAFTS_REQUIRED')
    return sorted(pins,key=lambda p:p['task_id']),sorted(branches,key=lambda p:p['run_id']),d2


def build_revision(conn,root,effective,*,evidence,new_source_sha256):
    need(not effective.get('source_revision') and _sha(new_source_sha256)
         and new_source_sha256!=effective['contract']['execution_source_manifest_sha256'], 'INDEPENDENT_SINGLE_SOURCE_REVISION_ONLY')
    need(set(evidence)==set(EVIDENCE) and all(set(p)=={'artifact_id','sha256'} and p['artifact_id'] and _sha(p['sha256'])
         for p in evidence.values()),'INDEPENDENT_REVISION_EXACT_EVIDENCE_REQUIRED')
    tasks,branches,_=frozen_tasks(conn,root,effective)
    return {'schema_version':SCHEMA,'scope':'NINE_FROZEN_UNSUBMITTED_INDEPENDENT_D2_ONLY',
        'root_id':str(root['id']),'root_contract_sha256':root['contract_sha256'],
        'independent_execution_id':effective['id'],'independent_contract_sha256':effective['contract_sha256'],
        'old_source_sha256':effective['contract']['execution_source_manifest_sha256'],'new_source_sha256':new_source_sha256,
        'tasks':tasks,'branches':branches,'limits':deepcopy(effective['contract']['limits']),
        'expires_at':effective['contract']['expires_at'],'evidence':deepcopy(evidence),
        'resource_authorization_created':False,'original_authority_unchanged':True,
        'job_specs_and_staged_registrations_unchanged':True,'formal_promotion_authorized':False}


def scope_sha256(contract):
    value=deepcopy(contract);value['evidence'].pop('independent_review',None)
    return digest(value)


@scoped_static_evidence
def validate_evidence(contract,contents,*,current_manifest=None):
    need(set(contents)==set(EVIDENCE),'INDEPENDENT_REVISION_REGISTERED_BYTES_REQUIRED')
    for key,raw in contents.items():
        need(hashlib.sha256(raw).hexdigest()==contract['evidence'][key]['sha256'],'INDEPENDENT_REVISION_EVIDENCE_HASH_DRIFT')
    old,new,changes=[json.loads(contents[k]) for k in ('old_manifest','new_manifest','diff')]
    before,after=_manifest_index(old),_manifest_index(new)
    actual=[{'path':p,'before_sha256':before.get(p),'after_sha256':after.get(p)}
        for p in sorted(before.keys()|after.keys()) if before.get(p)!=after.get(p)]
    need(actual and actual==changes and _source_hash(old)==contract['old_source_sha256']
         and _source_hash(new)==contract['new_source_sha256']
         and (current_manifest is None or new==current_manifest),'INDEPENDENT_REVISION_EXACT_SOURCE_DIFF_REQUIRED')
    for change in actual:
        path=change['path'].replace('\\','/').lower()
        need(not any(p in path for p in ('/policies/','/phase3_replay_inputs/','/model_weights/'))
             and not path.endswith(('/source_bindings.json','/remote_boltz_wrapper.py','/cloud_job_contract.py')),
             'INDEPENDENT_REVISION_FROZEN_SCIENCE_CHANGE_FORBIDDEN')
    xml=ET.fromstring(contents['tests']);cases=list(xml.iter('testcase'))
    need(cases and not list(xml.iter('failure')) and not list(xml.iter('error'))
         and any(not list(c.iter('skipped')) for c in cases),'INDEPENDENT_REVISION_PASSING_TESTS_REQUIRED')
    review=json.loads(contents['independent_review'])
    successor=contract['schema_version']==SUCCESSOR_SCHEMA
    if successor:
        prefix=str(BASE).replace('\\','/').lower()+'/'
        allowed={prefix+'backend/'+name for name in ('queue.py','independent_source_revision.py',
            'independent_msa_validation.py','independent_target_registry.py','launch_readiness.py','cloud_nodes.py')}
        need(all(c['path'].replace('\\','/').lower() in allowed
             or c['path'].replace('\\','/').lower().startswith(prefix+'tests/') for c in actual),
             'INDEPENDENT_SUCCESSOR_QUEUE_MSA_REPAIR_FILES_ONLY')
    expected={'schema_version':SUCCESSOR_REVIEW_SCHEMA if successor else REVIEW_SCHEMA,'decision':'APPROVE','scope_sha256':scope_sha256(contract),
        **{k:contract[k] for k in ('scope','root_id','root_contract_sha256','independent_execution_id',
            'independent_contract_sha256','old_source_sha256','new_source_sha256')},
        'diff_sha256':contract['evidence']['diff']['sha256'],'test_report_sha256':contract['evidence']['tests']['sha256'],
        'nine_original_slots_and_budget_unchanged':True,'original_authority_and_frozen_tasks_unchanged':True,
        'job_specs_registrations_protocol_weights_unchanged':True,'fresh_claim_and_submit_ticket_still_required':True,
        'formal_promotion_forbidden':True,'no_new_resource_authorization':True}
    if successor:
        expected.update(previous_revision=contract['previous_revision'],
            original_source_sha256=contract['original_source_sha256'],
            launch_state_sha256=digest(contract['launch_state']),
            heartbeat_row_lock_removed_without_weakening_claim_guards=True,
            msa_reuse_scoped_to_verified_bytes_with_live_authority_checks=True,
            existing_children_and_tickets_preserved=True,all_pending_tasks_paused_and_unspent=True)
    need(all(review.get(k)==v for k,v in expected.items()) and review.get('reviewer') and review.get('implementation_author')
         and review['reviewer']!=review['implementation_author'],'INDEPENDENT_REVISION_INDEPENDENT_REVIEW_REQUIRED')


def _load(conn,root,effective,pin,*,current=False):
    row,raw=artifact(conn,root['research_id'],pin,KIND);contract=json.loads(raw)
    expected=build_revision(conn,root,effective,evidence=contract['evidence'],new_source_sha256=contract['new_source_sha256'])
    need(contract==expected,'INDEPENDENT_REVISION_IMMUTABLE_SCOPE_DRIFT')
    contents={k:artifact(conn,root['research_id'],contract['evidence'][k],kind)[1] for k,kind in EVIDENCE.items()}
    validate_evidence(contract,contents,current_manifest=platform_sources() if current else None)
    return row,contract


def _scope(row,contract):
    return {'root_id':contract['root_id'],'independent_execution_id':contract['independent_execution_id'],
        'artifact_id':str(row['id']),'artifact_sha256':row['sha256'],'contract_sha256':digest(contract),
        'scope_sha256':scope_sha256(contract),'old_source_sha256':contract['old_source_sha256'],
        'new_source_sha256':contract['new_source_sha256'],'resource_authorization_created':False}


def with_revision(conn,root,effective,*,require_current=True):
    from . import independent_gc_source_revision as gc_revision
    from . import independent_recovery_source_revision as recovery_revision
    from . import independent_input_amendment as input_amendment
    from . import production_execution_revision as production_revision
    production_rows=production_revision.approved_rows(conn,root['id'],effective['id'])
    maintenance_rows=production_revision.maintenance_rows(conn,root['id'],effective['id'])
    need(not maintenance_rows or production_rows,'PRODUCTION_MAINTENANCE_APPROVED_BASE_REQUIRED')
    legacy_current=require_current and not production_rows
    amendment_rows=(input_amendment.approved_rows(conn)
        if str(root['id'])==input_amendment.ROOT and effective['id']==input_amendment.AUTHORITY else [])
    recovery_rows=recovery_revision.approved_rows(conn,effective['id'])
    gc_rows=gc_revision.approved_rows(conn,effective['id'])
    need(not recovery_rows or gc_rows,'RECOVERY_REVISION_APPROVED_V3_REQUIRED')
    need(not production_rows or amendment_rows,'PRODUCTION_REVISION_PREVIOUS_INPUT_AMENDMENT_REQUIRED')
    rows=conn.execute("SELECT * FROM approvals WHERE kind=%s AND scope->>'independent_execution_id'=%s AND status='APPROVED'",
        (KIND,effective['id'])).fetchall()
    need(len(rows)<=1,'INDEPENDENT_SINGLE_SOURCE_REVISION_ONLY')
    successors=conn.execute("SELECT * FROM approvals WHERE kind=%s AND scope->>'independent_execution_id'=%s AND status='APPROVED'",
        (KIND_SUCCESSOR,effective['id'])).fetchall()
    need(len(successors)<=1 and (not successors or rows),'INDEPENDENT_SINGLE_SUCCESSOR_AFTER_V1_ONLY')
    need(not gc_rows or successors,'GC_REVISION_APPROVED_V2_REQUIRED')
    if rows:
        approved=rows[0];scope=approved['scope']
        row,contract=_load(conn,root,effective,{'artifact_id':scope['artifact_id'],'sha256':scope['artifact_sha256']},current=legacy_current and not successors)
        need(approved['run_id']==root['source_run_id'] and scope==_scope(row,contract)
             and approved['decision'].get('decision')=='APPROVE'
             and approved['decision'].get('explicit_source_compatibility_approval') is True
             and approved['decision'].get('prepared_scope_sha256')==digest(scope)
             and approved['decision'].get('approved_contract_sha256')==digest(contract),'INDEPENDENT_REVISION_APPROVAL_DRIFT')
        effective={**effective,'source_revision':{'id':str(approved['id']),'artifact_id':str(row['id']),
            'artifact_sha256':row['sha256'],'contract_sha256':digest(contract),'contract':contract}}
    if successors:
        approved=successors[0];scope=approved['scope']
        row,contract=_load_successor(conn,root,effective,{'artifact_id':scope['artifact_id'],'sha256':scope['artifact_sha256']},current=legacy_current and not gc_rows)
        need(approved['run_id']==root['source_run_id'] and scope==_successor_scope(row,contract)
             and approved['decision'].get('decision')=='APPROVE'
             and approved['decision'].get('explicit_source_compatibility_approval') is True
             and approved['decision'].get('prepared_scope_sha256')==digest(scope)
             and approved['decision'].get('approved_contract_sha256')==digest(contract),'INDEPENDENT_REVISION_APPROVAL_DRIFT')
        effective={**effective,'source_revision':{'id':str(approved['id']),'artifact_id':str(row['id']),
            'artifact_sha256':row['sha256'],'contract_sha256':digest(contract),'contract':contract}}
    effective=gc_revision.resolve_approved(conn,root,effective,gc_rows,require_current=legacy_current and not recovery_rows)
    patch_rows=recovery_revision.worker_patch_rows(conn)
    effective=recovery_revision.resolve_approved(conn,root,effective,recovery_rows,require_current=legacy_current and not patch_rows)
    if patch_rows:
        effective=recovery_revision.with_worker_patch(conn,effective,current=legacy_current and not amendment_rows)
    effective=input_amendment.resolve_approved(conn,root,effective,amendment_rows,require_current=legacy_current)
    effective=production_revision.resolve_approved(conn,root,effective,production_rows,
        require_current=require_current and not maintenance_rows)
    effective=production_revision.resolve_maintenance(conn,root,effective,maintenance_rows,require_current=require_current)
    if require_current:
        need(execution_source(effective)==source_manifest_hash(),'INDEPENDENT_STALE_EXECUTION_VERSION')
    return effective


def _unstarted(conn,root,effective):
    from .research_execution import _immutable_source_guard
    _immutable_source_guard(conn,root)
    from ..execution_context import execution_context
    pending=conn.execute("SELECT * FROM tasks WHERE parameters->>'independent_execution_id'=%s AND status<>'COMPLETED'",
        (effective['id'],)).fetchall()
    need(all(t['attempt_count']==0 and not execution_context(t['run_id'],t['execution_id']).root.exists() for t in pending),
         'INDEPENDENT_REVISION_UNSTARTED_OUTPUT_CONTEXT_REQUIRED')
    _,branches,tasks=frozen_tasks(conn,root,effective);ids=[t['id'] for t in tasks]
    need(all(t['attempt_count']==0 and t['status']=='PAUSED' for t in tasks)
         and not conn.execute('SELECT 1 FROM task_attempts WHERE task_id=ANY(%s::uuid[])',(ids,)).fetchone()
         and not conn.execute('SELECT 1 FROM external_jobs WHERE task_id=ANY(%s::uuid[])',(ids,)).fetchone()
         and not conn.execute('SELECT 1 FROM research_launch_consumptions WHERE task_id=ANY(%s::uuid[])',(ids,)).fetchone()
         and not conn.execute("SELECT 1 FROM research_gpu_children WHERE root_id=%s AND slot_id NOT LIKE 'G-A:%%'",(root['id'],)).fetchone()
         and not conn.execute("SELECT 1 FROM assign_cloud_jobs WHERE spec->'execution_namespace'->>'id'=ANY(%s)",
             ([b['run_id'] for b in branches],)).fetchone()
         and not conn.execute("SELECT 1 FROM tasks WHERE parameters->>'independent_execution_id'=%s AND status='RUNNING'",(effective['id'],)).fetchone(),
         'INDEPENDENT_REVISION_ALL_NINE_UNCLAIMED_NO_INTENT_OR_CHILD_REQUIRED')


def prepare_revision(conn,root_id,authority_id,pin):
    from .research_execution import get_root
    from .independent_execution import guard_root
    root=get_root(conn,root_id,lock=True)
    effective=guard_root(conn,root,authority_id,require_current=False)
    row,contract=_load(conn,root,effective,pin,current=True);_unstarted(conn,root,effective)
    scope=_scope(row,contract)
    old=conn.execute("SELECT * FROM approvals WHERE kind=%s AND scope->>'independent_execution_id'=%s",(KIND,effective['id'])).fetchall()
    if old:
        need(len(old)==1 and old[0]['scope']==scope and old[0]['status']=='PENDING','INDEPENDENT_SINGLE_SOURCE_REVISION_ONLY')
        return serializable(old[0])
    return serializable(conn.execute("INSERT INTO approvals(id,run_id,kind,status,scope,decision) VALUES(%s,%s,%s,'PENDING',%s,%s) RETURNING *",
        (new_id(),root['source_run_id'],KIND,json_value(scope),json_value({'prepared_scope_sha256':digest(scope),
         'explicit_source_compatibility_approval':False,'resource_authorization_created':False}))).fetchone())


def decide_revision(conn,root_id,authority_id,revision_id,*,decision,reason):
    from .research_execution import get_root
    from .independent_execution import guard_root
    need(decision in {'APPROVE','REJECT'} and isinstance(reason,str) and 1<=len(reason.strip())<=1000,'INDEPENDENT_INVALID_DECISION')
    root=get_root(conn,root_id,lock=True)
    row=conn.execute('SELECT * FROM approvals WHERE id=%s FOR UPDATE',(revision_id,)).fetchone()
    need(row and row['kind']==KIND and row['scope'].get('independent_execution_id')==str(authority_id)
         and row['scope'].get('root_id')==str(root_id) and row['status']=='PENDING','INDEPENDENT_REVISION_PENDING_DECISION_REQUIRED')
    if decision=='APPROVE':
        effective=guard_root(conn,root,authority_id,require_current=False)
        artifact_row,contract=_load(conn,root,effective,{'artifact_id':row['scope']['artifact_id'],'sha256':row['scope']['artifact_sha256']},current=True)
        need(row['scope']==_scope(artifact_row,contract) and row['decision']['prepared_scope_sha256']==digest(row['scope']),
             'INDEPENDENT_REVISION_APPROVAL_DRIFT')
        _unstarted(conn,root,effective)
    value={**row['decision'],'decision':decision,'reason':reason,'explicit_source_compatibility_approval':decision=='APPROVE',
        'approved_contract_sha256':row['scope']['contract_sha256'] if decision=='APPROVE' else None}
    return serializable(conn.execute('UPDATE approvals SET status=%s,decision=%s WHERE id=%s RETURNING *',
        ('APPROVED' if decision=='APPROVE' else 'REJECTED',json_value(value),row['id'])).fetchone())


def _launch_state(conn,root,effective):
    """Immutable history already present before the queue-only repair."""
    _,_,tasks=frozen_tasks(conn,root,effective);ids=[t['id'] for t in tasks]
    children=conn.execute("SELECT * FROM research_gpu_children WHERE root_id=%s AND task_id=ANY(%s::uuid[]) ORDER BY slot_id",
        (root['id'],ids)).fetchall()
    need(all(c['task_id'] in ids and c['slot_id']==next(t['parameters']['research_root_slot_id']
         for t in tasks if t['id']==c['task_id']) for c in children), 'INDEPENDENT_SUCCESSOR_EXACT_CHILD_SCOPE_REQUIRED')
    tickets=conn.execute('SELECT * FROM research_launch_readiness WHERE task_id=ANY(%s::uuid[]) ORDER BY generation',(ids,)).fetchall()
    pins=[]
    for child in children:
        approval=conn.execute('SELECT * FROM approvals WHERE id=%s',(child['approval_id'],)).fetchone()
        need(approval and approval['status']=='APPROVED' and digest(child['binding'])==child['binding_sha256'],
             'INDEPENDENT_SUCCESSOR_EXISTING_CHILD_APPROVAL_REQUIRED')
        pins.append({'slot_id':child['slot_id'],'task_id':str(child['task_id']),'approval_id':str(child['approval_id']),
            'binding_sha256':child['binding_sha256'],'row_sha256':digest(serializable(child)),
            'approval_sha256':digest(serializable(approval))})
    need(all(digest(t['binding'])==t['binding_sha256'] for t in tickets),'INDEPENDENT_SUCCESSOR_TICKET_DRIFT')
    return {'children':pins,'tickets':[{'id':str(t['id']),'task_id':str(t['task_id']),
        'generation':t['generation'],'binding_sha256':t['binding_sha256'],'row_sha256':digest(serializable(t))} for t in tickets]}


def build_successor_revision(conn,root,effective,*,evidence,new_source_sha256):
    """Exactly one v2 successor; no rewriting the approved v1 or frozen jobs."""
    previous=effective.get('source_revision')
    need(previous and previous['contract']['schema_version']==SCHEMA and _sha(new_source_sha256)
         and new_source_sha256 not in {execution_source(effective),effective['contract']['execution_source_manifest_sha256']},
         'INDEPENDENT_SINGLE_SUCCESSOR_AFTER_V1_ONLY')
    base=build_revision(conn,root,{k:v for k,v in effective.items() if k!='source_revision'},
        evidence=evidence,new_source_sha256=new_source_sha256)
    need(base['tasks']==previous['contract']['tasks'] and base['branches']==previous['contract']['branches'],
         'INDEPENDENT_SUCCESSOR_ORIGINAL_TASK_SCOPE_REQUIRED')
    return {**base,'schema_version':SUCCESSOR_SCHEMA,'scope':'QUEUE_HEARTBEAT_AND_MSA_VALIDATION_REPAIR_SAME_NINE_UNSUBMITTED_D2',
        'previous_revision':revision_pin(effective),'original_source_sha256':base['old_source_sha256'],
        'old_source_sha256':execution_source(effective),'launch_state':_launch_state(conn,root,effective),
        'fresh_launch_ticket_required_after_revision':True}


def _load_successor(conn,root,effective,pin,*,current=False):
    row,raw=artifact(conn,root['research_id'],pin,KIND_SUCCESSOR);contract=json.loads(raw)
    expected=build_successor_revision(conn,root,effective,evidence=contract['evidence'],new_source_sha256=contract['new_source_sha256'])
    # Later valid child/ticket appends and normal task status changes do not
    # alter the pinned pre-repair history. Every old row remains byte-identical.
    actual=expected['launch_state'];frozen=contract.get('launch_state',{})
    need(set(frozen)=={'children','tickets'} and all(isinstance(frozen[k],list)
         and all(p in actual[k] for p in frozen[k]) for k in frozen), 'INDEPENDENT_SUCCESSOR_LAUNCH_HISTORY_DRIFT')
    expected['launch_state']=frozen
    need(contract==expected,'INDEPENDENT_REVISION_IMMUTABLE_SCOPE_DRIFT')
    contents={k:artifact(conn,root['research_id'],contract['evidence'][k],kind)[1] for k,kind in EVIDENCE.items()}
    validate_evidence(contract,contents,current_manifest=platform_sources() if current else None)
    return row,contract


def _successor_scope(row,contract):
    return {**_scope(row,contract),'previous_revision':contract['previous_revision'],
        'launch_state_sha256':digest(contract['launch_state'])}


def _successor_unstarted(conn,root,effective,contract):
    from .research_execution import _immutable_source_guard
    from ..execution_context import execution_context
    _immutable_source_guard(conn,root)
    tasks,branches,d2=frozen_tasks(conn,root,effective)
    pending=conn.execute("SELECT * FROM tasks WHERE parameters->>'independent_execution_id'=%s AND status<>'COMPLETED'",
        (effective['id'],)).fetchall()
    need(all(t['status']=='PAUSED' and t['attempt_count']==0
         and not execution_context(t['run_id'],t['execution_id']).root.exists() for t in pending),
         'INDEPENDENT_SUCCESSOR_ALL_PENDING_PAUSED_UNSTARTED_REQUIRED')
    ids=list({t['id'] for t in pending+d2})
    need(all(t['status']=='PAUSED' and t['attempt_count']==0 for t in d2)
         and not conn.execute('SELECT 1 FROM task_attempts WHERE task_id=ANY(%s::uuid[])',(ids,)).fetchone()
         and not conn.execute('SELECT 1 FROM external_jobs WHERE task_id=ANY(%s::uuid[])',(ids,)).fetchone()
         and not conn.execute('SELECT 1 FROM research_launch_consumptions WHERE task_id=ANY(%s::uuid[])',(ids,)).fetchone()
         and not conn.execute("SELECT 1 FROM assign_cloud_jobs WHERE spec->'execution_namespace'->>'id'=ANY(%s)",
             ([b['run_id'] for b in branches],)).fetchone(), 'INDEPENDENT_SUCCESSOR_ALL_NINE_UNCLAIMED_NO_INTENT_REQUIRED')
    need(_launch_state(conn,root,effective)==contract['launch_state'],'INDEPENDENT_SUCCESSOR_EXACT_LAUNCH_SNAPSHOT_REQUIRED')


def prepare_successor_revision(conn,root_id,authority_id,pin):
    from .research_execution import get_root
    from .independent_execution import guard_root
    root=get_root(conn,root_id,lock=True)
    effective=guard_root(conn,root,authority_id,require_current=False)
    row,contract=_load_successor(conn,root,effective,pin,current=True)
    _successor_unstarted(conn,root,effective,contract);scope=_successor_scope(row,contract)
    old=conn.execute("SELECT * FROM approvals WHERE kind=%s AND scope->>'independent_execution_id'=%s",(KIND_SUCCESSOR,effective['id'])).fetchall()
    if old:
        need(len(old)==1 and old[0]['scope']==scope and old[0]['status']=='PENDING','INDEPENDENT_SINGLE_SUCCESSOR_AFTER_V1_ONLY')
        return serializable(old[0])
    return serializable(conn.execute("INSERT INTO approvals(id,run_id,kind,status,scope,decision) VALUES(%s,%s,%s,'PENDING',%s,%s) RETURNING *",
        (new_id(),root['source_run_id'],KIND_SUCCESSOR,json_value(scope),json_value({'prepared_scope_sha256':digest(scope),
         'explicit_source_compatibility_approval':False,'resource_authorization_created':False}))).fetchone())


def decide_successor_revision(conn,root_id,authority_id,revision_id,*,decision,reason):
    from .research_execution import get_root
    from .independent_execution import guard_root
    need(decision in {'APPROVE','REJECT'} and isinstance(reason,str) and 1<=len(reason.strip())<=1000,'INDEPENDENT_INVALID_DECISION')
    root=get_root(conn,root_id,lock=True)
    row=conn.execute('SELECT * FROM approvals WHERE id=%s FOR UPDATE',(revision_id,)).fetchone()
    need(row and row['kind']==KIND_SUCCESSOR and row['scope'].get('independent_execution_id')==str(authority_id)
         and row['scope'].get('root_id')==str(root_id) and row['status']=='PENDING','INDEPENDENT_REVISION_PENDING_DECISION_REQUIRED')
    if decision=='APPROVE':
        effective=guard_root(conn,root,authority_id,require_current=False)
        artifact_row,contract=_load_successor(conn,root,effective,{'artifact_id':row['scope']['artifact_id'],'sha256':row['scope']['artifact_sha256']},current=True)
        need(row['scope']==_successor_scope(artifact_row,contract) and row['decision']['prepared_scope_sha256']==digest(row['scope']),
             'INDEPENDENT_REVISION_APPROVAL_DRIFT')
        _successor_unstarted(conn,root,effective,contract)
    value={**row['decision'],'decision':decision,'reason':reason,'explicit_source_compatibility_approval':decision=='APPROVE',
        'approved_contract_sha256':row['scope']['contract_sha256'] if decision=='APPROVE' else None}
    return serializable(conn.execute('UPDATE approvals SET status=%s,decision=%s WHERE id=%s RETURNING *',
        ('APPROVED' if decision=='APPROVE' else 'REJECTED',json_value(value),row['id'])).fetchone())
