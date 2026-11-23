"""Paired evidence admission, using synthetic selectors without new model execution."""
from types import SimpleNamespace
from uuid import uuid4
import pytest
from fastapi import HTTPException
from skill_agent_phase1_2.backend import candidate_target_pairs as pairs
from skill_agent_phase1_2.backend.comparison_registry import ComparisonSide
from skill_agent_phase1_2.tests.platform.test_candidate_selection import screening
from skill_agent_phase1_2.tests.platform.test_platform import client,database,post
from skill_agent_phase1_2.tests.scientific.test_cloud_transport import synthetic_registration_and_spec


def side(target):
    return {'molecule_id':'synthetic-candidate','target_accession':target,
            'seeds':[{'seed':seed,'snapshot_artifact_id':str(uuid4()),'qc_artifact_id':str(uuid4()),
                    'plip_artifact_id':str(uuid4())} for seed in (17,29,43)]}


def test_unproven_website_or_arbitrary_pair_never_admitted(client,database,screening):
    rid,mid,_=screening
    body={'molecule_id':mid,'on_target_policy_id':'prospective-not-registered','handoff_id':str(uuid4()),
          'target_panel_id':'unknown','on_target':side('O60885'),'off_target':side('Q00987')}
    assert post(client,f'/researches/{rid}/candidate-target-pairs',body).status_code==404
    assert post(client,f'/researches/{rid}/candidate-target-pairs',{**body,'query_verified':True}).status_code==422
    with database.transaction() as conn:
        assert not conn.execute('SELECT 1 FROM candidate_target_pairs').fetchone()
        assert not conn.execute('SELECT 1 FROM external_jobs').fetchone()


@pytest.mark.parametrize('mismatch',['target','identity','construct','mapping','conditional','synthetic_store'])
def test_paired_seed_checks_original_target_construct_or_source(monkeypatch,mismatch):
    _,spec=synthetic_registration_and_spec()
    s=ComparisonSide(**side(spec['target']['accession']))
    ident=spec['molecule']
    stub=SimpleNamespace(synthetic=mismatch=='synthetic_store',json=lambda *a,**k:(None,{'record':{'spec':spec}}))
    mol={'identity':{'full_inchikey':ident['inchikey'] if mismatch!='identity' else 'different',
                     'canonical_isomeric_smiles':ident['isomeric_smiles']}}
    monkeypatch.setattr(pairs,'load_registered_seed',lambda e,*args:{
        'ligand_identity':ident,'formal_evidence_eligible':mismatch!='conditional','seed':e['seed']})
    construct=dict(spec['construct'])
    if mismatch=='construct':
        construct['segments']=[[1,2]]
    with pytest.raises((HTTPException,ValueError)):
        pairs.validated_side(stub,s,mol,accession=spec['target']['accession'] if mismatch!='target' else 'OTHER',
            policy_sha256=spec['policy_sha256'],construct=construct,
            required_mapping_sha='f'*64 if mismatch=='mapping' else spec['mapping_sha256'])
