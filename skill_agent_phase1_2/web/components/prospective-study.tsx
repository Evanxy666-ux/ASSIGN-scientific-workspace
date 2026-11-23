'use client';
import {useEffect,useState} from 'react';
import {api,mutate} from '@/lib/platform-api';
import {taskUrl} from '@/lib/task-navigation';
import {ProspectiveTargetReview} from './prospective-target-review';
import {ProspectiveOperatorGrants} from './prospective-operator-grants';
import {ProspectiveBatchApproval} from './prospective-batch-approval';
import {ProspectiveSeedResults} from './prospective-seed-results';
import {ProspectiveScreening} from './prospective-screening';
import {useWorkspaceLanguage} from './workspace-language';

type Policy={id:string;status:string;reviewed_policy_sha256?:string;target_accession:string;policy:{research_id?:string;seeds?:number[];construct?:unknown;schema_version?:string;returned_target?:{molecule_id:string;primary_accession:string}}};
type Cohort={id:string;created_at:string;kind:string;vina_below:string|null;identity_count:number};
type Molecule={id:string;external_id:string;batch_id:string;role:string;identity_status:string};
type Preview={policy_id:string;maximum_records_before_verified_reuse:number;maximum_seconds_before_verified_reuse:number;remaining_jobs?:number;remaining_maximum_seconds?:number;reused_first_seeds?:{registered_molecule_id:string;original_run_id:string}[];execution_authorized:false;reservations_created:number;new_job_ceiling?:number;new_seconds_ceiling?:number;existing_slots?:{slot_sha256:string;molecule_id:string;seed:number;original_run_id:string;status:string}[]};
type ScopeIndex={run_id:string;policy_id:string;scope_status:string;scope_sha256:string;created_at:string};
type ScopeTask={task_id:string;status:string;seed:string;remote_id?:string|null;execution_stage?:string;external_state?:string|null;qc_status?:string|null;plip_status?:string|null;terminal_lease_status?:string|null;hold_reason?:string|null;exact_grant_status?:string|null;molecule_id?:string;local_package_artifact_id?:string|null};
type Scope={launch_policy?:string|null;research_id?:string;run_id:string;policy_id:string;scope_sha256:string;scope_status:string;limits:{gpu_jobs:number;gpu_seconds:number;per_job_seconds:number};requires_exact_job_grants:true;tasks:ScopeTask[];reused_first_seeds?:Preview['reused_first_seeds'];reuse_tasks?:{molecule_id:string;seed:number;status:string;hold_reason?:string|null}[]};
type InputOption={id:string;name:string};
type PackageInputs={constructs:InputOption[];structures:InputOption[];hold_reasons:string[];execution_authorized:false};
type LocalPackage={status:'LOCAL_PACKAGE_PREPARED';job_spec_sha256:string;input_manifest_sha256:string;input_count:number;artifact_id:string;execution_authorized:false};
const taskStages:Record<string,[string,string]>={
 PREPARING_INPUTS:['后台准备输入','Preparing inputs'],APPROVED:['已批准','Approved'],REJECTED:['未获批准','Declined'],CANCELLED:['已取消','Cancelled'],NEEDS_REVIEW:['需要复核','Awaiting review'],
 WAITING_SCOPE_APPROVAL:['等待范围批准','Awaiting scope approval'],SIGNED_PENDING_LAUNCH:['已签署，尚未启动','Signed, awaiting launch'],WAITING_INPUTS:['待核验输入','Awaiting qualified inputs'],
 WAITING_EXACT_GRANT:['等待资源授权','Awaiting resource grant'],WAITING_WORKER:['等待执行器','Waiting for worker'],
 WORKER_PREFLIGHT:['正在检查提交条件','Checking submission requirements'],RECONCILING:['正在核对云端状态','Reconciling cloud status'],
 REMOTE_SUBMITTED:['云端已接收','Received by cloud executor'],REMOTE_RUNNING:['云端运行中','Running on cloud GPU'],REMOTE_FINISHED:['云端执行结束','Cloud execution finished'],
 STRUCTURE_QC:['正在核验结构','Checking structure'],CONTACT_ANALYSIS:['正在分析接触','Analyzing contacts'],
 COMPLETE:['已完成','Complete'],COMPLETED:['已完成','Complete'],HOLD:['需要处理','Needs review'],FAILED:['失败','Failed'],
 QUEUED:['已入队','Queued'],PENDING:['等待处理','Pending'],PAUSED:['已暂停','Paused'],RUNNING:['运行中','Running'],
 BLOCKED:['等待前序','Waiting on prerequisite'],SUCCEEDED:['通过','Passed'],PASS:['通过','Passed'],
};
function LocalPilotPackage({path}:{path:string}){
 const en=useWorkspaceLanguage().language==='en';
 const [open,setOpen]=useState(false),[options,setOptions]=useState<PackageInputs|null>(null);
 const [construct,setConstruct]=useState(''),[structure,setStructure]=useState('');
 const [working,setWorking]=useState(false),[error,setError]=useState(false),[revision,reload]=useState(0);
 const [receipt,setReceipt]=useState<LocalPackage|null>(null);
 useEffect(()=>{
  if(!open)return;
  const c=new AbortController();setError(false);setOptions(null);setConstruct('');setStructure('');setReceipt(null);
  api<PackageInputs>(path+'/package-inputs',{signal:c.signal}).then(r=>{
   if(c.signal.aborted)return;
   if(r.execution_authorized!==false||!Array.isArray(r.constructs)||!Array.isArray(r.structures)||!Array.isArray(r.hold_reasons))throw Error();
   setOptions(r);if(r.constructs.length===1)setConstruct(r.constructs[0].id);if(r.structures.length===1)setStructure(r.structures[0].id);
  }).catch(()=>{if(!c.signal.aborted)setError(true);});
  return()=>c.abort();
 },[path,open,revision]);
 async function prepare(){
  if(!options?.constructs.some(x=>x.id===construct)||!options.structures.some(x=>x.id===structure)||options.hold_reasons.length||working)return;
  setWorking(true);setError(false);
  try{
   const r=await mutate<LocalPackage>(path+'/package',{construct_artifact_id:construct,structure_export_id:structure});
   if(r.status!=='LOCAL_PACKAGE_PREPARED'||r.execution_authorized!==false||!r.artifact_id||![r.job_spec_sha256,r.input_manifest_sha256].every(h=>/^[0-9a-f]{64}$/.test(h))||!(Number.isInteger(r.input_count)&&r.input_count>0))throw Error();
   setReceipt(r);
  }catch{setError(true);}finally{setWorking(false);}
 }
 return <details className="research-limitations" open={open} onToggle={e=>setOpen(e.currentTarget.open)}>
  <summary>{en?'Prepare Seed 17 inputs locally':'本地编译 Seed 17 试点输入'}</summary>
  {open&&<div>{error&&<p role="alert">{en?'The local package or its registered inputs could not be verified.':'未能核验本地输入包或登记来源。'} <button onClick={()=>reload(n=>n+1)}>{en?'Reload':'重新读取'}</button></p>}
   {receipt?<><p role="status">{en?'Local inputs prepared':'已完成本地编译'} · {receipt.input_count} {en?'files':'个文件'} · {en?'GPU execution requires separate authorization.':'GPU 执行需独立授权。'}</p>
    <details><summary>{en?'Input provenance':'输入来源'}</summary><p>JobSpec SHA256 · <code>{receipt.job_spec_sha256}</code></p><p>Manifest SHA256 · <code>{receipt.input_manifest_sha256}</code></p></details></>:
    options?<fieldset className="selection-settings" disabled={working}>
     <label>{en?'Qualified construct':'合格蛋白构建体'}<select value={construct} onChange={e=>setConstruct(e.target.value)}><option value="">{en?'Choose a construct':'选择构建体'}</option>{options.constructs.map(c=><option key={c.id} value={c.id}>{c.name}</option>)}</select></label>
     <label>{en?'Qualified ligand SDF':'合格配体 SDF'}<select value={structure} onChange={e=>setStructure(e.target.value)}><option value="">{en?'Choose a structure':'选择配体结构'}</option>{options.structures.map(s=><option key={s.id} value={s.id}>{s.name}</option>)}</select></label>
     {(!options.structures.length||!options.constructs.length||!!options.hold_reasons.length)&&<p>{en?'This task needs registered inputs that match the frozen protocol and molecule.':'此任务需要与冻结协议及分子身份匹配的已登记输入。'}</p>}
     {options.hold_reasons.length>0&&<details><summary>{en?'Review conditions':'查看核验条件'}</summary><ul>{options.hold_reasons.map(reason=><li key={reason}><code>{reason}</code></li>)}</ul></details>}
     <button type="button" className="research-button" disabled={!construct||!structure||!!options.hold_reasons.length} onClick={()=>void prepare()}>{en?'Compile local input package':'编译本地输入包'}</button>
    </fieldset>:!error&&<p role="status">{en?'Checking registered inputs…':'正在核查登记输入…'}</p>}</div>}
 </details>;
}

