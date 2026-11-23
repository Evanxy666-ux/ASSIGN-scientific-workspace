'use client';
import {useCallback,useEffect,useRef,useState} from 'react';
import {api,ApiError,mutate,type Research} from '@/lib/platform-api';
import {importUrl,rememberStudy,studyName,taskUrl} from '@/lib/task-navigation';
import {TaskIncident} from './task-incident';
import {nextStudyAction,taskLabel,type Activity,type TaskNode,type TaskPage,type TaskRun,type Workflow} from '@/lib/task-status';
import {useWorkspaceLanguage} from './workspace-language';
import {NewResearchWizard} from './study-registration';
import {ScientificPreflight} from './scientific-preflight';

const summaryPath='/researches?view=summary&include_archived=true';
type GpuBudget={status:'RECONCILIATION_REQUIRED'}|{
  status:'OBSERVED';unique_intents:number;frozen_job_slots:number;reserved_seconds:number;
  observed_elapsed_seconds:number;terminal_without_meter:number;unconfirmed_intents:number;
  unconsumed_slots:number;unconsumed_maximum_seconds:number;unexpired:boolean;expires_at:string;
};
type Detail={run:TaskRun;items:TaskNode[];gpu_budget?:GpuBudget|null};
function date(value:string|undefined,english:boolean) {
  if(!value)return '—';
  const when=new Date(value);
  return Number.isFinite(when.getTime())?when.toLocaleString(english?'en-GB':'zh-CN',{hour12:false}):'—';
}
function scopeFromUrl() {
  const p=new URLSearchParams(location.search);
  const old=location.pathname.match(/^\/runs\/([a-f\d-]{36})\/?$/i);
  return {research:p.get('research')||'',run:p.get('run')||old?.[1]||''};
}

