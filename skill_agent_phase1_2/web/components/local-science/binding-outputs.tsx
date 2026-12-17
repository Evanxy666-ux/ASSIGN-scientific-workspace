'use client';
import {useCallback,useEffect,useRef,useState} from 'react';
import {ApiError,explain,get,post} from './api-client';
import type {Translate} from './science-types';

import {useBindingPreference} from './binding-preferences';

type Figure={title:string;caption:string;hashes:Record<string,string>};
type Snapshot={id:string;run_count:number;figure_count:number;snapshot_sha256:string;figures:Record<string,Figure>;version:string;recovered_figures?:Record<string,Figure>;recovered_template_version?:string};
type Run={id:string;ligand_name:string;seed:number|null;external_job_id:string;adapter:string;poses?:{pose_id:string}[]};
type Frame={id:string;mode:string;anchor_id:string;region_source?:string;inputs:Record<string,{label:string}>;coordinates:Record<string,string>};
type Props={base:string;study:string;t:Translate;en:boolean};

export function BindingOutputs({base,study,t,en}:Props){
  const root=base+'/binding-predictions/outputs';
  const [items,setItems]=useState<Snapshot[]>([]),[choice,setSelected]=useBindingPreference(study,'bpSnapshot','');
  const [ready,setReady]=useState(false),[opened,setOpened]=useState('');
  const [runs,setRuns]=useState<Run[]>([]),[members,setMembers]=useState<string[]>([]);
  const [frames,setFrames]=useState<Frame[]>([]),[refs,setRefs]=useState<string[]>([]),[mixedFrame,setMixedFrame]=useState('');
  const [dualRequired,setDualRequired]=useState(false),[secondId,setSecondId]=useState('');
  const [proof,setProof]=useState<{selection:string;digest:string;plip:{native:{state:string};experimental:{status:string}}}|null>(null);
  const [revisionChoice,setRevisionChoice]=useState<{id:string;value:number}|null>(null),[renderReason,setRenderReason]=useState('LAYOUT');
  const [error,setError]=useState<unknown>(null),[busy,setBusy]=useState(false);
  const action=useRef<AbortController|null>(null);
  const refresh=useCallback(async(signal:AbortSignal)=>{
    const [saved,data]=await Promise.all([get<{snapshots:Snapshot[];dual_required:boolean}>(root,signal),
      get<{predictions:{runs:Run[]}}>(base+'/binding-predictions/workspace',signal)]);
    if(signal.aborted)return;
    setItems(saved.snapshots);setDualRequired(saved.dual_required);setRuns(data.predictions.runs);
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
    setProof(null);setSecondId('');setRevisionChoice(null);setDualRequired(false);setItems([]);setRuns([]);setMembers([]);setMixedFrame('');setFrames([]);setRefs([]);setOpened('');setReady(false);setError(null);setBusy(false);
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
  const referenceId=reference&&Object.keys(reference.coordinates).find(id=>refs.includes(id));
  const partners=chosen.length===1&&reference?.mode==='GLOBAL'&&reference.anchor_id===referenceId?mixedFrames.filter(f=>
    f.mode==='POCKET'&&f.anchor_id===referenceId&&f.region_source===referenceId&&Object.keys(f.coordinates).length===2&&
    Object.keys(reference.coordinates).length===2&&Object.keys(f.coordinates).every(id=>id in reference.coordinates)):[];
  const pocket=partners.find(f=>f.id===secondId);
  const selection=[study,...members,reference?.id,pocket?.id].join('/');
  const reviewed=proof?.selection===selection?proof:null;
  async function preflight(){
    if(!reference||!referenceId||!pocket||chosen.length!==1||action.current)return;
    const controller=new AbortController();action.current=controller;setBusy(true);setProof(null);setError(null);
    try{
      const params=new URLSearchParams({run_id:chosen[0].id,experimental_pose_id:referenceId,global_id:reference.id,pocket_id:pocket.id});
      const value=await get<{snapshot_digest:string;plip:{native:{state:string};experimental:{status:string}}}>(root+'/mixed-preflight?'+params,controller.signal);
      if(!controller.signal.aborted)setProof({selection,digest:value.snapshot_digest,plip:value.plip});
    }catch(e){if(!controller.signal.aborted)setError(e);}
    finally{if(action.current===controller){action.current=null;if(!controller.signal.aborted)setBusy(false);}}
  }
  async function create(){
    if(action.current)return;
    const controller=new AbortController();action.current=controller;setBusy(true);setError(null);
    try{
      const frameScope=pocket&&reference&&reviewed?{experimental_pose_id:referenceId,frame_ids:[reference.id,pocket.id],
        reviewed_snapshot_sha256:reviewed.digest}:reference?{experimental_pose_id:referenceId,frame_id:reference.id}:{};
      const s=await post<Snapshot>(root,{run_ids:members.length?members:null,...frameScope},crypto.randomUUID(),controller.signal);
      if(!controller.signal.aborted){
        setItems(old=>[s,...old.filter(v=>v.id!==s.id)]);setSelected(s.id);
      }
    }catch(e){if(!controller.signal.aborted)setError(e);}
    finally{if(action.current===controller){action.current=null;if(!controller.signal.aborted)setBusy(false);}}
  }
  const selected=choice||items[0]?.id||'',view=items.find(s=>s.id===selected);
  const useRevision=view?.recovered_figures?(revisionChoice?.id===view.id?revisionChoice.value:2):1;
  const gallery=(useRevision===2?view?.recovered_figures:view?.figures)??{};
  const href='/api/v1'+root+'/'+selected,fmtList=['pdf','html'] as const;
  async function recover(){
    if(action.current||!view)return;
    const controller=new AbortController();action.current=controller;setBusy(true);setError(null);
    try{
      await post(root+'/'+view.id+'/render-recovery',{reason:renderReason},crypto.randomUUID(),controller.signal);
      await refresh(controller.signal);
      if(!controller.signal.aborted)setRevisionChoice({id:view.id,value:2});
    }catch(e){if(!controller.signal.aborted)setError(e);}
    finally{if(action.current===controller){action.current=null;if(!controller.signal.aborted)setBusy(false);}}
  }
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
      {view.recovered_figures&&<label>{t('渲染版本','Render revision')} <select value={useRevision} onChange={e=>{setRevisionChoice({id:view.id,value:Number(e.target.value)});setOpened('');}}><option value={1}>{t('原始导出','Original export')}</option><option value={2}>{view.recovered_template_version?t('新版导出','Updated export'):t('修复导出','Recovered export')}</option></select></label>}
      {(['summary','archive'] as const).map(k=><section className="bp-report-type" key={k}><h3>{k==='summary'?t('科研摘要','Scientific Summary'):t('证据档案','Evidence Archive')}</h3>
        {(['zh','en'] as const).map(lang=><div className="bp-report-row" key={lang}><span>{lang==='zh'?'中文':'English'}</span>
          {fmtList.map(fmt=><a key={fmt} href={href+'/'+lang+'/'+k+'/'+fmt+'?revision='+useRevision} target="_blank" rel="noreferrer" aria-label={(k==='summary'?'Scientific Summary':'Evidence Archive')+' '+lang+' '+fmt.toUpperCase()}>{fmt.toUpperCase()}</a>)}
        </div>)}</section>)}
      <a className="bp-package-link" href={href+'/package?revision='+useRevision}>{t('下载本快照科研素材包','Download snapshot evidence package')}</a>
      <a href={href+'/snapshot'}>{t('快照数据 JSON','Snapshot data · JSON')}</a>
      <SnapshotSources key={view.id} path={root+'/'+view.id} t={t} en={en}/>
      {dualRequired&&view.version==='assign.m2.2.mixed-outputs.v2'&&!view.recovered_figures&&<details><summary>{t('恢复同快照导出','Recover exports from this snapshot')}</summary>
        <select aria-label={t('展示问题','Presentation issue')} value={renderReason} onChange={e=>setRenderReason(e.target.value)}>
          {Object.entries({LAYOUT:t('排版','Layout'),FONT:t('字体','Font'),CROPPING:t('裁切','Cropping'),IMAGE:t('图件显示','Image'),DOWNLOAD:t('下载','Download'),TRANSLATION:t('译文','Translation'),DISPLAY:t('显示','Display')}).map(([k,v])=><option key={k} value={k}>{v}</option>)}</select>
        <button disabled={busy} onClick={recover}>{t('使用唯一工程重渲额度','Use the one render recovery')}</button></details>}</>}
    <details className="bp-report-generate"><summary>{t('生成新的报告','Generate new reports')}</summary>
      <div className="bp-run-picks">{runs.map(r=><label key={r.id}><input type="checkbox" checked={members.includes(r.id)}
        onChange={e=>setMembers(old=>e.target.checked?[...old,r.id]:old.filter(id=>id!==r.id))}/>{r.ligand_name} · Seed {r.seed??'—'}</label>)}</div>
      {members.length>0&&<button onClick={()=>setMembers([])}>{t('使用全部任务','Use all runs')}</button>}
      {!!mixedFrames.length&&<label>{t('实验参考结构及已保存框架','Experimental reference and saved frame')}
        <select value={reference?.id||''} onChange={e=>{setMixedFrame(e.target.value);setSecondId('');setProof(null);}}><option value="">{t('仅预测结果','Prediction results only')}</option>
        {mixedFrames.filter(f=>!dualRequired||f.mode==='GLOBAL').map(f=><option key={f.id} value={f.id}>{f.mode} · {Object.values(f.inputs).map(p=>p.label).join(' / ')}</option>)}</select></label>}
      {dualRequired&&!pocket&&<small>{!members.length?t('先勾选已登记的 Native 预测任务。','Select the registered native prediction run.'):
        !mixedFrames.some(f=>f.mode==='GLOBAL')?t('需先保存此构象与实验参考的 GLOBAL 框架。','First save a GLOBAL frame for this pose and the experimental reference.'):
        !reference?t('选择同一对构象的 GLOBAL 框架。','Choose the GLOBAL frame for this pair.'):
        !partners.length?t('需先保存同一实验锚点的 POCKET 框架。','First save a POCKET frame with the same experimental anchor.'):
        t('选择对应的 POCKET 框架后核对报告证据。','Select the matching POCKET frame to review the report evidence.')}</small>}
      {(dualRequired||partners.length>0)&&<><label>{t('同锚点 POCKET 框架','POCKET frame with the same anchor')} <select value={pocket?.id||''} onChange={e=>{setSecondId(e.target.value);setProof(null);}}>
        <option value="">{t('选择已保存框架','Select a saved frame')}</option>{partners.map(f=><option value={f.id} key={f.id}>POCKET · {Object.values(f.inputs).map(p=>p.label).join(' / ')}</option>)}</select></label>
        <button disabled={busy||!pocket} onClick={preflight}>{t('核对双框架报告证据','Review dual-frame report evidence')}</button>
        {reviewed&&<small>GLOBAL · POCKET · 3.5 / 4.0 / 4.5 / 5.0 Å · PLIP {reviewed.plip.native.state} / {reviewed.plip.experimental.status}</small>}</>}
      <button disabled={busy||(!members.length&&runs.length>24)||!runs.length||((dualRequired||!!pocket)&&!reviewed)} onClick={create}>{busy?t('正在生成…','Generating…'):t('生成科研图件和双语报告','Generate figures and bilingual reports')}</button>
    </details></aside>
    {view&&<section className="bp-gallery"><h2>{t('科研图件','Scientific figures')} · {Object.keys(gallery).length}</h2>
      <div className="bp-figure-grid">{Object.entries(gallery).map(([key,f])=><Thumb key={view.id+key} f={f} revision={useRevision} url={href+'/figures/'+key} t={t} onOpen={()=>setOpened(key)}/>)}</div>
    </section>}</div>
    {view&&opened&&gallery[opened]&&<ZoomFigure key={view.id+opened} f={gallery[opened]} revision={useRevision} url={href+'/figures/'+opened} close={()=>setOpened('')} t={t}/>}
  </section>;
}

function SnapshotSources({path,t,en}:{path:string;t:Translate;en:boolean}){
  const [opened,setOpened]=useState(false),[failure,setFailure]=useState(''),[entries,setEntries]=useState<{label:string;sha256:string;resource:string}[]>([]);
  useEffect(()=>{
    if(!opened)return;
    const ctrl=new AbortController();setFailure('');
    get<{sources:typeof entries}>(path+'/sources',ctrl.signal).then(doc=>{if(!ctrl.signal.aborted)setEntries(doc.sources);})
      .catch(e=>{if(!ctrl.signal.aborted)setFailure(explain(e,en));});
    return ()=>ctrl.abort();
  },[path,opened,en]);
  return <details onToggle={e=>setOpened(e.currentTarget.open)}><summary>{t('原始文件和对齐坐标','Original files and aligned coordinates')}</summary>
    {failure&&<p role="alert">{failure}</p>}
    {entries.map(e=><p key={e.resource}><a href={'/api/v1'+path+'/'+e.resource} download>{e.label}</a><small> SHA-256 <code>{e.sha256}</code></small></p>)}</details>;
}

function FigureLinks({f,url,revision}:{f:Figure;url:string;revision:number}){
  return <span className="bp-figure-links">{Object.keys(f.hashes).map(fmt=><a key={fmt} href={url+'/'+fmt+'?revision='+revision} download aria-label={f.title+' '+fmt.toUpperCase()}>{fmt.toUpperCase()}</a>)}</span>;
}

function Thumb({f,url,t,onOpen,revision}:{f:Figure;url:string;revision:number;t:Translate;onOpen:()=>void}){
  const host=useRef<HTMLElement>(null),[visible,setVisible]=useState(false);
  useEffect(()=>{if(!host.current)return;
    const observer=new IntersectionObserver(entries=>{if(entries.some(e=>e.isIntersecting)){setVisible(true);observer.disconnect();}},{rootMargin:'80px'});
    observer.observe(host.current);return ()=>observer.disconnect();
  },[]);
  return <figure ref={host} className="bp-figure"><button type="button" className="bp-thumb" onClick={onOpen} aria-label={t('放大：','Enlarge ')+f.title}>
    {visible&&<img decoding="async" src={url+'/png?revision='+revision} alt={f.title}/>}
  </button><figcaption><button type="button" onClick={onOpen}>{f.title}</button><FigureLinks f={f} revision={revision} url={url}/></figcaption></figure>;
}
function ZoomFigure({f,url,t,close,revision}:{f:Figure;url:string;revision:number;t:Translate;close:()=>void}){
  const ref=useRef<HTMLDialogElement>(null);
  useEffect(()=>{const el=ref.current,origin=document.activeElement as HTMLElement|null;el?.showModal();
    return ()=>{el?.close();if(origin?.isConnected)origin.focus({preventScroll:true});};},[]);
  return <dialog ref={ref} className="bp-figure-dialog" aria-labelledby="bp-figure-title" onCancel={e=>{e.preventDefault();close();}}>
    <div className="bp-dialog-heading"><h2 id="bp-figure-title">{f.title}</h2><button autoFocus onClick={close}>{t('关闭','Close')}</button></div>
    <img alt={f.title} src={url+'/png?revision='+revision}/><p>{f.caption}</p><FigureLinks f={f} revision={revision} url={url}/>
  </dialog>;
}
