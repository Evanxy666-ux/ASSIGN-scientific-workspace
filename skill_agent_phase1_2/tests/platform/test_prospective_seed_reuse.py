"""Validation-to-Research contract tests with a disposable database and synthetic selectors."""
from copy import deepcopy
import json
from uuid import uuid4

from fastapi import HTTPException
import pytest

from skill_agent_phase1_2.backend import artifacts,prospective_seed_reuse as reuse
from skill_agent_phase1_2.backend import prospective_execution as flow
from skill_agent_phase1_2.backend.db import json_value
from skill_agent_phase1_2.scientific.cloud_job_contract import seed_reuse_sha256
from skill_agent_phase1_2.scientific.cloud_identity import execution_identity
from skill_agent_phase1_2.execution_context import execution_context
from skill_agent_phase1_2.scientific.contracts import digest
from skill_agent_phase1_2.tests.platform.test_candidate_selection import screening
from skill_agent_phase1_2.tests.platform.test_platform import client,database
from skill_agent_phase1_2.tests.platform.test_prospective_execution import prepared


def frozen_modes(conn,fixture):
    original=flow.load_frozen(conn,fixture.rid,fixture.pid)
    policies=[]
    for mode,seeds in [('VALIDATION',[17]),('RESEARCH',[17,29,43])]:
        policy={**original,'mode':mode,'seeds':seeds,'segments':fixture.bindings[0].spec['construct']['segments']}
        pid='prospective-'+digest(policy)
        conn.execute("""INSERT INTO target_policies(id,version,target_accession,status,policy)
                        VALUES(%s,'1.0','O60885','PROTOCOL_FROZEN',%s)""",(pid,json_value(policy)))
        policies.append(pid)
    return policies


@pytest.mark.parametrize('change',['mode','unfinished','unknown','failed','duplicate','test_double'])
def test_only_one_original_completed_production_record_can_be_reused(change):
    record={'run_status':'COMPLETED','task_status':'COMPLETED','mode':'REGISTERED_PRODUCTION','state':'COMPLETED',
            'remote_id':'fixture','scientific_key':'f'*64}
    if change!='mode':
        if change=='unfinished':record['task_status']='RUNNING'
        if change=='unknown':record['state']='EXTERNAL_JOB_UNKNOWN'
        if change=='failed':record['state']='FAILED'
        if change=='test_double':record['mode']='TEST_DOUBLE'
        with pytest.raises(HTTPException):
            reuse.original_slot([record,record] if change=='duplicate' else [record])
    else:
        assert reuse.original_slot([record])==record


def test_exact_scientific_binding_is_required_across_seeds(prepared):
    before=prepared.bindings[0].spec
    after=deepcopy(before)
    after['seed']=29
    assert seed_reuse_sha256(before)==seed_reuse_sha256(after)
    for field,key in [('molecule','sdf_sha256'),('molecule','stereo'),('construct','sequence_sha256'),
                      ('target','isoform'),('environment','scientific_fingerprint_sha256'),('msa','raw_sha256'),
                      ('model_weights','boltz2_aff.ckpt'),('binding_region','required_residues')]:
        drift=deepcopy(after);drift[field][key]='different'
        assert seed_reuse_sha256(before)!=seed_reuse_sha256(drift)


def test_pending_validation_blocks_research_without_another_seed17(database,prepared):
    with database.transaction() as conn:
        val,res=frozen_modes(conn,prepared)
        flow.prepare(conn,prepared.rid,val,flow.PrepareSlots(**prepared.body))
        with pytest.raises(HTTPException,match='RECONCILIATION_REQUIRED'):
            flow.prepare(conn,prepared.rid,res,flow.PrepareSlots(**prepared.body))
        assert conn.execute('SELECT COUNT(*) AS n FROM runs WHERE target_policy_id=%s',(res,)).fetchone()['n']==0
        assert not conn.execute('SELECT 1 FROM external_jobs').fetchone()


