'use client';
import {useEffect,useRef,useState} from 'react';
import {get,post,explain} from './api-client';
import ContactAgent from './contact-agent';

type History={id:string;study:string;objective:string;status:string;updated_at:string};
type Index={enabled:boolean;provider_ready:boolean;runs:History[]};
type Decision={id:string;action:string;why:string;summary?:string;next_step?:string;basis?:string[]};
type Evidence={kind:string;label:string;href:string|null;sha256?:string};
type Observation={ref:string;action:string;decision_id:string;operation_ack?:boolean;job_id?:string;receipt_id?:string;
  raw?:{status:string;observed_at?:string;latest_event_at?:string;job_id?:string;registration_state?:string;facts:Record<string,number|boolean|string>;
    tasks:{type:string;status:string;count:number}[];pending:{code:string;count:number}[];evidence:Evidence[]}};
type Run=History&{version:string;reason?:string;checkpoint:number;conclusion?:Decision;decisions:Decision[];
  observations:Observation[];calls:{step_key:string;invocation_id:string;offered:string[];accounting:{state:string}}[]};
const status:Record<string,string>={READY:'已排队',RUNNING:'正在检查',WAITING_SESSION:'等待本机会话',RECONCILE:'等待调用对账',
  BLOCKED:'执行受限',COMPLETE:'已完成',AWAIT_HUMAN:'需要人工判断'};
const action:Record<string,string>={inspect_progress:'查看研究进度',track_job:'核对原任务',reconcile_job:'对账任务与产物',
  recover_registration:'恢复原任务的结果登记',readback:'重新读取原任务',report_progress:'报告结论和下一步',request_review:'请求人工判断'};
const taskLabels:Record<string,string>={scientific_analysis:'科研分析',research_workflow:'工作流任务',COMPLETED:'已登记完成',RESULT_COMPUTED_REGISTRATION_PENDING:'计算完成，终态登记待恢复',UNRESOLVED:'状态待对账',PENDING:'待核对',RUNNING:'执行中',BLOCKED:'受阻',NOT_STARTED:'尚未开始',FAILED:'失败'};
const example='检查当前研究做到哪一步了，有哪些任务卡住？能安全恢复的请处理，完成后告诉我依据和下一步。';
const flagLabels:Record<string,[string,string]>={
 goal_present:['研究已有登记目标','研究尚无登记目标'],result_present:['已找到保存的结果','本次未找到保存的结果'],
 registration_complete:['终态已登记','终态尚未登记'],interrupted_registration:['登记曾中断','当前没有登记中断'],
 recoverable:['当前可安全恢复','当前无可自动恢复项']};
const terms:Record<string,string>={RESULT_COMPUTED_REGISTRATION_PENDING:'计算已完成、终态待登记',INTERRUPTED_REGISTRATION:'结果登记中断',
 RECOVERED:'恢复已核实',COMPLETED:'已登记完成',NORMAL_PROGRESS:'登记状态正常',recover_registration:'恢复结果登记',readback:'重新读取原任务'};
function readableModel(text:string){
 return text.replace(/\s*[（(](?:goal_present|result_present|registration_complete|interrupted_registration|recoverable)=(?:true|false)[）)]/g,'')
 .replace(/\b(goal_present|result_present|registration_complete|interrupted_registration|recoverable)=(true|false)\b/g,(_,k,v)=>flagLabels[k][v==='true'?0:1])
 .replace(/\bregistered_completed_jobs=(\d+)\b/g,'已登记完成的科研任务为 $1 个')
 .replace(/\b(RESULT_COMPUTED_REGISTRATION_PENDING|INTERRUPTED_REGISTRATION|NORMAL_PROGRESS|RECOVERED|COMPLETED|recover_registration|readback)\b/g,m=>terms[m]);
}
function confirmedFiles(files:Evidence[]){
 const groups=new Map<string,Set<string>>();
 const labels:Record<string,string>={analysis:'分析结果',pair:'距离比较',report:'报告文件'};
 for(const f of files){if(!f.sha256)continue;
  const name=labels[f.kind]||'科研文件',found=groups.get(name)||new Set<string>();found.add(f.sha256);groups.set(name,found);}
 return [...groups].map(([k,v])=>k+' '+v.size+' 份').join('、');
}
function detailLink(id:string){const u=new URL(location.href);u.searchParams.set('projectRun',id);u.searchParams.delete('agentCase');u.searchParams.delete('agentRun');history.replaceState(history.state,'',u);}

