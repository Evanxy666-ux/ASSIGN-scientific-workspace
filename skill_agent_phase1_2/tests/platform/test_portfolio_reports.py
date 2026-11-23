import hashlib
import io
import json
from zipfile import ZipFile
from copy import deepcopy

from skill_agent_phase1_2.backend.portfolio_reports import render
from skill_agent_phase1_2.scientific.contracts import digest
from skill_agent_phase1_2.tests.platform.test_optimization_portfolio import context, screening, database, client, post, research


def test_report_workflow_both_languages_share_exact_snapshot(client,context):
    path,body,_=context
    portfolio=post(client,path,body).json()
    route=path+'/'+portfolio['id']+'/reports'
    saved=post(client,route,{})
    assert saved.status_code==200,saved.text
    links=saved.json()
    assert post(client,route,{}).json()==links
    archives=[]
    for lang in ('zh','en'):
        response=client.get(links['downloads'][lang])
        assert response.status_code==200,response.text[:100] if response.status_code!=200 else ''
        archive=ZipFile(io.BytesIO(response.content))
        manifest=json.loads(archive.read('manifest.json'))
        assert manifest['source_snapshot_sha256']==links['snapshot_id'] and manifest['locale']==lang
        assert all(hashlib.sha256(archive.read(k)).hexdigest()==v for k,v in manifest['files'].items())
        assert archive.read('report.pdf').startswith(b'%PDF')
        assert len(archive.read('objectives.csv').splitlines())==1
        archives.append(archive)
    for name in ('snapshot.json','parents.csv','objectives.csv'):
        assert archives[0].read(name)==archives[1].read(name)
    snapshot=json.loads(archives[0].read('snapshot.json'))
    assert digest(snapshot)==links['snapshot_id'] and snapshot['experimental_validation'] is False
    other=research(client)
    assert client.get(links['downloads']['en'].replace(snapshot['research_id'],other)).status_code==404


def test_report_preserves_zero_and_missing_and_neutralizes_formula_in_sheet():
    s={'parents':[{'id':'p','name':'=test','origins':1,'evaluations':0}],
       'lineages':[{'parent_id':'p','derivative_record_id':'d','objective_assessment':{'objectives':[
           {'objective':'X','parent_value':0,'value':None,'delta_child_minus_parent':None,'unit':'nM','status':'NOT_EVALUABLE'}]}}]}
    file=ZipFile(io.BytesIO(render(s,'en')))
    text=file.read('objectives.csv').decode('utf-8-sig')
    assert "'=test,d,X,0,,,nM,NOT_EVALUABLE" in text
    assert 'Insufficient evidence' in file.read('report.html').decode()


def test_report_refuses_decision_pin_which_differs_from_approved_contract(client,context,monkeypatch):
    from skill_agent_phase1_2.backend import portfolio_reports
    path,body,_=context
    saved=post(client,path,body).json()
    original=portfolio_reports._get
    def divergent_decision_pin(*args,**kwargs):
        row=original(*args,**kwargs)
        # Inject a wrongly assembled read-model row without rewriting immutable source data.
        return {**row,'contract':{**row['contract'],'decision_sha256':'a'*64}}
    monkeypatch.setattr(portfolio_reports,'_get',divergent_decision_pin)
    response=post(client,path+'/'+saved['id']+'/reports',{})
    assert response.status_code==409 and response.json()['detail']=='PORTFOLIO_REPORT_DECISION_BINDING_INVALID'


def test_comparison_requires_all_three_exact_parent_target_and_qc_plip_bindings():
    from skill_agent_phase1_2.backend.portfolio_reports import matched_comparison_parents
    identity={'full_inchikey':'fixture-parent','canonical_isomeric_smiles':'C'}
    rows=[{'parent_id':'parent','identity':identity,'target':'target','derivative_record_id':'same-child',
           'canonical_record_id':'canonical-child','seed':str(seed),'qc':f'qc-{seed}','plip':f'plip-{seed}'} for seed in (17,29,43)]
    report={'subject':{'target_accession':'target','molecule_id':'canonical-child'},
            'baseline':{'target_accession':'target'},'seed_evidence':{
              'baseline':[{'seed':int(r['seed']),'ligand_identity':{'inchikey':'fixture-parent','isomeric_smiles':'C'}} for r in rows],
              'subject':[{'seed':int(r['seed']),'artifacts':{'qc_artifact_id':r['qc'],'plip_artifact_id':r['plip']}} for r in rows]}}
    assert list(matched_comparison_parents(report,rows))==['parent']
    for key,value in {'qc':'wrong-qc','plip':'wrong-plip','target':'off-target','parent_id':'different-parent',
                      'seed':'29'}.items():
        changed=[*rows[:2],{**rows[2],key:value}]
        assert not list(matched_comparison_parents(report,changed))
    wrong_parent=deepcopy(report)
    wrong_parent['seed_evidence']['baseline'][0]['ligand_identity']['isomeric_smiles']='other-graph'
    assert not list(matched_comparison_parents(wrong_parent,rows))


def test_registered_lineage_is_rendered_as_paired_cpu_property_not_gpu_evaluation(client,database,context):
    from skill_agent_phase1_2.tests.platform.test_optimization_portfolio import fixture_child
    from skill_agent_phase1_2.backend.syncraft_batch import get_batch
    path,body,catalog=context
    parent=body['parents'][0]
    frozen=post(client,path,body).json()
    approved=post(client,path+'/'+frozen['id']+'/approve',{'contract_sha256':frozen['sha256']})
    assert approved.status_code==200
    with database.transaction() as conn:
        origin,_,_=fixture_child(conn,get_batch(conn,parent['batch_id']),parent,catalog,1)
    report=post(client,path+'/'+frozen['id']+'/reports',{}).json()
    archive=ZipFile(io.BytesIO(client.get(report['downloads']['zh']).content))
    snapshot=json.loads(archive.read('snapshot.json'))
    assert snapshot['lineages'][0]['objective_assessment']==origin['objective_assessment']
    assert snapshot['registered_comparisons']==[] and snapshot['evaluations']==[]
    assert len(archive.read('comparisons.csv').splitlines())==1
    assert '降低分子量' in archive.read('report.html').decode() and b'LOWER_MW' in archive.read('objectives.csv')
