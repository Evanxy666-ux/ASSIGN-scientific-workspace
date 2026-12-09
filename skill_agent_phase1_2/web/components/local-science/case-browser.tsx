'use client';

import Link from 'next/link';
import {useRouter} from 'next/navigation';
import {useEffect,useState} from 'react';
import {ApiError,get,getFile} from './api-client';
import {CoordinateView,digestHex} from './coordinate-view';
import type {ContactLine} from './coordinate-view';
import {Navigation} from './navigation';

type Localized={en:string;zh:string};
type Summary={id:string;name:Localized;target:string;source:Localized;scope:Localized;status:string;kind:string;access:string};
type Asset={permission:"VIEW"|"DOWNLOAD";distribution:"LOCAL_ONLY"|"SYNTHETIC_EXAMPLE";key:string;name:Localized;extension:string;size:number;sha256:string};
type Section={title:Localized;columns:Localized[];rows:string[][]};
type RecordView={summary:Summary;source_ref:string;method:Localized;sections:Section[];assets:Asset[]};

function Pose({base,files,en,entry}:{base:string;files:Asset[];en:boolean;entry:RecordView}){
  const [lines,setLines]=useState<ContactLine[]>([]),[error,setError]=useState(false),[active,setActive]=useState<number|null>(null);
  const asset=files.find(a=>a.key==='structure'&&a.extension==='pdb');
  const mapped=files.find(a=>a.key==='pose-contacts'&&a.extension==='json');
  useEffect(()=>{
    let current=true;
    if(mapped)void getFile(base+'/'+mapped.key).then(async response=>{const bytes=await response.arrayBuffer();if(await digestHex(bytes)!==mapped.sha256)throw Error('Contact mapping hash mismatch');const data=JSON.parse(new TextDecoder().decode(bytes)) as {contacts:ContactLine[]};if(current)setLines(data.contacts);})
      .catch(()=>{if(current)setError(true);});
    return ()=>{current=false;};
  },[base,mapped]);
  if(!asset||!mapped)return null;
  if(error)return <p role="alert">{en?'The verified contact map is unavailable.':'已核验的接触映射暂不可用。'}</p>;
  return <section className="panel"><h2>{en?'Selected predicted pose':'选定预测构象'}</h2>
    <CoordinateView auto t={(cn,english)=>en?english:cn} path={base+'/'+asset.key} expected={asset.sha256}
      links={active===null?lines:lines.filter(row=>row.canonical_position===active)} active={active} evidence={{label:entry.summary.name.en,research:entry.summary.id,molecule:entry.sections.find(s=>s.columns.some(c=>c.en==='Ligand'))?.rows[0]?.[0]||entry.source_ref,pose:entry.source_ref,source:entry.summary.source.en,method:'PLIP_CHEMICAL · historical replay',analysis:mapped.sha256}} />
    <div className="table-wrap"><table><caption>{en?'Mapped contact residues':'有映射的接触残基'}</caption><thead><tr><th>{en?'Canonical residue':'标准残基'}</th><th>{en?'Atom-pair events':'原子对事件'}</th></tr></thead><tbody>{[...new Set(lines.map(x=>x.canonical_position))].sort((a,b)=>a-b).map(n=><tr key={n}><th><button type="button" aria-pressed={active===n} onClick={()=>setActive(active===n?null:n)}>{n}</button></th><td>{lines.filter(x=>x.canonical_position===n).length}</td></tr>)}</tbody></table></div>
  </section>;
}

