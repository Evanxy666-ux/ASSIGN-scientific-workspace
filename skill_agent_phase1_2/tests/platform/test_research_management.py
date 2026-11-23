from concurrent.futures import ThreadPoolExecutor

from skill_agent_phase1_2.backend import cloud_nodes, queue
from skill_agent_phase1_2.backend.db import json_value,new_id
from skill_agent_phase1_2.tests.platform.test_cloud_nodes import _advance, cloud_scenario
from skill_agent_phase1_2.tests.platform.test_platform import client,database,post,queued


def test_duplicate_decision_receipt_and_revisioned_archive(client,database):
    body={'name':'Cohort 1','target_accession':'O60885','species':'Human','objective':'Offline QA'}
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(lambda key:post(client,'/researches',body,key),['create-race-a','create-race-b']))
    assert sorted(r.status_code for r in results)==[200,409]
    i=next(i for i,r in enumerate(results) if r.status_code==200)
    key=['create-race-a','create-race-b'][i]
    row=results[i].json()
    rid=row['id']
    assert row['revision']==1 and row['action']=='CREATED'
    assert client.get('/api/v1/researches/creation-receipt',params={'key':key}).json()['research_id']==rid
    assert post(client,'/researches',body,key).headers['Idempotent-Replay']=='true'
    mismatch=post(client,'/researches',dict(body,name='Ｃohort   1'))
    assert mismatch.status_code==409 and mismatch.json()['detail']['matches'][0]['id']==rid
    similar=post(client,'/researches',dict(body,name='Cohort-1'))
    assert similar.status_code==409 and similar.json()['detail']['matches'][0]['match_reason']=='SIMILAR'
    assert post(client,'/researches',dict(body,name='Cohort-1',duplicate_action='continue')).status_code==409
    continued=post(client,'/researches',dict(body,duplicate_action='continue',existing_research_id=rid)).json()
    assert continued['action']=='CONTINUED' and continued['id']==rid
    assert post(client,'/researches',dict(body,duplicate_action='continue',existing_research_id=new_id())).status_code==409
    separate=post(client,'/researches',dict(body,duplicate_action='create_separate')).json()
    assert separate['id']!=rid
    assert post(client,'/researches',dict(body,duplicate_action='continue')).status_code==409
    update=post(client,f'/researches/{rid}/metadata',{'revision':1,'display_name':'Second name','archived':True})
    assert update.status_code==200 and update.json()['revision']==2 and update.json()['name']==body['name']
    assert post(client,f'/researches/{rid}/metadata',{'revision':1,'description':'stale'}).status_code==409
    assert rid not in [x['id'] for x in client.get('/api/v1/researches?view=summary').json()['items']]
    assert rid in [x['id'] for x in client.get('/api/v1/researches?view=summary&include_archived=true').json()['items']]
    base=f'/api/v1/researches/{rid}'
    page=client.get(base+'/activity?limit=1').json()
    assert page['items'][0]['kind']=='RESEARCH_ARCHIVED'
    older=client.get(base+'/activity',params={'before':page['next_before']}).json()
    assert all(i['kind']!='RESEARCH_ARCHIVED' for i in older['items'])
    assert {i['kind'] for i in older['items']}=={'RESEARCH_CREATED','RESEARCH_CONTINUED'}
    stages=client.get(base+'/workflow').json()
    assert len(stages['stages'])==14 and stages['next_stage']=='molecular_input'
    assert all(s['total'] is None for s in stages['stages'][1:])
    assert client.get(base+'/workspace').json()['workflow']==stages


def test_scoped_run_controls_idempotent_and_archived_work_visible(database,client):
    run_id,_,_=queued(database)
    rid=str(client.get('/api/v1/runs/'+run_id).json()['research_id'])
    other=post(client,'/researches',{'name':'Another','target_accession':'O60885'}).json()['id']
    base=f'/researches/{rid}/tasks/{run_id}'
    assert client.get('/api/v1'+base).json()['items'][0]['attempts']==[]
    assert client.get(f'/api/v1/researches/{other}/tasks/{run_id}').status_code==404
    command={'expected_status':'QUEUED','reason':'User pause'}
    assert post(client,f'/researches/{other}/tasks/{run_id}/pause',command).status_code==404
    assert post(client,base+'/pause',command,'scope-pause-key').json()['status']=='PAUSED'
    assert post(client,base+'/pause',command,'scope-pause-key').headers['Idempotent-Replay']=='true'
    receipt=client.get('/api/v1'+base+'/pause/receipt?key=scope-pause-key').json()
    assert (receipt['status'],receipt['run_id'],receipt['research_id'])==('PAUSED',run_id,rid)
    assert client.get('/api/v1'+base+'/resume/receipt?key=scope-pause-key').status_code==404
    assert client.get(f'/api/v1/researches/{other}/tasks/{run_id}/pause/receipt?key=scope-pause-key').status_code==404
    assert post(client,base+'/resume',command).status_code==409
    assert post(client,base+'/resume',dict(command,expected_status='PAUSED')).json()['status']=='QUEUED'
    assert post(client,f'/researches/{rid}/metadata',{'revision':0,'archived':True}).status_code==200
    rows=client.get('/api/v1/tasks?state=QUEUED').json()['items']
    assert any(r['run_id']==run_id and r['archived'] for r in rows)


