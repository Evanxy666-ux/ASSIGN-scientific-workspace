'use client';
import {useId,useState} from 'react';
import type {Translate} from './science-types';
import styles from './comparison.module.css';

export type Entry={id:string;name:string;role:string;grade:string;source:string;reference_id?:string;identity_hash?:string;
  full_inchikey?:string;comparison_methods?:string[];historical_alias?:boolean;selection_key?:string;recovery_source?:{namespace:string;public_id:string}|null};

const roleLabels:Record<string,[string,string]>={
  REFERENCE:['参考物','Reference'],PARENT:['母体','Parent'],CANDIDATE:['候选','Candidate'],
  DERIVATIVE:['衍生物','Derivative'],SCREEN_INPUT:['筛选输入','Screening input'],USER_PROVIDED:['用户提供','User-provided'],
  UNSCREENED:['未筛选','Unscreened'],TECHNICAL_TEST:['技术验证','Technical test'],LITERATURE_DERIVED:['文献分子','From literature'],
  RECOVERED_IDENTITY:['恢复身份','Recovered identity'],SCREENED_MOLECULE:['已筛选分子','Screened molecule']
};
export function roleLabel(role:string,t:Translate){return roleLabels[role]?t(...roleLabels[role]):role;}

export function MoleculePicker({items,values,onChange,multiple,title,t,method}:{items:Entry[];values:string[];method:string;
  onChange:(values:string[])=>void;multiple:boolean;title:string;t:Translate}){
  const [q,query]=useState(''),[role,setRole]=useState(''),[open,setOpen]=useState(false);
  const panel=useId();
  const roles=Array.from(new Set(items.map(i=>i.role)));
  const eligible=(i:Entry)=>!!i.comparison_methods?.includes(method);
  const usedKeys=new Set(items.filter(i=>values.includes(i.id)).map(i=>i.selection_key));
  const matches=items.filter(i=>!i.historical_alias||values.includes(i.id)).filter(i=>(!role||i.role===role)&&[i.name,i.reference_id,i.full_inchikey].some(s=>s?.toLowerCase().includes(q.trim().toLowerCase())));
  matches.sort((a,b)=>Number(eligible(b))-Number(eligible(a)));
  function choose(id:string){
    if(!multiple){onChange([id]);setOpen(false);return;}
    if(values.includes(id))onChange(values.filter(v=>v!==id));
    else if(values.length<8)onChange([...values,id]);
  }
  return <div className={styles.picker}>
    <strong>{title}</strong>
    <button type="button" className={styles.trigger} aria-expanded={open} aria-controls={panel} onClick={()=>setOpen(!open)}>
      {multiple?t('选择分子','Choose molecules')+' · '+values.length+'/8':items.find(i=>i.id===values[0])?.name||t('选择分子','Choose molecule')}
    </button>
    {multiple&&values.length>0&&<div className={styles.chips}>{values.map(id=><button type="button" key={id} onClick={()=>choose(id)}>{items.find(i=>i.id===id)?.name} ×</button>)}
      <button type="button" onClick={()=>onChange([])}>{t('清除','Clear')}</button></div>}
    {open&&<div className={styles.search} id={panel}>
      <input type="search" aria-label={title+' · '+t('搜索','Search')} placeholder={t('名称、编号或 InChIKey','Name, ID or InChIKey')} value={q} onChange={e=>query(e.target.value)}/>
      <select aria-label={title+' · '+t('角色','Role')} value={role} onChange={e=>setRole(e.target.value)}><option value="">{t('全部角色','All roles')}</option>{roles.map(r=><option key={r} value={r}>{roleLabel(r,t)}</option>)}</select>
      <div className={styles.options}>{matches.map(i=><button type="button" key={i.id} onClick={()=>choose(i.id)} aria-pressed={values.includes(i.id)} disabled={!values.includes(i.id)&&(!eligible(i)||(multiple&&(values.length>=8||usedKeys.has(i.selection_key))))}>
        <span>{i.name}</span><small>{roleLabel(i.role,t)} · {i.grade}{!eligible(i)&&" · "+t("方法受限","Restricted")}</small></button>)}
        {!matches.length&&<p>{t('无匹配分子','No matching molecules')}</p>}</div></div>}
  </div>;
}

export type FigureView='structures'|'scaffolds'|'properties'|'differences'|'heatmap';
export function Figure({base,kind,id,reverse,view,t,matrix}:{base:string;kind:'pairs'|'batches';id:string;reverse?:boolean;view:FigureView;t:Translate;
  matrix?:{left:string[];right:string[];label:(a:string,b:string)=>string;pick:(a:string,b:string)=>void}}){
  const prefix='/api/v1'+base+'/molecular-comparisons/'+kind+'/'+encodeURIComponent(id)+'/figures/'+view+'.';
  const suffix='?figure_version=2&reverse='+(reverse?'true':'false');
  const [failed,setFailed]=useState(false);
  const title={structures:t('二维结构','Molecular structures'),scaffolds:t('骨架','Scaffolds'),properties:t('理化性质','Properties'),differences:t('性质差值','Property differences'),heatmap:t('相似性矩阵','Similarity matrix')}[view];
  return <figure className={styles.figure}>
    {failed?<p role="alert">{t('图件不可用，详见下载状态。','Figure unavailable. See the download status.')}</p>:matrix?<svg viewBox={'0 0 1000 '+(184+51*matrix.left.length)} width="100%" aria-label={title}>
      <image href={prefix+'svg'+suffix} width={1000} height={184+51*matrix.left.length} onError={()=>setFailed(true)}/>
      {matrix.left.flatMap((a,i)=>matrix.right.map((b,j)=><rect key={a+'|'+b} role="button" tabIndex={0}
        x={184+790*j/matrix.right.length} y={112+51*i} width={790/matrix.right.length-2} height={48} fill="transparent"
        aria-label={matrix.label(a,b)} onClick={()=>matrix.pick(a,b)} onKeyDown={e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();matrix.pick(a,b);}}}>
        <title>{matrix.label(a,b)}</title></rect>))}</svg>:<img src={prefix+'svg'+suffix} alt={title} onError={()=>setFailed(true)}/>}
    <figcaption><span>{title}</span><span>{['svg','png','csv','json'].map(fmt=><a key={fmt} download href={prefix+fmt+suffix+'&download=true'}>{fmt.toUpperCase()}</a>)}</span></figcaption>
  </figure>;
}
