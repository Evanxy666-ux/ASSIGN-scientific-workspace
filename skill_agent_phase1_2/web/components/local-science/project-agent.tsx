'use client';
import {useEffect,useRef,useState} from 'react';
import {get,post,explain,ApiError} from './api-client';
import ContactAgent from './contact-agent';
import ResearchAgent from './research-agent';
import {useSearch,updateLocation} from './research-context';
import {scopedDate} from './navigation';
import {EvidenceLinks} from './evidence-links';

type Submission={question:string;phase:'sending'|'created'|'reused'|'denied'|'unknown';message:string;existing?:string;receiptId?:string;code?:string};
type History={id:string;study:string;objective:string;status:string;updated_at:string};
type Index={enabled:boolean;admission_status?:'AVAILABLE'|'OCCUPIED'|'UNAVAILABLE';admission_reason?:string;existing_run_id?:string;provider_ready:boolean;runs:History[]};
type Decision={id:string;action:string;why:string;summary?:string;next_step?:string;basis?:string[]};
type Evidence={kind:string;label:string;href:string|null;sha256?:string};
type Observation={ref:string;action:string;decision_id:string;operation_ack?:boolean;job_id?:string;receipt_id?:string;
  raw?:{status:string;observed_at?:string;latest_event_at?:string;job_id?:string;registration_state?:string;facts:Record<string,number|boolean|string>;
    tasks:{type:string;status:string;count:number}[];pending:{code:string;count:number}[];evidence:Evidence[]}};
