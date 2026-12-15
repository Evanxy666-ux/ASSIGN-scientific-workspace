'use client';
import {useCallback,useEffect,useState,type ReactNode} from 'react';
import {get,getFile,post,explain} from './api-client';
import type {Translate} from './science-types';

type Mode='deterministic'|'ai_polished';
type Report={id:string;created_at:string;narrative_mode:Mode;nominated_molecules:string[];locale:'zh'|'en';snapshot_sha256:string;exports:Record<string,string>;
  article:{title:string;abstract:string;sections:{title:string;text:string;paragraphs?:string[];additional_figures?:number[];tables?:{title:string;columns:string[];rows:string[][]}[]}[];highlights?:string[];
  provenance_appendix?:{name:string;type:string;sha256:string}[];boundary:string;
  table:{columns:string[];rows:string[][]};figures:{number:number;caption:string;svg_sha256:string;png_sha256:string}[]}};
type Nomination={id:string;nominated_molecule_ids:string[];nomination_sha256:string;created_at:string};
export function ManuscriptReader({base,study,en,t,children}:{base:string;study:string;en:boolean;t:Translate;children:ReactNode}){
  const endpoint=base+'/manuscript-reports';
  const [reports,setReports]=useState<Report[]>([]),[noms,setNoms]=useState<Nomination[]>([]),[nom,setNom]=useState(''),[active,setActive]=useState('');
  const [busy,setBusy]=useState(false),[error,setError]=useState('');
  const report=reports.find(r=>r.id===active)??reports[0];
  const [locale,setLocale]=useState<'zh'|'en'>(en?'en':'zh'),[mode,setMode]=useState<Mode>('deterministic');
  const [ready,setReady]=useState(false);
  const load=useCallback(async(signal?:AbortSignal,selected?:string)=>{
    try{
      const [history,m]=await Promise.all([get<Report[]>(endpoint,signal),get<{history:Nomination[]}>(base+'/nominations',signal)]);
      if(signal?.aborted)return;
      setReports(history);setNoms(m.history);
      const requested=selected||new URLSearchParams(window.location.search).get('nomination');
      setNom(m.history.find(n=>n.id===requested)?.id??m.history[0]?.id??'');
      setReady(true);
    }catch(e){if(!signal?.aborted)setError(explain(e,en));}
  },[base,endpoint,en]);
  useEffect(()=>{
    const ctl=new AbortController();
    function updated(event:Event){
      const detail=(event as CustomEvent).detail;
      if(detail?.study===study)void load(ctl.signal,detail.id);
    }
    void load(ctl.signal);window.addEventListener('assign-nomination-saved',updated);
    return ()=>{ctl.abort();window.removeEventListener('assign-nomination-saved',updated);};
  },[load,study]);
  const format=(value?:string)=>value?new Date(value).toLocaleString(en?'en-GB':'zh-CN',{hour12:false}):'—';
  const modeName=(value:Mode)=>value==='ai_polished'?t('DeepSeek 学术论文润色 · 数据已锁','DeepSeek polish'):t('本地确定性学术成文','Local deterministic');
  const selection=noms.find(n=>n.id===nom);
  async function generate(){
    if(busy||!ready)return;
    setBusy(true);setError('');
    try{
      const r=await post<Report>(endpoint,{locale,nomination_id:nom||null,narrative_mode:mode},crypto.randomUUID());
      setActive(r.id);await load(undefined,nom);
      window.dispatchEvent(new CustomEvent('assign-study-updated',{detail:study}));
    }catch(e){setError(explain(e,en));}finally{setBusy(false);}
  }
  async function download(report:Report,fmt:'pdf'|'html'|'zip'){
    try{const resp=await getFile(endpoint+'/'+report.id+'/'+fmt),bytes=await resp.arrayBuffer();
      const hash=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',bytes)),v=>v.toString(16).padStart(2,'0')).join('');
      if(hash!==report.exports[fmt])throw Error('CHECKSUM_MISMATCH');
      const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([bytes]));a.download=['ASSIGN',report.locale,report.narrative_mode,report.id.slice(0,8)].join('-')+'.'+fmt;a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1500);
    }catch(e){setError(explain(e,en));}}
  const zh=report?.locale==='zh';
  return <>
    <section className="panel workflow-goal"><div><h2>{t('核对实验提名，生成并阅读可追溯的图文报告。','Review experimental nominations and prepare an illustrated report.')}</h2>
      <a className="next-step" href="#manuscript-controls">{t('前往成文设置','Choose report settings')} ↓</a></div>
      <dl>{[[t('已提名分子','Nominated'),selection?.nominated_molecule_ids?.length??0],
        [t('中文报告','Chinese reports'),reports.filter(r=>r.locale==='zh').length],
        [t('英文报告','English reports'),reports.filter(r=>r.locale==='en').length],
        [t('最近生成','Last generated'),format(reports[0]?.created_at)]].map(([k,v])=><div key={k}><dt>{k}</dt><dd>{ready?v:'—'}</dd></div>)}</dl>
    </section>
    {children}
    <form id="manuscript-controls" data-testid="manuscript-controls" className="panel" onSubmit={e=>{e.preventDefault();void generate();}}>
      <h2>{t('生成类论文全流程图文报告','Generate manuscript-style illustrated report')}</h2>
      <div className="fields"><label>{t('提名快照','Nomination snapshot')}<select name="nomination_id" value={nom} onChange={e=>setNom(e.target.value)}>
        {!noms.length&&<option value="">{t('尚无提名 · 记录研究进展','No nomination · progress report')}</option>}
        {noms.map((n,i)=><option value={n.id} key={n.id}>{noms.length-i} · {format(n.created_at)} · {n.nominated_molecule_ids?.length??0} {t('项','entries')}</option>)}</select></label>
        <label>{t('报告语言','Language')}<select name="locale" value={locale} onChange={e=>setLocale(e.target.value as 'zh'|'en')}><option value="zh">中文</option><option value="en">English</option></select></label>
        <label>{t('成文模式','Narrative mode')}<select name="narrative_mode" value={mode} onChange={e=>setMode(e.target.value as Mode)}><option value="deterministic">{modeName('deterministic')}</option><option value="ai_polished">{modeName('ai_polished')}</option></select></label>
      </div>
      {mode==='ai_polished'&&<p>{t('提交后，DeepSeek 将收到比较表和学术底稿，按已有密钥及人民币预算计费。数值和结论边界在本机校验。','DeepSeek receives the comparison table and draft. Usage is charged to your CNY budget. Facts are checked locally.')}</p>}
      <button type="submit" className="primary" disabled={!ready||busy}>{busy?t('正在排版…','Typesetting…'):t('生成图文报告','Generate report')}</button>
      {error&&<p role="alert">{error}</p>}
    </form>
    <section className="panel" data-testid="manuscript-library"><h2>{t('历史已生成报告库','Saved Manuscript Reports Library')}</h2>
      {ready&&!reports.length&&<p>{t('生成后的报告将保存在这里。','Your reports will appear here.')}</p>}
      {reports.map(r=><div className="library-row" key={r.id} data-report-id={r.id} data-locale={r.locale} data-mode={r.narrative_mode} aria-current={report?.id===r.id}>
        <button className="library-choice" onClick={()=>setActive(r.id)}><time dateTime={r.created_at}>{format(r.created_at)}</time>
        <b>{r.locale==='zh'?'中文':'English'}</b><span>{modeName(r.narrative_mode)}</span>
        <small>{r.nominated_molecules?.join(' · ')||t('无提名','No nomination')}</small></button>
        <div className="actions"><button onClick={()=>setActive(r.id)}>{report?.id===r.id?t('正在阅读','Reading'):t('阅读','Read')}</button>
        {(['pdf','html','zip'] as const).map(fmt=><button key={fmt} onClick={()=>void download(r,fmt)}>{fmt.toUpperCase()}</button>)}</div>
      </div>)}
    </section>
    {report&&<article className="panel manuscript" data-testid="manuscript-reader" data-report-id={report.id} data-figure-gallery="" lang={report.locale}>
      <header>ASSIGN / RESEARCH ARTICLE</header>
      <h2>{report.article.title}</h2><h3>{zh?'摘要':'Abstract'}</h3><p>{report.article.abstract}</p>
      {report.article.highlights&&<aside><b>{zh?'研究亮点':'Highlights'}</b><ul>{report.article.highlights.map((v,i)=><li key={i}>{v}</li>)}</ul></aside>}
      <nav><ol>{report.article.sections.map((s,i)=><li key={s.title}><a href={'#section-'+report.id+'-'+i}>{s.title}</a></li>)}</ol></nav>
      {report.article.sections.map((s,i)=><section key={s.title} id={'section-'+report.id+'-'+i}><h3>{i+1}. {s.title}</h3>
        {(s.paragraphs||[s.text]).map((v,j)=><p key={j}>{v}</p>)}
        {i>=1&&i<=4&&<figure><img data-research-figure="" alt={report.article.figures[i-1].caption} src={'/api/v1'+endpoint+'/'+report.id+'/figure/'+i+'.svg'}/><figcaption>{report.article.figures[i-1].caption}</figcaption></figure>}
        {s.additional_figures?.map(n=><figure key={n}><img data-research-figure="" alt={report.article.figures[n-1].caption} src={'/api/v1'+endpoint+'/'+report.id+'/figure/'+n+'.svg'}/><figcaption>{report.article.figures[n-1].caption}</figcaption></figure>)}
        {s.tables?.filter(v=>v.rows.length).map(v=><div key={v.title} className="table-wrap"><table><caption>{v.title}</caption><thead><tr>{v.columns.map(c=><th key={c}>{c}</th>)}</tr></thead>
          <tbody>{v.rows.map((row,j)=><tr key={j}>{row.map((value,k)=><td key={k}>{value}</td>)}</tr>)}</tbody></table></div>)}
        {i===4&&<div className="table-wrap"><table><caption>{zh?'表 1 · 实验提名与对照':'Table 1 · Experimental priorities and controls'}</caption>
          <thead><tr>{report.article.table.columns.map(v=><th key={v}>{v}</th>)}</tr></thead>
          <tbody>{report.article.table.rows.map((r,j)=><tr key={j}>{r.map((v,k)=><td key={k}>{v}</td>)}</tr>)}</tbody></table></div>}
      </section>)}
      <aside>{report.article.boundary}</aside>
      <details className="provenance-drawer"><summary>{zh?'附录表 S1 · 数据溯源与校验哈希（点击展开）':'Appendix Table S1 · Provenance and checksums'}</summary>
        <table><thead><tr><th>{zh?'名称':'Name'}</th><th>{zh?'类型':'Type'}</th><th>SHA-256</th></tr></thead>
        <tbody>{[...(report.article.provenance_appendix||[{name:'Snapshot',type:'JSON',sha256:report.snapshot_sha256}]),
          ...Object.entries(report.exports).map(([type,sha256])=>({name:'ASSIGN',type,sha256}))].map((r,i)=><tr key={i}><td>{r.name}</td><td>{r.type}</td><td><code>{r.sha256}</code></td></tr>)}</tbody></table>
      </details>
    </article>}
  </>;
}