export function TaskCenter({legacy=false}:{legacy?:boolean}) {
  const en=useWorkspaceLanguage().language==='en';
  const l=(zh:string,english:string)=>en?english:zh;
  const [scope,setScope]=useState<{research:string;run:string}|null>(null);
  const [verified,setVerified]=useState('');
  const [studyFilter,setStudyFilter]=useState(''),[studyState,setStudyState]=useState(''),[studyPage,setStudyPage]=useState(0);
  const [studies,setStudies]=useState<Research[]>([]);
  const [scopeIssue,setScopeIssue]=useState(''),[loadError,setLoadError]=useState(false),[generation,reload]=useState(0);
  const [filter,setFilter]=useState(''),[offset,setOffset]=useState(0),[includeArchive,setIncludeArchive]=useState(false);
  const [result,setResult]=useState<{key:string;page:TaskPage;flow:Workflow|null;activity:Activity[];before:string|null}|null>(null);
  const [detail,setDetail]=useState<(Detail&{owner:string})|null>(null);
  const [more,setMore]=useState(false),[operation,setOperation]=useState(''),[reason,setReason]=useState(''),[error,setError]=useState('');
  const [busy,setBusy]=useState(false);const writing=useRef(false);
  const [pendingAction,setPendingAction]=useState('');
  const [controlReceipt,setControlReceipt]=useState('');
  const [checking,setChecking]=useState(false);
  const research=scope?.research||'',run=scope?.run||'';
  const scopeKey=JSON.stringify([research,run]);
  const queryKey=JSON.stringify([research,filter,offset]);
  const latest=useRef(queryKey);latest.current=queryKey;
  const base=research?'/researches/'+encodeURIComponent(research):'';
  const current=studies.find(r=>r.id===research);
  const page=result?.key===queryKey?result:null;
  const selectedDetail=detail?.owner===research&&detail.run.id===run?detail:null;

  const navigate=useCallback((id:string,runId='',replace=false)=>{
    const url=taskUrl(id,runId);
    history[replace?'replaceState':'pushState'](history.state,'',url);
    if(id)rememberStudy(id);
    window.dispatchEvent(new Event('research-state'));window.dispatchEvent(new Event('task-scope'));
  },[]);
  useEffect(()=>{
    const restore=()=>{setScope(scopeFromUrl());setScopeIssue('');setVerified('');setMore(false);setOffset(0);setFilter('');setDetail(null);setResult(null);setOperation('');setReason('');setError('');};
    restore();window.addEventListener('popstate',restore);window.addEventListener('task-scope',restore);
    return ()=>{window.removeEventListener('popstate',restore);window.removeEventListener('task-scope',restore);};
  },[]);
  useEffect(()=>{
    if(!scope)return;
    const c=new AbortController();setScopeIssue('');
    (async()=>{
      let id=scope.research;
      if(scope.run){
        const owner=await api<{id:string;research_id:string}>('/runs/'+encodeURIComponent(scope.run),{signal:c.signal});
        if(owner.id!==scope.run||(id&&id!==owner.research_id)){setScopeIssue('mismatch');return;}
        id=owner.research_id;
      }
      if(legacy||scope.run&&!scope.research){
        const canonical=taskUrl(id,scope.run);
        if(location.pathname+location.search!==canonical){location.replace(canonical);return;}
      }
      const records=await api<{items:Research[]}>(summaryPath,{signal:c.signal});
      if(c.signal.aborted)return;
      setStudies(records.items);
      if(id&&!records.items.some(s=>s.id===id)){setScopeIssue('missing');return;}
      if(id)rememberStudy(id);setVerified(JSON.stringify([id,scope.run]));
    })().catch(()=>{if(!c.signal.aborted)setScopeIssue('missing');});
    return ()=>c.abort();
  },[scope,legacy,generation]);
  useEffect(()=>{
    if(verified!==scopeKey||!scope||legacy||scopeIssue||run&&!research)return;
    const c=new AbortController();let inflight=false;
    const read=async()=>{
      if(inflight)return;inflight=true;
      try{
        const params=new URLSearchParams({limit:'20',offset:String(offset)});if(filter)params.set('state',filter);
        const [page,flow,activity,detail,summary]=await Promise.all([
          api<TaskPage>(base+'/tasks?'+params,{signal:c.signal}),
          research?api<Workflow>(base+'/workflow',{signal:c.signal}):null,
          research?api<{items:Activity[];next_before:string|null}>(base+'/activity?limit=12',{signal:c.signal}):null,
          research&&run?api<Detail&{research_id:string}>(base+'/tasks/'+encodeURIComponent(run),{signal:c.signal}):null,
          api<{items:Research[]}>(summaryPath,{signal:c.signal}),
        ]);
        if(c.signal.aborted)return;
        if(research&&(page.research_id!==research||flow?.research_id!==research)||detail&&(detail.research_id!==research||detail.run.id!==run))throw new Error('SCOPE');
        if(research&&!summary.items.some(s=>s.id===research)){setScopeIssue('missing');return;}
        setStudies(summary.items);setLoadError(false);setResult({key:queryKey,page,flow,activity:activity?.items||[],before:activity?.next_before||null});
        setDetail(detail?{owner:detail.research_id,run:detail.run,items:detail.items,gpu_budget:detail.gpu_budget}:null);
      }catch{if(!c.signal.aborted)setLoadError(true);}
      finally{inflight=false;}
    };
    if(!more)read();
    const timer=setInterval(()=>{if(!document.hidden && !more)read();},10000);
    return ()=>{c.abort();clearInterval(timer);};
  },[verified,scopeKey,scope,research,run,legacy,scopeIssue,base,filter,offset,generation,more,queryKey]);
  async function earlier(){
    if(!page?.before||busy)return;
    const owner=queryKey;setBusy(true);
    try{
      const rows=await api<{items:Activity[];next_before:string|null}>(base+'/activity?'+new URLSearchParams({limit:'12',before:page.before}));
      if(latest.current===owner){setMore(true);setResult(old=>old?.key===owner?{...old,activity:[...old.activity,...rows.items.filter(r=>!old.activity.some(s=>s.id===r.id))],before:rows.next_before}:old);}
    }catch{setError(l('活动记录读取失败。','Could not load study activity.'));}
    finally{setBusy(false);}
  }
  const controlStorage='assign.task-control.'+research+'.'+run;
  const checkControl=useCallback(async(signal?:AbortSignal)=>{
    setControlReceipt('');setPendingAction('');
    if(!research||!run)return;
    const text=sessionStorage.getItem(controlStorage);if(!text)return;
    try{
      const pending=JSON.parse(text);
      if(!['pause','resume','cancel'].includes(pending.action)||typeof pending.key!=='string')return;
      setPendingAction(pending.action);
      const receipt=await api<{research_id:string;run_id:string;action:string}>(base+'/tasks/'+encodeURIComponent(run)+'/'+pending.action+'/receipt?key='+encodeURIComponent(pending.key),{signal});
      if(!signal?.aborted&&receipt.research_id===research&&receipt.run_id===run&&receipt.action===pending.action){
        sessionStorage.removeItem(controlStorage);setPendingAction('');setControlReceipt(pending.action);
      }
    }catch(e){if(!signal?.aborted&&!(e instanceof ApiError&&e.status===404))setError(l('无法核实操作回执。','The action receipt could not be verified.'));}
  // The receipt belongs to the immutable study and run, independently of locale.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  },[research,run,controlStorage,base]);
  useEffect(()=>{const controller=new AbortController();checkControl(controller.signal);return()=>controller.abort();},[checkControl]);
  async function control(){
    if(writing.current||!selectedDetail||!selectedDetail.run.allowed_actions?.includes(operation)||!reason.trim())return;
    writing.current=true;setBusy(true);setError('');
    const original=scope;
    const path=base+'/tasks/'+encodeURIComponent(run)+'/'+operation,body={reason:reason.trim(),expected_status:selectedDetail.run.status};
    try{
      const hash=new Uint8Array(await crypto.subtle.digest('SHA-256',new TextEncoder().encode(JSON.stringify([path,body]))));
      const digest=Array.from(hash,b=>b.toString(16).padStart(2,'0')).join('');
      const raw=sessionStorage.getItem(controlStorage);
      let pending=raw?JSON.parse(raw):null;
      if(pending&&pending.digest!==digest){setError(l('原操作尚待核对。请核查回执或用相同原因重试。','An earlier action awaits reconciliation. Check the receipt or retry with the same reason.'));return;}
      if(!pending){pending={digest,key:crypto.randomUUID(),action:operation};sessionStorage.setItem(controlStorage,JSON.stringify(pending));}
      setPendingAction(operation);
      await mutate(path,body,pending.key);
      sessionStorage.removeItem(controlStorage);setPendingAction('');setControlReceipt(operation);
      if(original?.run===scopeFromUrl().run){setOperation('');setReason('');setMore(false);reload(v=>v+1);}
    }catch(e){if(e instanceof ApiError&&[400,403,404,409,422].includes(e.status)){sessionStorage.removeItem(controlStorage);setPendingAction('');}setError(e instanceof ApiError?e.message:l('运行操作回执待核对，请刷新任务。','Refresh the task to check the operation receipt.'));}
    finally{writing.current=false;setBusy(false);}
  }
  const intro=<header className="research-page-heading"><div><h1>{l('任务中心','Task center')}</h1>
    <p>{l('查看研究进度、任务与下一步操作。','View study progress, tasks and next steps.')}</p></div></header>;
  if(scopeIssue)return <div className="research-workspace">{intro}<p role="alert">{scopeIssue==='mismatch'?l('链接中的运行不属于所选研究。请从研究任务列表重新打开。','The linked run belongs to another study. Open the run from its study task list.'):l('无法读取链接中的研究或任务。','The linked study or task could not be loaded.')}</p><a href={taskUrl('')}>{l('打开任务列表','Open task list')}</a></div>;
  if(legacy||!scope||verified!==scopeKey&&(run||research&&!current))return <div className="research-workspace">{intro}<p role="status">{l('正在核对运行归属…','Checking run ownership…')}</p></div>;
  const filteredStudies=studies.filter(s=>(includeArchive||!s.archived)&&(!studyState||s.study_filters?.includes(studyState))&&[s.display_name,s.name,s.target_name,s.target_accession,s.species,s.id.slice(0,8)].some(v=>v?.toLowerCase().includes(studyFilter.trim().toLowerCase())));
  const stages=page?.flow?.stages||[];
  const next=stages.find(s=>s.current);
  return <div className="research-workspace task-center">{intro}
    <div className="research-actions"><NewResearchWizard onCreated={r=>{setStudies(old=>[r,...old.filter(s=>s.id!==r.id)]);navigate(r.id);reload(n=>n+1);}}/>
      <button className="research-button" onClick={()=>{setMore(false);reload(n=>n+1);}}>{l('刷新任务','Refresh tasks')}</button></div>
    <div className="research-controls"><label>{l('研究','Study')}<select aria-label={l('研究','Study')} value={research} onChange={e=>navigate(e.target.value)}>
      <option value="">{l('全部研究','All studies')}</option>{studies.filter(s=>includeArchive||!s.archived||s.id===research).map(s=><option key={s.id} value={s.id}>{studyName(s,studies)} {s.archived&&l('（已归档）','(archived)')}</option>)}</select></label>
    <label><input type="checkbox" checked={includeArchive} onChange={e=>{setIncludeArchive(e.target.checked);if(!e.target.checked&&studyState==='ARCHIVED')setStudyState('');setStudyPage(0);}}/>{l('显示已归档研究','Show archived studies')}</label>
    <label>{l('运行状态','Run status')}<select value={filter} onChange={e=>{setFilter(e.target.value);setOffset(0);}}><option value="">{l('全部状态','All statuses')}</option>
      {['QUEUED','RUNNING','PAUSED','COMPLETED','FAILED','CANCELLED'].map(s=><option key={s} value={s}>{taskLabel(s,en)}</option>)}</select></label></div>
    {!research&&<section className="research-section"><h2>{l('研究列表','Studies')}</h2>
      <label className="research-field">{l('查找研究或靶点','Find study or target')}<input value={studyFilter} onChange={e=>{setStudyFilter(e.target.value);setStudyPage(0);}}/></label>
      <label className="research-field">{l('研究进展','Study progress')}<select value={studyState} onChange={e=>{setStudyState(e.target.value);if(e.target.value==='ARCHIVED')setIncludeArchive(true);setStudyPage(0);}}>
        <option value="">{l('全部进展','All progress')}</option>{['RUNNING','IN_PROGRESS','NEEDS_ACTION','NO_PREDICTIONS','NOT_STARTED','PARTIAL','FAILED_OR_PAUSED','COMPLETED','ARCHIVED'].map(k=><option key={k} value={k}>{taskLabel(k,en)}</option>)}</select></label>
      <ul className="study-list">{filteredStudies.slice(studyPage*10,studyPage*10+10).map(s=><li key={s.id}>
        <div className="study-list-heading"><a href={taskUrl(s.id)}>{s.display_name||s.name}</a>
          <span>{[s.target_name,s.target_accession].filter(Boolean).join(' · ')} · #{s.id.slice(0,8)}</span></div>
        <div>{(s.study_filters||[]).filter(k=>!['NO_PREDICTIONS','NOT_STARTED'].includes(k)||s.study_filters?.length===1).map(k=>taskLabel(k,en)).join(' · ')}</div>
        <dl className="study-list-facts">{[
          [l('已登记分子','Registered molecules'),s.registered_molecule_count],[l('合格预测','QC-qualified predictions'),s.completed_prediction_count],
          [l('运行中任务','Running tasks'),s.running_task_count],[l('需处理的执行任务','Flagged execution tasks'),s.needs_attention_count]
        ].map(([label,value])=><div key={label}><dt>{label}</dt><dd>{value??'—'}</dd></div>)}</dl>
        <div className="study-list-meta">{l('创建','Created')} {date(s.created_at,en)} · {l('最近更新','Last updated')} {date(s.last_activity_at||s.updated_at,en)}</div>
        <div className="study-list-links"><a href={taskUrl(s.id)}>{l('继续研究','Open study')}</a>
          {s.next_action&&<a href={nextStudyAction(s.next_action,s.id)}>{l('下一步','Next')} · {taskLabel(s.next_action.key,en)} · {taskLabel(s.next_action.state,en)}</a>}</div>
      </li>)}</ul>
      {!filteredStudies.length&&<p>{l('没有匹配的研究。','No matching studies.')}</p>}
      {filteredStudies.length>10&&<div className="research-actions"><button disabled={!studyPage} onClick={()=>setStudyPage(s=>s-1)}>{l('上一组研究','Previous studies')}</button>
      <button disabled={(studyPage+1)*10>=filteredStudies.length} onClick={()=>setStudyPage(s=>s+1)}>{l('下一组研究','Next studies')}</button></div>}</section>}
    {current&&<><section className="research-section"><div className="research-section-head"><div><h2>{current.display_name||current.name}</h2><p>{current.target_accession} {current.species&&' · '+current.species}</p></div>
    <a className="research-link" href={'/?'+new URLSearchParams({research})}>{l('进入研究工作区','Open study workspace')}</a></div>
    <div className="research-actions">{next&&<a className="research-button research-primary" href={nextStudyAction(next,research)}>{l('下一步','Next')} · {taskLabel(next.key,en)}</a>}
      {(!next||nextStudyAction(next,research)!==importUrl(research))&&<a className="research-button" href={importUrl(research)}>{l('导入初筛数据','Import screening data')}</a>}</div>
    <ScientificPreflight key={current.id} study={current.id} en={en}/>
    <StudyMetadata key={current.id+'-'+current.revision} study={current} afterSave={()=>reload(v=>v+1)}/>
    {stages.length>0&&<details><summary>{l('完整研究流程','Study workflow')}</summary><ol className="task-stages">{stages.map(s=><li key={s.key}><a href={nextStudyAction(s,research)}>{taskLabel(s.key,en)}</a> · {taskLabel(s.state,en)}{s.total!=null&&s.completed!=null?' · '+s.completed+' / '+s.total:''}</li>)}</ol></details>}</section></>}
    {(loadError||error)&&<p className="research-error" role="alert">{error||l('任务账本读取失败，请刷新。','Could not read the task ledger. Refresh to retry.')}</p>}
    <section className="research-section"><h2>{l('运行记录','Runs')}</h2>{!page?<p role="status">{l('正在读取…','Loading…')}</p>:!page.page.items.length?<p>{l('此范围尚无运行记录。','There are no runs in this scope.')}</p>:<>
      <div className="research-table-scroll"><table><thead><tr>{[l('任务','Task'),l('状态','Status'),l('已完成节点','Completed steps'),l('更新时间','Updated')].map(c=><th scope="col" key={c}>{c}</th>)}</tr></thead>
      <tbody>{page.page.items.map(row=><tr key={row.id} data-selected={row.id===run}><td><a href={taskUrl(research||row.research_id,row.id)}>{taskLabel(row.recipe,en,['科研运行','Scientific run'])}</a>
        {!research&&<span> · {row.research_name||studies.find(s=>s.id===row.research_id)?.name}</span>}</td>
        <td>{taskLabel(row.status,en)} {row.external_pending_count>0&&l(' · 正在核对云端',' · Reconciling cloud status')} {row.hold_count>0&&l(' · 需要处理',' · Needs attention')}</td>
        <td>{row.completed_tasks} / {row.task_count}</td><td>{date(row.updated_at||row.created_at,en)}</td></tr>)}</tbody></table></div>
      {page.page.total>20&&<div className="research-actions"><button disabled={!offset} onClick={()=>setOffset(Math.max(0,offset-20))}>{l('上一页','Previous')}</button><span>{offset+1}–{offset+page.page.items.length} / {page.page.total}</span>
      <button disabled={offset+20>=page.page.total} onClick={()=>setOffset(offset+20)}>{l('下一页','Next')}</button></div>}</>}</section>
    {selectedDetail&&<section className="research-section"><h2>{taskLabel(selectedDetail.run.recipe,en,['运行详情','Run details'])}</h2>
      <p>{l('运行状态','Run status')} · {taskLabel(selectedDetail.run.status,en)}</p>
      {selectedDetail.run.recipe==='SCIENCE_EVALUATION_V1'&&selectedDetail.items.some(n=>n.kind==='qc'&&n.status==='COMPLETED')&&
        <a className="research-link" href={'/interactions/?'+new URLSearchParams({research,run:selectedDetail.run.id,scope:'NEW_PREDICTION',lang:en?'en':'zh-CN'})}>
          {l('查看本轮逐 Seed 预测与结构核验','View seed predictions and structure QC for this run')}</a>}
      {selectedDetail.gpu_budget?.status==='OBSERVED'&&<p>
        GPU · {l('已预留任务','Reserved jobs')} {selectedDetail.gpu_budget.unique_intents}/{selectedDetail.gpu_budget.frozen_job_slots}
        {' · '}{l('已预留时长','Reserved time')} {selectedDetail.gpu_budget.reserved_seconds} s
        {' · '}{l('已回收实耗','Reported elapsed time')} {selectedDetail.gpu_budget.observed_elapsed_seconds.toFixed(3)} s
        {' · '}{l('未占用名额','Unconsumed slots')} {selectedDetail.gpu_budget.unconsumed_slots}
        {' · '}{l('未占用时长上限','Unconsumed time ceiling')} {selectedDetail.gpu_budget.unconsumed_maximum_seconds} s
        {' · '}{l('授权到期','Authorization expiry')} {date(selectedDetail.gpu_budget.expires_at,en)}
        {selectedDetail.gpu_budget.unconfirmed_intents>0&&<> · {l('提交待核对','Pending reconciliation')} {selectedDetail.gpu_budget.unconfirmed_intents}</>}
        {selectedDetail.gpu_budget.terminal_without_meter>0&&<> · {l('缺少终态计时','Missing terminal timing')} {selectedDetail.gpu_budget.terminal_without_meter}</>}
      </p>}
      {selectedDetail.gpu_budget?.status==='RECONCILIATION_REQUIRED'&&<p role="status">{l('GPU 预算与任务回执正在核对，余额待确认。','GPU reservations and task receipts need reconciliation before a balance can be shown.')}</p>}
      <ol>{selectedDetail.items.map(n=><li key={n.id}>{taskLabel(n.kind,en,['计算节点','Task step'])} {n.seed?(' · Seed '+n.seed):''} · {taskLabel(n.status,en)}
        <TaskIncident incident={n.last_incident} zh={!en} />
        {n.external_state&&' · '+taskLabel(n.external_state,en,['已有云端记录','Cloud execution registered'])}
        {n.error_code&&l(' · 需核查执行记录',' · Review execution details')}</li>)}</ol>
      {pendingAction&&<p role="status">{l('已请求，正在核对回执','Requested, checking receipt')} · {taskLabel(pendingAction,en)} <button className="research-button" disabled={checking||busy} onClick={async()=>{setChecking(true);try{await checkControl();}finally{setChecking(false);}}}>{l('核对操作回执','Check action receipt')}</button></p>}
      {controlReceipt&&<p role="status">{l('操作已登记','Action recorded')} · {taskLabel(controlReceipt,en)}</p>}
      {selectedDetail.run.desired_state==='PAUSED'&&selectedDetail.run.status!=='PAUSED'&&<p>{l('已请求在当前节点结束时暂停。','Pause requested at the next node boundary.')}</p>}
      {selectedDetail.run.desired_state==='CANCELLED'&&selectedDetail.run.status!=='CANCELLED'&&<p>{l('已请求取消。已提交的外部任务仍需核对终态。','Cancellation requested. Submitted cloud work still requires terminal reconciliation.')}</p>}
      {process.env.NEXT_PUBLIC_ASSIGN_ACCEPTANCE_PROFILE!=='local-review'&&<div className="research-actions">{selectedDetail.run.allowed_actions?.map(a=><button key={a} className="research-button" disabled={busy} onClick={()=>{setOperation(a);setReason('');}}>{taskLabel(a,en)}</button>)}</div>}
      {operation&&<div className="research-native-form"><label>{l('操作原因','Reason for action')}<input value={reason} onChange={e=>setReason(e.target.value)} maxLength={500}/></label><button className="research-button" disabled={!reason.trim()||busy} onClick={control}>{l('确认','Confirm')} · {taskLabel(operation,en)}</button>
      <button className="research-button" disabled={busy} onClick={()=>setOperation('')}>{l('返回','Back')}</button></div>}
      <details><summary>{l('专家记录','Expert details')}</summary><p>{selectedDetail.run.id} · {selectedDetail.run.recipe}</p>{selectedDetail.items.map(n=><p key={n.id}>{n.node_key} · {n.status} · {n.error_code||''} · {l('尝试次数','Attempts')} {n.attempt_count}{n.reserved_seconds!=null?' · '+l('原预留','Reserved')+' '+n.reserved_seconds+' s':''}{n.settled_seconds!=null?' · '+l('终态计时','Settled')+' '+n.settled_seconds+' s':''}{(n.dependencies||[]).length?' · '+l('依赖','Dependencies')+' '+n.dependencies!.join(', '):''}{(n.attempts||[]).map(a=><span key={a.ordinal}> · #{a.ordinal} {taskLabel(a.status,en)} · {date(a.started_at,en)}</span>)}</p>)}</details></section>}
    {research&&<section className="research-section"><h2>{l('研究活动','Study activity')}</h2>{(page?.activity||[]).map(a=><p key={a.id}><time>{date(a.created_at,en)}</time> · {taskLabel(a.kind,en,['运行事件','Run event'])} {a.state&&' · '+taskLabel(a.state,en)}
      {a.run_id&&<> · <a href={taskUrl(research,a.run_id)}>{l('查看运行','View run')}</a></>}</p>)}
      {page&&!page.activity.length&&<p>{l('尚无活动记录。','No activity has been recorded.')}</p>}
      {page?.before&&<button className="research-button" disabled={busy} onClick={earlier}>{l('更早活动','Earlier activity')}</button>}</section>}
  </div>;
}

function StudyMetadata({study,afterSave}:{study:Research;afterSave:()=>void}) {
  const en=useWorkspaceLanguage().language==='en',l=(zh:string,english:string)=>en?english:zh;
  const [name,setName]=useState(study.display_name||study.name),[description,setDescription]=useState(study.description||'');
  const [targetName,setTargetName]=useState(study.target_name||''),[species,setSpecies]=useState(study.species||''),[objective,setObjective]=useState(study.objective||'');
  const [busy,setBusy]=useState(false),[error,setError]=useState('');
  async function save(archive?:boolean){
    if(busy||study.revision===undefined)return;setBusy(true);setError('');
    try{
      await mutate('/researches/'+encodeURIComponent(study.id)+'/metadata',{revision:study.revision,...(archive===undefined?{display_name:name.trim(),description,target_name:targetName,species,objective}:{archived:archive})});
      afterSave();
    }catch(e){setError(e instanceof ApiError&&e.status===409?l('记录已被更新，请刷新后重新编辑。','The study was updated. Refresh before editing again.'):l('更新未完成。请刷新核对。','Update could not be confirmed. Refresh to check.'));}
    finally{setBusy(false);}
  }
  return <details><summary>{l('研究资料与归档','Study details and archive')}</summary><div className="research-native-form"><label>{l('显示名','Display name')}<input value={name} onChange={e=>setName(e.target.value)}/></label>
    <label>{l('研究描述','Description')}<textarea value={description} onChange={e=>setDescription(e.target.value)}/></label>
    <label>{l('靶点名称','Target name')}<input value={targetName} onChange={e=>setTargetName(e.target.value)}/></label><label>{l('物种','Species')}<input value={species} onChange={e=>setSpecies(e.target.value)}/></label>
    <label>{l('研究目的','Research objective')}<textarea value={objective} onChange={e=>setObjective(e.target.value)}/></label>
    <div className="research-actions"><button className="research-button" disabled={busy||!name.trim()} onClick={()=>save()}>{l('保存资料','Save details')}</button><button className="research-button" disabled={busy} onClick={()=>save(!study.archived)}>{study.archived?l('取消归档','Restore study'):l('归档研究','Archive study')}</button></div>
    <p>{l('归档仅改变列表展示，后台任务按原授权继续。','Archiving changes list visibility. Background work follows its existing authorization.')}</p>{error&&<p role="alert">{error}</p>}</div></details>;
}

