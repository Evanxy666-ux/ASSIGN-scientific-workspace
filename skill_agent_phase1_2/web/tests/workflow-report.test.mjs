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