export function ProspectiveStudy({study}:{study:string}){
 const en=useWorkspaceLanguage().language==='en';
 const localReview=process.env.NEXT_PUBLIC_ASSIGN_ACCEPTANCE_PROFILE==='local-review';
 const [open,setOpen]=useState(false),[revision,refresh]=useState(0),[policies,setPolicies]=useState<Policy[]>([]),[molecules,setMolecules]=useState<Molecule[]>([]);
 const [cohorts,setCohorts]=useState<Cohort[]>([]),[cohort,setCohort]=useState('');
 const [policy,setPolicy]=useState(''),[ids,setIds]=useState<string[]>([]),[mode,setMode]=useState('VALIDATION');
 const [per,setPer]=useState('14400'),[jobs,setJobs]=useState(''),[total,setTotal]=useState('');
 const [preview,setPreview]=useState<Preview|null>(null),[scope,setScope]=useState<Scope|null>(null);
 const [working,setWorking]=useState(false),[error,setError]=useState(false),[loaded,setLoaded]=useState(false);
 const [previous,setPrevious]=useState<ScopeIndex[]>([]),[indexFailed,setIndexFailed]=useState(false),[stale,setStale]=useState(false);
 const base='/researches/'+encodeURIComponent(study)+'/prospective-protocols';
 const selected=policies.find(p=>p.id===policy);
 const candidates=molecules.filter(m=>m.role==='CANDIDATE'&&m.identity_status==='REGISTERED_AS_REPRESENTED'&&m.batch_id===cohort&&(!selected?.policy.returned_target||selected.policy.returned_target.molecule_id===m.id));
 const researchMode=selected?.policy.seeds?.join(',')==='17,29,43';
 const reused=scope?.reused_first_seeds??[];
 const seedTotal=(scope?.tasks.length??0)+reused.length;
 const finished=(scope?.tasks.filter(task=>task.execution_stage==='COMPLETE').length??0)+(scope?.reuse_tasks??[]).filter(t=>t.status==='COMPLETED').length;
 const execPath=scope?base+'/'+encodeURIComponent(policy)+'/executions/'+encodeURIComponent(scope.run_id):'';
 useEffect(()=>{
  const restore=()=>{const url=new URL(location.href);if(url.hash==='#target-protocol'||url.searchParams.has('prospective_run'))setOpen(true);};
  restore();window.addEventListener('hashchange',restore);
  return()=>window.removeEventListener('hashchange',restore);
 },[]);
 useEffect(()=>{
  setPrevious([]);setIndexFailed(false);
  if(!open||!policy||selected?.status!=='PROTOCOL_FROZEN')return;
  const c=new AbortController();
  api<{items:ScopeIndex[]}>(base+'/'+encodeURIComponent(policy)+'/executions',{signal:c.signal})
   .then(r=>{if(!c.signal.aborted){if(!r.items.every(item=>item.policy_id===policy))throw Error();setPrevious(r.items);}})
   .catch(()=>{if(!c.signal.aborted)setIndexFailed(true);});
  return()=>c.abort();
 },[base,policy,open,selected?.status,scope?.run_id,revision]);
 const trackedRun=scope?.run_id,trackedHash=scope?.scope_sha256;
 useEffect(()=>{
  setStale(false);
  if(!open||!trackedRun||!policy)return;
  const c=new AbortController();let timer:ReturnType<typeof setTimeout>;
  async function observe(){
   try{
    const saved=await api<Scope>(base+'/'+encodeURIComponent(policy)+'/executions/'+encodeURIComponent(trackedRun!),{signal:c.signal});
    if(c.signal.aborted)return;
    if(saved.policy_id!==policy||saved.run_id!==trackedRun||saved.scope_sha256!==trackedHash||saved.requires_exact_job_grants!==true)throw Error();
    setScope(saved);setStale(false);
    if(saved.tasks.length&&saved.tasks.every(t=>t.execution_stage==='COMPLETE'&&(!t.terminal_lease_status||t.terminal_lease_status==='COMPLETED')))return;
   }catch{if(c.signal.aborted)return;setStale(true);}
   timer=setTimeout(observe,15000);
  }
  timer=setTimeout(observe,15000);
  return()=>{c.abort();clearTimeout(timer);};
 },[base,open,policy,trackedRun,trackedHash]);
 useEffect(()=>{
  if(!open)return;
  const c=new AbortController();setError(false);setLoaded(false);
  Promise.all([api<{items:Policy[]}>('/target-policies',{signal:c.signal}),api<{items:Molecule[]}>('/molecules?research_id='+encodeURIComponent(study),{signal:c.signal}),api<{items:Cohort[]}>(base+'/cohorts',{signal:c.signal})])
   .then(async ([rows,mols,versions])=>{
    if(c.signal.aborted)return;
    const owned=rows.items.filter(p=>p.policy.research_id===study&&(p.status==='PROTOCOL_FROZEN'||p.status==='APPROVED'&&(p.policy.schema_version==='ProspectiveReviewedPolicy.v1'||'source_bindings' in p.policy)));
    setPolicies(owned);setMolecules(mols.items);setCohorts(versions.items);
    setCohort(current=>versions.items.some(v=>v.id===current)?current:versions.items.length===1?versions.items[0].id:'');
    const q=new URLSearchParams(location.search),p=q.get('prospective_policy')??'',r=q.get('prospective_run');
    if(owned.some(row=>row.id===p)){
     setPolicy(p);
     if(r){const saved=await api<Scope>(base+'/'+encodeURIComponent(p)+'/executions/'+encodeURIComponent(r),{signal:c.signal});
      if(!c.signal.aborted&&saved.run_id===r&&saved.policy_id===p&&saved.requires_exact_job_grants===true)setScope(saved);}
    }
    if(!c.signal.aborted)setLoaded(true);
   }).catch(()=>{if(!c.signal.aborted){setError(true);setLoaded(true);}});
  return()=>c.abort();
 },[base,open,revision,study]);
 function remember(id:string,run?:string){
  const url=new URL(location.href);
  if(id)url.searchParams.set('prospective_policy',id);else url.searchParams.delete('prospective_policy');
  if(run)url.searchParams.set('prospective_run',run);else url.searchParams.delete('prospective_run');
  history.replaceState(history.state,'',url);
  window.dispatchEvent(new Event('research-state'));
 }
 function resetScope(){setPreview(null);setScope(null);remember(policy);}
 async function perform(fn:()=>Promise<void>){setWorking(true);setError(false);try{await fn();}catch{setError(true);}finally{setWorking(false);}}
 const sec=Number(per),maxJobs=Number(jobs),maxTotal=Number(total);
 const ready=Boolean(selected?.status==='PROTOCOL_FROZEN'&&ids.length&&Number.isSafeInteger(sec)&&sec>10&&sec<=14400);
 return <details id="target-protocol" className="research-limitations" open={open} onToggle={e=>setOpen(e.currentTarget.open)}>
  <summary>{en?'Candidate batches and prediction runs':'候选批次与预测运行'}</summary>
  <p>{en?'Select a policy reviewed for this study. The server verifies the target, construct, MSA, residue mapping and registered ligand identities.':'请选择本研究已审核的靶点协议。服务器将核验靶点、构建体、MSA、残基映射和登记的分子身份。'}</p>
  {open&&<ProspectiveTargetReview study={study} onAdmitted={()=>refresh(v=>v+1)}/>}
  {open&&(!loaded?<p role="status">{en?'Reading registered study inputs…':'正在读取本研究输入…'}</p>:<fieldset className="selection-settings" disabled={working}>
   <label>{en?'Study target policy':'研究靶点协议'}<select value={policy} onChange={e=>{setPolicy(e.target.value);setIds([]);setPreview(null);setScope(null);remember(e.target.value);}}>
    <option value="">{en?'Select a reviewed policy':'选择已审核协议'}</option>{policies.map((p,i)=><option key={p.id} value={p.id}>{p.target_accession} · {p.status==='PROTOCOL_FROZEN'?(en?'Frozen':'已冻结'):(en?'Reviewed':'已审核')} · {p.policy.seeds?.join(' / ')??i+1}</option>)}</select></label>
   {!policies.length&&<p>{en?'No reviewed protocol is registered for this study.':'本研究尚未登记已审核的靶点协议。'}</p>}
   {indexFailed&&<p role="alert">{en?'Cannot verify earlier scopes on the connected service. Reload before registering an execution.':'无法读取此协议的既有执行范围，请重载后再登记。'} <button type="button" onClick={()=>refresh(v=>v+1)}>{en?'Reload':'重新读取'}</button></p>}
   {previous.length>0&&<label>{en?'Registered executions':'已有执行范围'}<select value={scope?.run_id??''} onChange={e=>{
    const run=e.target.value;setScope(null);setPreview(null);remember(policy,run);if(run)refresh(v=>v+1);
   }}><option value="">{en?'Select an execution':'选择已有执行'}</option>{previous.map(item=><option value={item.run_id} key={item.run_id}>{new Date(item.created_at).toLocaleString(en?'en':'zh-CN')} · {taskStages[item.scope_status]?.[en?1:0]??(en?'Review record':'查看记录')}</option>)}</select></label>}
   {selected?.status==='APPROVED'&&<>
    <label>{en?'Prediction mode':'预测模式'}<select value={mode} onChange={e=>setMode(e.target.value)}><option value="VALIDATION">{en?'Validation':'软件验证'} · 17</option><option value="RESEARCH">{en?'Research':'研究评价'} · 17 / 29 / 43</option></select></label>
    <button className="research-button" disabled={!selected.reviewed_policy_sha256} onClick={()=>void perform(async()=>{
     const r=await mutate<{policy_id:string;execution_authorized:boolean}>(base,{reviewed_target_policy_id:selected.id,reviewed_policy_sha256:selected.reviewed_policy_sha256,mode});
     if(r.execution_authorized!==false||!r.policy_id)throw Error();
     remember(r.policy_id);refresh(v=>v+1);
    })}>{en?'Freeze scientific protocol':'冻结科学协议'}</button></>}
   {selected?.status==='PROTOCOL_FROZEN'&&!scope&&<>
    {selected.policy.returned_target&&<p>{en?'Verified fishing target for the original query molecule':'原查询分子的已核验潜在靶点'} · {selected.target_accession}</p>}
    <label>{en?'Screening version':'筛选版本'}<select value={cohort} onChange={e=>{setCohort(e.target.value);setIds([]);resetScope();}}>
     <option value="">{en?'Select one input version':'选择本轮输入版本'}</option>{cohorts.map(v=><option key={v.id} value={v.id}>{v.vina_below!=null?'Vina < '+v.vina_below:v.kind==='DRUGCLIP'?'DrugCLIP':en?'Molecular input':'结构输入'} · {v.identity_count} {en?'identities':'个身份'} · {new Date(v.created_at).toLocaleString(en?'en':'zh-CN')}</option>)}</select></label>
    <fieldset><legend>{en?'Registered molecules':'已登记分子'}</legend>{!!candidates.length&&<button type="button" onClick={()=>{setIds(candidates.map(m=>m.id));resetScope();}}>{en?'Select all in this version':'选择本版本全部分子'}</button>}{candidates.length?candidates.map(m=><label key={m.id}><input type="checkbox" checked={ids.includes(m.id)} onChange={e=>{setIds(e.target.checked?[...ids,m.id]:ids.filter(id=>id!==m.id));resetScope();}}/>{m.external_id}</label>):<p>{en?'Register the input molecules first.':'请先登记输入分子。'}</p>}</fieldset>
    <label>{en?'Maximum seconds per job':'单任务上限（秒）'}<input type="number" min={1} value={per} onChange={e=>{setPer(e.target.value);resetScope();}}/></label>
    <button className="research-button" disabled={!ready} onClick={()=>void perform(async()=>{
     const r=await mutate<Preview>(base+'/'+encodeURIComponent(policy)+'/preview',{molecule_ids:ids,maximum_job_seconds:sec});
     if(r.policy_id!==policy||r.execution_authorized!==false||r.reservations_created!==0)throw Error();
     setPreview(r);setJobs(String(r.new_job_ceiling??r.remaining_jobs??r.maximum_records_before_verified_reuse));setTotal(String(r.new_seconds_ceiling??r.remaining_maximum_seconds??r.maximum_seconds_before_verified_reuse));
    })}>{en?'Preview scientific slots':'预览待评价项目'}</button>
    {preview&&<><p>{en?'Upper bounds before verified reuse':'严格复用核验前的上限'} · {preview.maximum_records_before_verified_reuse} {en?'jobs':'个任务'} · {preview.maximum_seconds_before_verified_reuse} s</p>
     {preview.remaining_jobs!==undefined&&<p>{en?'Maximum new work':'预计新增任务上限'} · {preview.new_job_ceiling??preview.remaining_jobs} {en?'jobs':'个任务'} · {preview.new_seconds_ceiling??preview.remaining_maximum_seconds} s</p>}
     {!!preview.existing_slots?.length&&<><p>{en?'Some selections belong to an existing run. Open that run or select the other molecules for this batch.':'部分选项已有对应运行。请继续原运行，或选择其余分子组成新批次。'}</p>
       <ul>{preview.existing_slots.map(row=><li key={row.original_run_id+row.slot_sha256}>
         {molecules.find(m=>m.id===row.molecule_id)?.external_id} · Seed {row.seed} · {row.status==='COMPLETED_REUSE_REVIEW_REQUIRED'?(en?'Computed; reuse needs review':'已计算，复用资格待核验'):row.status==='RECONCILIATION_REQUIRED'?(en?'Reconciliation required':'待对账'):(en?'In original batch':'已纳入原批次')}
         {' · '}<a href={taskUrl(study,row.original_run_id)}>{en?'View original run':'查看原运行'}</a></li>)}</ul>
       {ids.some(id=>!preview.existing_slots?.some(row=>row.molecule_id===id))&&<button type="button" className="research-button" onClick={()=>{setIds(ids.filter(id=>!preview.existing_slots?.some(row=>row.molecule_id===id)));resetScope();}}>{en?'Select remaining molecules':'选择其余分子'}</button>}
     </>}
     {!!preview.reused_first_seeds?.length&&<details><summary>{en?'Verified Seed 17 reuse':'已核验的 Seed 17 复用'}</summary><ul>{preview.reused_first_seeds.map(row=><li key={row.registered_molecule_id}>{row.registered_molecule_id}{row.original_run_id&&<> · <a href={'/runs/'+encodeURIComponent(row.original_run_id)+'/'}>{en?'Original run':'来源运行'}</a></>}</li>)}</ul></details>}
     <label>{en?'Maximum jobs':'任务数上限'}<input type="number" min={1} max={300} value={jobs} onChange={e=>setJobs(e.target.value)}/></label>
     <label>{en?'Maximum total seconds':'累计时长上限（秒）'}<input type="number" min={1} value={total} onChange={e=>setTotal(e.target.value)}/></label>
     <button className="research-button" disabled={indexFailed||Boolean(preview.existing_slots?.length)||!(Number.isInteger(maxJobs)&&maxJobs>=(preview.remaining_jobs??preview.maximum_records_before_verified_reuse)&&maxJobs<=300&&Number.isSafeInteger(maxTotal)&&maxTotal>=(preview.remaining_maximum_seconds??preview.maximum_seconds_before_verified_reuse))} onClick={()=>void perform(async()=>{
      const preflight=await api<{revision?:string|null}>('/researches/'+encodeURIComponent(study)+'/preflight');
      const r=await mutate<Scope>(base+'/'+encodeURIComponent(policy)+'/prepare',{molecule_ids:ids,maximum_job_seconds:sec,maximum_jobs:maxJobs,maximum_total_seconds:maxTotal,preflight_revision:preflight.revision??null});
      if(r.policy_id!==policy||!r.run_id||r.requires_exact_job_grants!==true)throw Error();
      setScope(r);remember(policy,r.run_id);
     })}>{en?'Register scope for approval':'登记待批准的范围'}</button></>}
   </>}
   {scope&&<><p><strong>{selected?.target_accession}</strong> · {researchMode?(en?'Research':'研究评价'):(en?'Validation':'软件验证')} · {scope.limits.gpu_jobs} {en?'jobs maximum':'个任务上限'} · {scope.limits.gpu_seconds} s</p>
    <p aria-live="polite">{en?'Completed seed evaluations':'已完成 Seed 评价'} <strong>{finished} / {seedTotal}</strong></p>
    {reused.length>0&&<ul>{reused.map(r=><li key={r.registered_molecule_id}>{r.registered_molecule_id} · Seed 17 · <a href={'/runs/'+encodeURIComponent(r.original_run_id)+'/'}>{en?'Original qualified prediction':'原始合格预测'}</a> · {scope.reuse_tasks?.find(t=>t.molecule_id===r.registered_molecule_id)?.status==='COMPLETED'?(en?'Reuse verified for this batch':'已通过本批复用核验'):(en?'Awaiting batch reuse check':'等待本批复用核验')}</li>)}</ul>}
    {stale&&<p role="alert">{en?'Live updates interrupted. Showing the last verified task states.':'实时更新中断，显示上次核验的任务状态。'}</p>}
    <div className="research-table-scroll"><table><caption>{en?'Prediction progress':'预测进度'}</caption>
     <thead><tr><th>{en?'Molecule':'分子'}</th><th>Seed</th><th>{en?'Execution':'执行阶段'}</th><th>{en?'Structure QC':'结构核验'}</th><th>PLIP</th></tr></thead>
     <tbody>{scope.tasks.map(t=><tr key={t.task_id}><th scope="row">{t.molecule_id??(en?'Registered molecule':'已登记分子')}</th><td>{t.seed}</td>
      <td>{taskStages[t.execution_stage??'']?.[en?1:0]??(en?'Stage unverified':'阶段待核验')}
       {t.hold_reason==='TERMINAL_GPU_LEASE_REQUIRES_RECONCILIATION'&&<p>{en?'A previous external job still holds the GPU reservation. The operator must reconcile its terminal lease before this seed can run.':'前序外部任务仍占用 GPU 预留，需先核对其终态租约才能启动此 Seed。'}</p>}
       {t.execution_stage==='COMPLETE'&&t.terminal_lease_status&&t.terminal_lease_status!=='COMPLETED'&&<p>{['QUEUED','RUNNING','WAITING_EXTERNAL'].includes(t.terminal_lease_status)?
        (en?'Checking release of the GPU reservation.':'正在核对 GPU 预留释放状态。'):(en?'Scientific analysis complete. The GPU reservation requires operator reconciliation.':'科研分析已完成，GPU 预留需人工对账。')}</p>}
       {t.local_package_artifact_id&&<small className="research-muted"> · {en?'Local input package registered':'本地输入包已登记'}</small>}
       {!researchMode&&String(t.seed)==='17'&&!t.local_package_artifact_id&&!t.external_state&&!t.remote_id&&t.execution_stage!=='COMPLETE'&&
        <LocalPilotPackage path={base+'/'+encodeURIComponent(policy)+'/executions/'+encodeURIComponent(scope.run_id)+'/tasks/'+encodeURIComponent(t.task_id)}/>}
      </td>
      {[t.qc_status,t.plip_status].map((status,i)=><td key={i}>{status?taskStages[status]?.[en?1:0]??(en?'Review record':'查看记录'):'—'}</td>)}</tr>)}</tbody></table></div>
    {researchMode&&seedTotal>0&&finished===seedTotal&&<ProspectiveSeedResults key={scope.run_id} base={execPath} scopeHash={scope.scope_sha256} en={en}/>}
    {(researchMode||scope.launch_policy==='EXPLICIT_USER_LAUNCH_V1')&&!localReview&&['PENDING','APPROVED'].includes(scope.scope_status)&&<ProspectiveBatchApproval key={scope.run_id} base={execPath} run={scope.run_id} study={study} policy={policy} scopeHash={scope.scope_sha256} en={en} onApproved={()=>refresh(n=>n+1)}/>}
    <details><summary>{en?'Expert · task and approval records':'专家 · 任务与批准记录'}</summary><code>{scope.scope_status} · {scope.scope_sha256}</code>
     <ul>{scope.tasks.map(t=><li key={t.task_id}>Seed {t.seed} · {t.status} · <code>{[t.task_id,t.local_package_artifact_id,t.exact_grant_status,t.external_state,t.remote_id,t.hold_reason].filter(Boolean).join(' · ')}</code>
       {!researchMode&&!scope.launch_policy&&!localReview&&scope.scope_status==='APPROVED'&&String(t.seed)==='17'&&!t.external_state&&!t.remote_id&&t.execution_stage!=='COMPLETE'&&
        <ProspectiveOperatorGrants base={base+'/'+encodeURIComponent(policy)+'/executions/'+encodeURIComponent(scope.run_id)}
         run={scope.run_id} task={t.task_id} localPackage={t.local_package_artifact_id} en={en}/>}
      </li>)}</ul></details>
    {scope.scope_status==='PENDING'&&localReview&&<p>{en?'The local review supports input preparation and scope preview. Execution approval and cloud submission are disabled here.':'本地审阅支持输入准备及范围预览。此实例已禁用执行批准与云端提交。'}</p>}
    {scope.scope_status==='PENDING'&&!researchMode&&!scope.launch_policy&&!localReview&&<button className="research-button" onClick={()=>void perform(async()=>{
     const r=await mutate<Scope>(base+'/'+encodeURIComponent(policy)+'/executions/'+encodeURIComponent(scope.run_id)+'/approve',{scope_sha256:scope.scope_sha256});
     if(r.scope_sha256!==scope.scope_sha256||r.policy_id!==policy||r.run_id!==scope.run_id)throw Error();
     setScope(r);
    })}>{en?'Confirm this research scope':'确认本研究执行范围'}</button>}</>}
  </fieldset>)}
  {open&&selected?.status==='PROTOCOL_FROZEN'&&selected.policy.seeds?.length===3&&scope&&<ProspectiveScreening key={scope.run_id} study={study} policy={policy} run={scope.run_id}/>}
  {error&&<p role="alert">{en?'The registered scientific inputs or scope could not be verified.':'无法核验当前登记输入或执行范围。'} <button onClick={()=>refresh(v=>v+1)}>{en?'Reload':'重新读取'}</button></p>}
 </details>;
}
