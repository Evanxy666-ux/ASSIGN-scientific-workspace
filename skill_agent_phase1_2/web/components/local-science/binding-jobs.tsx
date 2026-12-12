'use client';
import {useCallback,useEffect,useRef,useState} from 'react';
import {get,post,explain} from './api-client';
import type {Translate} from './science-types';

type Job={id:string;status:string};
type Run={id?:string;adapter?:string;ligand_name?:string;poses?:{pose_id:string;sample_index:number}[]};
type Pose={id:string;source_type?:string;label:string};
type Receipt={job_id:string;stages?:{reason?:string;status?:string;method?:string;result?:string;pairs?:string[]}[]};
type Catalog={jobs:Job[];receipts:Receipt[]};
export function BindingJobs({base,t,en,runs}:{base:string;t:Translate;en:boolean;runs:Run[]}){
  const endpoint=base+'/binding-predictions/analysis-jobs';
  const [catalog,setCatalog]=useState<Catalog|null>(null),[error,setError]=useState(''),[revision,refresh]=useState(0),[busy,setBusy]=useState('');
  const [poses,setPoses]=useState<Pose[]>([]),[first,setFirst]=useState(''),[second,setSecond]=useState('');
  const [extra,setExtra]=useState<string[]>([]);
  const [method,setMethod]=useState('HEAVY_ATOM_DISTANCE');
  const nativeRuns=runs.filter(r=>r.id&&r.adapter==='BOLTZ_NATIVE_V1');
  const runFor=(pose:string)=>nativeRuns.find(r=>r.poses?.some(p=>p.pose_id===pose));
  const options=poses.filter(p=>p.source_type==='M2_STANDARD_BOLTZ'&&runFor(p.id));
  const other=poses.filter(p=>p.id!==first&&(p.source_type==='EXPERIMENTAL_COMPLEX'||options.includes(p)));
  useEffect(()=>{
    const controller=new AbortController();setFirst('');setSecond('');setExtra([]);setPoses([]);
    if(nativeRuns.length)void get<{inputs:Pose[]}>(base+'/binding-predictions/alignment-inputs',controller.signal)
      .then(v=>{if(!controller.signal.aborted)setPoses(v.inputs);})
      .catch(e=>{if(!controller.signal.aborted)setError(explain(e,en));});
    return ()=>controller.abort();
  },[base,en,nativeRuns.length]);
  const pending=useRef<AbortController|null>(null);
  useEffect(()=>{const c=new AbortController();let timer:ReturnType<typeof setTimeout>|undefined;
    async function update(){try{const r=await get<Catalog>(endpoint,c.signal);if(c.signal.aborted)return;setCatalog(r);setError('');
      if(r.jobs.some(j=>['RUNNING','QUEUED'].includes(j.status)))timer=setTimeout(update,2500);
    }catch(e){if(!c.signal.aborted)setError(explain(e,en));}}
    void update();return ()=>{c.abort();clearTimeout(timer);};
  },[endpoint,en,revision,nativeRuns.length]);
  useEffect(()=>()=>{pending.current?.abort();},[]);
  const action=useCallback(async(id:string,operation:'cancel'|'resume')=>{
    if(pending.current)return;const c=new AbortController();pending.current=c;setBusy(id);
    try{await post(endpoint+'/'+id+'/'+operation,{},crypto.randomUUID(),c.signal);if(!c.signal.aborted)refresh(n=>n+1);}
    catch(e){if(!c.signal.aborted)setError(explain(e,en));}
    finally{if(pending.current===c){pending.current=null;if(!c.signal.aborted)setBusy('');}}
  },[endpoint,en]);
  async function start(){
    const left=runFor(first),right=runFor(second);
    if(!left?.id||pending.current)return;
    const c=new AbortController();pending.current=c;setBusy('new');setError('');
    try{
      const job=await post<{status:string;reason?:string}>(endpoint,{run_ids:Array.from(new Set([left.id,...(right?.id?[right.id]:[]),...extra.map(p=>runFor(p)!.id!)])),
        pose_ids:[first,...(right?[second]:[]),...extra],reference_pose_id:second&&!right?second:null,methods:[method]},crypto.randomUUID(),c.signal);
      if(!c.signal.aborted){if(job.reason)setError(job.reason);refresh(n=>n+1);}
    }catch(e){if(!c.signal.aborted)setError(explain(e,en));}
    finally{if(pending.current===c){pending.current=null;if(!c.signal.aborted)setBusy('');}}
  }
  const labels:Record<string,string>={WAITING_CPU:t('等待本地 CPU，可恢复','Waiting for local CPU · resume available'),COMPLETED:t('已完成','Completed'),PARTIAL:t('部分完成','Partial'),FAILED:t('失败','Failed'),RUNNING:t('分析中','Running'),QUEUED:t('已排队','Queued'),CANCELLED:t('已取消','Cancelled'),INTERRUPTED:t('已中断','Interrupted')};
  return <section className="bp-card"><h2>{t('分析任务','Analysis tasks')}</h2>
    {!!options.length&&<details><summary>{t('原生构象分析及比较','Native pose analysis and comparison')}</summary>
      <label>{t('原生构象','Native pose')} <select value={first} onChange={e=>{setFirst(e.target.value);setSecond('');setExtra([]);}}><option value="">{t('请选择','Select')}</option>
        {options.map(p=><option key={p.id} value={p.id}>{p.label} · {runFor(p.id)?.poses?.find(q=>q.pose_id===p.id)?.sample_index}</option>)}</select></label>
      <label>{t('比较对象','Compare with')} <select value={second} onChange={e=>{setSecond(e.target.value);setExtra([]);}}><option value="">{t('仅当前构象','Single pose')}</option>
        {other.map(p=><option key={p.id} value={p.id}>{p.label} · {p.source_type==='EXPERIMENTAL_COMPLEX'?t('实验结构','Experimental'):t('原生预测','Native prediction')}</option>)}</select></label>
      {first&&second&&<fieldset><legend>{t('加入更多原生构象（共 2–4 个）','Add native poses (2–4 total)')}</legend>{options.filter(p=>p.id!==first&&p.id!==second).map(p=><label key={p.id}><input type="checkbox" disabled={!extra.includes(p.id)&&extra.length>=2} checked={extra.includes(p.id)} onChange={e=>setExtra(v=>e.target.checked?[...v,p.id]:v.filter(i=>i!==p.id))}/>{p.label}</label>)}</fieldset>}
      <label>{t('方法','Method')} <select value={method} onChange={e=>setMethod(e.target.value)}><option value="HEAVY_ATOM_DISTANCE">{t('重原子距离','Heavy-atom distance')}</option><option value="PLIP_CHEMICAL">PLIP</option></select></label>
      <button disabled={!!busy||!first} onClick={()=>void start()}>{t('执行合格分析','Run eligible analysis')}</button></details>}
    {error&&<p role="alert">{error} <button onClick={()=>refresh(n=>n+1)}>{t('重试','Retry')}</button></p>}
    {!catalog&&!error&&<p role="status">{t('读取中','Loading')}</p>}
    {catalog&&!catalog.jobs.length&&<p>{t('当前研究尚无分析任务。','No analysis tasks in this study.')}</p>}
    {catalog?.jobs.map(job=>{const active=['QUEUED','RUNNING'].includes(job.status),end=catalog.receipts.find(r=>r.job_id===job.id);
      const limits=end?.stages?.filter(s=>s.reason).map(s=>s.reason);
      const results=end?.stages?.filter(s=>s.result&&s.status!=='EXISTING_EXPERIMENTAL_RESULT')||[];
      return <div className="bp-job" key={job.id}><strong>{labels[job.status]||job.status}</strong>
        {active&&<button disabled={!!busy} onClick={()=>void action(job.id,'cancel')}>{t('取消分析','Cancel analysis')}</button>}
        {!active&&job.status!=='COMPLETED'&&<button disabled={!!busy} onClick={()=>void action(job.id,'resume')}>{t('恢复分析','Resume analysis')}</button>}
        {!!results.length&&<details><summary>{t('已保存的分析结果','Saved method results')}</summary>
          {results.map(s=><div key={s.result}><a href={'/api/v1'+endpoint+'/results/analysis/'+s.result} target="_blank" rel="noreferrer">{s.method} · JSON</a></div>)}</details>}
        {!!limits?.length&&<details><summary>{t('阶段限制','Stage limitations')}</summary>{limits.join(' · ')}</details>}
      </div>;})}
  </section>;
}
