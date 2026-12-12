'use client';
import {useState} from 'react';
import type {Translate} from './science-types';
import {useRecord} from './syncraft-data';
import styles from './discovery-evidence.module.css';

export type Paper = {
  title:string; authors?:string|string[]; journal?:string; date?:string; source?:string;
  pmid?:string; doi?:string; url?:string; evidence_level?:string; categories?:string[]; abstract?:string;
};
export type Assay = {
  source_id?:string|number; assay_id?:string; document_id?:string; endpoint?:string; relation?:string;
  value?:string|number; units?:string; raw_endpoint?:string; raw_relation?:string; raw_value?:string|number;
  raw_units?:string; species?:string; system?:string; source_url?:string; supported_actions?:string[];
  primary_publication?:{pmid?:string;doi?:string;title?:string};
};
export type Reference = {
  id:string; name?:string; identity_key?:string;evidence_row_id?:string;catalog_id?:string;source_job_id?:string;source_snapshot?:string;
  coverage_status?:string;objective_relevance?:string;context_relevance?:string;context_mechanism_status?:string;context_mechanism?:string;
  assertions?:{job_id:string;objective?:string;objective_version?:string;original_mechanism?:string;mechanism?:string;mechanism_status?:string;artifact_hash:string}[];mechanism?:string; mechanism_status?:string; roles?:string[];
  target_mechanism_match?:boolean; target?:{species?:string}; identity_status?:string;
  identity?:{full_inchikey?:string; canonical_isomeric_smiles?:string};
  properties?:Record<string,number|string>; assays?:Assay[]; svg?:string; source_url?:string;
  qualification_reason?:string; identity_grade?:string; reason?:string; source_id?:string;
};
export type Evidence = {
  artifact_hash?:string; job_id?:string; papers?:Paper[]; references?:Reference[];
  pending_references?:Reference[]; conflicting_evidence?:Reference[]; funnel?:Record<string,unknown>;
  source_errors?:{source?:string;code?:string}[]; limitations?:string[]; coverage?:unknown;
  outcomes?:unknown; changes?:unknown; qualification_outcome?:string; phase_receipts?:unknown;
};
const terms:Record<string,[string,string]>={
  OTHER_OBJECTIVE:['其他目标的证据','Evidence from another objective'],
  OUTSIDE_LATEST_COVERAGE:['本次未覆盖','Outside latest coverage'],CURRENT_OBJECTIVE:['当前目标','Current objective'],
  ANTAGONIST_INVERSE_AGONIST:['拮抗与反向激动','Antagonism and inverse agonism'],ENZYME_INHIBITION_SELECTIVITY:['酶抑制与选择性','Enzyme inhibition and selectivity'],
  PHARMACOLOGY:['药理','Pharmacology'], SAR:['构效关系与药物发现','SAR & drug discovery'],
  BINDING_ASSAY:['结合测定','Binding assay'], FUNCTIONAL_ASSAY:['功能测定','Functional assay'],
  STRUCTURE:['结构研究','Structural biology'], SELECTIVITY:['选择性','Selectivity'], BACKGROUND:['背景','Background'],
  ABSTRACT:['摘要','Abstract'], BIBLIOGRAPHIC:['题录','Bibliographic record'],
  UNCLASSIFIED:['未分类','Unclassified'], ANTAGONIST:['拮抗剂','Antagonist'], AGONIST:['激动剂','Agonist'],
  INVERSE_AGONIST:['反向激动剂','Inverse agonist'], ENZYME_INHIBITION:['酶抑制','Enzyme inhibition'],
  MECHANISM_UNRESOLVED:['机制未决','Mechanism unresolved'], UNRESOLVED:['机制未决','Mechanism unresolved'],
  MECHANISM_QUALIFIED:['机制已核验','Mechanism qualified'], QUALIFIED:['身份已核验','Identity verified'],
  KNOWN_ACTIVE_COMPOUND:['已知活性化合物','Known active compound'], MECHANISM_QUALIFIED_REFERENCE:['机制合格参考物','Mechanism-qualified reference'],
  REFERENCE_COMPOUND:['参考化合物','Reference compound'], USER_NOMINATED_LEAD:['用户提名先导物','User-nominated lead'],
  UNDEFINED_STEREO:['立体化学待确认','Unresolved stereochemistry'], REQUEST_BUDGET_EXHAUSTED:['本轮额度已用尽','Request allowance exhausted'],
  QUEUED:['排队中','Queued'],RUNNING:['检索中','Running'],COMPLETED:['检索完成','Search complete'],
  INTERRUPTED:['已中断','Interrupted'],FAILED:['检索失败','Search failed'],CANCELLED:['已取消','Cancelled'],
  NO_ELIGIBLE_REFERENCES:['暂无合格参考物','No eligible references'], QUALIFIED_REFERENCES_AVAILABLE:['已发现参考物','Qualified references available'],
};
export function term(code:string|undefined,t:Translate){
  if(!code)return '—';
  const v=terms[code]; return v?t(...v):code.replaceAll('_',' ').toLowerCase();
}
export function safeLink(url?:string){
  try{const u=new URL(url||'');return u.protocol==='https:'&&!u.username&&!u.password?u.href:undefined;}catch{return undefined;}
}
function External({url,children}:{url?:string;children:React.ReactNode}){
  const href=safeLink(url);
  return href?<a href={href} target="_blank" rel="noreferrer">{children}</a>:<>{children}</>;
}
export function Publications({papers,t}:{papers:Paper[];t:Translate}){
  const [filter,setFilter]=useState('');
  const options=['PHARMACOLOGY','SAR','BINDING_ASSAY','FUNCTIONAL_ASSAY','STRUCTURE','SELECTIVITY','BACKGROUND'];
  const shown=papers.filter(p=>!filter||p.categories?.includes(filter));
  return <div className={styles.evidence}>
    <label className={styles.filter}>{t('文献类别','Publication category')} <select value={filter} onChange={e=>setFilter(e.target.value)}>
      <option value="">{t('全部文献','All publications')} ({papers.length})</option>
      {options.map(k=><option value={k} key={k}>{term(k,t)} ({papers.filter(p=>p.categories?.includes(k)).length})</option>)}</select></label>
    {shown.length===0&&<p>{t('此范围暂无已保存题录。','No saved publications in this scope.')}</p>}
    <ol className={styles.papers}>{shown.map((p,i)=><li key={p.pmid||p.doi||i}>
      <strong><External url={p.url}>{p.title}</External></strong>
      <div>{[Array.isArray(p.authors)?p.authors.join(', '):p.authors,p.journal,p.date].filter(Boolean).join(' · ')}</div>
      <div className={styles.sources}>{p.pmid&&<External url={'https://pubmed.ncbi.nlm.nih.gov/'+encodeURIComponent(p.pmid)+'/'}>PMID {p.pmid}</External>}
      {p.doi&&<External url={'https://doi.org/'+p.doi}>DOI {p.doi}</External>}<span>{[p.source,p.evidence_level&&term(p.evidence_level,t)].filter(Boolean).join(' · ')}</span>
      {p.categories?.map(k=><span key={k}>{term(k,t)}</span>)}</div>
      {p.abstract&&<details><summary>{t('摘要','Abstract')}</summary><p>{p.abstract}</p></details>}
    </li>)}</ol></div>;
}
function activity(a?:Assay,raw=false){
  return a ? (raw?[a.raw_endpoint,a.raw_relation,a.raw_value,a.raw_units]:[a.endpoint,a.relation,a.value,a.units])
    .filter(v=>v!==undefined&&v!==null&&v!=='').join(' ')||'—':'—';
}
function representative(ref:Reference){
  function rank(a:Assay){
    return [Number(!!a.species && a.species===ref.target?.species),
      Number(!!ref.mechanism&&!!a.supported_actions?.includes(ref.mechanism)),
      Number(!!a.system&&!!a.assay_id), Number(!!a.primary_publication?.pmid||!!a.primary_publication?.doi)];
  }
  return [...(ref.assays||[])].sort((a,b)=>{
    const x=rank(a),y=rank(b);for(let i=0;i<x.length;i++){if(x[i]!==y[i])return y[i]-x[i];}
    return String(a.assay_id||'').localeCompare(String(b.assay_id||''))||String(a.source_id||'').localeCompare(String(b.source_id||''));
  })[0];
}
function Diagram({r,large=false}:{r:Reference;large?:boolean}){
  return r.svg ? <img className={large?styles.structure:styles.thumbnail} alt={r.name||r.id} src={'data:image/svg+xml;charset=utf-8,'+encodeURIComponent(r.svg)}/>:<span>—</span>;
}
export function referenceRowKey(record:Reference){
  return record.evidence_row_id||record.identity_key||record.id;
}

