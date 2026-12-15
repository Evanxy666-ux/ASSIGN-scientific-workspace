'use client';
import Link from 'next/link';
import {useEffect,useRef,useState} from 'react';
import {ApiError,explain,get,post} from './api-client';
import {BudgetLine,CredentialLabel,type Budget,type CredentialStatus} from './assistant-budget';
import {EvidenceLinks} from './evidence-links';
import {CloudBoltzPlanCard} from './cloud-boltz-plan-card';
import {scopedDate} from './navigation';

export const starterQuestions=[
  ['检查当前研究的任务进度，说明哪些步骤需要处理。','Check the current study’s progress and identify any steps needing attention.'],
  ['当前有哪些研究证据支持候选分子的结合预测，还缺什么？','What evidence supports the candidates’ predicted binding, and what is missing?'],
  ['核对当前研究已有的 4.0 Å 接触比较，说明依据、限制和下一步。','Review existing 4.0 Å contact comparisons, their sources, limits and next steps.'],
];
type Row={id:string;study_id:string;objective:string;status:string;updated_at:string;provenance_badge?:string;is_archived_m23?:boolean};
type Evidence={id:string;label:string;href:string;kind?:string;threshold?:number;sha256?:string;statements?:string[]};
type Claim={text:string;refs?:string[]};
type Detail=Row&{reason?:string;dataset_version:string;platform_preload:Record<string,unknown>;model_selected_tools:{tool:string;reason?:string;arguments?:unknown}[];
  actual_observations:{tool:string;registration_status?:string;summary?:string;evidence?:Evidence[]}[];final_judgment?:{claims?:Claim[];limitations?:(string|Claim)[];next_step?:string};
  action_audit?:Record<string,unknown>&{target_options?:{label?:string;job_id?:string;left_pose_id?:string;right_pose_id?:string;left?:string;right?:string}[]};accounting?:Record<string,unknown>;allow_local_action:boolean;side_effects_used:number;checkpoint:number};
