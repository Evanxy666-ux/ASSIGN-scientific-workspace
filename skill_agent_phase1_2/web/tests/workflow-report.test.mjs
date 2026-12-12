import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
const moduleText = name => readFileSync(new URL('../components/local-science/'+name+'.tsx',import.meta.url),'utf8');

test('six steps and one active step, with legacy deep links',()=>{
  const nav=moduleText('navigation');
  const steps=nav.split('export const workflow=[')[1].split('] as const')[0];
  assert.deepEqual([...steps.matchAll(/\['([^']+)'/g)].map(m=>m[1]),
    ['candidates','literature','binding-predictions','target-fishing','syncraft','reports']);
  assert.match(moduleText('study-pipeline'),/aria-current=\{selected\?'step'/);
  for(const legacy of ['constructs','nominations','interactions','admet'])assert.ok(nav.includes(legacy));
});
test('single report library preserves immutable identity and checks each export',()=>{
  const reader=moduleText('manuscript-reader');
  for(const marker of ['manuscript-library','data-report-id','narrative_mode','nomination_id','crypto.subtle.digest','CHECKSUM_MISMATCH','provenance_appendix'])assert.ok(reader.includes(marker));
  for(const name of ['chemistry-view','molecule-library','syncraft-result','discovery-workspace','science-workspace','binding-workspace'])
    assert.doesNotMatch(moduleText(name),/Generate and save report|Generate research report|<BindingOutputs|<ResearchReports/);
  const workspace=moduleText('science-workspace');
  const roots=Array.from(workspace.matchAll(/<(?:ManuscriptReader|LegacyArchive) key=\{([^}]+)\}/g),m=>m[1]);
  assert.equal(new Set(roots).size,2,'The library and legacy archive must have distinct sibling keys');
  assert.doesNotMatch(workspace,/intake&&<(?:MoleculeLibrary|BatchAdmet)/);
  assert.match(workspace,/open=\{!version\}[^>]+molecular-intake/);
});
test('fast paths preserve explicit review and download checks',()=>{
  assert.match(moduleText('fishing-view'),/WORKFLOW_FIXTURE_BOUND/);
  assert.match(moduleText('fishing-view'),/Generate and download 3D query/);
  assert.match(moduleText('cloud-boltz-plan-card'),/FROZEN_REUSE/);
  assert.match(moduleText('syncraft-view'),/readable\(derivativeFor/);
});

import ts from 'typescript';
const src=readFileSync(new URL('../components/local-science/fishing-selection.ts',import.meta.url),'utf8');
const js=ts.transpileModule(src,{compilerOptions:{module:ts.ModuleKind.ESNext,target:ts.ScriptTarget.ES2022}}).outputText;
const {fishingSelection}=await import('data:text/javascript;base64,'+Buffer.from(js).toString('base64'));
const molecule=(id,role='CANDIDATE',hash=id)=>({id,role,version_id:'v',identity_hash:hash,full_inchikey:'key-'+hash});
const subjects=[molecule('first'),molecule('duplicate','CANDIDATE','same'),molecule('locked','PARENT','same'),molecule('child','DERIVATIVE')];
const handoff=(s,id,done)=>({...s,id,research_id:'study',returns:done?[{handoff_id:id,version_id:'v'}]:[]});
const choose=(items,query='',manual='',selected='',pool=subjects)=>fishingSelection(pool,items,'study','v',new URLSearchParams(query),manual,selected);
test('fishing opens a returned parent and honors both manual controls',()=>{
  const items=[handoff(subjects[0],'pending'),handoff(subjects[1],'new'),handoff(subjects[1],'completed',true)];
  const chosen=choose(items,'derivative=child');
  assert.equal(chosen.subject.id,'locked');
  assert.equal(chosen.active.id,'completed');
  assert.equal(choose(items,'','first','completed').active.id,'pending');
  assert.equal(choose(items,'','locked','new').active.id,'new');
  assert.equal(choose(items.slice(0,2)).subject.id,'locked');
  assert.equal(choose([items[0]],'parent=same').subject.id,'first');
});
test('unrelated or unbound returns cannot displace a valid handoff',()=>{
  const wrong=handoff(subjects[0],'wrong',true);
  const bad=[{...wrong,research_id:'another'}, {...wrong,version_id:'old'}, {...wrong,full_inchikey:'mismatch'}];
  const valid=handoff(subjects[3],'eligible');
  assert.equal(choose([...bad,valid]).active.id,'eligible');
  assert.equal(choose(bad,'','first').scoped.length,0);
  assert.equal(choose([{...wrong,returns:[{version_id:'v',handoff_id:'other'}]},handoff(subjects[2],'parent')]).active.id,'parent');
});
test('without handoffs use explicit links, parent or candidate, then first eligible subject',()=>{
  assert.equal(choose([],'parent=same&derivative=child').subject.id,'child');
  assert.equal(choose([],'parent=first').subject.id,'first');
  assert.equal(choose([],'candidate=first').subject.id,'locked');
  const pool=[subjects[0],subjects[1]];
  assert.equal(choose([],'candidate=same','','',pool).subject.id,'duplicate');
  assert.equal(choose([],'','','',pool).subject.id,'first');
  assert.equal(choose([],'','','',[]).subject,undefined);
});