function Progress({study,en}:{study:string;en:boolean}){
 const base='/researches/'+encodeURIComponent(study)+'/cpu/project-agent';
 const [index,setIndex]=useState<Index|null>(null),[run,setRun]=useState<Run|null>(null),[text,setText]=useState(''),
   [error,setError]=useState(''),[busy,setBusy]=useState(false);
 const selected=useRef(''),version=useRef(0),secret=useRef<HTMLInputElement>(null),locked=useRef(false);
 const tr=(cn:string,other:string)=>en?other:cn;
 async function select(id:string,rev:number){
   selected.current=id;detailLink(id);
   const value=await get<Run>(base+'/runs/'+id);
   if(rev===version.current&&selected.current===id&&value.study===study)setRun(value);
 }
 useEffect(()=>{const rev=++version.current;selected.current='';setIndex(null);setRun(null);setError('');
   void get<Index>(base).then(async i=>{if(version.current!==rev)return;setIndex(i);
     const wanted=new URL(location.href).searchParams.get('projectRun');
     const saved=wanted?i.runs.find(r=>r.id===wanted):i.runs[0];
     if(wanted&&!saved)throw Error('当前研究没有此运行');if(saved)await select(saved.id,rev);
   }).catch(e=>{if(rev===version.current)setError(explain(e,en));});
   return ()=>{version.current++;selected.current='';};
   // eslint-disable-next-line react-hooks/exhaustive-deps
 },[study]);
 useEffect(()=>{if(!run||!['READY','RUNNING'].includes(run.status))return;
   const rev=version.current,id=run.id,t=setInterval(()=>{void get<Run>(base+'/runs/'+id).then(s=>{
     if(rev===version.current&&selected.current===id)setRun(s);
   }).catch(e=>{if(rev===version.current)setError(explain(e,en));});},1300);return ()=>clearInterval(t);
 },[base,en,run?.id,run?.status]);
 async function handle(fn:()=>Promise<void>){if(locked.current)return;locked.current=true;setBusy(true);setError('');
   try{await fn();}catch(e){setError(explain(e,en));}finally{locked.current=false;setBusy(false);}}
 async function launch(){await handle(async()=>{const rev=version.current;
   const s=await post<Run>(base+'/runs',{objective:text.trim()},crypto.randomUUID());if(rev!==version.current)return;
   selected.current=s.id;detailLink(s.id);setRun(s);setIndex(await get<Index>(base));
 });}
 const last=run?.observations.filter(o=>o.raw).at(-1)?.raw;const conclusion=run?.conclusion;
 return <div className="research-agent">
 {error&&<p role="alert">{error}</p>}
 {run&&<section className="panel ra-reading" aria-label="研究检查结果">
   <h3>{tr('研究检查结果','Study review')}</h3><p><strong>{status[run.status]||run.status}</strong> · {run.objective}</p>
   {conclusion?<><p data-testid="project-conclusion">{en?(conclusion.summary||conclusion.why):readableModel(conclusion.summary||conclusion.why)}</p>
   {conclusion.next_step&&<p><strong>{tr('下一步','Next step')}</strong>　{en?conclusion.next_step:readableModel(conclusion.next_step)}</p>}</>:
   <p role="status">{run.reason||action[run.decisions.at(-1)?.action||'']||tr('等待读取研究记录','Waiting to read study records')}</p>}
   {last&&<p>{tr('已登记预测 Run','Registered prediction runs')} {last.facts.registered_prediction_runs??'—'} ·
   {tr(' 已登记构象',' Registered poses')} {last.facts.registered_poses??'—'} ·
   {tr(' 状态待对账的科研任务',' Scientific jobs requiring reconciliation')} {last.facts.unresolved_science_jobs??'—'}</p>}
   {last&&<div aria-label="本次核验范围">
     <p>{tr('已核对的原件','Verified source files')} · {confirmedFiles(last.evidence)||tr('本次未逐文件核验','No file hashes were verified in this observation')}{typeof last.facts.registered_report_snapshots==='number'&&<>。{tr('已登记报告快照','Registered report snapshots')} {last.facts.registered_report_snapshots} {tr('个','')}</>}。</p>
     {last.evidence.some(e=>e.kind==='report')&&!last.evidence.some(e=>e.kind==='report'&&e.sha256)&&
        <p>{tr('报告链接来自快照登记。本次未逐份复核报告导出文件。','The report link identifies the registered snapshot. Its individual exports were outside this check.')}</p>}
     <p>{tr('未开始的步骤及整体完成度需对照完整项目计划。本次只能确认已登记的目标、任务和结果。','A complete project plan is needed to identify unstarted steps and overall completion. This review covers registered goals, tasks and results.')}</p>
   </div>}
   {!!last?.evidence?.length&&<div className="actions">{last.evidence.filter(e=>e.href).map((e,i)=>
      <a key={i} className="ra-source" target="_blank" rel="noreferrer" href={e.href!}>{e.label}</a>)}</div>}
   <details><summary>{tr('查看决策、任务及依据','Decisions, jobs and evidence')} · {run.decisions.length}</summary>
   {conclusion&&<div><strong>{tr('模型原文','Original model submission')}</strong><p data-testid="project-model-original">{conclusion.summary||conclusion.why}</p><p>{conclusion.next_step}</p></div>}
   <ol>{run.decisions.map(d=>{const o=run.observations.find(v=>v.decision_id===d.id);
     return <li key={d.id}><strong>{action[d.action]||d.action}</strong>　{d.why}
       {o&&<p>{o.ref} · {o.operation_ack?tr('登记回执已保存','Registration receipt saved'):o.raw?.registration_state||o.raw?.status}
       {(o.job_id||o.raw?.job_id)&&<> · Job {o.job_id||o.raw?.job_id}</>}</p>}</li>;})}</ol>
   {last?.tasks?.map((item,i)=><p key={i}>{taskLabels[item.type]||item.type} · {taskLabels[item.status]||item.status} · {item.count}</p>)}
   {(last?.latest_event_at||last?.observed_at)&&<p>{tr('状态时间','Status time')}　{new Date(last.latest_event_at||last.observed_at!).toLocaleString()}</p>}
   <small>Run {run.id} · {tr('模型调用','Model calls')} {run.calls.length} · {tr('检查点','Checkpoint')} {run.checkpoint}</small>
   </details>
   {run.status==='WAITING_SESSION'&&<button disabled={busy||!index?.provider_ready} onClick={()=>void handle(async()=>{await post(base+'/runs/'+run.id+'/resume',{},crypto.randomUUID());await select(run.id,version.current);})}>续接原检查</button>}
 </section>}
 {index?.enabled&&<section className="panel"><label htmlFor="project-objective">{tr('研究问题','Research goal')}</label>
   <textarea id="project-objective" maxLength={300} value={text} placeholder={example} onChange={e=>setText(e.target.value)}/>
   {!index.provider_ready&&<div><label htmlFor="project-key">{tr('本次会话的 DeepSeek API Key','DeepSeek session key')}</label>
   <input id="project-key" type="password" autoComplete="off" ref={secret}/>
   <button disabled={busy} onClick={()=>void handle(async()=>{if(!secret.current)return;const value=secret.current.value;secret.current.value='';
     await post('/providers/deepseek/configure',{key:value},crypto.randomUUID());setIndex(await get<Index>(base));})}>{tr('配置本机会话','Configure session')}</button></div>}
   <button disabled={busy||!text.trim()||!index.provider_ready} onClick={()=>void launch()}>{tr('开始检查','Start review')}</button>
 </section>}
 {index&&!index.enabled&&!run&&<p>{tr('本研究当前没有进度检查授权。','This study has no active progress review authorization.')}</p>}
 {!!index?.runs.length&&<section className="panel"><label htmlFor="project-history">{tr('已保存的项目检查','Saved reviews')}</label>
   <select id="project-history" value={run?.id||''} onChange={e=>void select(e.target.value,version.current).catch(e=>setError(explain(e,en)))}>
   <option disabled value="">—</option>{index.runs.map(r=><option key={r.id} value={r.id}>{r.objective} · {status[r.status]||r.status}</option>)}</select></section>}
 </div>;
}
export default function ProjectAgent({study,en}:{study:string;en:boolean}){
 const [old,setOld]=useState(false),[ready,setReady]=useState(false);
 useEffect(()=>{setOld(new URL(location.href).searchParams.has('agentRun'));setReady(true);},[study]);
 if(!ready)return null;
 if(old)return <ContactAgent study={study} en={en}/>;
 return <><Progress study={study} en={en}/><details><summary>{en?'Saved contact reviews':'已保存的接触研判'}</summary><ContactHistory study={study} en={en}/></details></>;
}
function ContactHistory({study,en}:{study:string;en:boolean}){
 const [rows,setRows]=useState<History[]>([]);
 useEffect(()=>{let live=true;void get<{runs:History[]}>('/researches/'+encodeURIComponent(study)+'/cpu/contact-agent').then(r=>{if(live)setRows(r.runs);}).catch(()=>{});return ()=>{live=false;};},[study]);
 return rows.length?<ul>{rows.map(r=><li key={r.id}><a href={'/research-agent?study='+encodeURIComponent(study)+'&agentRun='+encodeURIComponent(r.id)}>{r.objective} · {status[r.status]||r.status} · {r.id.slice(0,8)}</a></li>)}</ul>:<p>{en?'No saved contact review':'暂无接触研判记录'}</p>;
}
