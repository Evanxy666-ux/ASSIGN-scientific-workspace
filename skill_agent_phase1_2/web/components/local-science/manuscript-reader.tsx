'use client';
import {useEffect,useState} from 'react';
import {get,getFile,post,explain} from './api-client';
import type {Translate} from './science-types';

type Report={id:string;locale:'zh'|'en';snapshot_sha256:string;exports:Record<string,string>;
  article:{title:string;abstract:string;sections:{title:string;text:string}[];boundary:string;
  table:{columns:string[];rows:string[][]};figures:{number:number;caption:string;svg_sha256:string;png_sha256:string}[]}};
type Nomination={id:string;nomination_sha256:string;created_at:string};
export function ManuscriptReader({base,en,t}:{base:string;en:boolean;t:Translate}){
  const endpoint=base+'/manuscript-reports';
  const [reports,setReports]=useState<Report[]>([]),[noms,setNoms]=useState<Nomination[]>([]),[nom,setNom]=useState(''),[active,setActive]=useState('');
  const [busy,setBusy]=useState(false),[error,setError]=useState('');
  const report=reports.find(r=>r.id===active)??reports[0];
  useEffect(()=>{const ctl=new AbortController();setReports([]);setNoms([]);setNom('');setActive('');setError('');
    Promise.all([get<Report[]>(endpoint,ctl.signal),get<{history:Nomination[]}>(base+'/nominations',ctl.signal)]).then(([history,m])=>{
      if(ctl.signal.aborted)return;setReports(history);setNoms(m.history);
      const requested=new URLSearchParams(window.location.search).get('nomination');setNom(m.history.find(n=>n.id===requested)?.id??m.history[0]?.id??'');
    }).catch(e=>{if(!ctl.signal.aborted)setError(explain(e,en));});return ()=>ctl.abort();},[base,endpoint,en]);
  async function generate(locale:'zh'|'en'){setBusy(true);setError('');
    try{const latest=await get<{history:Nomination[]}>(base+'/nominations');setNoms(latest.history);
      const selected=nom||latest.history[0]?.id;const r=await post<Report>(endpoint,{locale,nomination_id:selected||null},crypto.randomUUID());
      setReports(prev=>[r,...prev.filter(v=>v.id!==r.id)]);setActive(r.id);setNom(selected||'');}catch(e){setError(explain(e,en));}finally{setBusy(false);}}
  async function download(fmt:'pdf'|'html'|'zip'){if(!report)return;
    try{const resp=await getFile(endpoint+'/'+report.id+'/'+fmt),bytes=await resp.arrayBuffer();
      const hash=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',bytes)),v=>v.toString(16).padStart(2,'0')).join('');
      if(hash!==report.exports[fmt])throw Error('CHECKSUM_MISMATCH');
      const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([bytes]));a.download=report.locale+'.'+fmt;a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1500);
    }catch(e){setError(explain(e,en));}}
  return <section className="panel"><h2>{t('生成类论文全流程图文报告','Generate manuscript-style illustrated report')}</h2>
    <label>{t('提名快照','Nomination snapshot')}<select value={nom} onChange={e=>setNom(e.target.value)}><option value="">{t('最新提名','Latest nomination')}</option>{noms.map(n=><option key={n.id} value={n.id}>{n.created_at} · {n.nomination_sha256.slice(0,12)}</option>)}</select></label>
    <div className="actions"><button disabled={busy} onClick={()=>void generate('zh')}>{t('生成中文图文报告','Generate Chinese manuscript report')}</button><button disabled={busy} onClick={()=>void generate('en')}>{t('生成英文图文报告','Generate English manuscript report')}</button></div>
    {busy&&<p role="status">{t('正在绘制组合图并排版 PDF…','Rendering figures and typesetting the PDF…')}</p>}{error&&<p role="alert">{error}</p>}
    {report&&<article data-testid="manuscript-reader" data-figure-gallery="" lang={report.locale}><label>{t('已保存报告','Saved reports')}<select value={report.id} onChange={e=>setActive(e.target.value)}>{reports.map(r=><option key={r.id} value={r.id}>{r.locale} · {r.snapshot_sha256.slice(0,12)}</option>)}</select></label>
    <h2>{report.article.title}</h2><small>Snapshot SHA-256 {report.snapshot_sha256}</small>
    <nav className="actions">{(['pdf','html','zip'] as const).map((k,i)=><button key={k} onClick={()=>void download(k)}>{[t('下载印刷级 PDF','Download print PDF'),t('下载自包含 HTML','Download self-contained HTML'),t('下载图件与证据 ZIP','Download figures and evidence ZIP')][i]}</button>)}
    <button disabled={busy} onClick={()=>void generate(report.locale==='zh'?'en':'zh')}>{t('中 / 英切换生成','Generate alternate language')}</button></nav>
    <h3>{report.locale==='zh'?'摘要':'Abstract'}</h3><p>{report.article.abstract}</p>
    <nav><ol>{report.article.sections.map((s,i)=><li key={s.title}><a href={'#section-'+report.id+'-'+i}>{s.title}</a></li>)}</ol></nav>
    {report.article.sections.map((s,i)=><section key={s.title} id={'section-'+report.id+'-'+i}><h3>{i+1}. {s.title}</h3><p>{s.text}</p>
       {i>=1&&i<=4&&<figure><img loading="lazy" style={{width:'100%'}} data-research-figure="" alt={report.article.figures[i-1].caption} src={'/api/v1'+endpoint+'/'+report.id+'/figure/'+i+'.svg'}/><figcaption>{report.article.figures[i-1].caption}</figcaption></figure>}</section>)}
    <div className="table-wrap"><table><caption>Table 1 · {report.locale==='zh'?'实验候选与对照':'Experimental candidates and controls'}</caption><thead><tr>{report.article.table.columns.map(v=><th key={v}>{v}</th>)}</tr></thead>
    <tbody>{report.article.table.rows.map((r,i)=><tr key={i}>{r.map((v,j)=><td key={j}>{v}</td>)}</tr>)}</tbody></table></div><aside>{report.article.boundary}</aside></article>}</section>;
}
