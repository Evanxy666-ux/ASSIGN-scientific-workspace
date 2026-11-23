"""All data in this file are isolated fixtures. No publication or prediction uses production inputs."""
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException
import pytest
from pydantic import ValidationError

from skill_agent_phase1_2.backend import prospective_screening as screen
from skill_agent_phase1_2.backend.db import json_value
from skill_agent_phase1_2.backend.prospective_protocols import ProspectiveScreeningRules
from skill_agent_phase1_2.scientific.construct_comparability import KEYS
from skill_agent_phase1_2.scientific.contracts import digest
from skill_agent_phase1_2.tests.platform.test_candidate_selection import screening
from skill_agent_phase1_2.tests.platform.test_candidate_target_pairs import side
from skill_agent_phase1_2.tests.platform.test_platform import client,database,post


def policy(mid=None,ref=None):
    return {'mode':'RESEARCH','seeds':[17,29,43],'accession':'O60885','binding_region':[17],
        'independent_review':{'fixture':True},'reference_ligand':'TEST-REFERENCE',
        'jaccard_policy':'COMMON_COVERAGE_2_OF_3_DISTINCT_SEEDS','candidate_selection_rules':{
            'schema_version':'ProspectiveScreeningRules.v1','candidate_ids':[str(mid or uuid4())],
            'reference_molecule_id':str(ref or uuid4()),'literature_result':{'artifact_id':str(uuid4()),'sha256':'b'*64},
            'reference_activity_id':'123','maximum_median_nm':3.0,'minimum_consensus_jaccard':0.5,
            'minimum_anchor_fraction':1.0}}


@pytest.mark.parametrize('drift',['free_text','jaccard','seed','duplicate','reference_alias','bad_number'])
def test_nonexecutable_rules_remain_held(drift):
    frozen=policy()
    rules=frozen['candidate_selection_rules']
    if drift=='free_text':frozen['candidate_selection_rules']='Choose promising molecules'
    if drift=='jaccard':frozen['jaccard_policy']='other contact policy'
    if drift=='seed':frozen['seeds']=[17]
    if drift=='duplicate':rules['candidate_ids']*=2
    if drift=='reference_alias':rules['candidate_ids']=[rules['reference_molecule_id']]
    if drift=='bad_number':rules['maximum_median_nm']=float('nan')
    with pytest.raises((HTTPException,ValidationError)):
        screen.scientific_rules(frozen)


def metadata():
    return {'target_accession':'O60885','public_target_identity':{'accession':'O60885'},
        'chembl_target_resolution':'EXACT_SINGLE_PROTEIN',
        'reference_candidates':[{'standard_inchikey':'TEST-KEY','molecule_chembl_id':'CHEMBL1','activity_ids':[123]}],
        'assays':[{'activity_id':123,'molecule_chembl_id':'CHEMBL1','assay_type':'B','target_organism':'Homo sapiens',
            'standard_type':'Ki','standard_value':'3.0','standard_relation':'=','standard_units':'nM',
            'status':'DATABASE_REPORTED_ASSAY_CONTEXT','assay_chembl_id':'CHEMBL2','target_chembl_id':'CHEMBL3',
            'document_chembl_id':'CHEMBL4'}]}


def test_reference_is_the_registered_measured_binding_assay():
    data=metadata()
    assert screen.matched_reference(data,'O60885','TEST-KEY','123')['standard_type']=='Ki'
    for field,value in [('target_organism','other'),('standard_relation','>'),('document_chembl_id',''),
                        ('status','REQUIRES_ASSAY_REVIEW'),('standard_units','percent'),('assay_type','F'),
                        ('standard_value',None),('standard_value','not measured'),('standard_value','NaN'),('standard_value',0)]:
        changed=deepcopy(data)
        changed['assays'][0][field]=value
        with pytest.raises(HTTPException):screen.matched_reference(changed,'O60885','TEST-KEY','123')


