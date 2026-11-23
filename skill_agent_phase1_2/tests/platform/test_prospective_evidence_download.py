"""Synthetic scientific bytes; real isolated PostgreSQL, registry, ZIP and HTTP routes."""
import io
import json
import hashlib
from zipfile import ZipFile
from types import SimpleNamespace
from uuid import uuid4

from skill_agent_phase1_2.backend.artifacts import register
from skill_agent_phase1_2.backend.db import json_value
from skill_agent_phase1_2.backend.prospective_evidence_zip import register_package
from skill_agent_phase1_2.backend.prospective_execution import KIND, stable
from skill_agent_phase1_2.execution_context import execution_context
from skill_agent_phase1_2.scientific.contracts import digest
from skill_agent_phase1_2.tests.platform.test_platform import client, database


def export_fixture(database):
    """The export endpoint needs a pinned scope, not private model inputs or a launch grant."""
    rid,mid,grant = (str(uuid4()) for _ in range(3))
    pid = "public-fixture-" + rid
    source = "a"*64
    scope = {"research_id":rid,"policy_id":pid,"source_manifest_sha256":source}
    fingerprint = digest(scope)
    run_id = stable(fingerprint)
    with database.transaction() as conn:
        conn.execute("INSERT INTO researches(id,name,target_accession) VALUES(%s,'Archive export test','SYNTHETIC')",(rid,))
        conn.execute("""INSERT INTO target_policies(id,version,target_accession,status,policy)
                        VALUES(%s,'1.0','SYNTHETIC','PROTOCOL_FROZEN','{}')""",(pid,))
        run = conn.execute("""INSERT INTO runs(id,research_id,target_policy_id,recipe,evidence_scope,status,
                           execution_id,source_manifest_sha256,parameters) VALUES(%s,%s,%s,'SCIENCE_EVALUATION_V1',
                           'SCIENTIFIC_EVALUATION','RUNNING',%s,%s,%s) RETURNING *""",
                           (run_id,rid,pid,uuid4(),source,json_value({"scope_approval_id":grant,"prospective_scope_sha256":fingerprint}))).fetchone()
        conn.execute("INSERT INTO approvals(id,run_id,kind,status,scope) VALUES(%s,%s,%s,'PENDING',%s)",
                     (grant,run_id,KIND,json_value(scope)))
        tasks=[]
        for seed in (17,29,43,None):
            kind = "d2" if seed is not None else "evidence_assembly"
            task = conn.execute("""INSERT INTO tasks(id,run_id,kind,status,execution_id,node_key,parameters)
                                VALUES(%s,%s,%s,'QUEUED',%s,%s,%s) RETURNING *""",
                                (uuid4(),run_id,kind,uuid4(),f"fixture.{kind}_{seed}",json_value({"seed":seed}))).fetchone()
            if seed is not None:
                tasks.append(task)
    return SimpleNamespace(path=f"/researches/{rid}/prospective-protocols/{pid}",run=run,tasks=tasks,
                           rid=rid,pid=pid,receipt={"scope_sha256":fingerprint},body={"molecule_ids":[mid]})