type Index={auth_mode:string;provider_ready:boolean;active_run_id?:string;runs:Row[];cny_budget:Budget};
const live=(s?:string)=>s==='READY'||s==='RUNNING';
const states:Record<string,[string,string]>={READY:['准备中','Ready'],RUNNING:['正在分析','Running'],COMPLETE:['已完成','Completed'],BLOCKED:['受限','Blocked'],AWAIT_HUMAN:['待确认对象','Select an object'],RECONCILE:['调用待对账','Reconciliation pending'],CANCELLED:['已停止','Cancelled'],FAILED:['执行失败','Failed']};
const toolsZh:Record<string,string>={inspect_study_progress:'核对研究进度',inspect_jobs_and_registrations:'核对任务与结果登记',read_study_candidates_and_screens:'读取筛选与母体',read_binding_predictions:'读取预测与 Seed 来源',read_contact_comparisons:'读取接触比较与拟合',read_saved_reports:'读取已保存报告',read_admet_and_syncraft:'读取 ADMET 与 SynCraft',recover_interrupted_registration:'恢复结果登记',ensure_heavy_atom_distance_comparison:'核对或补齐接触比较',readback:'读回同一任务结果',finish:'提交最终判断'};
function toolName(name:string,en:boolean){return en?name:(toolsZh[name]||name);}
function pick(id:string){const u=new URL(location.href);for(const k of ['mode','agentRun','projectRun','goal','agentCase','prefill'])u.searchParams.delete(k);u.searchParams.set('assistantRun',id);history.replaceState(history.state,'',u);}
function requested(){const p=new URLSearchParams(location.search);return p.get('assistantRun')||p.get('projectRun')||p.get('agentRun')||'';}
function initialText(en:boolean){if(typeof location==='undefined')return '';const i=Number(new URLSearchParams(location.search).get('prefill')??-1);return starterQuestions[i]?.[Number(en)]||'';}
export default function UnifiedAssistant({study,en}:{study:string;en:boolean}){
 const t=(zh:string,eng:string)=>en?eng:zh;
 const api='/researches/'+encodeURIComponent(study)+'/cpu/assistant';
 const [index,setIndex]=useState<Index|null>(null),[id,setId]=useState(''),[run,setRun]=useState<Detail|null>(null),[text,setText]=useState(()=>initialText(en));
 const [permit,setPermit]=useState(false),[busy,setBusy]=useState(false),[notice,setNotice]=useState(''),[error,setError]=useState(''),[showAudit,setShowAudit]=useState(false);
 const [fresh,setFresh]=useState(''),[seq,refresh]=useState(0);
 const [credential,setCredential]=useState<CredentialStatus|null>(null),[replacing,setReplacing]=useState(false);
 const input=useRef<HTMLInputElement>(null),lock=useRef(false),mounted=useRef(true);
 useEffect(()=>{mounted.current=true;return()=>{mounted.current=false;};},[]);
 useEffect(()=>{const c=new AbortController();get<Index>(api,c.signal).then(item=>{
   if(c.signal.aborted)return;setIndex(item);setId(old=>old||requested()||item.active_run_id||item.runs[0]?.id||'');
 }).catch(e=>{if(!c.signal.aborted)setError(explain(e,en));});
 get<CredentialStatus>('/providers/deepseek/status',c.signal).then(item=>{if(!c.signal.aborted)setCredential(item);})
   .catch(e=>{if(!c.signal.aborted)setError(explain(e,en));});
 return()=>c.abort();},[api,en,seq]);
 useEffect(()=>{if(!id)return;const c=new AbortController();let timer:ReturnType<typeof setTimeout>;
   async function read(){try{const d=await get<Detail>(api+'/runs/'+encodeURIComponent(id),c.signal);
       if(c.signal.aborted)return;if(d.id!==id||d.study_id!==study)throw Error('STUDY_SCOPE_MISMATCH');setRun(d);
       if(live(d.status))timer=setTimeout(read,1000);else refresh(v=>v+1);
     }catch(e){if(!c.signal.aborted){setRun(null);setError(explain(e,en));}}}
   setRun(null);setShowAudit(false);void read();return()=>{clearTimeout(timer);c.abort();};},[api,id,study,en]);
 async function action(fn:()=>Promise<void>){if(lock.current)return;lock.current=true;setBusy(true);setError('');
   try{await fn();}catch(e){if(mounted.current)setNotice('');if(mounted.current)setError(e instanceof ApiError?explain(e,en):t('连接中断。请重开本研究核对已登记的分析记录。','Connection interrupted. Reopen this study to check its saved runs.'));}
   finally{lock.current=false;if(mounted.current){setBusy(false);refresh(v=>v+1);}}}
 function submit(){if(!index?.provider_ready||!text.trim()||busy||live(run?.status))return;
   const body={objective:text.trim(),allow_local_action:permit},signature=JSON.stringify(body);

   setNotice(t('正在提交，等待本机服务确认…','Submitting to the local service…'));
   void action(async()=>{const digest=await crypto.subtle.digest('SHA-256',new TextEncoder().encode(signature));
     const slot='assign.assistant.pending.'+study+'.'+Array.from(new Uint8Array(digest),n=>n.toString(16).padStart(2,'0')).join('');
     const key=sessionStorage.getItem(slot)||crypto.randomUUID();
     sessionStorage.setItem(slot,key);
     const created=await post<Row>(api+'/runs',body,key);
     if(!mounted.current)return;if(!created.id)throw Error('MISSING_RUN');
     sessionStorage.removeItem(slot);pick(created.id);setFresh(created.id);setId(created.id);setNotice(t('已登记本次问题','Question accepted'));});}
 const visible=run?.id===id?run:null;
 const sources=visible?.actual_observations.flatMap(o=>o.evidence||[])||[];
 function sourceLink(e:Evidence){if(!visible)return null;return <EvidenceLinks key={e.href} studyId={study} runId={visible.id}
   agentKind="assistant" datasetVersion={visible.dataset_version} view={visible.is_archived_m23?'archive':'live'} source={e} en={en}/>;}
 return <div className="research-agent">
  <CloudBoltzPlanCard study={study} en={en} compact/>

  <section className="panel" data-private="credentials"><h2>{t('本机 DeepSeek 密钥与预算','Local DeepSeek key and budget')}</h2>
    {credential?.configured&&<div className="actions">
      <CredentialLabel status={credential} en={en}/>
      <button disabled={busy} onClick={()=>setReplacing(value=>!value)}>{replacing?t('取消更换','Cancel replacement'):t('更换 Key','Replace key')}</button>
      <button disabled={busy} onClick={()=>{if(window.confirm(t('彻底清除本机保存的 DeepSeek Key？','Clear the DeepSeek key saved on this computer?'))){
        void action(async()=>{setCredential(await post<CredentialStatus>('/providers/deepseek/clear',{},crypto.randomUUID()));setReplacing(false);});
      }}}>{t('彻底清除','Clear saved key')}</button>
    </div>}
    {(!credential?.configured||replacing)&&<>
      <label>DeepSeek API Key<input ref={input} type="password" autoComplete="off" spellCheck={false} maxLength={255}/></label>
      {credential?.storage_mode==='LOCAL_DPAPI_PERSISTENT'&&<p><small>{t('使用当前 Windows 账户加密保存，重启后可继续使用。','Encrypted under the current Windows account and available after restart.')}</small></p>}
      <button disabled={busy||!credential} onClick={()=>void action(async()=>{const key=input.current?.value.trim();if(!key)return;
        if(input.current)input.current.value='';
        setCredential(await post<CredentialStatus>('/providers/deepseek/configure',{key},crypto.randomUUID()));
        setReplacing(false);})}>{credential?.storage_mode==='LOCAL_DPAPI_PERSISTENT'?t('保存并记住本机 Key','Save key on this computer'):t('保存本次会话','Save session key')}</button>
    </>}
    {index?.cny_budget&&<BudgetLine budget={index.cny_budget} en={en}/>}
  </section>
  <section className="panel"><h2>{t('本次问题','Research question')}</h2><div className="actions">{starterQuestions.map((prompt,i)=><button key={prompt[0]} onClick={()=>setText(prompt[Number(en)])}>{[t('检查任务进度','Study progress'),t('核对研究证据','Review evidence'),t('核对接触比较','Contact comparison')][i]}</button>)}</div>
    <label>{t('研究问题','Question')}<textarea value={text} onChange={e=>setText(e.target.value)} maxLength={1200}/></label>
    <label><input type="checkbox" checked={permit} onChange={e=>setPermit(e.target.checked)}/>{t('允许本次绑定具体任务或构象配对，执行至多一次登记恢复、距离派生或补算。有歧义时先确认对象。','Allow one scoped registration recovery, distance derivation or calculation. Ambiguous objects require confirmation.')}</label>
    <button className="primary" disabled={!index?.provider_ready||!!index.active_run_id||busy||!text.trim()} onClick={submit}>{t('开始分析','Start analysis')}</button>
    {!index?.provider_ready&&index&&<p>{t('请先在上方保存本机 Key，然后提交新问题。','Save a local key above to submit a new question.')}</p>}
    {index?.active_run_id&&<button onClick={()=>{pick(index.active_run_id!);setId(index.active_run_id!);}}>{t('查看进行中的分析','View active analysis')}</button>}
    <span role="status" aria-live="polite">{busy&&!error?notice:!error?notice:''}</span>{error&&<p role="alert">{error}</p>}
  </section>
  {visible&&!busy&&<section className="panel" aria-label={t('分析结果','Analysis result')}><p className={'ra-badge '+(visible.is_archived_m23?'ra-archive':'ra-current')}>{visible.is_archived_m23?visible.provenance_badge:visible.id===fresh?t('本次结果','Current result'):t('已保存记录','Saved run')} · {states[visible.status]?.[Number(en)]||visible.status} · {scopedDate(visible.updated_at,en)}</p><h2>{visible.objective}</h2>
    {!!visible.reason&&<p>{visible.reason}</p>}
    {live(visible.status)&&<button disabled={busy} onClick={()=>void action(async()=>{await post(api+'/runs/'+id+'/cancel',{},crypto.randomUUID());setNotice(t('已请求停止后续步骤','Stop requested'));})}>{t('停止分析','Stop analysis')}</button>}
    <h3>{t('最终判断','Final judgment')}</h3>
    {visible.final_judgment?.claims?.map((c,i)=><div key={i}><p>{c.text}</p>{c.refs?.map(ref=>{const e=sources.find(x=>x.id===ref);return e?sourceLink(e):null;})}</div>)}
    {visible.final_judgment?.limitations?.map((s,i)=><div key={i}><p>{typeof s==='string'?s:s.text}</p>{typeof s!=='string'&&s.refs?.map(ref=>{const e=sources.find(x=>x.id===ref);return e?sourceLink(e):null;})}</div>)}{visible.final_judgment?.next_step&&<p>{t('下一步','Next step')} · {visible.final_judgment.next_step}</p>}
    <details><summary>{t('① 平台预读 · 仅供定位','① Platform inventory · context only')}</summary><pre>{JSON.stringify(visible.platform_preload,null,2)}</pre></details>
    <h3>{t('② 模型主动选择的工具','② Tools selected by the model')}</h3>{visible.model_selected_tools.map((d,i)=><p key={i}>{i+1}. {toolName(d.tool,en)} · {d.reason}</p>)}
    <h3>{t('③ 实际观察与来源','③ Observations and sources')}</h3>{visible.actual_observations.map((o,i)=><div key={i}><strong>{toolName(o.tool,en)}</strong><p>{o.summary}</p>{o.registration_status==='VERIFIED_HEALTHY'&&<p>{t('无需恢复（登记正常）','No recovery needed · registration verified')}</p>}{o.evidence?.map(sourceLink)}</div>)}
    <details><summary>{t('④ 判断、动作和费用','④ Decision, actions and cost')}</summary><p>{t('本地动作','Local actions')} {visible.side_effects_used} / 1</p>
     <pre>{JSON.stringify({action:visible.action_audit,cost:visible.accounting},null,2)}</pre></details>
    {visible.status==='RECONCILE'?<div className="actions"><button onClick={()=>void navigator.clipboard.writeText(visible.objective)}>{t('复制问题','Copy question')}</button><button onClick={()=>setShowAudit(!showAudit)}>{t('查看对账状态','View reconciliation')}</button></div>:
    (visible.status==='AWAIT_HUMAN'||(['BLOCKED','CANCELLED'].includes(visible.status)&&visible.side_effects_used===0&&!visible.action_audit?.pending&&Array.isArray(visible.accounting?.calls)&&visible.accounting.calls.length===0))&&<button onClick={()=>{setText(visible.objective);setPermit(false);}}>{t('以此问题重新发起','Use this question again')}</button>}
    {visible.status==='AWAIT_HUMAN'&&visible.action_audit?.target_options?.map((opt,i)=><button key={i} onClick={()=>{
      const target=opt.job_id?[opt.job_id]:[opt.left_pose_id,opt.right_pose_id].filter(Boolean);
      setText(visible.objective+'\n'+t('指定对象','Selected object')+' '+target.join(' / '));setPermit(false);
    }}>{opt.label||[opt.left,opt.right].filter(Boolean).join(' / ')||t('选择对象','Select object')}</button>)}
    {showAudit&&<pre>{JSON.stringify(visible.accounting,null,2)}</pre>}
  </section>}
  {index&&<section className="panel"><h2>{t('历史分析记录','Saved analyses')}</h2>{index.runs.map(r=><p key={r.id}><Link href={'/research-agent?'+new URLSearchParams({study,assistantRun:r.id})} onClick={e=>{if(e.ctrlKey||e.metaKey||e.shiftKey||e.altKey)return;e.preventDefault();pick(r.id);setNotice('');setError('');setId(r.id);}}>{r.objective}</Link> · {r.provenance_badge||states[r.status]?.[Number(en)]||r.status}</p>)}</section>}
 </div>;
}
