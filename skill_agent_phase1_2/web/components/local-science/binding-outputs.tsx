'use client';
import {useCallback,useEffect,useRef,useState} from 'react';
import {ApiError,explain,get,post} from './api-client';
import type {Translate} from './science-types';

import {useBindingPreference} from './binding-preferences';

type Figure={title:string;caption:string;hashes:Record<string,string>};
type Snapshot={id:string;run_count:number;figure_count:number;snapshot_sha256:string;figures:Record<string,Figure>};
type Run={id:string;ligand_name:string;seed:number|null;external_job_id:string;adapter:string;poses?:{pose_id:string}[]};
type Frame={id:string;mode:string;inputs:Record<string,{label:string}>;coordinates:Record<string,string>};
type Props={base:string;study:string;t:Translate;en:boolean};

export function BindingOutputs({base,study,t,en}:Props){
  const root=base+'/binding-predictions/outputs';
  const [items,setItems]=useState<Snapshot[]>([]),[choice,setSelected]=useBindingPreference(study,'bpSnapshot','');
  const [ready,setReady]=useState(false),[opened,setOpened]=useState('');
  const [runs,setRuns]=useState<Run[]>([]),[members,setMembers]=useState<string[]>([]);
  const [frames,setFrames]=useState<Frame[]>([]),[refs,setRefs]=useState<string[]>([]),[mixedFrame,setMixedFrame]=useState('');
  const [error,setError]=useState<unknown>(null),[busy,setBusy]=useState(false);
  const action=useRef<AbortController|null>(null);
  const refresh=useCallback(async(signal:AbortSignal)=>{
    const [saved,data]=await Promise.all([get<{snapshots:Snapshot[]}>(root,signal),
      get<{predictions:{runs:Run[]}}>(base+'/binding-predictions/workspace',signal)]);
    if(signal.aborted)return;
    setItems(saved.snapshots);setRuns(data.predictions.runs);
    if(data.predictions.runs.some(r=>r.adapter==='BOLTZ_NATIVE_V1')){
      const choices=await get<{inputs:{id:string;source_type:string}[];frames:Frame[]}>(base+'/binding-predictions/alignment-inputs',signal);
      if(signal.aborted)return;
      setRefs(choices.inputs.filter(p=>p.source_type==='EXPERIMENTAL_COMPLEX').map(p=>p.id));
      setFrames(choices.frames);
    }
    setReady(true);
    setMembers(old=>old.filter(id=>data.predictions.runs.some(r=>r.id===id)));
  },[root,base]);
  useEffect(()=>{
    const controller=new AbortController();
    setItems([]);setRuns([]);setMembers([]);setMixedFrame('');setFrames([]);setRefs([]);setOpened('');setReady(false);setError(null);setBusy(false);
    refresh(controller.signal).catch(e=>{if(!controller.signal.aborted)setError(e);});
    return ()=>{controller.abort();action.current?.abort();};
  },[study,refresh]);
  const chosen=runs.filter(r=>members.includes(r.id));
  const nativePoses=new Set(chosen.flatMap(r=>r.poses?.map(p=>p.pose_id)||[]));
  const mixedFrames=chosen.length&&chosen.every(r=>r.adapter==='BOLTZ_NATIVE_V1')?frames.filter(f=>{
    const ids=Object.keys(f.coordinates);
    return ids.filter(id=>refs.includes(id)).length===1&&ids.some(id=>nativePoses.has(id))&&ids.every(id=>nativePoses.has(id)||refs.includes(id));
  }):[];
  const reference=mixedFrames.find(f=>f.id===mixedFrame);
  async function create(){
    if(action.current)return;
    const controller=new AbortController();action.current=controller;setBusy(true);setError(null);
    try{
      const s=await post<Snapshot>(root,{run_ids:members.length?members:null,...(reference?{experimental_pose_id:Object.keys(reference.coordinates).find(id=>refs.includes(id)),frame_id:reference.id}:{})},crypto.randomUUID(),controller.signal);
      if(!controller.signal.aborted){
        setItems(old=>[s,...old.filter(v=>v.id!==s.id)]);setSelected(s.id);
      }
    }catch(e){if(!controller.signal.aborted)setError(e);}
    finally{if(action.current===controller){action.current=null;if(!controller.signal.aborted)setBusy(false);}}
  }
  const selected=choice||items[0]?.id||'',view=items.find(s=>s.id===selected);
  const href='/api/v1'+root+'/'+selected,fmtList=['pdf','html'] as const;
  return <section className="bp-outputs" aria-label={t('图件与报告','Figures and reports')}>
    {error!=null&&<p role="alert">{explain(error,en)} {error instanceof ApiError?error.code:''}</p>}
    {!ready&&error==null&&<p role="status">{t('读取已保存快照…','Loading saved snapshots…')}</p>}
    {ready&&items.length>0&&choice&&!view&&<p role="status">{t('此研究中找不到所选快照，请重新选择。','This snapshot is unavailable in this study. Choose a saved snapshot.')}</p>}
    {ready&&!items.length&&<p>{t('此研究尚无已保存的图件与报告。','This study has no saved figures or reports.')}</p>}
    <div className="bp-report-layout">
    <aside className="bp-card bp-report-index"><h2>{t('已保存报告','Saved reports')}</h2>
    {items.length>1||choice&&!view?<label>{t('科研快照','Scientific snapshot')}
      <select value={view?.id||''} onChange={e=>{setSelected(e.target.value);setOpened('');}}>
        {!view&&<option value="">{t('选择已保存快照','Select saved snapshot')}</option>}
        {items.map(s=><option key={s.id} value={s.id}>{s.snapshot_sha256.slice(0,12)} · {s.run_count} {t('个任务','runs')}</option>)}</select></label>:null}
    {view&&<>
      {(['summary','archive'] as const).map(k=><section className="bp-report-type" key={k}><h3>{k==='summary'?t('科研摘要','Scientific Summary'):t('证据档案','Evidence Archive')}</h3>
        {(['zh','en'] as const).map(lang=><div className="bp-report-row" key={lang}><span>{lang==='zh'?'中文':'English'}</span>
          {fmtList.map(fmt=><a key={fmt} href={href+'/'+lang+'/'+k+'/'+fmt} target="_blank" rel="noreferrer" aria-label={(k==='summary'?'Scientific Summary':'Evidence Archive')+' '+lang+' '+fmt.toUpperCase()}>{fmt.toUpperCase()}</a>)}
        </div>)}</section>)}
      <a className="bp-package-link" href={href+'/package'}>{t('下载本快照科研素材包','Download snapshot evidence package')}</a>
      <a href={href+'/snapshot'}>{t('快照数据 JSON','Snapshot data · JSON')}</a></>}
    <details className="bp-report-generate"><summary>{t('生成新的报告','Generate new reports')}</summary>
      <div className="bp-run-picks">{runs.map(r=><label key={r.id}><input type="checkbox" checked={members.includes(r.id)}
        onChange={e=>setMembers(old=>e.target.checked?[...old,r.id]:old.filter(id=>id!==r.id))}/>{r.ligand_name} · Seed {r.seed??'—'}</label>)}</div>
      {members.length>0&&<button onClick={()=>setMembers([])}>{t('使用全部任务','Use all runs')}</button>}
      {!!mixedFrames.length&&<label>{t('实验参考结构及已保存框架','Experimental reference and saved frame')}
        <select value={reference?.id||''} onChange={e=>setMixedFrame(e.target.value)}><option value="">{t('仅预测结果','Prediction results only')}</option>
        {mixedFrames.map(f=><option key={f.id} value={f.id}>{f.mode} · {Object.values(f.inputs).map(p=>p.label).join(' / ')}</option>)}</select></label>}
      <button disabled={busy||(!members.length&&runs.length>24)||!runs.length} onClick={create}>{busy?t('正在生成…','Generating…'):t('生成科研图件和双语报告','Generate figures and bilingual reports')}</button>
    </details></aside>
    {view&&<section className="bp-gallery"><h2>{t('科研图件','Scientific figures')} · {Object.keys(view.figures).length}</h2>
      <div className="bp-figure-grid">{Object.entries(view.figures).map(([key,f])=><Thumb key={view.id+key} f={f} url={href+'/figures/'+key} t={t} onOpen={()=>setOpened(key)}/>)}</div>
    </section>}</div>
    {view&&opened&&view.figures[opened]&&<ZoomFigure key={view.id+opened} f={view.figures[opened]} url={href+'/figures/'+opened} close={()=>setOpened('')} t={t}/>}
  </section>;
}

