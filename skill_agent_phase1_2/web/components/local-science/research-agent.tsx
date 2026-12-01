'use client';
import {useEffect, useRef, useState} from 'react';
import type {FormEvent} from 'react';
import {explain, get, post} from './api-client';
import {currentContext} from './navigation';

type Status='READY'|'PLANNING'|'PAUSED'|'COMPLETE'|'REVOKED'|'RECONCILE'|'BLOCKED';
type Entry={id:string;status:Status;objective:string;updated_at:string};
type Index={research_id:string;enabled:boolean;provider_ready:boolean;credential_mode?:'session-vault'|'configured-reference';runs:Entry[]};
type Evidence={id:string;label:string;text:string;href:string};
type Run=Entry & {research_id:string;objective_version:number;plan:string[];
  receipts:{tool:string;evidence_ids:string[];summary:string}[]; evidence:Evidence[];
  claims:{text:string;evidence_ids:string[]}[];checkpoint:unknown};
const states:Record<Status,[string,string]>={
  READY:['可继续','Ready'],PLANNING:['正在研判','Planning'],PAUSED:['已暂停','Paused'],
  COMPLETE:['已完成','Complete'],REVOKED:['已撤权','Revoked'],
  RECONCILE:['等待调用对账','Awaiting reconciliation'],BLOCKED:['执行受限','Blocked']
};
const sample='这个研究有哪些证据支持候选分子的结合预测，目前还缺什么？';

function evidenceHref(raw:string, study:string) {
  try {
    const u=new URL(raw,location.origin);
    if(u.origin!==location.origin||u.username||u.password||!raw.startsWith('/')||raw.startsWith('//'))return null;
    if(u.pathname.startsWith('/api/v1/researches/'+encodeURIComponent(study)+'/cpu/'))return u.pathname+u.search;
    const own=u.searchParams.getAll('study');
    return own.length===1&&own[0]===study&&!u.searchParams.has('research')&&
      ['/','/research','/binding-predictions','/evidence','/literature','/reports','/constructs','/interactions'].includes(u.pathname)
      ?u.pathname+u.search+u.hash:null;
  }catch{return null;}
}
async function stepKey(run:Run) {
  const identity=JSON.stringify([run.research_id,run.id,run.objective_version,run.checkpoint,run.updated_at]);
  const hex=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',new TextEncoder().encode(identity))),x=>x.toString(16).padStart(2,'0')).join('');
  return hex.slice(0,8)+'-'+hex.slice(8,12)+'-5'+hex.slice(13,16)+'-8'+hex.slice(17,20)+'-'+hex.slice(20,32);
}

