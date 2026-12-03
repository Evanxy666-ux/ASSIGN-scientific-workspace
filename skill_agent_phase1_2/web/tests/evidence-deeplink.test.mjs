import assert from 'node:assert/strict';
import test from 'node:test';
import {comparisonLink,parseComparison,returnToAgent,sourcePath,sourceRef} from '../lib/evidence-deeplink.ts';

const studyId='10000000-0000-4000-8000-000000000001',runId='10000000-0000-4000-8000-000000000002';
const project={studyId,runId,agentKind:'project',datasetVersion:'a'.repeat(64)};
const source={label:'4.0 Å 距离比较',kind:'pair',href:sourcePath(project,'sources/0/4')};

test('a saved project reference resolves its original study, run and threshold',()=>{
  const url=new URL(comparisonLink(project,source),'http://localhost');
  const params=parseComparison(url.searchParams);
  assert.deepEqual(params,{...project,view:'original-project',threshold:4,ref:'sources/0/4'});
  assert.match(returnToAgent(params),new RegExp('projectRun='+runId+'&mode=progress'));
  assert.match(returnToAgent({...project,agentKind:'contact',view:'B2'}),/agentCase=B2&mode=contact/);
  assert.match(returnToAgent({...project,agentKind:'research',view:'before'}),/mode=evidence/);
});
test('different study/run, external source or unbound threshold cannot open a visual result',()=>{
  for(const href of [source.href.replace(studyId,runId),source.href.replace(runId,studyId),
    '//another.example'+source.href,source.href+'?threshold=4']) assert.equal(sourceRef(project,href),null);
  for(const item of [{...source,kind:'report'},{...source,label:'Native PLIP'},
    {...source,label:'1.5 Å 距离比较'}]) assert.equal(comparisonLink(project,item),null);
  const u=new URL(comparisonLink(project,source),'http://localhost');
  u.searchParams.append('study',runId);assert.equal(parseComparison(u.searchParams),null);
});
test('research evidence and B sources require their own run resolver and version',()=>{
  const a={...project,agentKind:'research',view:'after'},b={...project,agentKind:'contact',view:'B1'};
  const raw=sourcePath(a,'reviewed/sources/e12345678');
  assert.equal(sourceRef(a,raw),'reviewed/sources/e12345678');
  assert.equal(sourceRef(b,raw),null);
  assert.ok(comparisonLink(a,{href:raw,label:'4 Å 重原子距离'}));
  assert.ok(comparisonLink(b,{href:sourcePath(b,'sources/5'),label:'4.0 Å 配对原件'}));
  assert.equal(comparisonLink({...a,datasetVersion:''},{href:raw,label:'4 Å 重原子距离'}),null);
});
