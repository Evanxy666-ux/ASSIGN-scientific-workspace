'use strict';
// All mutations originate from form submissions. Responses are observed, never replayed.
const fs=require('node:fs'), path=require('node:path'), hash=require('node:crypto');
const {performance}=require('node:perf_hooks');
const {chromium}=require(path.join(process.env.USERPROFILE,'.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright'));
const env=process.env,out=env.V080_EXPORT,origin='http://127.0.0.1:20770';
const read=f=>JSON.parse(fs.readFileSync(f,'utf8').replace(/^\uFEFF/,''));
const file=k=>path.join(out,k);
const lock=JSON.parse(env.V080_APPROVAL);
function guard(){
  const s=read('D:/ASSIGN/qa/v080-d2-full-loop-handoff/handoff_state.json');
  if(!env.V080_QA_LEASE||env.V080_QA_LEASE!==s.active_lease_id||s.status!=='CANDIDATE_APPROVED'||
    s.gate!=='FORMAL_CUTOVER'||s.phase!=='PHASE_V080_FULL_LOOP_RELEASE'||s.active_owner!=='CODEX'||
    ['commit_sha','tree_sha','release_manifest_sha256'].some(k=>!lock[k]||lock[k]!==s.approved_artifact_lock[k]))process.exit(3);
}
guard();
const timeline='action_timeline.json';
const state=fs.existsSync(file(timeline))?read(file(timeline)):{lock,parts:[],plans:{},reports:{},references:{}};
const requireThat=(ok,code)=>{if(!ok)throw new Error(code)};
requireThat(state.lock.commit_sha===lock.commit_sha&&!state.complete,'ALREADY_RECORDED_OR_DIFFERENT_SHA');
function save(){
  guard();
  fs.writeFileSync(file(timeline+'.new'),JSON.stringify(state,null,2));
  fs.renameSync(file(timeline+'.new'),file(timeline));
}
let page,ctx,browser,part,start;
const elapsed=()=>Math.round(performance.now()-start);
const wait=ms=>page.waitForTimeout(ms);
const test=(id,p=page)=>p.getByTestId(id);
const label=(name,p=page)=>p.getByLabel(name,{exact:true});
const button=(name,p=page)=>p.getByRole('button',{name,exact:true});
function log(type,name){console.log(part.n,type,name);part.events.push({at:elapsed(),type,name});save()}
async function move(loc){
  await loc.scrollIntoViewIfNeeded();
  const box=await loc.boundingBox();
  requireThat(box,'CONTROL_NOT_VISIBLE');
  await page.mouse.move(box.x+box.width/2,box.y+box.height/2,{steps:12});
  await wait(120);
}
async function click(loc,name='Select'){
  await move(loc);log('click',name);await loc.click({timeout:15000});await wait(320);
}
async function fill(loc,text){
  await click(loc,'Edit field');await loc.fill(text);log('fill','Form');await wait(300);
}
async function choose(loc,value){
  await move(loc);log('select','Select option');await loc.selectOption(value);await wait(340);
}
async function byOption(loc,pattern){
  await loc.locator('option').filter({hasText:pattern}).first().waitFor({state:'attached',timeout:90000});
  const options=await loc.locator('option').evaluateAll(xs=>xs.map(x=>[x.textContent,x.value]));
  const match=options.filter(([n])=>pattern.test(n));
  requireThat(match.length===1,'AMBIGUOUS_OPTION');
  await choose(loc,match[0][1]);return match[0][1];
}
async function upload(loc,key){
  await move(loc);log('upload',key);await loc.setInputFiles(env['V080_'+key]);await wait(550);
}
const endpoint=r=>new URL(r.url()).pathname;
async function postUI(loc,suffix,name){
  const [r]=await Promise.all([page.waitForResponse(r=>r.request().method()==='POST'&&
    endpoint(r).endsWith(suffix),{timeout:140000}),click(loc,name)]);
  if(name==='Save study'&&suffix==='/researches'&&r.status()===409&&
    (await r.json()).detail?.code==='RESEARCH_NAME_TARGET_MATCH')return {duplicate:true};
  requireThat(r.ok(),'UI_POST_'+r.status());
  return r.json();
}
async function chapter(title){
  await page.evaluate(title=>{document.querySelector('#journey-badge').textContent=title},title);
  log('chapter',title);
}
async function nav(route){
  const dest=page.locator('#research-navigation nav a[href^="/'+route+'?"]').first();
  if(new URL(page.url()).pathname!=='/'+route)await click(dest,route);
  await page.waitForURL(u=>u.pathname==='/'+route&&u.searchParams.get('study')===state.study_id);
  await wait(450);
}
async function passive(kind,fn){
  const interval={kind,start:elapsed()};part.waits.push(interval);save();
  try{return await fn()}finally{interval.end=elapsed();save()}
}
const observed=new Map();
async function until(fn,timeout=120000){
  const limit=Date.now()+timeout;
  do{const x=await fn();if(x)return x;await wait(750)}while(Date.now()<limit);
  throw new Error('UI_EVIDENCE_TIMEOUT');
}
async function startPart(name){
  guard();
  const n=String(state.parts.length+1).padStart(3,'0');
  ctx=await browser.newContext({viewport:{width:1920,height:1080},deviceScaleFactor:1,locale:'en-US',
    acceptDownloads:true,recordVideo:{dir:file('raw_segments'),size:{width:1920,height:1080}}});
  await ctx.route('**/*',route=>{
    const u=new URL(route.request().url());
    if(u.origin!==origin&&!['data:','blob:'].includes(u.protocol))return route.abort();
    if(route.request().method()==='POST')guard();
    return route.continue();
  });
  await ctx.addInitScript(title=>{
    if(location.protocol!=='http:')return;
    localStorage.setItem('assign-m1-language','en');localStorage.setItem('assign.showcase.intro.seen.v4','1');
    addEventListener('DOMContentLoaded',()=>{
      const style=document.createElement('style');
      style.textContent='#journey-badge,#journey-pointer,.journey-ring{position:fixed;z-index:2147483646;pointer-events:none}'+
      '#journey-badge{left:12px;top:6px;background:#0b2732ed;color:#fff;font:600 15px system-ui;padding:7px 13px;border-radius:20px;border-left:4px solid #30d5c0}'+
      '#journey-pointer{color:#16ead4;font-size:34px;transform:rotate(-38deg);filter:drop-shadow(0 2px 2px #103545);transition:left .09s linear,top .09s linear}'+
      '.journey-ring{border:3px solid #06cfbd;width:36px;height:36px;border-radius:50%;animation:ring80 .58s ease-out forwards}'+
      '@keyframes ring80{to{transform:scale(2.4);opacity:0}} input:focus,textarea:focus,select:focus{outline:3px solid #149c99!important}'+
      'input[type=password],input[autocomplete=current-password],input[name=host],input[name=username]{visibility:hidden!important}';
      document.head.append(style);
      const text=document.createElement('span');text.id='journey-badge';text.textContent=title;
      const cursor=document.createElement('span');cursor.id='journey-pointer';cursor.textContent='➤';
      document.body.append(text,cursor);
      addEventListener('mousemove',e=>{cursor.style.left=e.clientX-22+'px';cursor.style.top=e.clientY-3+'px'},true);
      addEventListener('pointerdown',e=>{
        const ring=document.createElement('i');ring.className='journey-ring';
        ring.style.left=e.clientX-18+'px';ring.style.top=e.clientY-18+'px';
        document.body.append(ring);setTimeout(()=>ring.remove(),650);
      },true);
    });
  },name);
  page=await ctx.newPage();start=performance.now();
  page.setDefaultTimeout(13000);
  page.on('response',async r=>{
    if(r.status()<400)return;
    try{
      const d=(await r.json()).detail;
      const action=endpoint(r).split('/').at(-1);
      console.log('HTTP',r.status(),/^[a-z_-]{1,45}$/.test(action)?action:'resource',
          typeof d==='string'&&/^[A-Z0-9_]{1,80}$/.test(d)?d:'');
    }catch{console.log('HTTP',r.status())}
  });
  part={n,name,commit_sha:lock.commit_sha,events:[],waits:[],started:new Date().toISOString()};state.parts.push(part);save();
  observed.clear();
  page.on('response',async r=>{
    if(r.request().method()!=='GET'||!r.ok()||!state.study_id||!endpoint(r).includes('/'+state.study_id+'/'))return;
    const key=endpoint(r).split('/cpu/').at(-1);
    if(!/^(public-reference|public-structures|poses\/[^/]+\/analyses|m3\/(plans\/[^/]+|consensus)|syncraft\/campaigns(\/[^/]+)?|fishing\/handoffs\/proteins)$/.test(key))return;
    try{observed.set(key,await r.json())}catch{}
  });
  await page.goto(origin+(state.study_id?'/?study='+state.study_id:'/'),{waitUntil:'domcontentloaded'});
}
async function stopPart(){
  const video=page.video();part.end=elapsed();
  await ctx.close();ctx=null;
  const f='raw_segments/seg_'+part.n+'.webm';
  fs.renameSync(await video.path(),file(f));part.source=f;save();
}
function intent(id){requireThat(!state.pending,'REVIEW_PENDING_UI_RESPONSE');state.pending=id;save()}
function recorded(){delete state.pending;save()}
async function setup(){
  if(!state.study_id){
    await click(button('Create study'),'New blank study');
    await fill(label('Study name'),'P2Y14R · Full D2 · ASSIGN v0.8.0');
    await fill(label('Target accession'),'Q15391');
    await fill(label('Species (optional)'),'Homo sapiens');
    await fill(label('Objective (optional)'),'Evaluate P2Y14R computational probes for experimental follow-up.');
    intent('new-study');
    let s=await postUI(button('Save study'),'/researches','Save study');
    if(s.duplicate)s=await postUI(button('Create separate study'),'/researches','Separate study');
    requireThat(s.action==='CREATED'&&s.id&&s.id!=='8f7f8682-1d6a-4662-92b5-7c3e5f46fdc6'&&s.target_accession==='Q15391','STUDY_MISMATCH');
    state.study_id=s.id;recorded();
  }
  await nav('candidates');
  if(!state.screen_id){
    const panel=test('molecular-intake');
    await panel.waitFor({state:'attached'});
    if(!await panel.evaluate(el=>el.open))await click(panel.locator('summary').first());
    await upload(panel.getByLabel('Select local file'),'SCREEN');
    await fill(panel.getByLabel('Upload Vina threshold'),'-4.5');
    const screen=await postUI(button('Upload, check identities and screen'),'/upload-screen','Screen · Vina < −4.5');
    const candidates=screen.version.candidates;
    requireThat(screen.version.row_count===14&&['89380218','84128150'].every(n=>candidates.some(c=>c.mol_id===n)),'SCREEN_SCOPE');
    state.screen_id=screen.version_id;state.parent=candidates.find(c=>c.mol_id==='89380218').identity_hash;save();
  }
  if(!state.selection){
    const row=test('candidate-row').filter({has:button('89380218')});
    requireThat(await row.getAttribute('data-identity')===state.parent&&
      await test('candidate-comparison').getAttribute('data-version')===state.screen_id,'SCREEN_MISMATCH');
    if(!await row.getByRole('button',{name:/Selected parent/}).count()){
      await click(button('89380218',row),'Select 89380218');
      await click(button('Retain this scaffold for derivative property comparisons.'),'Choose rationale');
      const s=await postUI(row.getByRole('button',{name:'Set as parent'}),'/selection','Parent · 89380218');
      requireThat(s.identity_hash===state.parent,'PARENT_MISMATCH');
    }
    state.selection=true;save();
  }
  await nav('literature');await chapter('02   /   Literature and cryo-EM references');
  if(!state.reference){
    const saved=await until(()=>observed.get('public-reference'));
    const ref=saved.registered?saved:await postUI(button('Verify and register PPTN'),'/public-reference','PPTN · comparator');
    requireThat(ref.id&&ref.full_inchikey==='FOECKIWHCOYYFL-UHFFFAOYSA-N','PPTN_IDENTITY');
    state.reference=ref.id;save();
  }
  for(const [pdb,ccd] of [['9J0B','UPG'],['9J0I','UGA']]){
    if(state.references[pdb])continue;
    await nav('literature');
    await click(test('literature-tabs').getByText('Experimental structures (PDB)',{exact:true}),pdb);
    const panel=page.getByRole('region',{name:'Public experimental structures'});
    await panel.waitFor();
    let listing=await until(()=>observed.get('public-structures'));
    if(!listing.items.length&&!listing.tasks.length)await click(button('Search public structures',panel),'Query public structures');
    if(listing.items.length&&!listing.items.some(v=>v.entry===pdb)&&
        listing.tasks.every(t=>['COMPLETED','FAILED','CANCELLED'].includes(t.last_event?.status))){
      await click(button('Update structure evidence',panel),'Refresh incomplete public structure listing');
    }
    listing=await until(()=>observed.get('public-structures')?.items.some(r=>r.entry===pdb)&&observed.get('public-structures'));
    const entry=listing.items.find(r=>r.entry===pdb);
    await choose(panel.getByLabel('Public entry'),entry.id);
    await choose(panel.getByLabel('Ligand CCD'),ccd);
    const chain=panel.getByLabel('Receptor chain');
    requireThat(await chain.locator('option').count()===1,'RECEPTOR_CHAIN_REVIEW');
    await choose(chain,await chain.locator('option').first().evaluate(o=>o.value));
    const poseOf=()=>observed.get('public-structures')?.poses.find(p=>p.pdb_entry===pdb&&
      p.source_metadata_id===entry.id&&p.instance.ccd===ccd&&p.ligand_review_version==='ASSIGN_PUBLIC_CCD_INSTANCE_V4');
    if(!poseOf())await click(button('Import selected complex',panel),'Import '+pdb+' · '+ccd);
    const pose=await until(poseOf);
    requireThat(pose.ligand_identity?.status==='QUALIFIED'&&pose.source_type==='EXPERIMENTAL_COMPLEX','CCD_REVIEW');
    await choose(panel.getByLabel('Imported complex'),pose.id);
    await click(panel.getByText('View contacts for this complex',{exact:true}),'Review complex');
    const key='poses/'+pose.id+'/analyses';
    const result=()=>observed.get(key)?.analyses.find(a=>a.method==='HEAVY_ATOM_DISTANCE'&&a.status==='COMPUTED');
    await until(()=>observed.get(key));
    if(!result()){
      const d=page.locator('details').filter({has:page.getByText('Residue analyses',{exact:true})}).last();
      if(!await d.evaluate(e=>e.open))await click(d.locator('summary').first());
      await click(button('Run analysis',d.locator('p').filter({hasText:/Heavy-atom distance/})),'4.0 Å heavy-atom distance');
    }
    const a=await until(result);state.references[pdb]={ccd,pose:pose.id,distance:a.id,method:'ELECTRON MICROSCOPY'};save();
  }
}

