'use client';

import Link from 'next/link';
import {useEffect,useState} from 'react';
import {get} from './api-client';
import {destination,label,scopedDate,type View} from './navigation';
import type {Translate} from './science-types';

type Study={id:string;name:string;display_name?:string;target_accession:string;species?:string;created_at?:string;archived?:boolean;study_purpose?:string};
type Visit={study:string;view:View};
const storageKey='assign.workspace.recent-studies.v1';
const views=new Set<View>(['overview','research','workflow','research-agent','binding-predictions','interactions','reports','evidence','admet','syncraft','candidates','nominations','target-fishing','constructs','literature','history','tasks','approvals','replay']);
function readVisits():Visit[]{
  try{const entries:unknown=JSON.parse(localStorage.getItem(storageKey)||'[]');
    return Array.isArray(entries)?entries.filter((v):v is Visit=>!!v&&typeof v.study==='string'&&views.has(v.view)).slice(0,2):[];
  }catch{return [];}
}
export function recordVisit(study:string,view:View){
  if(!views.has(view))return;
  const entries=[{study,view},...readVisits().filter(v=>v.study!==study)].slice(0,2);
  try{localStorage.setItem(storageKey,JSON.stringify(entries));}catch{/* The current study remains available when storage is disabled. */}
}
function AssetSummary({study,t}:{study:string;t:Translate}){
  type Counts={molecules:number;runs:number;screenings:number;reports:number};
  const [counts,setCounts]=useState<Counts|null>(null),[failed,setFailed]=useState(false);
  useEffect(()=>{const abort=new AbortController();
    get<{research_id:string;counts:Counts}>('/researches/'+encodeURIComponent(study)+'/cpu/overview',abort.signal)
      .then(x=>{if(!abort.signal.aborted){if(x.research_id===study&&x.counts)setCounts(x.counts);else setFailed(true);}})
      .catch(()=>{if(!abort.signal.aborted)setFailed(true);});
    return ()=>abort.abort();
  },[study]);
  return <span className="dir-assets">{counts?[
    [counts.molecules,t('分子','molecules')],[counts.runs,t('预测','runs')],[counts.screenings,t('筛选版本','screens')],[counts.reports,t('报告','reports')]
  ].map(([n,l])=><span key={l}>{n} {l}</span>):failed?t('资产摘要暂不可用','Asset summary unavailable'):t('读取资产…','Loading assets…')}</span>;
}
export function StudyDirectory({studies,t,en,view}:{studies:Study[];t:Translate;en:boolean;view:View}){
  const [visits,setVisits]=useState<Visit[]>([]),[filter,setFilter]=useState('research'),[search,setSearch]=useState('');
  useEffect(()=>setVisits(readVisits()),[]);
  const recent=visits.flatMap(v=>{const s=studies.find(row=>row.id===v.study);return s?[{...v,row:s}]:[];});
  const terms=search.toLowerCase().trim();
  const shown=studies.filter(s=>(filter==='all'||(filter==='qa')===(s.study_purpose==='QA_DEMO'))&&[s.name,s.display_name,s.target_accession,s.species].some(v=>v?.toLowerCase().includes(terms)));
  return <div className="study-directory">
    {!!recent.length&&<section className="dir-recent"><h2>{t('继续上次研究','Continue a recent study')}</h2><div>{recent.map(v=><Link key={v.study} href={destination(v.view,v.study)}><span>{v.row.target_accession}</span><strong>{v.row.display_name||v.row.name}</strong><small>{t('上次查看','Last viewed')} · {label(v.view,t)}　→</small></Link>)}</div></section>}
    <section className="dir-list"><div className="dir-heading"><h2>{t('已保存的研究','Saved studies')}</h2><input aria-label={t('搜索研究或靶点','Search studies or targets')} type="search" placeholder={t('搜索研究名称或靶点','Search study or target')} value={search} onChange={e=>setSearch(e.target.value)}/></div>
    <div className="sc-tabs">{[['research',t('科研研究','Research')],['qa',t('质控与演示','QA & demos')],['all',t('全部研究','All studies')]].map(([key,title])=><button key={key} aria-pressed={key===filter} onClick={()=>setFilter(key)}>{title}</button>)}</div>
    {!!shown.length&&<div className="dir-colnames" aria-hidden="true"><span>{t('研究 / 靶点','Study / target')}</span><span>{t('已登记科研资产','Registered assets')}</span><span>{t('创建日期','Created')}</span></div>}
    {shown.map(s=><Link key={s.id} className="row study dir-study" href={destination(view==='research'?'overview':view,s.id)}><div><strong>{s.display_name||s.name}</strong><small>{s.target_accession}{s.species?' · '+s.species:''}{s.archived?' · '+t('归档','Archived'):''}</small></div><AssetSummary study={s.id} t={t}/><time dateTime={s.created_at}>{s.created_at?scopedDate(s.created_at,en).split(/[ ,]/)[0]:'—'}</time><span aria-hidden="true">→</span></Link>)}
    {!shown.length&&<p>{t('没有符合当前条件的研究。','No studies match the selected filters.')}</p>}</section>
  </div>;
}
