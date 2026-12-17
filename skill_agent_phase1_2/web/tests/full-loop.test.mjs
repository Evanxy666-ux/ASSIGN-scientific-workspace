import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
const component = name=>readFileSync(new URL('../components/local-science/'+name,import.meta.url),'utf8');
test('Drafting is independent of plan approval and cloud consent',()=>{
  const s=component('cloud-boltz-plan-card.tsx');
  for(const control of ['advise_construct_window','recommend_syncraft_cloud_shortlist','preflight_and_draft_d2_cloud_plan',
    'Approve this exact scope once','requiresConsent','allow_local_action:allow','D2_READY','17,29,43,53,71','86400'])
    assert.ok(s.includes(control),control);
  assert.doesNotMatch(s.slice(s.indexOf('async function advise'),s.indexOf('const [now')),/\/approve/);
  assert.doesNotMatch(component('cloud-server-panel.tsx'),/\{profile\.host\}/);
});
test('The campaign funnel and external attribution are explicit',()=>{
  const s=component('full-loop.tsx');
  for(const control of ['Confirm charges and start campaign','ADMET','QED','PAINS','SA','seed-consensus','fishing-proteins'])
    assert.ok(s.includes(control),control);
  assert.match(component('fishing-view.tsx'),/User attribution only/);
  assert.match(component('syncraft-view.tsx'),/CAMPAIGN/);
  assert.match(component('discovery-workspace.tsx'),/Verify and register PPTN/);
});
test('Chrome journey records form interactions without out-of-band HTTP writes',()=>{
  const code=readFileSync(new URL('../../../scripts/full_loop_journey.cjs',import.meta.url),'utf8');
  assert.doesNotMatch(code,/\.request\.post\(|fetch\(|\.evaluate\(.+\.submit\(|\.request\.get\(/);
  for(const contract of ['1920','1080','FORMAL_CUTOVER','CANDIDATE_APPROVED','state.pending','scope.gpu_task_cap',
    'LOCKED_MSA_REQUIRED','D2_DUAL_IDLE_REQUIRED','USER_DECLARED_QUERY','FISHING_EVIDENCE','EXPORT_HASH_MISMATCH'])
    assert.ok(code.includes(contract),contract);
});
