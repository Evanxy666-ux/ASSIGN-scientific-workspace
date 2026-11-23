import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import ts from 'typescript';
const source=fs.readFileSync(new URL('../lib/platform-api.ts',import.meta.url),'utf8');
const readiness=ts.transpileModule(fs.readFileSync(new URL('../lib/runtime-readiness.ts',import.meta.url),'utf8'),{compilerOptions:{module:ts.ModuleKind.ESNext,target:ts.ScriptTarget.ES2020}}).outputText;
const readinessUrl='data:text/javascript;base64,'+Buffer.from(readiness).toString('base64');
const output=ts.transpileModule(source,{compilerOptions:{module:ts.ModuleKind.ESNext,target:ts.ScriptTarget.ES2020}}).outputText.replace("'./runtime-readiness'",JSON.stringify(readinessUrl));
let ordinal=0;
const fresh=()=>import('data:text/javascript;base64,'+Buffer.from(output+'\n//'+ordinal++).toString('base64'));
test('cold parallel scientific reads share session initialization',async()=>{
 const before=globalThis.fetch,calls=[];
 globalThis.fetch=async(url)=>{calls.push(url);return new Response(JSON.stringify({ok:true}),{status:200})};
 try{const api=await fresh();await Promise.all([api.api('/researches'),api.api('/workers')]);assert.equal(calls.filter(x=>x.endsWith('/session')).length,1);assert.equal(calls[0],'/api/v1/session');}finally{globalThis.fetch=before}
});
test('expired read session refreshes once; failed backend never returns frozen data',async()=>{
 const before=globalThis.fetch,calls=[];let reads=0;
 globalThis.fetch=async(url)=>{calls.push(url);return new Response(JSON.stringify({detail:'expired'}),{status:url.endsWith('/session')?200:++reads===1?401:503})};
 try{const api=await fresh();await assert.rejects(api.api('/researches'),e=>e.status===503);assert.equal(reads,2);assert.equal(calls.filter(x=>x.endsWith('/session')).length,2)}finally{globalThis.fetch=before}
});
test('mutating requests never transparently repeat after unauthorized response',async()=>{
 const before=globalThis.fetch;let posts=0;
 globalThis.fetch=async(url,options)=>{if(options.method==='POST')posts++;return new Response('{}',{status:url.endsWith('/session')?200:401})};
 try{const api=await fresh();await assert.rejects(api.api('/runs',{method:'POST',body:'{}'}),e=>e.status===401);assert.equal(posts,1)}finally{globalThis.fetch=before}
});
test('scientific views distinguish absent registered evidence, missing routes and integrity holds without echoing response bodies',async()=>{
 const before=globalThis.fetch;
 try{
  const {api}=await fresh();
  for(const [status,detail,code] of [[404,'MINIMAL_LOOP_EVIDENCE_NOT_REGISTERED','MINIMAL_LOOP_EVIDENCE_NOT_REGISTERED'],[404,'Not Found',undefined],[409,'MINIMAL_LOOP_EVIDENCE_INTEGRITY_HOLD','MINIMAL_LOOP_EVIDENCE_INTEGRITY_HOLD'],[503,'private diagnostic text',undefined]]){
   globalThis.fetch=async url=>new Response(JSON.stringify({detail}),{status:url.endsWith('/session')?200:status});
   await assert.rejects(api('/researches/example/minimal-loop'),e=>e.status===status&&e.detailCode===code&&!e.message.includes(detail)&&!e.message.includes('API '+status));
  }
 }finally{globalThis.fetch=before;}
});
