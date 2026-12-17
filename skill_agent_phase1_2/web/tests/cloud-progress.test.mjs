import assert from 'node:assert/strict';
import test from 'node:test';
import {cloudProgress, duration} from '../components/local-science/cloud-progress.ts';

function plan(status, stage, kind='PREDICTION', extra={}) {
  return {status, msa_mode:'STAGE0_FREEZE_EXTERNAL', frozen_msa_sha256: null,
    seeds_json:[17], molecule_ids_json:['m'], jobs:stage ? [{id:'j',job_kind:kind,seed:17,status:stage,...extra}] : []};
}
test('six stages follow local plan and job transitions', () => {
  assert.deepEqual(cloudProgress(plan('PROPOSED')).steps, Array(6).fill('waiting'));
  for(const [status,kind,stage,index] of [
    ['RUNNING','PREDICTION','QUEUED',0], ['MSA_FREEZING','MSA_FREEZE','UPLOADING',1],
    ['MSA_FREEZING','MSA_FREEZE','RUNNING',2], ['RUNNING','PREDICTION','SUBMITTED',3],
    ['RUNNING','PREDICTION','COLLECTING',4], ['RUNNING','PREDICTION','COMMITTING',5],
  ]) {
    assert.equal(cloudProgress(plan(status,stage,kind)).steps[index],'active');
  }
  const frozen={...plan('RUNNING','QUEUED'),frozen_msa_sha256:'fixture'};
  assert.equal(cloudProgress(frozen).steps[2],'done');
});
test('terminal state and 100% require a local contact receipt', () => {
  const complete=plan('COMPLETED','COMPLETED','PREDICTION',{imported_prediction_run_id:'run',analysis_status:'COMPLETED'});
  assert.equal(cloudProgress(complete).percent,100);
  assert.equal(cloudProgress(complete).settled,true);
  complete.jobs[0].analysis_status='PENDING';
  assert.equal(cloudProgress(complete).settled,false);
  assert.ok(cloudProgress(complete).percent<100);
  complete.jobs[0].analysis_status='PARTIAL';
  assert.equal(cloudProgress(complete).analysisFailed,true);
});
test('a reconnect retains the active GPU stage and only hard failures offer retry', () => {
  const retry=cloudProgress(plan('FAILED','FAILED','PREDICTION',{error_code:'M3_INPUT_PACKAGE_COMPILE_FAILED'}));
  assert.equal(retry.steps[0],'failed');
  assert.ok(retry.retryable && retry.settled);
  const reconnect=cloudProgress(plan('RUNNING','RUNNING','PREDICTION',{error_code:'M3_SSH_TRANSIENT_RETRY'}));
  assert.equal(reconnect.steps[3],'active');
  assert.ok(!reconnect.retryable && !reconnect.settled);
  assert.equal(cloudProgress(plan('CANCELLED','CANCELLED')).steps[0],'cancelled');
  assert.equal(duration(2700),'45:00');
  assert.equal(duration(10737,true),'02:58:57');
});
