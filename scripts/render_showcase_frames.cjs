'use strict';
// One signed render path. The interactive canvas is the offline fallback only.
const path=require('node:path'),fs=require('node:fs'),assert=require('node:assert/strict');
const {spawnSync}=require('node:child_process');
const [sha,lease]=process.argv.slice(2);
const qa='D:/ASSIGN/qa/v082-biological-english-showcase';
const state=JSON.parse(fs.readFileSync(qa+'-handoff/handoff_state.json','utf8'));
if(!lease||lease!==state.active_lease_id)process.exit(3);
assert.match(sha,/^[a-f0-9]{40}$/);
assert.equal(state.gate,'CANDIDATE');
const python=path.join(qa,'render-venv/Scripts/python.exe');
const child=spawnSync(python,['-B',path.join(__dirname,'build_showcase_videos.py'),'--mode','candidate',
  '--sha',sha,'--lease',lease,'--study','1df9f10d-c6d9-40bc-9363-ed56e2c5220f'],{stdio:'inherit',windowsHide:true});
if(child.error)throw child.error;
process.exit(child.status??1);
