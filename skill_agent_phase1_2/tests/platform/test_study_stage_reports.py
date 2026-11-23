import csv
import io
import json
from zipfile import ZipFile

from skill_agent_phase1_2.scientific.contracts import digest
from skill_agent_phase1_2.tests.platform.test_platform import client, database, post


def test_partial_report_download_is_frozen_bilingual_and_study_scoped(client,database):
    study=post(client,'/researches',{'name':'Stage snapshot fixture','target_accession':'TEST1'}).json()['id']
    other=post(client,'/researches',{'name':'Unrelated scope','target_accession':'TEST2'}).json()['id']
    path=f'/researches/{study}/stage-reports'
    first=post(client,path,{})
    assert first.status_code==200,first.text
    sid=first.json()['snapshot_id']
    assert post(client,path,{}).json()['snapshot_id']==sid
    assert len(client.get('/api/v1'+path).json()['items'])==1
    post(client,'/inputs',{'research_id':study,'records':[{'external_id':'one','smiles':'CCO'}]})
    second=post(client,path,{}).json()['snapshot_id']
    assert second!=sid
    for locale in ('en','zh'):
        result=client.get(f'/api/v1{path}/{sid}/{locale}.zip')
        assert result.status_code==200,result.text[:100] if result.status_code!=200 else ''
        with ZipFile(io.BytesIO(result.content)) as bundle:
            frozen=json.loads(bundle.read('snapshot.json'))
            assert frozen['research']['id']==study and frozen['inputs']==[] and digest(frozen)==sid
            assert len(list(csv.DictReader(io.StringIO(bundle.read('stages.csv').decode('utf-8-sig')))))==14
            assert bundle.read('report.pdf').startswith(b'%PDF-')
            assert bundle.read('report.html').decode().find(f'lang="{locale}"')>=0
    assert client.get(f'/api/v1/researches/{other}/stage-reports/{sid}/zh.zip').status_code==404