const planKey=id=>'m3/plans/'+id;
async function deployment(){
  await page.goto(origin+'/system',{waitUntil:'domcontentloaded'});
  const server=page.locator('article').filter({has:page.getByText('Paratera-4090',{exact:true})});
  const r=await postUI(button('Install and verify Full D2 (9/9)',server),'/sync-d2-overlay','Verify nine originals');
  console.log('Profile',r.status,r.d2?.status,r.d2?.verified_files,r.gpu_idle,r.gpu_models?.length,
    (r.unverified_reasons||[]).filter(s=>/^[A-Z_]+$/.test(s)));
  requireThat(r.status==='READY'&&r.d2?.status==='D2_READY'&&r.d2.verified_files===9&&
    r.gpu_idle===true&&r.gpu_models?.length===2&&r.gpu_models.every(x=>/4090/.test(x)),'D2_DUAL_IDLE_REQUIRED');
  state.deployment={at:new Date().toISOString(),status:r.d2.status,assets:r.d2.asset_sha256,
    gpu_models:r.gpu_models,idle:r.gpu_idle};save();await wait(1100);
}
async function evidence(record){
  let last=-1;
  const jobs=await passive('gpu',()=>until(async()=>{
    const plan=observed.get(planKey(record.id));
    if(!plan)return;
    const tasks=plan.jobs.filter(j=>j.job_kind==='PREDICTION');
    requireThat(plan.protocol==='D2'&&plan.plan_sha256===record.plan_sha256&&tasks.length<=record.count,'PLAN_DRIFT');
    requireThat(!['PARTIAL','CANCELLED','FAILED'].includes(plan.status)&&!plan.jobs.some(j=>['FAILED','RECONCILE','CANCELLED'].includes(j.status)),'CLOUD_REVIEW_REQUIRED');
    const done=tasks.filter(j=>j.status==='COMPLETED'&&j.imported_prediction_run_id);
    if(last!==done.length){
      last=done.length;record.registered=last;save();
      const sum=Object.values(state.plans).reduce((n,p)=>n+(p.registered||0),0);
      console.log('Full D2 '+sum+'/64');
      if(sum===64&&!state.notice){
        state.notice='[云端 64/64 Full D2 任务已全部完成并入库，可立即去云控制台关机停费]';
        console.log(state.notice);save();
      }
    }
    if(done.length!==record.count)return;
    requireThat(!done.some(j=>!j.analysis_job_id||['PARTIAL','FAILED','CANCELLED'].includes(j.analysis_status)),'DISTANCE_REVIEW_REQUIRED');
    if(plan.status!=='COMPLETED'||!done.every(j=>j.analysis_status==='COMPLETED'))return;
    record.frozen_msa_sha256=plan.frozen_msa_sha256;
    requireThat(/^[0-9a-f]{64}$/.test(record.frozen_msa_sha256),'NO_FROZEN_MSA');
    return done.map(j=>({id:j.id,run:j.imported_prediction_run_id,analysis:j.analysis_job_id,
      seed:j.seed,molecule:j.molecule_id,gpu_index:j.gpu_index,retry_from_gpu:j.retry_from_gpu,
      result_bundle_sha256:j.result_bundle_sha256}));
  },86400000));
  record.jobs=jobs;save();await wait(1150);
}
async function retryParserFailures(record,proof){
  const plan=await until(()=>observed.get(planKey(record.id)));
  const scope=plan.approved_scope_json;
  const jobs=plan.jobs.filter(j=>j.job_kind==='PREDICTION');
  const frozen=plan.jobs.filter(j=>j.job_kind==='MSA_FREEZE');
  const attempts=new Map(proof.failed.map(j=>[j.id,j]));
  const cells=new Set(jobs.map(j=>JSON.stringify([j.molecule_id,j.seed])));
  requireThat(!record.retried&&record.count===15&&!record.registered&&Object.keys(state.plans).length===1&&
    proof.all_pre_inference===true&&proof.reason==='RDKIT_ALLCHEM_DESCRIPTORS_MISSING'&&
    proof.plan_id===plan.id&&plan.id===record.id&&proof.plan_sha256===plan.plan_sha256&&
    plan.plan_sha256===record.plan_sha256&&plan.study_id===state.study_id&&plan.protocol==='D2'&&
    scope.target_accession==='Q15391'&&scope.construct_id===record.construct_id&&scope.gpu_task_cap===15&&
    scope.seeds.join()==='17,29,43,53,71'&&scope.gpu_count===2&&scope.d2_overlay?.verified_files===9&&
    state.deployment?.status==='D2_READY'&&state.deployment.idle&&plan.approved_at&&
    plan.status==='PARTIAL'&&!plan.cancel_requested_at&&plan.frozen_msa_sha256===proof.frozen_msa_sha256&&
    /^[a-f0-9]{64}$/.test(plan.frozen_msa_sha256)&&plan.jobs.length===16&&frozen.length===1&&
    frozen[0].status==='COMPLETED'&&cells.size===15&&attempts.size===15&&jobs.every(j=>{
      const a=attempts.get(j.id);
      return a&&a.attempt_id===j.attempt_id&&a.molecule_id===j.molecule_id&&a.seed===String(j.seed)&&
        scope.seeds.includes(j.seed)&&Object.hasOwn(scope.molecules,j.molecule_id)&&
        a.package_sha256===j.package_sha256&&j.status==='FAILED'&&j.error_code==='M3_REMOTE_PROCESS_FAILED'&&
        !j.imported_prediction_run_id&&!j.result_bundle_sha256;
    }),'UNSAFE_PARSER_RETRY');
  intent('retry-'+plan.id);
  const r=await postUI(button('Retry failed jobs'),'/plans/'+plan.id+'/retry','Retry failed input parsing · same scope');
  requireThat(r.id===plan.id&&r.plan_sha256===record.plan_sha256&&r.status==='RUNNING'&&
    r.frozen_msa_sha256===plan.frozen_msa_sha256,'RETRY_NOT_OBSERVED');
  record.retried={at:r.approved_at,prior:proof};delete state.parser_retry;recorded();
  await until(()=>{
    const next=observed.get(planKey(record.id));
    return next?.jobs.filter(j=>attempts.has(j.id)&&j.attempt_id!==attempts.get(j.id).attempt_id).length===15;
  });
}
async function approve(key,accession,second=false){
  const off=accession!=='Q15391', count=off?3:second?40:15;
  if(state.plans[key]?.jobs)return;
  await nav('research-agent');
  if(state.plans[key]){
    const id=state.plans[key].id;
    await choose(page.getByLabel(/Saved plans/),id);
    if(key==='primary'&&state.parser_retry)await retryParserFailures(state.plans[key],state.parser_retry);
    return evidence(state.plans[key]);
  }
  const panel=test('d2-assistant');
  const allowance=panel.getByRole('checkbox');
  if(!await allowance.isChecked())await click(allowance,'Allow local registration or draft');
  let selection,construct;
  if(second){
    selection=await postUI(button('Shortlist eight designs',panel),'/recommend_syncraft_cloud_shortlist','Rank eight designs');
    construct=selection.construct_id;
    requireThat(construct===state.plans.primary.construct_id&&selection.top8.length===8&&
      selection.top8.join()===state.campaign.top8.join(),'SHORTLIST_MISMATCH');
  }else{
    await fill(label('UniProt accession',panel),accession);
    const a=await postUI(button('Review and register target window',panel),'/advise_construct_window','Review '+accession);
    requireThat(a.accession===accession&&a.construct_id&&(off?
      a.construct_role==='OFF_TARGET'&&a.end-a.start+1>=200&&a.end-a.start+1<=750&&a.length>500:
      a.construct_role==='PRIMARY_TARGET'&&a.start===1&&a.end===338&&a.length===338),'WINDOW_SCOPE');
    requireThat(accession!=='P29317'||a.length===976,'EPHA2_LENGTH');
    state.windows??={};state.windows[accession]={start:a.start,end:a.end,length:a.length,basis:a.basis};save();
    construct=a.construct_id;
  }
  const form=page.locator('form').filter({has:page.locator('[name=molecules]')});
  await choose(form.locator('[name=profile]'),{label:'Paratera-4090'});
  await choose(form.locator('[name=construct]'),construct);
  const select=form.locator('[name=molecules]');
  const parent='screen:'+state.screen_id+':'+state.parent;
  const ids=second?selection.top8:off?[parent]:[state.reference,parent,await select.locator('option')
    .filter({hasText:/^84128150 ·/}).evaluate(el=>el.value)];
  await choose(select,ids);
  const seeds=off?[17,29,43]:[17,29,43,53,71];
  requireThat(await form.locator('[name=seeds]').inputValue()===seeds.join(),'UNEXPECTED_SEED_SELECTION');
  const draft=await postUI(button('Create draft',form),'/preflight_and_draft_d2_cloud_plan','Preflight and create draft');
  const scope=draft.approved_scope_json;
  requireThat(scope?.study_id===state.study_id&&scope.construct_id===construct&&scope.target_accession===accession&&
    scope.seeds.join()===seeds.join()&&scope.gpu_task_cap===count&&scope.gpu_count===2&&scope.protocol==='D2'&&
    scope.max_plan_runtime_sec===86400&&scope.d2_overlay.status==='D2_READY'&&scope.d2_overlay.verified_files===9&&
    draft.status==='PROPOSED'&&ids.every(id=>Object.hasOwn(scope.molecules,id)),'DRAFT_MISMATCH');
  if(second)requireThat(scope.initial_msa_sha256===state.plans.primary.frozen_msa_sha256&&
    scope.msa_mode==='FROZEN_REUSE','LOCKED_MSA_REQUIRED');
  requireThat(count+Object.values(state.plans).reduce((x,r)=>x+r.count,0)<=64,'AUTHORIZATION_CAP');
  const header=page.locator('[data-plan="'+draft.id+'"]');
  await header.scrollIntoViewIfNeeded();await wait(1800);
  if(scope.msa_mode==='STAGE0_FREEZE_EXTERNAL')await click(page.getByRole('checkbox',{name:/I approve sending/}),'Approve sequence disclosure');
  intent('approve-'+draft.id);
  const result=await postUI(button('Approve this exact scope once'),'/plans/'+draft.id+'/approve','Approve '+count+' tasks once');
  requireThat(result.id===draft.id&&result.approved_at,'APPROVAL_NOT_OBSERVED');
  const record={id:draft.id,count,construct_id:construct,accession,plan_sha256:draft.plan_sha256,seeds};
  state.plans[key]=record;recorded();
  await header.scrollIntoViewIfNeeded();await evidence(record);
}
async function geometry(){
  if(state.snapshot&&state.primary_consensus)return;
  await nav('binding-predictions');
  if(!state.snapshot){
  await click(page.locator('#bp-tab-structure'),'3D pocket');
  const panel=test('binding-structure');
  await choose(label('Display',panel),'separate');
  const drawer=panel.locator('details.bp-control-drawer').first();
  if(await drawer.locator('summary').first().isVisible()&&!await drawer.evaluate(e=>e.open))await click(drawer.locator('summary').first());
  await choose(label('Seed',panel),{label:'17'});
  const select=label('Molecule and pose',panel);
  await until(()=>select.locator('option').filter({hasText:/89380218/}).count());
  const options=await select.locator('option').filter({hasText:/89380218/})
    .evaluateAll(rows=>rows.map(o=>({id:o.value,native:o.textContent.includes('Structure stage')})));
  const picked=options.find(o=>o.native)||options[0];
  await choose(select,picked.id);
  const side=picked.native?test('native-viewer',panel):panel.locator('[data-viewer-side=left]');
  await wait(1000);
  const canvas=side.locator('canvas[data-state=ready]:visible').first();
  await canvas.waitFor({timeout:70000});await move(canvas);
  const box=await canvas.boundingBox();
  log('drag','Inspect registered coordinates');await page.mouse.down();
  for(let i=0;i<=54;i++){
    await page.mouse.move(box.x+box.width*(.5+.27*i/54),box.y+box.height*(.5+.12*Math.sin(i/18)));
    await wait(30);
  }
  await page.mouse.up();await wait(650);
  const r=await postUI(button('Save current 3D view to report gallery',side),'/poses/'+picked.id+'/report-figure','Save 3D view');
  requireThat(r.id&&r.pose_id===picked.id,'GALLERY_MISSING');
  state.snapshot=r.id;state.snapshot_pose=picked.id;save();
  }
  await click(page.locator('#bp-tab-residues'),'Check 4.0 Å consensus');
  await test('seed-consensus').waitFor();
  const groups=await until(()=>observed.get('m3/consensus')?.groups);
  const initial=groups.filter(g=>g.construct_id===state.plans.primary.construct_id&&g.protocol==='D2');
  requireThat(initial.length===3&&initial.every(g=>g.references.length>=2&&g.n===5&&g.contact_n===5&&g.stereo_pass===5),'PRIMARY_CONSENSUS_REQUIRED');
  state.primary_consensus=initial;save();await wait(1300);
}
async function fishing(){
  if(state.targets)return;
  await nav('target-fishing');
  const panel=test('fishing-handoff');
  await byOption(panel.getByLabel('Query molecule'),/^89380218（Parent/);
  if(!state.handoff){
    const h=await postUI(button('Generate and download 3D query (.sdf)',panel),'/fishing/handoffs','Prepare 3D query');
    requireThat(h.identity_hash===state.parent,'QUERY_MISMATCH');state.handoff=h.id;save();
  }
  if(!state.fishing){
    await choose(panel.getByLabel('Saved handoff'),state.handoff);
    await upload(panel.getByLabel('Returned original CSV'),'FISHING');
    await choose(panel.getByLabel('Return source'),'USER_SUPPLIED');
    await click(panel.getByRole('checkbox',{name:/I confirm this result/}),'Record user attribution');
    const receipt=await postUI(button('Register returned result',panel),'/'+state.handoff+'/returns','Register user-supplied file');
    requireThat(receipt.handoff_id===state.handoff&&receipt.source_kind==='USER_SUPPLIED'&&
      receipt.binding_status==='USER_DECLARED_QUERY'&&receipt.row_count===100&&
      receipt.source_sha256==='59e918daabc280980a36f766ad4037e7356387a03c236c2bfe5e0dd5d6bea099','FISHING_SCOPE');
    const result=await until(()=>observed.get('fishing/handoffs/proteins')?.panel);
    requireThat(result.count===85&&result.pockets===100&&result.binding==='USER_DECLARED_QUERY'&&
      result.source_sha256==='59e918daabc280980a36f766ad4037e7356387a03c236c2bfe5e0dd5d6bea099','FISHING_EVIDENCE');
    state.fishing={count:result.count,pockets:result.pockets,sha256:result.source_sha256,binding:result.binding};save();
  }
  const annotate=button('Annotate from public UniProt identifiers');
  await click(annotate,'Review annotated domain windows');
  let retried=false;
  state.targets=await until(async()=>{
    if(!retried&&await annotate.isEnabled()&&await test('fishing-proteins').getByRole('alert').count()){
      retried=true;await click(annotate,'Retry missing public annotations');
    }
    const list=observed.get('fishing/handoffs/proteins')?.panel?.proteins||[];
    const eligible=list.filter(p=>p.length>500&&p.advice&&p.advice.end-p.advice.start+1>=200&&
      p.advice.end-p.advice.start+1<=750&&p.features?.filter(f=>f.type==='Domain').length>=2);
    if(!eligible.some(p=>p.accession==='P29317'&&p.length===976)||eligible.length<3)return;
    const others=eligible.filter(p=>p.accession!=='P29317').sort((a,b)=>a.rank-b.rank).slice(0,2);
    if(list.some(p=>p.rank<others[1].rank&&!p.length))return;
    return ['P29317',...others.map(x=>x.accession)];
  },245000);
  save();
  for(const acc of state.targets){await page.locator('[data-accession="'+acc+'"]').scrollIntoViewIfNeeded();await wait(750)}
}
async function campaign(){
  if(state.campaign?.top8?.length===8)return;
  await nav('syncraft');
  await choose(label('Selected parent'),state.parent);
  await click(button('New generation'),'Review campaign controls');
  await choose(label('Optimization mode'),'CAMPAIGN');
  const p=test('campaign');await p.waitFor();
  if(!state.campaign){
    requireThat(!state.local_recovery_proof,'NO_SECOND_CAMPAIGN');
    await fill(p.locator('[name=slots]'),'38');await wait(1350);
    intent('paid-campaign');
    const c=await postUI(button('Confirm charges and start campaign',p),'/syncraft/campaigns','Confirm 38 slots');
    requireThat(c.id&&c.total_slots===38&&c.identity_hash===state.parent,'CAMPAIGN_SCOPE');
    state.campaign={id:c.id};recorded();
  }
  // This continuation has no provider request. Keep the previous charge and every open hold exact.
  const prior=state.local_recovery_proof;
  function sameLedger(r){
    return prior&&prior.campaign_id===r.id&&prior.study_id===state.study_id&&prior.additional_calls===35&&
      r.unknown===prior.unknown&&Math.round(r.charged_cny*1e6)===prior.accounted_micro_cny&&
      Math.round(r.held_cny*1e6)===prior.held_micro_cny&&r.done===38&&r.total_slots===38&&
      r.frozen_msa_sha256===state.plans.primary.frozen_msa_sha256&&r.identity_hash===state.parent;
  }
  const getCampaign=()=>observed.get('syncraft/campaigns/'+state.campaign.id)||observed.get('syncraft/campaigns')?.campaign;
  if(prior){
    const old=await until(getCampaign);
    requireThat(sameLedger(old)&&old.id===state.campaign.id,'CAMPAIGN_LEDGER_DRIFT');
    if(!old.local_recovery){
      requireThat(old.status==='PARTIAL'&&old.can_recover&&!state.campaign.recovery_requested,'RECOVERY_REVIEW');
      intent('local-recovery-'+old.id);
      const resumed=await postUI(button('Fill rejected slots locally',p),'/syncraft/campaigns/local-recovery','Apply local rules · no model calls');
      requireThat(sameLedger(resumed)&&resumed.local_recovery,'LOCAL_RECOVERY_NOT_OBSERVED');
      state.campaign.recovery_requested=true;recorded();
    }
  }
  const c=await passive('campaign',()=>until(()=>{
    const r=getCampaign();
    if(prior&&!r?.local_recovery)return;
    return r?.id===state.campaign.id&&r.status!=='RUNNING'&&r;
  },7200000));
  const accounting=prior?(sameLedger(c)&&c.local_recovery==='COMPLETED'&&c.supplemental>0):c.unknown===0;
  requireThat(c.status==='COMPLETED'&&accounting&&c.top8.length===8&&c.admet===c.geometry&&c.done===38&&
    c.frozen_msa_sha256===state.plans.primary.frozen_msa_sha256,'CAMPAIGN_QUALIFICATION');
  for(const k of ['done','top8','valid','geometry','admet','charged_cny','held_cny','arm_progress','unknown','local_recovery','supplemental'])state.campaign[k]=c[k];
  state.campaign.unique=c.items.length;save();
  const image=p.locator('img[data-research-figure]').first();await click(image,'Inspect 2D design');
  await wait(1650);await page.keyboard.press('Escape');await wait(450);
}
async function reports(){
  await nav('research-agent');
  const selection=await postUI(button('Shortlist eight designs',test('d2-assistant')),'/recommend_syncraft_cloud_shortlist','Review retained parent contacts');
  requireThat(selection.probes?.length===2,'QUALIFIED_PROBES_REQUIRED');await wait(1800);
  await nav('reports');
  const panel=test('experimental-nomination');
  if(!state.nomination){
    for(const name of selection.probes)await click(panel.getByRole('checkbox',{name,exact:true}),'Nominate computational probe');
    await choose(panel.getByLabel('Primary candidate (optional)'),{label:selection.probes[0]});
    await fill(panel.getByLabel('Experimental nomination rationale'),'Priority by majority contact retention, then median predicted IC50-like within the same sequence and frozen MSA. Computational probes pending experimental validation.');
    const n=await postUI(button('Save experimental candidate nomination',panel),'/nominations','Save experimental nomination');
    requireThat(n.id&&n.nominated_molecule_ids.length===2&&n.nominated_molecule_ids.every(x=>state.campaign.top8.includes(x)),'NOMINATION_SCOPE');
    state.nomination=n.id;state.probes=selection.probes;save();
  }
  const controls=test('manuscript-controls');
  for(const lang of ['zh','en']){
    if(!state.reports[lang]){
      await choose(controls.locator('[name=nomination_id]'),state.nomination);
      await choose(controls.locator('[name=locale]'),lang);
      await choose(controls.locator('[name=narrative_mode]'),'deterministic');
      const r=await postUI(button('Generate report',controls),'/manuscript-reports','Generate '+lang.toUpperCase());
      requireThat(r.id&&r.locale===lang&&r.exports&&r.snapshot_sha256,'REPORT_CONTRACT');
      state.reports[lang]={id:r.id,exports:r.exports,snapshot_sha256:r.snapshot_sha256};save();
    }
    const r=state.reports[lang];
    const row=test('manuscript-library').locator('[data-report-id="'+r.id+'"]');
    await row.scrollIntoViewIfNeeded();
    if(await row.getAttribute('aria-current')!=='true')await click(row.locator('.library-choice'),'Read report');
    const article=page.locator('[data-testid="manuscript-reader"][data-report-id="'+r.id+'"]');
    await article.waitFor();
    for(const ext of ['pdf','html','zip']){
      const [d]=await Promise.all([page.waitForEvent('download',{timeout:95000}),click(button(ext.toUpperCase(),row),lang+' · '+ext)]);
      const f=file(lang+'.'+ext);await d.saveAs(f);
      requireThat(hash.createHash('sha256').update(fs.readFileSync(f)).digest('hex')===r.exports[ext],'EXPORT_HASH_MISMATCH');
    }
    const figs=article.locator('figure:visible');
    for(let i=0;i<Math.min(await figs.count(),8);i++){await figs.nth(i).scrollIntoViewIfNeeded();await wait(900)}
  }
}
async function main(){
  requireThat(!state.pending,'RECONCILE_PENDING_INTENT');
  requireThat(['tree_sha','release_manifest_sha256'].every(k=>state.lock[k]===lock[k]),'DIFFERENT_LOCK');
  fs.mkdirSync(file('raw_segments'),{recursive:true});
  browser=await chromium.launch({channel:'chrome',headless:true,args:['--disable-background-networking',
    '--no-proxy-server','--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1','--enable-webgl','--enable-unsafe-swiftshader']});
  try{
    for(const [title,done,fn] of [
      ['00   /   Two GPUs · Full D2',()=>state.deployment,deployment],
      ['01   /   P2Y14R · screening',()=>state.references['9J0I'],setup],
      ['03   /   Five-seed consensus',()=>state.snapshot&&state.primary_consensus,async()=>{await approve('primary','Q15391');await geometry()}],
      ['04   /   Target hypotheses',()=>state.targets?.every(a=>state.plans[a]?.jobs),async()=>{
        await fishing();for(const a of state.targets)await approve(a,a)}],
      ['05   /   SynCraft · 38 slots',()=>state.plans.round2?.jobs,async()=>{
        await campaign();await chapter('05   /   Eight designs · locked MSA');await approve('round2','Q15391',true)}],
      ['06   /   Computational probes · reports',()=>state.complete,reports]
    ]){
      if(done())continue;
      await startPart(title);
      try{await fn()}finally{await stopPart()}
      if(fn===reports){state.complete=true;save()}
    }
  }finally{await browser.close()}
}
main().catch(e=>{
  console.log('Stopped · '+(/^[A-Z0-9_]+$/.test(e.message)?e.message:e.name==='TimeoutError'?'CONTROL_TIMEOUT':'UI_REVIEW_REQUIRED'));
  console.log('operator lines',String(e.stack).split('\n').filter(l=>l.includes('full_loop_journey.cjs')).map(l=>l.match(/:(\d+):\d+/)?.[1]));
  process.exitCode=1;
});
