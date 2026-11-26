'use client';
import {useCallback,useEffect,useRef,useState} from 'react';
import {ApiError,explain,get,post} from './api-client';
import type {Translate} from './science-types';

type Figure={title:string;caption:string;hashes:Record<string,string>};
type Snapshot={id:string;run_count:number;figure_count:number;snapshot_sha256:string;figures:Record<string,Figure>};
type Run={id:string;ligand_name:string;seed:number|null;external_job_id:string};
type Props={base:string;study:string;t:Translate;en:boolean};

export function BindingOutputs({base,study,t,en}:Props){
  const root=base+'/binding-predictions/outputs';
  const [items,setItems]=useState<Snapshot[]>([]),[selected,setSelected]=useState('');
  const [runs,setRuns]=useState<Run[]>([]),[members,setMembers]=useState<string[]>([]);
  const [error,setError]=useState<unknown>(null),[busy,setBusy]=useState(false);
  const action=useRef<AbortController|null>(null);
  const refresh=useCallback(async(signal:AbortSignal)=>{
    const [saved,data]=await Promise.all([get<{snapshots:Snapshot[]}>(root,signal),
      get<{predictions:{runs:Run[]}}>(base+'/binding-predictions/workspace',signal)]);
    if(signal.aborted)return;
    setItems(saved.snapshots);setRuns(data.predictions.runs);
    setSelected(old=>saved.snapshots.some(s=>s.id===old)?old:(saved.snapshots[0]?.id||''));
    setMembers(old=>old.filter(id=>data.predictions.runs.some(r=>r.id===id)));
  },[root,base]);
  useEffect(()=>{
    const controller=new AbortController();
    setItems([]);setRuns([]);setMembers([]);setSelected('');setError(null);setBusy(false);
    refresh(controller.signal).catch(e=>{if(!controller.signal.aborted)setError(e);});
    return ()=>{controller.abort();action.current?.abort();};
  },[study,refresh]);
  async function create(){
    if(action.current)return;
    const controller=new AbortController();action.current=controller;setBusy(true);setError(null);
    try{
      const s=await post<Snapshot>(root,{run_ids:members.length?members:null},crypto.randomUUID(),controller.signal);
      if(!controller.signal.aborted){
        setItems(old=>[s,...old.filter(v=>v.id!==s.id)]);setSelected(s.id);
      }
    }catch(e){if(!controller.signal.aborted)setError(e);}
    finally{if(action.current===controller){action.current=null;if(!controller.signal.aborted)setBusy(false);}}
  }
  const view=items.find(s=>s.id===selected);
  const href='/api/v1'+root+'/'+selected;
  return <section aria-label={t('科研图件与报告','Figures and reports')}>
    <h3>{t('科研图件与报告','Figures and reports')}</h3>
    <details><summary>{t('选择报告中的预测任务','Select prediction runs')} ({members.length||runs.length})</summary>
      {runs.map(r=><label key={r.id} style={{display:'block'}}><input type="checkbox" checked={members.includes(r.id)}
        onChange={e=>setMembers(old=>e.target.checked?[...old,r.id]:old.filter(id=>id!==r.id))}/>
        {r.ligand_name} · Seed {r.seed??'—'} · {r.external_job_id}</label>)}
      {members.length>0&&<button type="button" onClick={()=>setMembers([])}>{t('使用全部任务','Use all runs')}</button>}
    </details>
    <button type="button" disabled={busy||(!members.length&&runs.length>24)||runs.length===0} onClick={create}>
      {busy?t('正在生成…','Generating…'):t('生成科研图件和双语报告','Generate figures and bilingual reports')}</button>
    {error!=null&&<p role="alert">{explain(error,en)} {error instanceof ApiError?error.code:''}</p>}
    {items.length>0&&<label> {t('科研快照','Scientific snapshot')} <select value={selected} onChange={e=>setSelected(e.target.value)}>
      {items.map(s=><option key={s.id} value={s.id}>{s.snapshot_sha256.slice(0,12)} · {s.run_count} {t('个预测任务','prediction runs')}</option>)}</select></label>}
    {view&&<>
      <table><thead><tr><th>{t('报告','Report')}</th><th>中文</th><th>English</th></tr></thead>
      <tbody>{(['summary','archive'] as const).map(k=><tr key={k}><td>{k==='summary'?t('科研摘要','Scientific Summary'):t('证据档案','Evidence Archive')}</td>
        {(['zh','en'] as const).map(lang=><td key={lang}>{(['html','pdf'] as const).map(fmt=><span key={fmt}>
          <a href={href+'/'+lang+'/'+k+'/'+fmt} target="_blank" rel="noreferrer">{fmt.toUpperCase()}</a>{' '}</span>)}</td>)}</tr>)}</tbody></table>
      <p><a href={href+'/snapshot'}>{t('快照 JSON','Snapshot JSON')}</a>{' · '}<a href={href+'/package'}>{t('下载图件与证据包','Download figures and evidence')}</a></p>
      {Object.entries(view.figures).map(([name,f])=><figure key={name}>
        <img src={href+'/figures/'+name+'/png'} alt={f.title} loading="lazy" style={{width:'min(100%,860px)',height:'auto'}}/>
        <figcaption>{f.caption}{' '}{Object.keys(f.hashes).map(fmt=><span key={fmt}><a href={href+'/figures/'+name+'/'+fmt}>{fmt.toUpperCase()}</a>{' '}</span>)}</figcaption>
      </figure>)}
    </>}
  </section>;
}