function FigureLinks({f,url}:{f:Figure;url:string}){
  return <span className="bp-figure-links">{Object.keys(f.hashes).map(fmt=><a key={fmt} href={url+'/'+fmt} download aria-label={f.title+' '+fmt.toUpperCase()}>{fmt.toUpperCase()}</a>)}</span>;
}

function Thumb({f,url,t,onOpen}:{f:Figure;url:string;t:Translate;onOpen:()=>void}){
  const host=useRef<HTMLElement>(null),[visible,setVisible]=useState(false);
  useEffect(()=>{if(!host.current)return;
    const observer=new IntersectionObserver(entries=>{if(entries.some(e=>e.isIntersecting)){setVisible(true);observer.disconnect();}},{rootMargin:'80px'});
    observer.observe(host.current);return ()=>observer.disconnect();
  },[]);
  return <figure ref={host} className="bp-figure"><button type="button" className="bp-thumb" onClick={onOpen} aria-label={t('放大：','Enlarge ')+f.title}>
    {visible&&<img decoding="async" src={url+'/png'} alt={f.title}/>}
  </button><figcaption><button type="button" onClick={onOpen}>{f.title}</button><FigureLinks f={f} url={url}/></figcaption></figure>;
}
function ZoomFigure({f,url,t,close}:{f:Figure;url:string;t:Translate;close:()=>void}){
  const ref=useRef<HTMLDialogElement>(null);
  useEffect(()=>{const el=ref.current,origin=document.activeElement as HTMLElement|null;el?.showModal();
    return ()=>{el?.close();if(origin?.isConnected)origin.focus({preventScroll:true});};},[]);
  return <dialog ref={ref} className="bp-figure-dialog" aria-labelledby="bp-figure-title" onCancel={e=>{e.preventDefault();close();}}>
    <div className="bp-dialog-heading"><h2 id="bp-figure-title">{f.title}</h2><button autoFocus onClick={close}>{t('关闭','Close')}</button></div>
    <img alt={f.title} src={url+'/png'}/><p>{f.caption}</p><FigureLinks f={f} url={url}/>
  </dialog>;
}