def observations():
    ident={k:'f'*64 for k in KEYS}
    ident.update(target='O60885',isoform='canonical',construct_segments=[[1,40]],seed_policy=[17,29,43],
        pose_layer='AFFINITY_SELECTED',classification='B',scientific_status='ELIGIBLE',
        ligand_identity={'isomeric_smiles':'CCO','inchikey':'TEST-KEY','sdf_sha256':'a'*64,'stereo':[]})
    raw=[{'identity':ident,'contact_anchors':[{'canonical':17,'aa':'F'}],'coverage':{17},'seed':s,
        'contacts':[{'canonical_position':17,'interaction_type':'hydrophobic'}],'affinity_pred_value':-2.5}
        for s in (17,29,43)]
    return {'scientific_scope_sha256':'a'*64,'protocol_sha256':'b'*64,'predicted_median_nm':3.0},raw,{
        'descriptors':{'HeavyAtomCount':3},'invalid_admet_endpoints':[]}


def test_registered_thresholds_are_inclusive_and_contact_gaps_are_not_zero():
    rules=screen.scientific_rules(policy())
    subject,baseline=observations(),observations()
    assert screen.compare(rules,subject,baseline,[17])[1]==[]
    subject[0]['predicted_median_nm']=3.00001
    for row in subject[1][:2]:row['contacts']=[]
    assert screen.compare(rules,subject,baseline,[17])[1]==['ABOVE_FROZEN_PREDICTED_MEDIAN_LIMIT',
        'BELOW_FROZEN_REFERENCE_JACCARD','BELOW_FROZEN_ANCHOR_FRACTION']
    subject[1][0]['coverage']=set()
    with pytest.raises(HTTPException,match='REFERENCE_CONTACTS_NOT_COMPARABLE'):
        screen.compare(rules,subject,baseline,[17])


def test_versioned_formal_comparison_requires_the_same_proved_contact_method_and_plip():
    frozen=policy()
    old=screen.scientific_rules(frozen)
    frozen['candidate_selection_rules']['schema_version']='ProspectiveScreeningRules.v2'
    current=screen.scientific_rules(frozen)
    subject,baseline=observations(),observations()
    baseline[0]['scientific_scope_sha256']='d'*64
    for seed in subject[1]+baseline[1]:
        seed.update(reference_method_sha256='c'*64,plip_version='fixture-1')
    with pytest.raises(HTTPException,match='NOT_SCIENTIFICALLY_COMPARABLE'):
        screen.compare(old,subject,baseline,[17])
    contacts,failures=screen.compare(current,subject,baseline,[17])
    assert not failures and contacts['reference_method_sha256']=='c'*64
    for field in ('plip_version','reference_method_sha256'):
        altered=deepcopy(baseline)
        altered[1][2][field]='different'
        with pytest.raises(HTTPException,match='NOT_SCIENTIFICALLY_COMPARABLE'):
            screen.compare(current,subject,altered,[17])


def test_selected_execution_cannot_publish_other_execution_selectors(monkeypatch):
    from skill_agent_phase1_2.backend import prospective_execution
    rid,run,mid,ref=[uuid4() for _ in range(4)]
    body=screen.ScreeningOutcomes.model_validate({'run_id':str(run),'reference':{
        'registry_molecule_id':str(ref),'seeds':side('O60885'),'property_artifact_id':str(uuid4())},'candidates':[]})
    frozen=policy(mid,ref)
    monkeypatch.setattr(screen,'load_frozen',lambda *args:frozen)
    monkeypatch.setattr(screen,'frozen_cohort',lambda *args:({'id':ref},[{'id':mid}]))
    monkeypatch.setattr(prospective_execution,'_scope',lambda *args:{'scope':{}})
    monkeypatch.setattr(screen,'registered_molecule',lambda *args:{'id':ref})
    def read_only(*args,run_id):
        assert run_id==run
        return None,'INCOMPLETE_OR_AMBIGUOUS_REGISTERED_SEED_CHAIN'
    monkeypatch.setattr(screen,'existing_selectors',read_only)
    with pytest.raises(HTTPException,match='SELECTED_EXECUTION_OUTCOME_BINDING_MISMATCH'):
        screen.evaluate_result(None,rid,'policy',body)


