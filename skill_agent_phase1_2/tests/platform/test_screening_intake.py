import base64

from skill_agent_phase1_2.tests.platform.test_platform import client,database,post


def test_screening_rows_structures_target_and_idempotency(client,database):
    rid=post(client,'/researches',{'name':'Three-seed intake fixture','target_accession':'TEST1'}).json()['id']
    def upload(text):
        return post(client,'/inputs',{'research_id':rid,'filename':'screen.csv','content_base64':base64.b64encode(text.encode()).decode()}).json()['id']
    src=upload('\ufeffentity_id,mol_id,library_name,smiles,drugclip_score,vina_docking_score,target_accession\r\n'
               '1,A,L,CCO,1,-3,TEST1\r\n2,A2,L,OCC,0.9,,TEST1\r\n3,B,L,,0.8,,TEST1\r\n'
               '4,C,L,CC(O)Cl,0.6,,TEST1\r\n5,D,L,CO,0.5,,TEST2\r\n')
    payload={'research_id':rid,'source_input_id':src,'target_accession':'TEST1','columns':{'molecule_id':'mol_id','smiles':'smiles','target':'target_accession'}}
    endpoint='/imports/drugclip/screening'
    result=post(client,endpoint,payload)
    assert result.status_code==200,result.text
    preview=result.json()
    assert preview['unique_count']==1 and preview['rows'][1]['representative_row']==1
    assert [r['errors'] for r in preview['rows'][2:]]==[['STRUCTURE_NEEDED'],['UNDEFINED_STEREO'],['TARGET_MISMATCH']]
    batch=post(client,'/inputs',{'research_id':rid,'records':[{'external_id':'explicit-link','smiles':'CCN'}]}).json()
    with database.transaction() as conn:
        molecule=conn.execute('SELECT id FROM molecules WHERE batch_id=%s',(batch['id'],)).fetchone()
    payload['structures']={3:str(molecule['id'])}
    assert post(client,endpoint,{**payload,'confirm_preview_sha256':preview['preview_sha256']}).status_code==409
    preview=post(client,endpoint,payload).json()
    assert preview['unique_count']==2
    payload['confirm_preview_sha256']=preview['preview_sha256']
    first=post(client,endpoint,payload).json()['batch_id']
    assert post(client,endpoint,payload).json()['batch_id']==first
    with database.transaction() as conn:
        bound=conn.execute("""SELECT m.identity_status,b.status FROM molecules m JOIN source_chemical_bindings b
            ON b.source_record_id=m.source_record_id WHERE m.batch_id=%s""",(first,)).fetchall()
        assert len(bound)==2 and all(r['identity_status']=='REGISTERED_AS_REPRESENTED' and r['status']=='REGISTERED' for r in bound)
    fishing=upload('pdb ID,score\nAF-P12345-F1,1\n')
    assert client.get(f'/api/v1/researches/{rid}/screening-sources/{fishing}').json()['detail']=='TARGET_FISHING_USE_HANDOFF'


def test_restore_preview_and_confirm_exact_filtered_source(client,database):
    def study(name):
        return post(client,'/researches',{'name':name,'target_accession':'TEST1'}).json()['id']

    rid=study('Original study')
    other=study('Independent study')
    header='mol_id,smiles,vina_docking_score\n'
    subset='a,CCO,-5\nb,CC(O)Cl,-6\n'
    def upload(rows):
        response=post(client,'/inputs',{'research_id':rid,'filename':'input.csv',
            'content_base64':base64.b64encode((header+rows).encode()).decode()})
        return response.json()['id']

    raw=upload(subset)
    original=upload('c,CO,-4.5\n'+subset)
    wrong=upload(subset+'extra,CO,-5\n')
    endpoint='/imports/drugclip/screening'
    route=f'/api/v1/researches/{rid}/screening-sources/{raw}/review'
    body={'research_id':rid,'target_accession':'TEST1','source_input_id':raw,
          'columns':{'molecule_id':'mol_id','smiles':'smiles'},'vina_below':'-4.5','original_source_id':original}
    assert client.get(route).json()['result'] is None
    assert post(client,endpoint,{**body,'original_source_id':wrong}).status_code==409
    preview=post(client,endpoint,body).json()
    assert preview['unique_count']==1 and preview['original_source']['original_rows']==3
    assert preview['rows'][1]['errors']==['UNDEFINED_STEREO']
    reopened=client.get(route).json()
    assert reopened['result']==preview and reopened['request']['original_source_id']==original
    batch=post(client,endpoint,{**body,'confirm_preview_sha256':preview['preview_sha256']}).json()['batch_id']
    assert client.get(route).json()['result']['batch_id']==batch
    assert post(client,endpoint,{**body,'confirm_preview_sha256':preview['preview_sha256']}).json()['batch_id']==batch
    assert client.get(route.replace(rid,other)).status_code==404
    assert client.get(f'/api/v1/researches/{other}/screening-sources').json()=={'items':[]}
    with database.transaction() as conn:
        assert conn.execute("SELECT count(*) n FROM molecules WHERE batch_id=%s",(batch,)).fetchone()['n']==1
        assert conn.execute("SELECT count(*) n FROM external_jobs").fetchone()['n']==0