export default function ResearchAgent({study,en}:{study:string;en:boolean}){
  const base='/researches/'+encodeURIComponent(study)+'/cpu/research-agent';
  const [index,setIndex]=useState<Index|null>(null),[run,setRun]=useState<Run|null>(null);
  const [question,setQuestion]=useState(''),[error,setError]=useState(''),[working,setWorking]=useState(false);
  const life=useRef(0),sequence=useRef(0),busy=useRef(false),selected=useRef(''),control=useRef(false);
  const createKey=useRef({question:'',key:''});
  const credentialInput=useRef<HTMLInputElement>(null);
  const [configuring,setConfiguring]=useState(false);
  const t=(zh:string,english:string)=>en?english:zh;
  const live=(token:number)=>token===life.current&&currentContext().study===study;
  function choose(id:string){
    selected.current=id;
    const u=new URL(location.href);
    if(id)u.searchParams.set('agentRun',id);else u.searchParams.delete('agentRun');
    history.replaceState(history.state,'',u);
  }
  function apply(item:Run,token:number){
    if(!live(token)||item.research_id!==study||item.id!==selected.current)return false;
    setRun(item);
    setIndex(old=>old&&({...old,runs:[item,...old.runs.filter(row=>row.id!==item.id)]}));
    return true;
  }
  async function loadRun(id:string,token:number){
    const item=await get<Run>(base+'/runs/'+encodeURIComponent(id));
    apply(item,token);
  }
  async function init(token:number){
    const list=await get<Index>(base);
    if(!live(token)||list.research_id!==study)return;
    setIndex(list);
    const requested=new URL(location.href).searchParams.get('agentRun');
    const id=requested&&list.runs.some(row=>row.id===requested)?requested:list.runs[0]?.id||'';
    if(requested&&!list.runs.some(row=>row.id===requested))setError(t('当前研究中没有这项研判记录。','This run is unavailable in this study.'));
    choose(id);
    if(id)await loadRun(id,token);
  }
  useEffect(()=>{
    const token=++life.current;
    void init(token).catch(e=>{if(live(token))setError(explain(e,en));});
    return ()=>{life.current++;sequence.current++;};
    // Study changes remount this component. Language changes do not restart an active run.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  },[study]);
  useEffect(()=>{
    if(run?.status!=='PLANNING'||working)return;
    const token=life.current,id=run.id;
    const timer=window.setInterval(()=>void loadRun(id,token).catch(e=>{if(live(token))setError(explain(e,en));}),3500);
    return ()=>clearInterval(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  },[study,run?.id,run?.status,working,en]);

  async function advance(item:Run,token:number,seq:number){
    for(let i=0;i<3&&item.status==='READY';i++){
      const key=await stepKey(item);
      if(!live(token)||sequence.current!==seq||selected.current!==item.id)return;
      item=await post<Run>(base+'/runs/'+encodeURIComponent(item.id)+'/step',{},key);
      if(sequence.current!==seq||!apply(item,token))return;
    }
  }
  async function start(event:FormEvent){
    event.preventDefault();
    const objective=question.trim();
    if(!index?.enabled||!index.provider_ready||!objective||busy.current||!live(life.current))return;
    if(createKey.current.question!==objective)createKey.current={question:objective,key:crypto.randomUUID()};
    const token=life.current,seq=++sequence.current;
    busy.current=true;setWorking(true);setError('');
    try{
      const item=await post<Run>(base+'/runs',{objective},createKey.current.key);
      if(!live(token)||seq!==sequence.current||item.research_id!==study)return;
      choose(item.id);apply(item,token);setQuestion('');createKey.current={question:'',key:''};
      await advance(item,token,seq);
    }catch(e){if(live(token)&&sequence.current===seq)setError(explain(e,en));}
    finally{if(live(token)&&sequence.current===seq){busy.current=false;setWorking(false);}}
  }
  async function command(action:'continue'|'resume'|'pause'|'revoke'){
    if(!run||!live(life.current)||control.current)return;
    if((action==='resume'||action==='continue')&&busy.current)return;
    control.current=true;busy.current=true;setWorking(true);setError('');
    const token=life.current,seq=++sequence.current;
    try{
      let item=run;
      if(action!=='continue'){
        item=await post<Run>(base+'/runs/'+encodeURIComponent(run.id)+'/'+action,{},crypto.randomUUID());
        if(!apply(item,token))return;
      }
      if(action==='resume'||action==='continue'){
        control.current=false;
        await advance(item,token,seq);
      }
    }catch(e){if(live(token)&&seq===sequence.current)setError(explain(e,en));}
    finally{if(live(token)&&seq===sequence.current){control.current=false;busy.current=false;setWorking(false);}}
  }
  async function configureSession(event:FormEvent){
    event.preventDefault();
    const token=life.current,input=credentialInput.current;
    if(!input||!input.value.trim()||configuring||!index?.enabled||index.credential_mode!=='session-vault')return;
    setConfiguring(true);setError('');
    try{
      const saved=post<{configured:boolean}>('/providers/deepseek/configure',{key:input.value.trim()},crypto.randomUUID());
      input.value='';
      const result=await saved;
      if(!result.configured)throw new Error('Session configuration failed');
      const current=await get<Index>(base);
      if(live(token)&&current.research_id===study)setIndex(current);
    }catch{if(live(token))setError(t('本次会话配置失败。请核对凭据后再试。','Session configuration failed. Check the credential and try again.'));}
    finally{if(live(token))setConfiguring(false);}
  }
  const sources=new Map(run?.evidence.map(e=>[e.id,e])||[]);
  function refs(ids:string[]){
    return ids.map(id=>{const ev=sources.get(id),url=ev&&evidenceHref(ev.href,study);
      return ev&&url?<a key={id} className="ra-source" href={url}>{ev.label}</a>:null;});
  }
  return <div className="research-agent">
    <section className="panel">
      <form onSubmit={e=>void start(e)}>
        <label htmlFor="research-question">{t('研究问题','Research question')}</label>
        <textarea id="research-question" rows={3} maxLength={2000} value={question}
          placeholder={en?'What evidence supports the binding predictions, and what is still missing?':sample}
          onChange={e=>setQuestion(e.target.value)} />
        <div className="ra-actions"><button className="primary" disabled={!question.trim()||!index?.enabled||!index.provider_ready||working}>{t('确认目标并开始','Confirm goal and start')}</button>
        <span>{t('仅查阅当前研究的已保存证据','Reads saved evidence in this study')}</span></div>
      </form>
      {index?.enabled&&!index.provider_ready&&index.credential_mode==='session-vault'?
        <form className="ra-provider" onSubmit={e=>void configureSession(e)}>
          <label htmlFor="ra-provider-key">{t('本次会话的 DeepSeek API Key','DeepSeek API key for this session')}</label>
          <input ref={credentialInput} id="ra-provider-key" type="password" autoComplete="off" spellCheck={false} maxLength={512} required />
          <button disabled={configuring}>{t('配置本机会话','Configure local session')}</button>
        </form>:index&&!index.provider_ready&&<p role="status">{t('模型调用尚未就绪，已有研判仍可查看。','Model calls are unavailable. Saved runs are available below.')}</p>}
    </section>
    {error&&<p role="alert" className="error">{error}</p>}
    {!index&&!error&&<p role="status">{t('正在读取已有研判…','Loading saved runs…')}</p>}
    {!!index?.runs.length&&<section className="panel"><label htmlFor="ra-history">{t('已保存的研究问题','Saved research questions')}</label>
      <select id="ra-history" value={run?.id||''} disabled={working} onChange={e=>{
        const id=e.target.value,token=life.current;choose(id);setRun(null);setError('');
        void loadRun(id,token).catch(x=>{if(live(token))setError(explain(x,en));});
      }}>{!run&&<option value="">—</option>}{index.runs.map(row=><option key={row.id} value={row.id}>{row.objective} · {new Date(row.updated_at).toLocaleString(en?'en':'zh-CN')}</option>)}</select>
    </section>}
    {run&&<section className="panel" aria-live="polite"><h2>{run.objective}</h2>
      <div className="ra-actions"><strong>{states[run.status]?.[en?1:0]||run.status}</strong>
        {run.status==='READY'&&!working&&<button onClick={()=>void command('continue')}>{t('继续研判','Continue')}</button>}
        {run.status==='PAUSED'&&<button disabled={working} onClick={()=>void command('resume')}>{t('恢复','Resume')}</button>}
        {['READY','PLANNING'].includes(run.status)&&<button onClick={()=>void command('pause')}>{t('暂停','Pause')}</button>}
        {['READY','PLANNING','PAUSED','RECONCILE','BLOCKED'].includes(run.status)&&<button onClick={()=>void command('revoke')}>{t('撤销本次授权','Revoke this run')}</button>}
      </div>
      {!!run.claims.length&&<div><h3>{t('研判与证据','Findings and sources')}</h3>{run.claims.map((claim,i)=><div className="ra-claim" key={i}><p>{claim.text}</p><div className="ra-sources">{refs(claim.evidence_ids)}</div></div>)}</div>}
      {!!run.plan.length&&<details open={!run.claims.length}><summary>{t('研究计划','Research plan')}</summary><ol>{run.plan.map((line,i)=><li key={i}>{line}</li>)}</ol></details>}
      {!!run.receipts.length&&<details open={!run.claims.length}><summary>{t('已查证据','Evidence consulted')} · {run.receipts.length}</summary><ol>{run.receipts.map((item,i)=><li key={i}><strong>{item.tool}</strong><p>{item.summary}</p><div className="ra-sources">{refs(item.evidence_ids)}</div></li>)}</ol></details>}
    </section>}
  </div>;
}