def test_summary_to_registered_zip_via_actual_api(client,database):
    s=export_fixture(database)
    route='/api/v1'+s.path+'/executions/'+str(s.run['id'])+'/results'
    assert client.get(route).json()['status']=='WAITING'
    seeds=[]
    with database.transaction() as conn:
        def add(folder,task,name,kind,content):
            path=folder/name
            path.write_bytes(content)
            return register(conn,s.run['id'],task['execution_id'],path,kind)
        for task in s.tasks:
            n=task['parameters']['seed']
            folder=execution_context(s.run['id'],task['execution_id']).path('integration_runs','download-fixture')
            folder.mkdir(parents=True,exist_ok=True)
            nodes={}
            for k in ('qc','plip'):
                row=add(folder,task,k+'.json','SCIENTIFIC_NODE_RESULT',b'{"fixture":true}')
                nodes[k+'_artifact_id']={'id':str(row['id']),'sha256':row['sha256']}
            add(folder,task,'report.xml','CLOUD_SCIENTIFIC_PROVENANCE',b'<fixture/>')
            pose=add(folder,task,'selected_complex.pdb','CLOUD_SCIENTIFIC_PROVENANCE',b'REMARK SYNTHETIC FIXTURE\nEND\n')
            snapshot=add(folder,task,'snapshot.json','CLOUD_SCIENTIFIC_PROVENANCE',b'{"fixture":true}')
            nodes['snapshot_artifact_id']={'id':str(snapshot['id']),'sha256':snapshot['sha256']}
            p={17:0.0,29:0.37,43:1.0}[n]
            fields={'affinity_probability_binary':p,'affinity_pred_value':-2}
            official=add(folder,task,'affinity_input.json','CLOUD_COLLECTED_OUTPUT',json.dumps(fields).encode())
            source={k:str(official[k]) for k in ('id','run_id','execution_id','sha256')}
            seeds.append({'seed':n,'artifacts':nodes,'selected_structure_artifact_id':str(pose['id']),
                          'predicted_binder_probability':p,'predicted_nm':10.,'contact_events':0,'canonical_residues':0,
                          'affinity_evidence':{'source':source,'raw_fields':fields,'selected_sample_index':2},
                          'selected_structure_sha256':pose['sha256']})
        summary={'schema_version':'ProspectiveThreeSeedSummary.v2','evidence_package_schema':'ProspectiveThreeSeedEvidence.v2',
                 'scope_sha256':s.receipt['scope_sha256'],'research_id':str(s.rid),'target_policy_id':s.pid,
                 'run_id':str(s.run['id']),'molecules':[{'molecule_id':'fixture','registry_molecule_id':s.body['molecule_ids'][0],
                 'target_accession':'SYNTHETIC','predicted_median_nm':10.,'predicted_range_nm':[10.,10.],
                 'common_coverage':[],'consensus_residues':[],'seeds':seeds}]}
        final=conn.execute("SELECT * FROM tasks WHERE kind='evidence_assembly' AND run_id=%s",(s.run['id'],)).fetchone()
        folder=execution_context(s.run['id'],final['execution_id']).path('integration_runs','download-fixture')
        folder.mkdir(parents=True,exist_ok=True)
        bundle=register_package(conn,s.run,final,folder,summary)
        evidence=add(folder,final,'EVIDENCE_PACKAGE.json','EVIDENCE',json.dumps({'prospective_three_seed':summary}).encode())
        receipt={'evidence_package_artifact_id':str(evidence['id']),'sha256':evidence['sha256'],
                 'three_seed_zip_artifact_id':str(bundle['id']),'three_seed_zip_sha256':bundle['sha256']}
        conn.execute("UPDATE tasks SET status='COMPLETED',result=%s WHERE id=%s",(json_value(receipt),final['id']))
    view=client.get(route)
    assert view.status_code==200 and view.json()['package_artifact_id']==str(bundle['id'])
    downloaded=client.get('/api/v1/artifacts/'+view.json()['package_artifact_id']+'/download')
    assert downloaded.status_code==200 and downloaded.headers['X-Content-SHA256']==bundle['sha256']
    with ZipFile(io.BytesIO(downloaded.content)) as contents:
        assert json.loads(contents.read('summary.json'))==summary
        manifest=json.loads(contents.read('manifest.json'))
        assert manifest['summary_sha256']==view.json()['summary_sha256']
        for seed in seeds:
            raw=contents.read(f"molecules/001/seed-{seed['seed']}/affinity_input.json")
            assert hashlib.sha256(raw).hexdigest()==seed['affinity_evidence']['source']['sha256']
            assert json.loads(raw)['affinity_probability_binary']==seed['predicted_binder_probability']
        query={'locale':'en','summary_sha256':manifest['summary_sha256']}
        for kind,filename in [('csv','predictions.csv'),('html','report.en.html')]:
            report=client.get(route+'/report.'+kind,params=query)
            assert report.status_code==200 and report.content==contents.read(filename)
            assert hashlib.sha256(report.content).hexdigest()==manifest['reports'][filename]
        assert client.get(route+'/report.csv',params={**query,'summary_sha256':'0'*64}).status_code==409
        pdf=client.get(route+'/report.pdf',params=query)
        assert pdf.status_code==200 and pdf.content.startswith(b'%PDF-')
    with database.transaction() as conn:
        conn.execute("UPDATE tasks SET result=%s WHERE id=%s",(json_value({**receipt,'three_seed_zip_sha256':'0'*64}),final['id']))
    assert client.get(route).status_code==409
