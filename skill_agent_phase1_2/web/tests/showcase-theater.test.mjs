import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import ts from 'typescript';
const read=name=>readFileSync(new URL('../components/local-science/showcase-'+name,import.meta.url),'utf8');
const code=ts.transpileModule(read('data.ts'),{compilerOptions:{target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.ESNext}}).outputText;
const data=await import('data:text/javascript;base64,'+Buffer.from(code).toString('base64'));
const theater=read('theater.tsx');

test('preserves the source title and scientific scope',()=>{
  assert.equal(data.LOCKED_ASSIGN_TITLE,'ASSIGN: Agent-aSsisted, Structure-Informed and reference-Guided computational screeNing of small molecules');
  const script=read('data.ts')+read('scene.ts')+theater;
  assert.doesNotMatch(script,/validated inhibitor|confirmed binder|confirmed off-target toxicity|实验证实|已验证抑制剂|实测活性|确认结合|确认脱靶毒性/i);
  for(const str of ['预测 IC50-like: 293.9 nM','Predicted IC50-like','WORKFLOW_FIXTURE','Target Hypotheses Only','Pending Experimental Validation','0.5517','88.89%'])assert(script.includes(str));
  assert.equal(new Set(data.plateNames).size,20);
  assert(theater.includes('data-testid="showcase-title">{LOCKED_ASSIGN_TITLE}'));
});
test('home only, respects reduced motion, no replay after skip',()=>{
  const auto=search=>data.autoIntro('/',search,false,null);
  assert(auto(''));assert(auto('?lang=zh'));
  for(const search of ['?study=x','?study=','?research=x','?view=tools','?tools=1','?run=x','?version=x'])assert(!auto(search));
  assert(!data.autoIntro('/reports','',false,null));assert(!data.autoIntro('/','',true,null));
  assert(!data.autoIntro('/','',false,'1'));
  assert.equal(data.INTRO_SEEN,'assign.showcase.intro.seen.v1');
  assert(theater.includes("localStorage.setItem(INTRO_SEEN,'1')"));
  assert(theater.includes("e.key==='Escape'"));
});
test('frame sequence and seven act boundaries',()=>{
  assert.deepEqual(data.acts.map(([t])=>t),[0,15,24,34,46,56,67]);
  data.acts.forEach(([t],i)=>{
    assert.equal(data.actAt(t*1000),i);
    if(i)assert.equal(data.actAt(t*1000-1000/60),i-1);
  });
  assert.equal(data.duration('intro15')*.06,900);
  assert.equal(data.duration('full75')*.06,4500);
  for(let frame=0;frame<4500;frame++)assert.equal(Math.round((frame*1000/60)*.06),frame);
});
