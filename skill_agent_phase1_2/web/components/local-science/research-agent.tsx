'use client';
import {useEffect, useRef, useState} from 'react';
import type {FormEvent} from 'react';
import {explain, get, post} from './api-client';
import {currentContext, scopedDate} from './navigation';
import {updateLocation,useSearch} from './research-context';
import {EvidenceLinks} from './evidence-links';

type Status = 'READY'|'PLANNING'|'VERIFYING'|'WAITING_SESSION'|'PAUSED'|'COMPLETE'|'REVOKED'|'RECONCILE'|'BLOCKED';
type Entry = {id:string; status:Status; objective:string; updated_at:string; view:string; campaign:string; legacy:boolean};
type Dataset = {view:string; label:string; dataset_version:string; can_start:boolean};
type Index = {research_id:string; enabled:boolean; provider_ready:boolean; credential_mode?:string; datasets:Dataset[]; runs:Entry[]};
type Evidence = {id:string; label:string; text:string; href:string};
type Statement = {text:string; evidence_ids:string[]; reason?:string};
type Receipt = {tool:string; origin?:string; evidence_ids:string[]; summary:string};
type Decision = {action?:string; tool?:string; summary?:string; highlight?:(Statement & {selector:string;kind:string}); feedback?:string; status?:string; evidence_ids?:string[]};
type Invocation = {ordinal:number; state:string; available_reads?:string[]|null; visible_sources?:Record<string,string>|null; format_issue?:string|null; usage?:{input_tokens?:number; output_tokens?:number; conservative_cost_micro_CNY?:number}|null};
type Run = Entry & {research_id:string; dataset_version:string; can_resume?:boolean; plan:string[]; receipts:Receipt[]; evidence:Evidence[]; claims:Statement[];
  limitations?:Statement[]; rejected_claims?:Statement[]; decisions?:Decision[]; invocations?:Invocation[]; reason?:string};

const reasons:Record<string,[string,string]>={
  AGENT_DECISION_INVALID:['模型回复未满足决策合同','The model response failed decision validation'], AGENT_CITATION_INVALID:['引用未通过来源核验','The evidence citation failed verification'], AGENT_HUMAN_REVIEW:['等待人工审查','Human review is required'],
  EVIDENCE_NOT_PRESENT_IN_THIS_CALL:['本次调用中没有该项证据','The evidence was absent from this call'],
  PROPOSITION_NOT_SUPPORTED:['所引来源不足以支持这条陈述','The cited sources do not support this statement'],
  EXTRANEOUS_EVIDENCE_REFERENCE:['引用包含与陈述无关的来源','An unrelated source was cited'],
  FINDING_LIMIT_CLASS_MISMATCH:['科研发现与证据限制的分类不符','The statement is in the wrong category'],
  AGENT_INCOMPLETE_INVOCATION_NO_RESEND:['既有调用的状态待对账','The previous invocation awaits reconciliation'],
  RESPONSE_TRUNCATED:['模型回复因长度限制而截断','The model response was truncated'],
  RESPONSE_EMPTY:['供应方返回空回复','The provider returned an empty response'],
  RESPONSE_INVALID_JSON:['模型回复不符合约定格式','The model response has an invalid format']
};
const tools:Record<string,[string,string]>={
  inventory:['研究登记清单','Research inventory'],run_sources:['预测运行与构象','Prediction runs and poses'],
  seed_comparison:['可比 Seed 与范围','Comparable seeds and ranges'],pair_evidence:['残基接触与叠合框架','Contacts and alignment frames'],
  structural_evidence:['结构比较','Structural comparison'],saved_reports:['已保存报告','Saved reports'],
  report_sources:['报告证据','Report evidence']
};
const sample='这个研究有哪些证据支持候选分子的结合预测，目前还缺什么？';
const active:Status[]=['READY','PLANNING','VERIFYING'];
const resumable:Status[]=['WAITING_SESSION','PAUSED'];
const states:Record<Status,[string,string]>={
  READY:['已排队','Queued'], PLANNING:['正在研判','Planning'], VERIFYING:['正在核验陈述','Verifying statements'],
  WAITING_SESSION:['等待配置模型会话','Waiting for a model session'], PAUSED:['已暂停','Paused'], COMPLETE:['已完成','Complete'],
  REVOKED:['已撤权','Revoked'], RECONCILE:['等待调用对账','Awaiting reconciliation'], BLOCKED:['执行受限','Blocked']
};
const actions:Record<string,[string,string]>={
  TOOL:['读取证据','Read evidence'], REVIEW:['复核证据覆盖','Review evidence coverage'], COMPLETE:['提交有来源的研判','Submit findings'], STOP:['停止','Stop'], AWAIT_HUMAN:['等待人工处理','Await human review']
};
const origins:Record<string,[string,string]>={preload:['系统预读','Preloaded'],model:['模型选择','Model-selected']};