def test_isolated_receipt_projects_verified_cohort_and_preserves_missing(client,database,screening,monkeypatch):
    rid,mid,_=screening
    ref=str(uuid4())
    frozen=policy(mid,ref)
    pid='prospective-'+digest(frozen)
    reference_identity={'identity_hash':'e'*64,'full_inchikey':'TEST-REFERENCE-KEY','canonical_isomeric_smiles':'CC',
                        'stereo_status':'AS_REPRESENTED'}
    with database.transaction() as conn:
        assert conn.execute('SELECT current_schema() AS n').fetchone()['n'].startswith('test_platform_')
        batch=conn.execute('SELECT batch_id FROM molecules WHERE id=%s',(mid,)).fetchone()['batch_id']
        sid=uuid4()
        conn.execute("INSERT INTO source_records(id,batch_id,ordinal,raw_record) VALUES(%s,%s,2,'{}')",(sid,batch))
        conn.execute("""INSERT INTO molecules(id,batch_id,source_record_id,external_id,role,smiles,identity_status,identity)
            VALUES(%s,%s,%s,'TEST-REFERENCE','REFERENCE','CC','REGISTERED_AS_REPRESENTED',%s)""",
            (ref,batch,sid,json_value(reference_identity)))
        conn.execute("INSERT INTO chemical_entities(identity_hash,full_inchikey,identity) VALUES(%s,%s,%s)",
            (reference_identity['identity_hash'],reference_identity['full_inchikey'],json_value(reference_identity)))
        conn.execute("INSERT INTO source_chemical_bindings(source_record_id,identity_hash,status,detail) VALUES(%s,%s,'REGISTERED','{}')",
            (sid,reference_identity['identity_hash']))
        conn.execute("INSERT INTO target_policies(id,version,target_accession,status,policy) VALUES(%s,'1.0','O60885','PROTOCOL_FROZEN',%s)",
            (pid,json_value(frozen)))
    # Raw D2/PLIP and assay verification have separate contract tests. Only their outputs are substituted here.
    monkeypatch.setattr(screen,'load_frozen',lambda *a:frozen)
    monkeypatch.setattr(screen,'reference_assay',lambda *a:metadata()['assays'][0])
    monkeypatch.setattr(screen,'primary_binding',lambda *a:{'policy_sha256':'a'*64,'construct':{'segments':[[1,40]],'sequence_sha256':'d'*64}})
    monkeypatch.setattr(screen,'outcome',lambda *a:observations())
    def entry(identifier):
        return {'registry_molecule_id':identifier,'seeds':side('O60885'),'property_artifact_id':str(uuid4())}
    body={'reference':entry(ref),'candidates':[entry(mid)]}
    path=f'/researches/{rid}/prospective-protocols/{pid}'
    preview=client.get('/api/v1'+path+'/screening-preview').json()
    assert preview['status']=='HOLD' and len(preview['missing'])==2 and preview['selectors'] is None
    receipt=post(client,path+'/screening-results',body).json()
    assert receipt['result']['candidate_count']==1 and receipt['result']['status']=='COMPLETE'
    assert post(client,path+'/screening-results',body).json()==receipt
    collection=client.get(f'/api/v1/researches/{rid}/eligible-parents',params={'screening_artifact_id':receipt['id']}).json()
    assert collection['candidates'][0]['screening_eligible'] and collection['source']['target_policy_id']==pid
    partial=post(client,path+'/screening-results',{**body,'candidates':[]}).json()['result']
    assert partial['candidate_count']==0 and partial['status']=='PARTIAL'
    assert partial['qualification_dimensions'][0]['decision']=='HOLD'
    assert post(client,path+'/screening-results',{**body,'candidates':[entry(str(uuid4()))]}).status_code==409
    with database.transaction() as conn:
        assert not conn.execute('SELECT 1 FROM external_jobs').fetchone()
        assert conn.execute('SELECT COUNT(*) AS n FROM candidate_prospective_screenings').fetchone()['n']==2