def test_resume_preserves_ungranted_d2_and_late_scientific_holds(database):
    run_id,owner,_=queued(database)
    with database.transaction() as conn:
        for reason in ('SCOPE_DECISION_REQUIRED','FIRST_SEED_QC_REQUIRED'):
            conn.execute("""INSERT INTO tasks(id,run_id,kind,status,execution_id,node_key,error_code)
                VALUES(%s,%s,'d2','PAUSED',%s,%s,%s)""",(new_id(),run_id,new_id(),reason,reason))
        queue.control_run(conn,run_id,'pause')
        queue.control_run(conn,run_id,'resume')
        states=conn.execute('SELECT id,status,attempt_count FROM tasks WHERE run_id=%s',(run_id,)).fetchall()
        assert {s['status'] for s in states if str(s['id'])!=owner}=={'PAUSED'}
        assert all(s['attempt_count']==0 for s in states)
        assert conn.execute('SELECT count(*) n FROM external_jobs').fetchone()['n']==0


def test_input_and_identity_progress_are_scoped_and_partial(client,database):
    a,b=[post(client,'/researches',{'name':'Matched','target_accession':'O60885','duplicate_action':'create_separate'}).json()['id'] for _ in range(2)]
    def stages(study):
        return {s['key']:s for s in client.get(f'/api/v1/researches/{study}/workflow').json()['stages']}
    source_id=new_id()
    with database.transaction() as conn:
        conn.execute("""INSERT INTO input_batches(id,research_id,kind,status,content_sha256,metadata)
            VALUES(%s,%s,'RAW_CSV_BYTES','UPLOADED','synthetic','{}')""",(source_id,a))
    assert stages(a)['molecular_input']['state']=='IN_PROGRESS'
    assert stages(b)['molecular_input']['state']=='NOT_STARTED'
    studies={r['id']:r for r in client.get('/api/v1/researches?view=summary').json()['items']}
    assert 'NEEDS_ACTION' in studies[a]['study_filters'] and 'NOT_STARTED' in studies[b]['study_filters']
    assert studies[a]['next_action']['key']=='molecular_input' and studies[b]['next_action']['state']=='NOT_STARTED'
    assert all(studies[a][k]==0 for k in ('registered_molecule_count','running_task_count','completed_prediction_count'))
    with database.transaction() as conn:
        bid=new_id()
        conn.execute("""INSERT INTO input_batches(id,research_id,kind,status,content_sha256,metadata)
            VALUES(%s,%s,'MOLECULES','IMPORTED','manual','{}')""",(bid,a))
        for ordinal in (1,2):
            src=new_id()
            conn.execute('INSERT INTO source_records(id,batch_id,ordinal,raw_record) VALUES(%s,%s,%s,\'{}\')',(src,bid,ordinal))
            identity={'identity_hash':'6'*64,'full_inchikey':'SYNTHETIC-ONLY'}
            conn.execute("""INSERT INTO molecules(id,batch_id,source_record_id,external_id,role,identity_status,identity)
                VALUES(%s,%s,%s,%s,'CANDIDATE','REGISTERED_AS_REPRESENTED',%s)""",
                (new_id(),bid,src,'m'+str(ordinal),json_value(identity)))
            if ordinal==1:
                conn.execute('INSERT INTO chemical_entities VALUES(%s,%s,%s,now())',
                    (identity['identity_hash'],identity['full_inchikey'],json_value(identity)))
                conn.execute("""INSERT INTO source_chemical_bindings(source_record_id,identity_hash,status,detail)
                    VALUES(%s,%s,'REGISTERED','{}')""",(src,identity['identity_hash']))
    m=stages(a)
    assert m['molecular_input']['state']=='IN_PROGRESS'
    assert (m['identity_qc']['state'],m['identity_qc']['completed'],m['identity_qc']['total'])==('PARTIAL',1,2)
    with database.transaction() as conn:
        conn.execute("""INSERT INTO input_batches(id,research_id,kind,status,content_sha256,metadata)
            VALUES(%s,%s,'DRUGCLIP','IMPORTED','confirmed',%s)""",(new_id(),a,json_value({'source_input_id':str(source_id)})))
    assert client.get(f'/api/v1/researches/{a}/workflow').json()['next_stage']=='target_preflight'
    studies={r['id']:r for r in client.get('/api/v1/researches?view=summary').json()['items']}
    assert studies[a]['registered_molecule_count']==1 and studies[b]['registered_molecule_count']==0
    assert studies[a]['next_action']['key']=='target_preflight'


