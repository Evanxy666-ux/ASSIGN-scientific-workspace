'use client';
import {useCallback,useEffect,useRef,useState} from 'react';
import {get,post,explain} from './api-client';
import type {Translate} from './science-types';

type Job={id:string;status:string};
type Receipt={job_id:string;stages?:{reason?:string}[]};
type Catalog={jobs:Job[];receipts:Receipt[]};
export function BindingJobs({base,t,en}:{base:string;t:Translate;en:boolean}){
  const endpoint=base+'/binding-predictions/analysis-jobs';
  const [catalog,setCatalog]=useState<Catalog|null>(null),[error,setError]=useState(''),[revision,refresh]=useState(0),[busy,setBusy]=useState('');
  const pending=useRef<AbortController|null>(null);
  useEffect(()=>{const c=new AbortController();let timer:ReturnType<typeof setTimeout>|undefined;
    async function update(){try{const r=await get<Catalog>(endpoint,c.signal);if(c.signal.aborted)return;setCatalog(r);setError('');
      if(r.jobs.some(j=>['RUNNING','QUEUED'].includes(j.status)))timer=setTimeout(update,2500);
    }catch(e){if(!c.signal.aborted)setError(explain(e,en));}}
    void update();return ()=>{c.abort();clearTimeout(timer);};
  },[endpoint,en,revision]);
  useEffect(()=>()=>{pending.current?.abort();},[]);
  const action=useCallback(async(id:string,operation:'cancel'|'resume')=>{
    if(pending.current)return;const c=new AbortController();pending.current=c;setBusy(id);
    try{await post(endpoint+'/'+id+'/'+operation,{},crypto.randomUUID(),c.signal);if(!c.signal.aborted)refresh(n=>n+1);}
    catch(e){if(!c.signal.aborted)setError(explain(e,en));}
    finally{if(pending.current===c){pending.current=null;if(!c.signal.aborted)setBusy('');}}
  },[endpoint,en]);
  const labels:Record<string,string>={COMPLETED:t('已完成','Completed'),PARTIAL:t('部分完成','Partial'),FAILED:t('失败','Failed'),RUNNING:t('分析中','Running'),QUEUED:t('已排队','Queued'),CANCELLED:t('已取消','Cancelled'),INTERRUPTED:t('已中断','Interrupted')};
  return <section className="bp-card"><h2>{t('分析任务','Analysis tasks')}</h2>
    {error&&<p role="alert">{error} <button onClick={()=>refresh(n=>n+1)}>{t('重试','Retry')}</button></p>}
    {!catalog&&!error&&<p role="status">{t('读取中','Loading')}</p>}
    {catalog&&!catalog.jobs.length&&<p>{t('当前研究尚无分析任务。','No analysis tasks in this study.')}</p>}
    {catalog?.jobs.map(job=>{const active=['QUEUED','RUNNING'].includes(job.status),end=catalog.receipts.find(r=>r.job_id===job.id);
      const limits=end?.stages?.filter(s=>s.reason).map(s=>s.reason);
      return <div className="bp-job" key={job.id}><strong>{labels[job.status]||job.status}</strong>
        {active&&<button disabled={!!busy} onClick={()=>void action(job.id,'cancel')}>{t('取消分析','Cancel analysis')}</button>}
        {!active&&job.status!=='COMPLETED'&&<button disabled={!!busy} onClick={()=>void action(job.id,'resume')}>{t('恢复分析','Resume analysis')}</button>}
        {!!limits?.length&&<details><summary>{t('阶段限制','Stage limitations')}</summary>{limits.join(' · ')}</details>}
      </div>;})}
  </section>;
}
