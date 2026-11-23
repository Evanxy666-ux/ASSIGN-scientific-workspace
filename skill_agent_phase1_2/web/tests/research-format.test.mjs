import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import ts from 'typescript';
async function load(name){const source=fs.readFileSync(new URL('../lib/'+name,import.meta.url),'utf8');const output=ts.transpileModule(source,{compilerOptions:{module:ts.ModuleKind.ESNext,target:ts.ScriptTarget.ES2020}}).outputText;return import('data:text/javascript;base64,'+Buffer.from(output).toString('base64'))}
const {formatScientificValue,trustedReferenceUrl}=await load('research-format.ts');
const {synCraftFailureExplanation,displayedSynCraftStages}=await load('syncraft-stages.ts');

test('ADMET display rounds only named numerical fields and keeps raw inputs intact',()=>{
 const raw={parent_value:'0.123456789012345',delta:'-0.00123456789',id:'008',source_sha256:'123456789012345'};
 assert.equal(formatScientificValue(raw.parent_value,'parent_value'),'0.12346');
 assert.equal(formatScientificValue(raw.delta,'delta'),'-0.0012346');
 assert.equal(formatScientificValue(raw.id,'id'),'008');
 assert.equal(formatScientificValue(raw.source_sha256,'source_sha256'),raw.source_sha256);
 assert.equal(raw.parent_value,'0.123456789012345');
});
test('missingness, zero, extreme values and range violations remain distinct',()=>{
 for(const x of [null,undefined,''])assert.equal(formatScientificValue(x,'raw_value'),'未记录');
 assert.equal(formatScientificValue(0,'raw_value'),'0');
 assert.equal(formatScientificValue('NOT_COMPUTED','raw_value'),'NOT_COMPUTED');
 assert.equal(formatScientificValue(1.23,'raw_value'),'1.23');
 assert.equal(formatScientificValue(0.000000123456,'raw_value'),'1.235e-7');
});
test('historical reference links accept HTTPS only and reject local or executable destinations',()=>{
 assert.equal(trustedReferenceUrl('https://doi.org/10.1234/example'),'https://doi.org/10.1234/example');
 for(const x of ['javascript:alert(1)','file:///C:/secret','http://example.com','C:/source.csv',null])assert.equal(trustedReferenceUrl(x),null);
});
test('atom-map failure translation keeps chemical reconstruction and QC unexecuted',()=>{
 const message=synCraftFailureExplanation('ATOM_MAP_IDS_MUST_BE_POSITIVE_INTEGERS');
 assert.match(message,/正整数/);assert.match(message,/提案已被拒绝/);assert.match(message,/QC 均未执行/);
 assert.equal(synCraftFailureExplanation('UNKNOWN_FAILURE'),null);
 const stages=displayedSynCraftStages({mode:'REGISTERED_PRODUCTION',source_class:'REGISTERED_PRODUCTION',stages:[{id:'proposal_format',status:'FAIL',reason:'ATOM_MAP_IDS_MUST_BE_POSITIVE_INTEGERS',dependencies:[]}]});
 assert.equal(stages.find(s=>s.id==='proposal_format').status,'FAIL');
 assert.equal(stages.find(s=>s.id==='identity_stereo_qc').status,'NOT_REPORTED');
});