export function ReferenceTable({refs,selected,pick,t}:{refs:Reference[];selected?:string;pick:(id:string)=>void;t:Translate}){
  return <div className={styles.scroll}><table className={styles.table}><thead><tr>{[t('结构','Structure'),t('参考化合物','Reference compound'),t('机制','Mechanism'),t('代表性测定','Representative assay')].map(h=><th key={h}>{h}</th>)}</tr></thead>
    <tbody>{refs.map(r=><tr key={referenceRowKey(r)} aria-selected={(referenceRowKey(r))===selected}><td><Diagram r={r}/></td>
      <td><button type="button" aria-pressed={(referenceRowKey(r))===selected} onClick={()=>pick(referenceRowKey(r))}>{r.name||r.id}</button>{r.name&&r.name!==r.id&&<details className="provenance-drawer"><summary>ID</summary>{r.id}</details>}</td>
      <td>{term(r.mechanism,t)}{r.context_mechanism?<small>{t('当前研究目标','Current objective')} · {term(r.context_mechanism,t)}</small>:r.objective_relevance==='OTHER_OBJECTIVE'&&<small>{term('OTHER_OBJECTIVE',t)}</small>}</td><td>{activity(representative(r))}</td></tr>)}</tbody></table></div>;
}
type SavedForecast={source_sha256:string;model?:string;model_version?:string;endpoints:{endpoint_id:string;value:number|null;units:string;status?:string}[]};
export function ReferenceDetails({r,t,compare,base,job}:{r:Reference;t:Translate;compare?:()=>void;base:string;job?:string}){
  const [showForecast,setShowForecast]=useState(false);
  const forecasts=useRecord<{items:SavedForecast[]}>(showForecast&&job?base+'/references/'+encodeURIComponent(r.id)+'/saved-admet?discovery='+encodeURIComponent(job):'',0);
  const smiles=r.identity?.canonical_isomeric_smiles;
  return <section className={styles.details}><div className={styles.identity}><Diagram r={r} large/>
    <div><h3>{r.name||r.id}</h3><p>{[r.id,term(r.identity_status,t),term(r.mechanism,t)].join(' · ')}</p>
    {r.context_mechanism&&<p>{t('当前研究目标','Current objective')} · {term(r.context_mechanism,t)}</p>}
    <p>{r.roles?.map(role=>term(role,t)).join(' · ')}</p>
    <p><strong>{activity(representative(r))}</strong></p>
    <div className={styles.sources}>{compare&&<button onClick={compare}>{t('比较','Compare')}</button>}
    {smiles&&<a download={r.id+'.smi'} href={'data:text/plain;charset=utf-8,'+encodeURIComponent(smiles+' '+r.id+'\n')}>{t('下载 SMILES','Download SMILES')}</a>}
    {r.source_url&&<External url={r.source_url}>{t('分子来源','Molecule source')}</External>}</div>
    <details><summary>{t('化学身份与性质','Chemical identity and properties')}</summary>
    <details className="provenance-drawer"><summary>{t('数据溯源与校验哈希（点击展开）','Provenance and checksums')}</summary>{r.identity?.full_inchikey}</details><code className={styles.wrap}>{smiles}</code><dl className="metrics">{Object.entries(r.properties||{}).map(([k,v])=><div key={k}><dt>{k}</dt><dd>{String(v)}</dd></div>)}</dl></details></div></div>
    {!!r.assertions?.length&&<details><summary>{t('目标及原始药理证据','Objective and source pharmacology')}</summary>
      <ul>{r.assertions.map((s,i)=><li key={s.artifact_hash+i}>{term(s.objective,t)} · {term(s.original_mechanism||s.mechanism,t)} · {term(s.mechanism_status,t)}</li>)}</ul></details>}
    {job&&<details onToggle={e=>setShowForecast(e.currentTarget.open)}><summary>{t('已有 ADMET','Saved ADMET predictions')}</summary>
      {forecasts.error&&<p role="alert">{forecasts.error}</p>}
      {forecasts.data&&!forecasts.data.items.length&&<p>{t('此身份在本研究中暂无已核验的模型结果。','There is no verified model result for this identity in this study.')}</p>}
      {forecasts.data?.items.map(a=><div key={a.source_sha256}><strong>{a.model} {a.model_version}</strong><table><tbody>{a.endpoints.map(e=><tr key={e.endpoint_id}><th>{e.endpoint_id}</th><td>{e.value??'—'}</td><td>{e.units}</td><td>{term(e.status,t)}</td></tr>)}</tbody></table></div>)}</details>}
    <div className={styles.scroll}><table><caption>{t('实验测定与来源','Experimental assays and sources')}</caption>
    <thead><tr>{[t('原始记录','Reported'),t('标准化','Standardized'),t('实验系统','Assay system'),t('来源','Sources')].map(s=><th key={s}>{s}</th>)}</tr></thead>
    <tbody>{(r.assays||[]).map((a,i)=><tr key={String(a.source_id||a.assay_id||"assay")+":"+i}><td>{activity(a,true)}</td><td>{activity(a)}</td><td>{a.system||a.assay_id}<small>{a.species}</small></td><td>
      <External url={a.source_url}>{a.assay_id||r.id}</External>{a.primary_publication?.pmid&&<small><External url={'https://pubmed.ncbi.nlm.nih.gov/'+encodeURIComponent(a.primary_publication.pmid)+'/'}>PMID {a.primary_publication.pmid}</External></small>}
      {a.document_id&&<small>{a.document_id}</small>}{a.source_id&&<small>Activity {a.source_id}</small>}</td></tr>)}</tbody></table></div></section>;
}
export function Funnel({doc,t}:{doc:Evidence;t:Translate}){
  const stages:Record<string,[string,string]>={
    target_matches:['检索靶点命中','Target matches'],qualified_targets:['合格靶点','Qualified targets'],
    activity_records:['来源报告活性数','Source activity total'],unique_activity_records:['实取唯一活性记录','Distinct activities retrieved'],
    unique_molecules:['实取不同分子','Distinct molecules retrieved'],eligible_measurement_molecules:['测定合格分子','Molecules with eligible assays'],
    detail_candidates:['详审分子','Identities reviewed'],chemical_identity_qualified:['完整身份','Qualified identities'],
    mechanism_qualified_after_chemistry:['目标机制合格','Mechanism qualified'],unprocessed_molecules:['尚未详审','Unreviewed molecules'],
  };
  const counts=doc.funnel||{};
  return <details className={styles.funnel}><summary>{t('发现漏斗','Discovery funnel')} · {(doc.references||[]).length} {t('个合格身份','qualified identities')}</summary>
    <dl className="metrics">{Object.entries(stages).filter(([k])=>k in counts).map(([k,label])=><div key={k}><dt>{t(...label)}</dt><dd>{counts[k]==null?'—':String(counts[k])}</dd></div>)}</dl>
    {doc.source_errors?.map((e,i)=><p key={i}>{e.source} · {e.code?.includes('BUDGET')?t('本轮额度已用尽','Request allowance exhausted'):t('数据源暂不可用','Source unavailable')}</p>)}
    <details><summary>{t('技术回执与覆盖','Technical receipts and coverage')}</summary><pre>{JSON.stringify({snapshot:doc.artifact_hash,outcomes:doc.outcomes,funnel:doc.funnel,coverage:doc.coverage,changes:doc.changes,limitations:doc.limitations,phases:doc.phase_receipts},null,2)}</pre></details></details>;
}