type Run=History&{version:string;view?:string;reason?:string;checkpoint:number;conclusion?:Decision;decisions:Decision[];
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
const exampleRead='检查当前研究进度，说明已保存的结果、待处理的问题和下一步。';
const stages=[
 {label:['读取研究进度','Read study progress'],actions:['inspect_progress']},
 {label:['核对任务与产物','Check tasks and outputs'],actions:['track_job','reconcile_job']},
 {label:['恢复中断登记','Recover interrupted registration'],actions:['recover_registration']},
 {label:['重读核验','Read back the result'],actions:['readback']},
 {label:['汇总结论','Summarize findings'],actions:['report_progress','request_review']},
];
function Trace({run,en}:{run:Run;en:boolean}){
 const observed=new Set(run.observations.map(o=>o.decision_id)),latest=run.decisions.at(-1);
 const active=['READY','RUNNING'].includes(run.status);
 const words=en?['Verified','In progress','Not executed','Pending']:['已核验','进行中','本次未执行','待定'];
 return <div className="ra-trace"><ol aria-label={en?'Five review stages':'五步核验轨迹'}>
   {stages.map(stage=>{
     const calls=run.decisions.filter(d=>stage.actions.includes(d.action));
     const running=active&&latest&&stage.actions.includes(latest.action)&&!observed.has(latest.id);
     const verified=calls.some(d=>observed.has(d.id)||run.conclusion?.id===d.id);
     return <li key={stage.actions[0]} data-phase={running?'active':verified?'done':active?'pending':'omitted'} aria-current={running?'step':undefined}>
       <span>{stage.label[en?1:0]}</span><small>{running?words[1]:verified?words[0]:active?words[3]:words[2]}</small></li>;
   })}
 </ol><small>{en?'Checkpoint':'检查点'} {run.checkpoint} · {en?'Last checkpoint':'最近记录'}　{scopedDate(run.updated_at,en)}</small></div>;
}
function detailLink(id:string){updateLocation({mode:'progress',projectRun:id,agentRun:null,agentCase:null},true);}

function Progress({study,en,text,setText}:{study:string;en:boolean;text:string;setText:React.Dispatch<React.SetStateAction<string>>}){
 const base='/researches/'+encodeURIComponent(study)+'/cpu/project-agent';
 const query=new URLSearchParams(useSearch()),wanted=query.get('projectRun'),goal=query.get('goal');
 const [currentId,setCurrentId]=useState('');
 const [index,setIndex]=useState<Index|null>(null),[run,setRun]=useState<Run|null>(null),
   [error,setError]=useState(''),[busy,setBusy]=useState(false);
 const [submission,setSubmission]=useState<Submission|null>(null);
 const selected=useRef(''),version=useRef(0),secret=useRef<HTMLInputElement>(null),locked=useRef(false);
 const command=useRef<{question:string;key:string}|null>(null);
 const resultRef=useRef<HTMLElement>(null),feedbackRef=useRef<HTMLElement>(null),submitArea=useRef<HTMLDivElement>(null);
 const tr=(cn:string,other:string)=>en?other:cn;
 useEffect(()=>{
   if(!submission)return;
   const success=submission.phase==='created'||submission.phase==='reused';
   const anchor=success?resultRef.current:feedbackRef.current;
   if(anchor){anchor.focus({preventScroll:true});(success?anchor:submitArea.current)?.scrollIntoView({block:success?'start':'center',behavior:'instant'});}
 },[submission]);
 async function select(id:string,rev:number,focusResult=false){
   selected.current=id;detailLink(id);
   const value=await get<Run>(base+'/runs/'+id);
   if(rev===version.current&&selected.current===id){
     if(value.study!==study||value.id!==id)throw Error('PROJECT_RESPONSE_SCOPE_MISMATCH');
     setRun(old=>old?.id===id&&old.checkpoint>value.checkpoint?old:value);
     if(focusResult)requestAnimationFrame(()=>{
       if(rev===version.current&&selected.current===id){
         resultRef.current?.focus({preventScroll:true});resultRef.current?.scrollIntoView({block:'start'});
       }
     });
   }
 }
 useEffect(()=>{const rev=++version.current;setSubmission(null);setCurrentId('');command.current=null;selected.current='';setIndex(null);setRun(null);setError('');
   void get<Index>(base).then(async i=>{if(version.current!==rev)return;setIndex(i);
     const wanted=new URL(location.href).searchParams.get('projectRun');
     const saved=wanted?i.runs.find(r=>r.id===wanted):i.runs[0];
     if(wanted&&!saved)throw Error('当前研究没有此运行');if(saved)await select(saved.id,rev);
   }).catch(e=>{if(rev===version.current)setError(explain(e,en));});
   return ()=>{version.current++;selected.current='';};
   // eslint-disable-next-line react-hooks/exhaustive-deps
 },[study]);
 useEffect(()=>{
   if(!index||!wanted||selected.current===wanted)return;
   if(!index.runs.some(row=>row.id===wanted)){setError(tr('当前研究没有此运行。','This review does not belong to this study.'));return;}
   setCurrentId('');setSubmission(null);void select(wanted,version.current).catch(e=>setError(explain(e,en)));
 },[wanted,index?.runs]);
 useEffect(()=>{if(goal==='progress'||goal==='recovery')setText(old=>old||(goal==='recovery'?example:exampleRead));},[goal]);
 useEffect(()=>{if(!run||!['READY','RUNNING'].includes(run.status))return;
   const rev=version.current,id=run.id,abort=new AbortController();
   let timer:ReturnType<typeof setTimeout>;
   const current=()=>!abort.signal.aborted&&rev===version.current&&selected.current===id;
   async function poll(){
     try{const s=await get<Run>(base+'/runs/'+id,abort.signal);
       if(current()&&s.id===id&&s.study===study){
         setRun(old=>old?.id===id&&old.checkpoint>s.checkpoint?old:s);
         setIndex(i=>i&&({...i,runs:i.runs.map(saved=>saved.id===id?{...saved,status:s.status,updated_at:s.updated_at}:saved)}));
       }
     }catch(e){if(current())setError(explain(e,en));}
     if(current())timer=setTimeout(poll,1300);
   }
   timer=setTimeout(poll,1300);return ()=>{clearTimeout(timer);abort.abort();};
 },[base,en,run?.id,run?.status]);
 async function handle(fn:()=>Promise<void>){if(locked.current)return;locked.current=true;setBusy(true);setError('');
   try{await fn();}catch(e){setError(explain(e,en));}finally{locked.current=false;setBusy(false);}}
 async function launch(){await handle(async()=>{
   const rev=version.current,question=text.trim();
   if(command.current?.question!==question)command.current={question,key:crypto.randomUUID()};
   setCurrentId('');setSubmission({phase:'sending',question,message:tr('正在提交，等待服务器确认。','Submitting. Waiting for the server to acknowledge.')});
   try{
     const s=await post<Run&{submission_kind?:'created'|'reused';submission?:{id:string}}>(base+'/runs',{objective:question},command.current.key);
     if(rev!==version.current)return;
     if(s.study!==study||!s.id||s.objective.trim()!==question)throw Error('PROJECT_RESPONSE_SCOPE_MISMATCH');
     selected.current=s.id;detailLink(s.id);setRun(s);
     setIndex(i=>i&&({...i,admission_status:'OCCUPIED',existing_run_id:s.id,runs:[s,...i.runs.filter(old=>old.id!==s.id)]}));
     const reused=s.submission_kind==='reused'||(s.submission_kind===undefined&&index?.runs.some(old=>old.id===s.id));
     setCurrentId(reused?'':s.id);
     setSubmission({phase:reused?'reused':'created',question,receiptId:s.submission?.id,message:reused
       ?tr('已打开原检查，结果时间','Opened the saved review. Last updated')+' '+new Date(s.updated_at).toLocaleString()
       :tr('已受理，可查看本次问题的进度。','Accepted. Progress appears below.')});
   }catch(e){
     if(rev!==version.current)return;
     const confirmed=e instanceof ApiError&&e.status>=400&&e.status<500;
     const code=e instanceof ApiError&&/^[A-Z][A-Z0-9_]{2,79}$/.test(e.code)?e.code:'';
     const existing=e instanceof ApiError&&e.existingRun&&/^[0-9a-f-]{36}$/i.test(e.existingRun)?e.existingRun:undefined;
     let message:string;
     if(code==='PROJECT_AUTHORIZED_RUN_ALREADY_EXISTS'){
       message=tr('本次授权的检查名额已用于另一个问题。这个新问题未创建检查。历史结果对应原问题。','The authorized review was used for another question. This question was not started. The saved result belongs to the original question.');
     }else if(code==='PROJECT_OBJECTIVE_OUTSIDE_APPROVED_CAPABILITIES'){
       message=tr('本入口支持核对研究进度、任务、结果及可授权恢复的登记。这个问题超出当前范围，未创建检查。','This entry supports research progress, tasks, saved results and authorized registration recovery. This question is outside that scope.');
     }else if(code==='BYOK_KEY_REQUIRED'){
       message=tr('模型会话尚未配置，未创建检查。请先配置本机会话。','The model session is not configured. Configure the session to start.');
     }else if(code==='PROJECT_PRIVATE_VALUE_NOT_ACCEPTED'){
       message=tr('问题中含疑似凭据。请移除后再提交。','Remove credentials from the question before submitting.');
     }else if(confirmed){
       message=tr('服务器未受理本次检查。','The server declined this review.')+' '+explain(e,en);
     }else{
       message=tr('尚未确认是否已受理，请先核对已保存的检查记录。','Submission is unconfirmed. Check saved reviews before retrying.');
     }
     setSubmission({phase:confirmed?'denied':'unknown',question,message,code,existing,
       receiptId:e instanceof ApiError?e.submissionId:undefined});
   }
 });}
 const reasonText=(code:string|undefined)=>{
   if(code==='AB_APPROVAL_EXPIRED_OR_PRICE_STALE')return tr('检查授权或价格核验已过期。','The review authorization or verified price is out of date.');
   if(code==='AB_CASE_NOT_AUTHORIZED'||code==='PROJECT_STUDY_NOT_AUTHORIZED')return tr('当前研究未取得新检查授权。','This study has no new review authorization.');
   if(code?.startsWith('PROJECT_HISTORY_')||code==='PROJECT_ARCHIVED_RUN_BINDING_MISMATCH')return tr('已保存检查与本次授权对应关系尚未核实。','The saved review could not be matched to this authorization.');
   return tr('当前检查授权暂不可用。','Review authorization is currently unavailable.');
 };
 const inFlight=!!run&&['READY','RUNNING'].includes(run.status);
 const last=run?.observations.filter(o=>o.raw).at(-1)?.raw;const conclusion=run?.conclusion;
 return <div className="research-agent">
 {error&&<p role="alert">{error}</p>}
 {index?.enabled&&<section className="panel ra-start" aria-labelledby="project-start">
   <h2 id="project-start">{tr('发起进度检查','Start a progress review')}</h2>
   <p>{tr('核对当前研究已登记的目标、任务和结果。已有产物可溯源且已获准时，可以恢复中断的结果登记。','Review registered goals, tasks and results. Interrupted registration can be recovered when existing outputs are traceable and authorized.')}</p>
   <div className="ra-permission"><span>{index.provider_ready?tr('模型会话已就绪','Model session ready'):tr('模型会话未配置','Model session unavailable')}</span>
   <span>{index.admission_status==='OCCUPIED'?tr('检查名额已使用','Review allowance used'):index.admission_status==='AVAILABLE'?tr('本研究可提交一次检查','One review is available'):tr('检查权限待核实','Review permission unverified')}</span></div>
   {index.admission_status==='OCCUPIED'&&<p>{tr('当前检查名额已使用。可输入原问题打开已保存结果；其他问题需要新检查授权。查看原记录无需配置模型。','The review allowance has been used. Enter the original question to open its saved result. A different question requires a new authorization. No model session is needed to view it.')}</p>}
   <label htmlFor="project-objective">{tr('研究问题','Research goal')}</label>
   <textarea id="project-objective" maxLength={300} value={text} placeholder={example} onChange={e=>setText(e.target.value)}/>
   {!index.provider_ready&&!index.existing_run_id&&<div><label htmlFor="project-key">{tr('本次会话的 DeepSeek API Key','DeepSeek session key')}</label>
   <input id="project-key" type="password" autoComplete="off" ref={secret}/>
   <button disabled={busy} onClick={()=>void handle(async()=>{if(!secret.current)return;const value=secret.current.value;secret.current.value='';
     await post('/providers/deepseek/configure',{key:value},crypto.randomUUID());setIndex(await get<Index>(base));})}>{tr('配置本机会话','Configure session')}</button></div>}
   <div ref={submitArea}><button className="primary" aria-describedby="project-start-reason" disabled={busy||inFlight||text.trim().length<2||(!index.provider_ready&&!index.existing_run_id)} onClick={()=>void launch()}>{submission?.phase==='sending'?tr('正在提交…','Submitting…'):inFlight?tr('正在检查…','Reviewing…'):tr('开始检查','Start review')}</button>
 <small id="project-start-reason" className="ra-start-reason">{inFlight?tr('可在下方查看进度。','Progress is shown below.'):busy?tr('等待本次提交回执。','Waiting for acknowledgment.'):text.trim().length<2?tr('至少输入两个字即可检查问题。','Enter at least two characters.'):!index.provider_ready&&!index.existing_run_id?tr('发起新检查需要配置本机会话。查看已有记录无需凭据。','Starting a new review requires a configured session. Saved reviews require no credential.'):''}</small>
 {submission&&<section className="ra-feedback" data-state={submission.phase} ref={feedbackRef} tabIndex={-1} role={submission.phase==='denied'||submission.phase==='unknown'?'alert':'status'} aria-live="polite" aria-label={tr('本次提交','Current submission')}>
   <p><strong>{tr('本次问题','Submitted question')}</strong>　{submission.question}</p><p>{submission.message}</p>
   {(submission.receiptId||submission.code)&&<details><summary>{tr('提交回执','Submission receipt')}</summary>
   {submission.receiptId&&<p>{submission.receiptId}</p>}{submission.code&&<p>{submission.code}</p>}</details>}
   {submission.existing&&<button disabled={busy} onClick={()=>void handle(async()=>{setCurrentId('');await select(submission.existing!,version.current,true);})}>{tr('定位原题结果','Open original review')}</button>}
   {submission.phase==='unknown'&&<button disabled={busy} onClick={()=>void handle(async()=>{const rev=version.current;const i=await get<Index>(base);if(rev!==version.current)return;setIndex(i);
     const matches=i.runs.filter(r=>r.study===study&&r.objective.trim()===submission.question);
     if(matches.length===1){setCurrentId('');await select(matches[0].id,rev);setSubmission({...submission,phase:'reused',message:tr('已找到同一问题的保存记录。','Found a saved record for this question.')});}
     else setSubmission({...submission,message:matches.length?tr('找到多个同题记录，请从历史列表按时间选择。','Multiple matching reviews were found. Choose by date below.'):tr('已保存记录中暂未找到本次问题。','The saved reviews do not currently include this question.')});
   })}>{tr('核对检查记录','Check saved reviews')}</button>}
 </section>}</div>
 </section>}
 {index&&!index.enabled&&<p role="status">{tr('本研究当前无法提交新检查，已保存的记录可从历史列表查看。','This study cannot start a new review. Saved records are available from its history.')}{index.admission_reason&&<> {reasonText(index.admission_reason)}</>}</p>}
 {run&&submission?.phase!=='sending'&&<section ref={resultRef} tabIndex={-1} className="panel ra-reading" aria-label="研究检查结果">
   <h2>{run.id===currentId?(run.status==='COMPLETE'?tr('本次检查已完成','Current review completed'):
     inFlight?tr('正在检查','Review in progress'):tr('本次检查需要处理','Review requires attention'))
     :tr('已保存的检查结果','Saved review result')}</h2>
   <p className={'ra-badge '+(run.id===currentId?'ra-current':'ra-archive')}>{run.id===currentId?tr('本次提交','Current submission'):tr('存档记录','Archived review')} · {run.status==='COMPLETE'?tr('完成于','Completed'):tr('更新于','Updated')} {scopedDate(run.updated_at,en)}</p>
   <p><strong>{tr('研究问题','Research question')}</strong>　{run.objective}</p>
   {submission?.phase==='reused'&&run.objective.trim()===submission.question&&<p>{tr('已打开原检查，结果时间','Opened saved review. Last updated')}　{scopedDate(run.updated_at,en)}</p>}
   <Trace run={run} en={en}/>
   {conclusion?<><p data-testid="project-conclusion">{en?(conclusion.summary||conclusion.why):readableModel(conclusion.summary||conclusion.why)}</p>
   {conclusion.next_step&&<p><strong>{tr('下一步','Next step')}</strong>　{en?conclusion.next_step:readableModel(conclusion.next_step)}</p>}</>:
   <p role="status">{status[run.status]||tr('状态待核实','Unverified state')} · {action[run.decisions.at(-1)?.action||'']||tr('等待读取研究记录','Waiting to read study records')}</p>}
   {last&&<p>{tr('已登记预测 Run','Registered prediction runs')} {last.facts.registered_prediction_runs??'—'} ·
   {tr(' 已登记构象',' Registered poses')} {last.facts.registered_poses??'—'} ·
   {tr(' 状态待对账的科研任务',' Scientific jobs requiring reconciliation')} {last.facts.unresolved_science_jobs??'—'}</p>}
   {last&&<div aria-label="本次核验范围">
     <p>{tr('已核对的原件','Verified source files')} · {confirmedFiles(last.evidence)||tr('本次未逐文件核验','No file hashes were verified in this observation')}{typeof last.facts.registered_report_snapshots==='number'&&<>。{tr('已登记报告快照','Registered report snapshots')} {last.facts.registered_report_snapshots} {tr('个','')}</>}。</p>
     {last.evidence.some(e=>e.kind==='report')&&!last.evidence.some(e=>e.kind==='report'&&e.sha256)&&
        <p>{tr('报告链接来自快照登记。本次未逐份复核报告导出文件。','The report link identifies the registered snapshot. Its individual exports were outside this check.')}</p>}
     <p className="ra-limit">{tr('未开始的步骤及整体完成度需对照完整项目计划。本次只能确认已登记的目标、任务和结果。','A complete project plan is needed to identify unstarted steps and overall completion. This review covers registered goals, tasks and results.')}</p>
   </div>}
   {!!last?.evidence?.length&&<div className="actions">{last.evidence.filter(e=>e.href).map((e,i)=>
      <EvidenceLinks key={i} studyId={study} runId={run.id} agentKind="project" datasetVersion={run.version} view={run.view} source={{...e,href:e.href!}} en={en}/>)}</div>}
   <details><summary>{tr('查看决策、任务及依据','Decisions, jobs and evidence')} · {run.decisions.length}</summary>
   {conclusion&&<div><strong>{tr('模型原文','Original model submission')}</strong><p data-testid="project-model-original">{conclusion.summary||conclusion.why}</p><p>{conclusion.next_step}</p></div>}
   <ol>{run.decisions.map(d=>{const o=run.observations.find(v=>v.decision_id===d.id);
     return <li key={d.id}><strong>{action[d.action]||d.action}</strong>　{d.why}
       {o&&<p>{o.ref} · {o.operation_ack?tr('登记回执已保存','Registration receipt saved'):o.raw?.registration_state||o.raw?.status}
       {(o.job_id||o.raw?.job_id)&&<> · Job {o.job_id||o.raw?.job_id}</>}</p>}</li>;})}</ol>
   {last?.tasks?.map((item,i)=><p key={i}>{taskLabels[item.type]||item.type} · {taskLabels[item.status]||item.status} · {item.count}</p>)}
   {(last?.latest_event_at||last?.observed_at)&&<p>{tr('状态时间','Status time')}　{new Date(last.latest_event_at||last.observed_at!).toLocaleString()}</p>}
   {run.reason&&<p>{tr('状态原因','Status reason')} · {run.reason}</p>}
   {last?.evidence.filter(e=>e.sha256).map(e=><p key={e.href||e.sha256}>{e.label} · SHA-256 {e.sha256}</p>)}
   <small>Run {run.id} · {tr('模型调用','Model calls')} {run.calls.length} · {tr('检查点','Checkpoint')} {run.checkpoint}</small>
   </details>
   {run.status==='WAITING_SESSION'&&<button disabled={busy||!index?.provider_ready} onClick={()=>void handle(async()=>{await post(base+'/runs/'+run.id+'/resume',{},crypto.randomUUID());await select(run.id,version.current);})}>续接原检查</button>}
 </section>}
 {!!index?.runs.length&&<section className="panel"><label htmlFor="project-history">{tr('已保存的项目检查','Saved reviews')}</label>
   <select id="project-history" disabled={busy} value={run?.id||''} onChange={e=>{setSubmission(null);setCurrentId('');void select(e.target.value,version.current,true).catch(e=>setError(explain(e,en)));}}>
   <option disabled value="">—</option>{index.runs.map(r=><option key={r.id} value={r.id}>{r.objective} · {status[r.status]||r.status} · {scopedDate(r.updated_at,en)}</option>)}</select></section>}
 </div>;
}
const modes=[
 {id:'progress',zh:'进度与恢复检查',en:'Progress and recovery'},
 {id:'evidence',zh:'证据综合研判',en:'Evidence review'},
 {id:'contact',zh:'受控接触分析',en:'Scoped contact analysis'}
] as const;
type Mode=typeof modes[number]['id'];
type ContactRecord=History&{case_id:string};
export default function ProjectAgent({study,en,reviewOnly=false}:{study:string;en:boolean;reviewOnly?:boolean}){
 const query=new URLSearchParams(useSearch()),requested=query.get('mode');
 const explicit=modes.find(item=>item.id===requested)?.id;
 const legacyId=!explicit&&!query.has('agentCase')?query.get('agentRun'):null;
 const [resolved,setResolved]=useState<{id:string;mode:Mode|null}|null>(null);
 const [progressDraft,setProgressDraft]=useState('');
 const tabs=useRef<Array<HTMLButtonElement|null>>([]);
 const [contactRows,setContactRows]=useState<ContactRecord[]>([]);
 useEffect(()=>{let live=true;const abort=new AbortController();
   setContactRows([]);
   void get<{runs:ContactRecord[]}>('/researches/'+encodeURIComponent(study)+'/cpu/contact-agent',abort.signal)
     .then(i=>{if(live)setContactRows(i.runs.filter(r=>r.study===study));}).catch(()=>{});
   return ()=>{live=false;abort.abort();};},[study]);
 useEffect(()=>{
   if(!legacyId)return;
   let live=true;
   const abort=new AbortController(),prefix='/researches/'+encodeURIComponent(study)+'/cpu/';
   async function resolve(){
     const [contacts,evidence]=await Promise.allSettled([
       get<{runs:ContactRecord[]}>(prefix+'contact-agent',abort.signal),
       get<{research_id:string;runs:{id:string}[]}>(prefix+'research-agent/reviewed',abort.signal)
     ]);
     if(!live)return;
     const inContacts=contacts.status==='fulfilled'&&contacts.value.runs.some(r=>r.id===legacyId&&r.study===study);
     const inEvidence=evidence.status==='fulfilled'&&evidence.value.research_id===study&&evidence.value.runs.some(r=>r.id===legacyId);
     setResolved({id:legacyId!,mode:inContacts!==inEvidence?(inContacts?'contact':'evidence'):null});
   }
   void resolve();return ()=>{live=false;abort.abort();};
 },[study,legacyId]);
 const mode:Mode=explicit||(query.has('agentCase')?'contact':legacyId&&resolved?.id===legacyId&&resolved.mode?resolved.mode:'progress');
 const pendingLegacy=!!legacyId&&resolved?.id!==legacyId;
 const unknownLegacy=!!legacyId&&!pendingLegacy&&!resolved?.mode;
 function change(next:Mode){
   if(next!==mode||pendingLegacy||unknownLegacy)updateLocation({mode:next,goal:null,projectRun:null,agentRun:null,agentCase:null});
 }
 function keyboard(e:React.KeyboardEvent<HTMLButtonElement>,pos:number){
   const next=e.key==='ArrowRight'?(pos+1)%modes.length:e.key==='ArrowLeft'?(pos+modes.length-1)%modes.length:
     e.key==='Home'?0:e.key==='End'?modes.length-1:-1;
   if(next>=0){e.preventDefault();change(modes[next].id);tabs.current[next]?.focus();}
 }
 return <div className="research-agent ra-modes">
   <div className="ra-mode-tabs" role="tablist" aria-label={en?'Study assistant mode':'研究助手模式'}>
     {modes.map((item,i)=><button id={'mode-'+item.id} key={item.id} role="tab" aria-selected={item.id===mode}
       aria-controls={'pane-'+item.id} tabIndex={item.id===mode?0:-1} ref={el=>{tabs.current[i]=el;}}
       onKeyDown={event=>keyboard(event,i)} onClick={()=>change(item.id)}>{en?item.en:item.zh}{item.id==='contact'&&contactRows.length>0?' ('+contactRows.length+')':''}</button>)}
   </div>
   <section role="tabpanel" id={'pane-'+mode} aria-labelledby={'mode-'+mode}>
     {reviewOnly&&mode!=='contact'&&<p className="ra-origin-link">{en?'This candidate displays saved records. ':'本候选可查看已保存记录。'}
       <a target="_blank" rel="noopener noreferrer" href={`http://127.0.0.1:${mode==='evidence'?39770:43770}/research-agent?study=${encodeURIComponent(study)}`}>
         {mode==='evidence'?(en?'Open the evidence review form':'打开科研研判原入口'):(en?'Open the project review form':'打开项目检查原入口')} ↗</a>
       {en?' · New requests require authorization there.':' · 新问题按原入口的授权提交。'}</p>}
     {pendingLegacy?<p role="status">{en?'Locating the saved review in this study…':'正在定位本研究已保存的研判…'}</p>:
      unknownLegacy?<p role="alert">{en?'This review could not be uniquely located in this study. Select a mode to view its records.':'无法在本研究中唯一定位这条研判。可选择上方模式查看已有记录。'}</p>:
      mode==='progress'?<Progress study={study} en={en} text={progressDraft} setText={setProgressDraft}/>:mode==='evidence'?<ResearchAgent study={study} en={en} archiveOnly/>:<ContactAgent study={study} en={en} archiveOnly/>}
   </section>
   {mode==='progress'&&contactRows.length>0&&<details className="ra-cross-history"><summary>{en?'Saved contact reviews':'已保存的接触研判'} · {contactRows.length}</summary>
     <ul>{contactRows.map(r=>{
       const next=new URLSearchParams(query);next.set('study',study);next.set('mode','contact');next.set('agentRun',r.id);next.set('agentCase',r.case_id);next.delete('projectRun');next.delete('goal');
       return <li key={r.id}><a href={'/research-agent?'+next.toString()} onClick={event=>{
         if(event.button!==0||event.ctrlKey||event.metaKey||event.shiftKey||event.altKey)return;
         event.preventDefault();updateLocation({mode:'contact',agentRun:r.id,agentCase:r.case_id,projectRun:null,goal:null});
       }}>{r.objective} · {scopedDate(r.updated_at,en)}</a></li>;
     })}</ul>
   </details>}
 </div>;
}
