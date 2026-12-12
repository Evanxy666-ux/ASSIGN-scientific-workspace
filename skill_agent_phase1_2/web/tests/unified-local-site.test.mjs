import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import ts from 'typescript';
import {comparisonLink,parseComparison,returnToAgent,sourcePath} from '../lib/evidence-deeplink.ts';
const source=fs.readFileSync(new URL('../components/local-science/api-client.ts',import.meta.url),'utf8');
const js=ts.transpileModule(source,{compilerOptions:{module:ts.ModuleKind.ESNext,target:ts.ScriptTarget.ES2022}}).outputText;
let serial=0;
async function setup(fetcher,work) {
  const orig=globalThis.fetch;
  globalThis.fetch=fetcher;
  try { await work(await import('data:text/javascript;base64,'+Buffer.from(js+'\n//'+serial++).toString('base64'))); }
  finally {globalThis.fetch=orig;}
}
const response=(body,status=200)=>Response.json(body,{status});
test('expired local write session refreshes exactly once with identical JSON and idempotency key',async()=>{
  const writes=[];let sessions=0;
  await setup(async (url,init)=>url.endsWith('/session')?response({csrf_token:'synthetic-'+ ++sessions}):
    (writes.push(init),writes.length===1?response({detail:'LOCAL_SESSION_REQUIRED'},401):response({ok:true})),
    async api=>assert.equal((await api.post('/qa',{value:'x'},'request-1')).ok,true));
  assert.deepEqual(writes.map(x=>[x.body,x.headers['Idempotency-Key']]),Array(2).fill(['{"value":"x"}','request-1']));
  assert.equal(sessions,2);assert.notEqual(writes[0].headers['X-CSRF-Token'],writes[1].headers['X-CSRF-Token']);
});
test('business denial and unrecognized 401 never retry a write',async()=>{
  for(const [status,code] of [[403,'LOCAL_ACTION_NOT_AUTHORIZED'],[401,'SOMETHING_ELSE']]){
    let total=0;
    await setup(async url=>url.endsWith('/session')?response({csrf_token:'synthetic-test'}):(total++,response({detail:code},status)),
      async api=>await assert.rejects(api.post('/qa',{},'request-2'),err=>err.code===code&&(status!==403||api.explain(err,false).includes(code))));
    assert.equal(total,1);
  }
});
test('a persistently expired session cannot trigger a third submission',async()=>{
  let writes=0;
  await setup(async url=>url.endsWith('/session')?response({csrf_token:'test'}):(writes++,response({detail:'LOCAL_SESSION_REQUIRED'},401)),
    async api=>await assert.rejects(api.post('/qa',{},'request-3')));
  assert.equal(writes,2);
});
test('unified archived and live links round-trip the same study, run, source, version and threshold',()=>{
  for(const [view,datasetVersion] of [['live','live'],['archive','2'.repeat(64)]]){
    const context={studyId:'f0000000-0000-4000-8000-000000000001',runId:'f0000000-0000-4000-8000-000000000002',agentKind:'assistant',datasetVersion,view};
    const source={label:'4.0 Å 距离比较',kind:'comparison',threshold:4,href:sourcePath(context,'sources/1/0')};
    const link=new URL(comparisonLink(context,source),'http://localhost');
    assert.deepEqual(parseComparison(link.searchParams),{...context,ref:'sources/1/0',threshold:4});
    assert.match(returnToAgent(context),new RegExp('assistantRun='+context.runId));
    assert.ok(comparisonLink(context,{...source,kind:'contact_pair',label:'原始配对文件'}));
    assert.equal(comparisonLink(context,{...source,kind:'report',label:'错误来源'}),null);
    link.searchParams.set('evidenceRef','sources/../0');assert.equal(parseComparison(link.searchParams),null);
  }
});