def test_verified_original_gate_allocates_only_29_43(database,prepared,monkeypatch):
    s=prepared
    with database.transaction() as conn:
        val,res=frozen_modes(conn,s)
        pilot=flow.prepare(conn,s.rid,val,flow.PrepareSlots(**s.body))
        flow.confirm(conn,s.rid,val,pilot['run_id'],pilot['scope_sha256'])
        original=conn.execute("SELECT * FROM tasks WHERE run_id=%s AND kind='d2'",(pilot['run_id'],)).fetchone()
        spec=deepcopy(s.bindings[0].spec)
        spec['execution_namespace']['id']=pilot['run_id']
        spec['grant']['execution_namespace']=spec['execution_namespace']
        spec['grant']['run_id']=pilot['run_id']
        binding=execution_identity(spec)
        jid=binding['job_id']
        conn.execute("INSERT INTO external_jobs(id,task_id,provider,request_hash,status,remote_id) VALUES(%s,%s,'CLOUD_BOLTZ',%s,'ASSOCIATED',%s)",
                     (uuid4(),original['id'],'f'*64,jid))
        conn.execute("INSERT INTO assign_cloud_jobs(job_id,scientific_key,spec,spec_sha256,mode) VALUES(%s,%s,%s,%s,'REGISTERED_PRODUCTION')",
                     (jid,binding['scientific_key'],json_value(spec),digest(spec)))
        conn.execute("INSERT INTO assign_cloud_grants(grant_id,limits_sha256,max_jobs,max_cost,max_seconds) VALUES('fixture',%s,1,1,20)",('c'*64,))
        conn.execute("""INSERT INTO assign_cloud_attempts(job_id,attempt_id,state,grant_id,reserved_cost,reserved_seconds,receipt)
            VALUES(%s,'attempt_0001','COMPLETED','fixture',1,20,%s)""",(jid,json_value({'fixture':True})))
        def register(task,file,value,kind):
            ctx=execution_context(task['run_id'],task['execution_id'])
            ctx.bind()
            path=ctx.path('integration_runs','synthetic')/file
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_text(json.dumps(value),encoding='utf8')
            return artifacts.register(conn,task['run_id'],task['execution_id'],path,kind)
        register(original,'CLOUD_SNAPSHOT.json',{'record':{**binding,'spec':spec,'mode':'REGISTERED_PRODUCTION',
            'state':'COMPLETED','receipt':{'fixture':True}}},'CLOUD_SCIENTIFIC_PROVENANCE')
        related=conn.execute("SELECT * FROM tasks WHERE run_id=%s AND kind IN ('qc','plip') ORDER BY kind DESC",(pilot['run_id'],)).fetchall()
        previous=None
        for task in related:
            values={'binding':binding,'historical_fallback':False,'new_prediction_claim':task['kind']=='qc'}
            if task['kind']=='qc':
                values.update(source_class='NEW_D2_OUTPUT',scientific_status='ELIGIBLE')
            else:
                values.update(source_class='NEW_D2_SELECTED_POSE_CONTACTS',scientific_status='CONTACT_MAPPING_ELIGIBLE',parent_qc_artifact_id=previous)
            original_output=register(task,'NODE_RESULT.json',values,'SCIENTIFIC_NODE_RESULT')
            previous=str(original_output['id'])
            conn.execute('UPDATE tasks SET result=%s WHERE id=%s',(json_value({'artifact_id':previous}),task['id']))
        conn.execute("UPDATE tasks SET status='COMPLETED' WHERE run_id=%s",(pilot['run_id'],))
        conn.execute("UPDATE runs SET status='COMPLETED' WHERE id=%s",(pilot['run_id'],))
        # Only raw numerical model output is substituted. Scope, actual fixture bytes, exact graph, ledger and grant binding are real checks.
        monkeypatch.setattr(reuse,'load_registered_seed',lambda *a:{'binding':binding,'formal_evidence_eligible':True,
            'input_hashes':{'sdf_hash':spec['molecule']['sdf_sha256']}})
        request=flow.PrepareSlots(**{**s.body,'maximum_jobs':2})
        result=flow.prepare(conn,s.rid,res,request)
        assert [slot['seed'] for slot in result['slots']]==[29,43]
        assert result['reused_first_seeds'][0]['original_run_id']==pilot['run_id']
        assert [t['seed'] for t in result['tasks']]==['29','43']
        nodes=conn.execute("""SELECT t.kind,t.node_key,d.depends_on FROM tasks t JOIN task_dependencies d
            ON t.run_id=d.run_id AND t.node_key=d.node_key WHERE t.run_id=%s AND t.kind='d2'""",(result['run_id'],)).fetchall()
        for seed in (29,43):
            edges=[row['depends_on'].split('.')[-1] for row in nodes if row['node_key'].endswith(str(seed))]
            assert 'reuse_seed_17' in edges and 'plip_seed_17' not in edges
        assert conn.execute('SELECT COUNT(*) AS n FROM external_jobs').fetchone()['n']==1
        assert flow.prepare(conn,s.rid,res,request)['run_id']==result['run_id']
        conn.execute("UPDATE assign_cloud_attempts SET receipt=%s WHERE job_id=%s",(json_value({'fixture':'drift'}),jid))
        with pytest.raises(HTTPException,match='REUSE_VALIDATION_ORIGINAL_EVIDENCE_REQUIRED'):
            flow.prepare(conn,s.rid,res,request)