def test_paused_run_reconciles_registered_remote_without_admitting_new_seeds(cloud_scenario,client):
    s=cloud_scenario
    cloud_nodes.execute_cloud_node(s.db,s.task,s.run,s.folder,runtime=s.runtime)
    with s.db.transaction() as conn:
        tail=new_id()
        conn.execute("""INSERT INTO tasks(id,run_id,kind,node_key,required_capability,status,execution_id)
            VALUES(%s,%s,'d2','planned.seed29','SCIENCE_EVALUATION_V1','QUEUED',%s)""",
            (tail,s.run['id'],new_id()))
        queue.control_run(conn,s.run['id'],'pause')
        assert conn.execute('SELECT status FROM tasks WHERE id=%s',(tail,)).fetchone()['status']=='PAUSED'
        before=conn.execute('SELECT count(*) n FROM external_jobs WHERE task_id=%s',(s.task['id'],)).fetchone()
    check=_advance(s)
    assert queue.boundary(s.db,check,'read existing receipt')
    cloud_nodes.execute_cloud_node(s.db,check,s.run,s.folder,runtime=s.runtime)
    with s.db.transaction() as conn:
        assert conn.execute('SELECT status FROM runs WHERE id=%s',(s.run['id'],)).fetchone()['status']=='PAUSED'
        assert conn.execute('SELECT status,attempt_count FROM tasks WHERE id=%s',(tail,)).fetchone()=={'status':'PAUSED','attempt_count':0}
        assert conn.execute('SELECT count(*) n FROM external_jobs WHERE task_id=%s',(s.task['id'],)).fetchone()==before
    assert s.transport.submissions==1 and s.transport.queries==1 and s.transport.cancellations==0
    # Publish synthetic log bytes through the original collector/registry. No
    # scientific validation or prediction is claimed by this queue-control test.
    check=_advance(s)
    with s.db.transaction() as conn:
        job=conn.execute('SELECT remote_id FROM external_jobs WHERE task_id=%s',(s.task['id'],)).fetchone()['remote_id']
    s.transport.remote_state='COMPLETED'
    s.adapter.status(job)
    s.adapter.collect(job,output_root=cloud_nodes.COLLECTION_ROOT)
    record=s.adapter.ledger.get(job)
    cloud_nodes._publish(s.db,check,s.run,s.folder,{'scientific_status':'NOT_EVALUATED',
        'new_prediction_claim':False,'binding':{'job_id':job,'attempt_id':record['attempt_id']},
        'collection_manifest':record['receipt']['collection_manifest']})
    with s.db.transaction() as conn:
        assert conn.execute('SELECT status FROM tasks WHERE id=%s',(s.task['id'],)).fetchone()['status']=='COMPLETED'
        assert conn.execute('SELECT status,attempt_count FROM tasks WHERE id=%s',(tail,)).fetchone()=={'status':'PAUSED','attempt_count':0}
        saved=conn.execute("""SELECT sha256 FROM artifacts WHERE run_id=%s AND execution_id=%s
            AND kind='CLOUD_COLLECTED_OUTPUT'""",(s.run['id'],s.task['execution_id'])).fetchone()
        assert saved['sha256']==record['receipt']['collection_manifest']['files'][0]['sha256']
    # Ambiguous legacy attempts retain their reservation and never display a
    # convenient terminal status belonging to the wrong attempt.
    path=f"/api/v1/researches/{s.run['research_id']}/tasks/{s.run['id']}"
    with s.db.transaction() as conn:
        conn.execute("""INSERT INTO assign_cloud_attempts(job_id,attempt_id,state,grant_id,reserved_cost,reserved_seconds,cost_mode)
            SELECT job_id,'attempt_0002','FAILED',grant_id,reserved_cost,reserved_seconds,cost_mode
            FROM assign_cloud_attempts WHERE job_id=%s AND attempt_id='attempt_0001'""",(job,))
        conn.execute("UPDATE tasks SET result='{}' WHERE id=%s",(s.task['id'],))
    nodes=client.get(path).json()['items']
    viewed=next(t for t in nodes if t['id']==str(s.task['id']))
    assert viewed['external_state']=='EXTERNAL_JOB_UNKNOWN' and viewed['external_binding_issue']=='ATTEMPT_BINDING_UNRESOLVED'
    with s.db.transaction() as conn:
        conn.execute('UPDATE tasks SET result=%s WHERE id=%s',(json_value({'job_id':job,'attempt_id':'attempt_0002'}),s.task['id']))
    assert next(t for t in client.get(path).json()['items'] if t['id']==str(s.task['id']))['external_state']=='FAILED'