function sourceLink(source:Evidence,run:Run) {
  // A saved run's resolver checks the study, dataset, grant and original item at click time.
  try {
    const u=new URL(source.href,location.origin);
    if(u.origin!==location.origin||u.username||u.password||!source.href.startsWith('/')||source.href.startsWith('//'))return null;
    const prefix='/api/v1/researches/'+encodeURIComponent(run.research_id)+'/cpu/research-agent/';
    const tail='runs/'+encodeURIComponent(run.id)+'/';
    const branches=run.legacy?[tail,'reviewed/'+tail]:['reviewed/'+tail];
    const path=u.pathname.slice(prefix.length);
    if(!u.pathname.startsWith(prefix)||!branches.some(branch=>path===branch+'sources/'+encodeURIComponent(source.id)||path===branch+'evidence/'+encodeURIComponent(source.id)))return null;
    return u.pathname+u.search;
  }catch{return null;}
}

export default function ResearchAgent({study,en,archiveOnly=false}:{study:string;en:boolean;archiveOnly?:boolean}){
  const route=new URLSearchParams(useSearch()),requested=route.get('agentRun');
  const base='/researches/'+encodeURIComponent(study)+'/cpu/research-agent/reviewed';
  const [index,setIndex]=useState<Index|null>(null),[run,setRun]=useState<Run|null>(null);
  const [view,setView]=useState(''),[question,setQuestion]=useState(''),[error,setError]=useState('');
  const [working,setWorking]=useState(false),[configuring,setConfiguring]=useState(false);
  const life=useRef(0),revision=useRef(0),selected=useRef(''),busy=useRef(false);
  const createKey=useRef({signature:'',key:''}),credentialInput=useRef<HTMLInputElement>(null);
  const t=(zh:string,english:string)=>en?english:zh;
  const live=(token:number)=>token===life.current&&currentContext().study===study&&!currentContext().invalid;
  function choose(id:string){
    revision.current++;
    selected.current=id;
    updateLocation({agentRun:id||null,agentCase:null,projectRun:null,...(archiveOnly?{mode:'evidence'}:{})},true);
  }
  function apply(item:Run,token:number){
    if(!live(token)||item.research_id!==study||item.id!==selected.current)return;
    setRun(item);
    setIndex(old=>old&&({...old,runs:[item,...old.runs.filter(row=>row.id!==item.id)]}));
  }
  async function loadRun(id:string,token:number){
    const turn=++revision.current;
    const item=await get<Run>(base+'/runs/'+encodeURIComponent(id));
    if(turn===revision.current)apply(item,token);
  }
  async function loadIndex(token:number){
    const list=await get<Index>(base);
    if(!live(token)||list.research_id!==study)return null;
    setIndex(list);
    setView(old=>list.datasets.some(d=>d.view===old)?old:(list.datasets.find(d=>d.can_start)||list.datasets[0])?.view||'');
    return list;
  }
  useEffect(()=>{
    const token=++life.current;
    async function initial(){
      const list=await loadIndex(token);
      if(!list)return;
      const requested=new URL(location.href).searchParams.get('agentRun');
      if(requested&&!list.runs.some(row=>row.id===requested)){
        setError(t('当前研究中没有这项研判记录。','This run is unavailable in this study.'));return;
      }
      const id=requested||list.runs[0]?.id||'';
      choose(id);if(id)await loadRun(id,token);
    }
    void initial().catch(e=>{if(live(token))setError(explain(e,en));});
    const focus=()=>{if(!busy.current)void loadIndex(token).catch(e=>{if(live(token))setError(explain(e,en));});};
    window.addEventListener('focus',focus);
    return ()=>{window.removeEventListener('focus',focus);life.current++;revision.current++;};
    // A change of study remounts this component. Reads never dispatch model calls.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  },[study]);
  useEffect(()=>{
    if(!requested||!index||requested===selected.current)return;
    const row=index.runs.find(item=>item.id===requested);
    if(!row){setError(t('当前研究中没有这项研判记录。','This run is unavailable in this study.'));return;}
    const token=life.current;choose(row.id);setRun(null);setError('');
    void loadRun(row.id,token).catch(e=>{if(live(token))setError(explain(e,en));});
  },[requested,index?.runs]);
  useEffect(()=>{
    if(!run||run.legacy||!active.includes(run.status)||working)return;
    let ended=false;
    const token=life.current,id=run.id;
    let timer:number;
    async function poll(){
      try{await loadRun(id,token);}catch(e){if(!ended&&live(token))setError(explain(e,en));}
      if(!ended)timer=window.setTimeout(poll,1800);
    }
    timer=window.setTimeout(poll,1000);
    return ()=>{ended=true;window.clearTimeout(timer);};
    // eslint-disable-next-line react-hooks/exhaustive-deps
  },[study,run?.id,run?.status,run?.legacy,working,en]);

  useEffect(()=>{
    if(!run||run.legacy||run.status!=='WAITING_SESSION')return;
    const token=life.current;
    // The worker may have observed expiry since this tab last checked the vault.
    // Reading session readiness must not wake the run.
    setIndex(old=>old&&({...old,provider_ready:false}));
    void loadIndex(token).catch(e=>{if(live(token))setError(explain(e,en));});
    // eslint-disable-next-line react-hooks/exhaustive-deps
  },[study,run?.id,run?.status,run?.legacy]);

  async function start(event:FormEvent){
    event.preventDefault();
    const objective=question.trim(),dataset=index?.datasets.find(d=>d.view===view);
    if(archiveOnly||!objective||!index?.enabled||!index.provider_ready||!dataset?.can_start||busy.current)return;
    const signature=JSON.stringify([study,view,objective]);
    if(createKey.current.signature!==signature)createKey.current={signature,key:crypto.randomUUID()};
    const token=life.current;
    busy.current=true;setWorking(true);setError('');
    try{
      const item=await post<Run>(base+'/runs',{objective,view},createKey.current.key);
      if(!live(token)||item.research_id!==study||item.view!==view)return;
      choose(item.id);apply(item,token);setQuestion('');createKey.current={signature:'',key:''};
    }catch(e){if(live(token))setError(explain(e,en));}
    finally{if(live(token)){busy.current=false;setWorking(false);}}
  }
  async function command(action:'resume'|'pause'|'revoke'){
    if(archiveOnly||!run||run.legacy||busy.current||!live(life.current))return;
    const token=life.current,turn=++revision.current;
    busy.current=true;setWorking(true);setError('');
    try{
      const item=await post<Run>(base+'/runs/'+encodeURIComponent(run.id)+'/'+action,{},crypto.randomUUID());
      if(turn===revision.current)apply(item,token);
    }catch(e){if(live(token))setError(explain(e,en));}
    finally{if(live(token)){busy.current=false;setWorking(false);}}
  }
  async function configureSession(event:FormEvent){
    event.preventDefault();
    const token=life.current,input=credentialInput.current;
    if(archiveOnly||!input||!input.value.trim()||configuring||!index?.enabled||index.credential_mode!=='session-vault')return;
    setConfiguring(true);setError('');
    try{
      const saved=post<{configured:boolean}>('/providers/deepseek/configure',{key:input.value.trim()},crypto.randomUUID());
      input.value='';
      if(!(await saved).configured)throw new Error();
      await loadIndex(token);
    }catch{if(live(token))setError(t('配置未生效，请核对本次会话的凭据。','Configuration failed. Check the credential for this session.'));}
    finally{if(live(token))setConfiguring(false);}
  }

  const datasets=index?.datasets||[];
  const label=(v:string)=>datasets.find(d=>d.view===v)?.label||v;
  const sources=new Map((run?.evidence||[]).map(e=>[e.id,e]));
  function refs(ids:string[]=[]){
    return ids.map(id=>{const ev=sources.get(id),url=ev&&run&&sourceLink(ev,run);
      return ev&&url&&run?.status!=='REVOKED'?<EvidenceLinks key={id} studyId={study} runId={run!.id} agentKind="research" datasetVersion={run!.dataset_version} view={run!.view} source={{id:ev.id,href:url,label:ev.label}} en={en}/>:null;});
  }
  function list(items:Statement[]=[]){
    return items.map((item,i)=><div className="ra-claim" key={i}><p>{item.text}</p>{item.reason&&<small>{reasons[item.reason]?.[en?1:0]||item.reason}</small>}
      {!!item.evidence_ids?.length&&<div className="ra-sources">{refs(item.evidence_ids)}</div>}</div>);
  }
  const configurable=index?.enabled&&!index.provider_ready&&index.credential_mode==='session-vault';
  return <div className="research-agent">
    {archiveOnly?<section className="panel ra-start"><h2>{t('证据综合研判','Evidence review')}</h2>
      <p>{t('查看本研究已保存的模型陈述、逐条来源和证据缺口。已保存的研判可直接复核，无需配置模型会话。','Review saved model findings, individual sources and evidence gaps for this study. Reviewing an existing result requires no model session.')}</p>
      {index&&!index.runs.length&&<p role="status">{t('本研究尚无已保存的证据研判。','This study has no saved evidence reviews.')}</p>}
    </section>:<section className="panel">
      <form onSubmit={e=>void start(e)}>
        {!!datasets.length&&<label htmlFor="ra-dataset">{t('科研数据版本','Research dataset')}
          <select id="ra-dataset" value={view} disabled={working} onChange={e=>setView(e.target.value)}>
            {datasets.map(d=><option key={d.view} value={d.view}>{d.label}</option>)}
          </select></label>}
        <label htmlFor="research-question">{t('研究问题','Research question')}</label>
        <textarea id="research-question" rows={3} maxLength={600} value={question}
          placeholder={en?'What evidence supports the binding predictions, and what is still missing?':sample}
          onChange={e=>setQuestion(e.target.value)} />
        <div className="ra-actions"><button className="primary" disabled={!question.trim()||!index?.enabled||!index.provider_ready||!datasets.some(d=>d.view===view&&d.can_start)||working}>{t('确认目标并开始','Confirm goal and start')}</button></div>
      </form>
      {configurable?<form className="ra-provider" onSubmit={e=>void configureSession(e)}>
        <label htmlFor="ra-provider-key">{t('本次会话的 DeepSeek API Key','DeepSeek API key for this session')}</label>
        <input ref={credentialInput} id="ra-provider-key" type="password" autoComplete="off" spellCheck={false} maxLength={512} required />
        <button disabled={configuring}>{t('配置本机会话','Configure local session')}</button>
      </form>:index&&!index.provider_ready&&<p role="status">{t('模型调用尚未就绪，已有研判仍可查看。','Model calls are unavailable. Saved runs remain available.')}</p>}
    </section>}
    {error&&<p role="alert" className="error">{error}</p>}
    {!index&&!error&&<p role="status">{t('正在读取已有研判…','Loading saved runs…')}</p>}
    {run&&<section className="panel ra-reading" aria-label={t('研判记录','Research run')}>
      <h2>{run.objective}</h2>
      {archiveOnly&&<p className="ra-badge ra-archive">{t('存档记录','Archived review')} · {scopedDate(run.updated_at,en)}</p>}
      <div className="ra-actions" aria-live="polite"><strong>{states[run.status]?.[en?1:0]||run.status}</strong><span>{label(run.view)}</span>
        {run.legacy&&<span>{t('历史记录 · 只读','Historical record · read only')}</span>}
        {!archiveOnly&&!run.legacy&&(run.can_resume===true||(run.can_resume===undefined&&resumable.includes(run.status)))&&<button disabled={working||!index?.enabled||!index.provider_ready} onClick={()=>void command('resume')}>{t('恢复原研判','Resume this run')}</button>}
        {!archiveOnly&&!run.legacy&&active.includes(run.status)&&<button disabled={working} onClick={()=>void command('pause')}>{t('暂停','Pause')}</button>}
        {!archiveOnly&&!run.legacy&&!['COMPLETE','REVOKED'].includes(run.status)&&<button disabled={working} onClick={()=>void command('revoke')}>{t('撤销本次授权','Revoke this run')}</button>}
      </div>
      {run.status==='WAITING_SESSION'&&<p role="status">{t('配置本次会话后，选择“恢复原研判”继续。','Configure this session, then choose “Resume this run”.')}</p>}
      {run.status==='COMPLETE'&&run.decisions?.at(-1)?.status==='ACCEPTED'&&run.decisions.at(-1)?.highlight&&
        <section aria-label={t('本次研判重点','Selected finding')}><h3>{t('本次研判重点','Selected finding')}</h3>
          {list([run.decisions.at(-1)!.highlight!])}</section>}
      {!!run.claims?.length&&<section><h3>{t('研判与证据','Findings and sources')}</h3>{list(run.claims)}</section>}
      {!!run.limitations?.length&&<section><h3>{t('尚缺证据与科学限制','Evidence gaps and limitations')}</h3>{list(run.limitations)}</section>}
      {!!run.rejected_claims?.length&&<details className="ra-rejected"><summary>{t('未通过核验的陈述','Statements that failed verification')} · {run.rejected_claims.length}</summary>{list(run.rejected_claims)}</details>}
      {!!run.plan?.length&&<details><summary>{t('研究计划','Research plan')}</summary><ol>{run.plan.map((line,i)=><li key={i}>{line}</li>)}</ol></details>}
      {!!run.receipts?.length&&<details><summary>{t('已查证据','Evidence consulted')} · {run.receipts.length}</summary><ol>{run.receipts.map((item,i)=><li key={i}>
        <strong>{tools[item.tool]?.[en?1:0]||item.tool}</strong>{item.origin&&<span> · {origins[item.origin.toLowerCase()]?.[en?1:0]||item.origin}</span>}
        <p>{item.summary}</p><div className="ra-sources">{refs(item.evidence_ids)}</div></li>)}</ol></details>}
      {!!run.decisions?.length&&<details><summary>{t('行动依据','Decisions and reasons')}</summary><ol>{run.decisions.map((d,i)=><li key={i}>
        <strong>{d.action?(actions[d.action]?.[en?1:0]||d.action):t('回复未通过校验','Response validation failed')}{d.tool&&' · '+(tools[d.tool]?.[en?1:0]||d.tool)}</strong><p>{d.summary}</p>{d.feedback&&<small>{reasons[d.feedback]?.[en?1:0]||d.feedback}</small>}<div className="ra-sources">{refs(d.evidence_ids)}</div></li>)}</ol></details>}
      <details><summary>{t('运行回执','Run receipts')}</summary><dl>
        <dt>{t('科研数据版本','Research dataset')}</dt><dd>{run.dataset_version||label(run.view)}</dd>
        {run.campaign&&<><dt>{t('授权活动','Campaign')}</dt><dd>{run.campaign}</dd></>}
        {run.reason&&<><dt>{t('状态原因','Status reason')}</dt><dd>{reasons[run.reason]?.[en?1:0]||run.reason}</dd></>}
      </dl>{!!run.invocations?.length&&<ol>{run.invocations.map((inv,i)=><li key={i}>
        {t('模型调用','Model call')} {inv.ordinal} · {inv.state}
        {inv.available_reads&&<div>{t('当轮可选读取','Reads offered this turn')} · {inv.available_reads.length
          ?inv.available_reads.map(name=>tools[name]?.[en?1:0]||name).join(en?', ':'、')
          :t('无','None')}</div>}
        {inv.visible_sources&&Object.keys(inv.visible_sources).length>0&&<div className="ra-sources">
          {refs(Object.values(inv.visible_sources))}</div>}
        {inv.format_issue&&<div>{reasons[inv.format_issue]?.[en?1:0]||inv.format_issue}</div>}
        {inv.usage&&<span> · {t('输入 / 输出 token','Input / output tokens')} {inv.usage.input_tokens??'—'} / {inv.usage.output_tokens??'—'}</span>}
      </li>)}</ol>}</details>
    </section>}
    {!!index?.runs.length&&<section className="panel"><label htmlFor="ra-history">{t('已保存的研究问题','Saved research questions')}</label>
      <select id="ra-history" value={run?.id||''} disabled={working} onChange={e=>{
        const id=e.target.value,token=life.current;choose(id);setRun(null);setError('');
        void loadRun(id,token).catch(x=>{if(live(token)&&selected.current===id)setError(explain(x,en));});
      }}>{!run&&<option value="">—</option>}{index.runs.map(row=><option key={row.id} value={row.id}>
        {row.objective} · {label(row.view)} · {row.legacy?t('历史','Historical'):states[row.status]?.[en?1:0]||row.status} · {scopedDate(row.updated_at,en)}
      </option>)}</select>
    </section>}
  </div>;
}