export function CaseBrowser({caseId}:{caseId?:string}){
  const router=useRouter();
  const [returnStudy,setReturnStudy]=useState('');
  const [en,setEn]=useState(false),[rows,setRows]=useState<Summary[]>([]),[entry,setEntry]=useState<RecordView|null>(null);
  const [state,setState]=useState<'loading'|'ready'|'missing'|'failed'>('loading');
  useEffect(()=>{
    const id=new URLSearchParams(location.search).get('returnStudy')||'';
    if(/^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i.test(id))setReturnStudy(id);
    const english=localStorage.getItem('assign-m1-language')==='en';setEn(english);
    document.documentElement.lang=english?'en':'zh-CN';
  },[]);
  const changeLanguage=()=>{localStorage.setItem('assign-m1-language',en?'zh':'en');document.documentElement.lang=en?'zh-CN':'en';setEn(!en);};
  useEffect(()=>{
    let current=true;setState('loading');setEntry(null);setRows([]);
    async function load(){
      try{
        if(caseId){
          const detail=await get<RecordView>('/cases/'+encodeURIComponent(caseId));
          if(current)setEntry(detail);
        }else{
          const index=await get<{cases:Summary[]}>('/cases');
          if(current)setRows(index.cases);
        }
        if(current)setState('ready');
      }catch(e){if(current)setState(e instanceof ApiError&&e.status===404?'missing':'failed');}
    }
    void load();return ()=>{current=false;};
  },[caseId]);
  const t=(cn:string,english:string)=>en?english:cn;
  const value=(label:Localized)=>en?label.en:label.zh;
  const title=t('科研案例库','Case library');
  const suffix=returnStudy?'?'+new URLSearchParams({returnStudy}).toString():'';
  const base='/cases/'+encodeURIComponent(caseId??'');
  const url=(asset:Asset)=>'/api/v1'+base+(asset.permission==='VIEW'?'/view/':'/artifacts/')+asset.key;
  const status=(s:Summary)=>s.kind==='SYNTHETIC_DEMONSTRATION'?t('合成工作流演示','Synthetic workflow demonstration'):
    s.status==='FORMAL_SCIENTIFIC_HOLD'?t('历史回放 · 正式科研 HOLD','Historical replay · formal scientific HOLD'):t('历史预测构象 · REPLAYED','Historical predicted pose · REPLAYED');
  return <Navigation view="cases" study="" t={t} en={en} onLanguage={changeLanguage} onStudies={()=>router.push('/')}>
    <div className="workspace-heading">{returnStudy&&<Link className="case-return" href={'/?'+new URLSearchParams({study:returnStudy})}>← {t('返回当前研究','Return to current study')}</Link>} {caseId&&<Link href={'/cases'+suffix}>← {title}</Link>}
      <h1>{entry?value(entry.summary.name):title}</h1>
      <p>{entry?value(entry.summary.scope):t('打开已核验的科研案例，查看计算来源、结果与证据。','Open a verified scientific case to explore its methods, results and evidence.')}</p></div>
    <div aria-live="polite">
    {state==='loading'&&<p>{t('正在读取案例…','Loading cases…')}</p>}
    {state==='missing'&&<p role="alert">{t('本机案例库未收录此案例。','This case is unavailable in this installation.')}</p>}
    {state==='failed'&&<p role="alert">{t('无法核验案例包或本机会话，请重新打开案例库。','The case package or local session could not be verified. Reopen the case library.')}</p>}
    </div>
    {state==='ready'&&!caseId&&<section aria-label={title} className="case-cards">{rows.map(s=><article className="panel" key={s.id}>
      <small>{s.target} · {status(s)}</small><h2>{value(s.name)}</h2><p>{value(s.scope)}</p>
      <p>{value(s.source)}</p><Link href={'/cases/'+s.id+suffix}>{t('打开案例','Open case')} →</Link></article>)}</section>}
    {state==='ready'&&entry&&<>
      <section className="panel"><p><strong>{entry.summary.target}</strong> · {status(entry.summary)} · {t('只读','Read-only')}</p>
        <p>{value(entry.method)}</p><p>{value(entry.summary.source)}</p>
        <details><summary>{t('来源与展示范围','Source and viewing scope')}</summary>
          <p>{entry.source_ref}</p><p>{entry.summary.access==='LOCAL_SHOWCASE_ONLY'?t('仅供本机获准展示。','Approved for local showcase only.'):t('合成示例。','Synthetic example.')}</p></details></section>
      {entry.assets.some(a=>a.extension==='png')&&<section className="panel"><h2>{t('分子结构','Molecular structures')}</h2>
        <div style={{display:'flex',flexWrap:'wrap',gap:16}}>{entry.assets.filter(a=>a.extension==='png').map(a=>
          <figure key={a.key} style={{margin:0,maxWidth:270}}><img src={url(a)} width={240} height={150} alt={value(a.name)} style={{maxWidth:'100%',objectFit:'contain'}}/>
            <figcaption>{value(a.name)}</figcaption></figure>)}</div></section>}
      <Pose key={base} base={base+'/view'} files={entry.assets} en={en} entry={entry}/>
      {entry.sections.map((section,i)=><section key={i} className="panel"><h2>{value(section.title)}</h2><div className="table-wrap">
        <table><thead><tr>{section.columns.map((col,index)=><th key={index} scope="col">{value(col)}</th>)}</tr></thead>
        <tbody>{section.rows.map((row,index)=><tr key={index}>{row.map((cell,n)=><td key={n}>{cell}</td>)}</tr>)}</tbody></table></div></section>)}
      <section className="panel"><h2>{t('报告与证据','Reports and evidence')}</h2>
        {entry.summary.access==='LOCAL_SHOWCASE_ONLY'&&<details><summary>{t('已核验展示资产','Verified viewing assets')}</summary>
          <ul>{entry.assets.map(a=><li key={a.key}>{value(a.name)} · {t('限本机查看','Local viewing only')} · <code>{a.sha256}</code></li>)}</ul></details>}<ul>{entry.assets.filter(a=>a.permission==='DOWNLOAD').map(a=>
        <li key={a.key}><a href={url(a)} download>{value(a.name)} · {a.extension.toUpperCase()}</a>
          <details><summary>SHA-256</summary><code>{a.sha256}</code></details></li>)}</ul></section>
    </>}
  </Navigation>;
}

