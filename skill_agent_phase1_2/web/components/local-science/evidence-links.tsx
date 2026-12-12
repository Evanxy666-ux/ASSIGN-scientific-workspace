'use client';
import { useEffect, useState } from 'react';
import { comparisonLink, parseComparison, returnToAgent, sourcePath, sourceRef, type EvidenceContext, type EvidenceSource } from '../../lib/evidence-deeplink';
import { useSearch } from './research-context';
import styles from './evidence-links.module.css';

export function EvidenceLinks({source,en=false,...context}: EvidenceContext & {source:EvidenceSource;en?:boolean}) {
  const ref=sourceRef(context,source.href);
  if(!ref) return <span>{source.label}</span>;
  const visual=comparisonLink(context,source);
  return <span className={styles.links}>
    {visual && <a className={styles.primary} href={visual}>{en?'View comparison':'查看比较图'} · {source.label}</a>}
    <a href={source.href} target="_blank" rel="noreferrer">{visual?(en?'Original evidence':'原始依据'):source.label}</a>
  </span>;
}

type Side={poseId:string;analysisId:string;label:string};
type Pair={studyId:string;runId:string;view:string;version:string;agentKind:string;threshold:number;
  method:string;pairId:string;jobId:string;sha256:string;left:Side;right:Side;
  domainCount:number;intersection:number;union:number;jaccard:number|null;shared:number[];uniqueLeft:number[];uniqueRight:number[];
  badge?:string;professionalHref:string|null};

export function AgentEvidenceComparison({en=false}:{en?:boolean}) {
  const search=useSearch();
  const context=parseComparison(new URLSearchParams(search));
  const valid=Boolean(context);
  const [result,setResult]=useState<{key:string;data?:Pair;reason?:string}>({key:''});
  useEffect(()=>{
    if(!valid) return;
    const stop=new AbortController();
    fetch('/api/evidence-comparison'+search,{signal:stop.signal,cache:'no-store'})
      .then(async response=>{const body=await response.json();if(!response.ok){
        const detail=body?.error;
        throw Error(typeof detail==='object'&&detail?.code==='ARCHIVED_PROVENANCE_OBJECT_MISSING'?
          [detail.reason,detail.object_id,detail.dataset_version].filter(Boolean).join(' · '):'');}
        return body as Pair;})
      .then(data=>{if(!stop.signal.aborted)setResult({key:search,data});})
      .catch(err=>{if(!stop.signal.aborted)setResult({key:search,reason:err.message||'UNVERIFIED'});});
    return ()=>stop.abort();
  },[search,valid]);
  const t=(zh:string,english:string)=>en?english:zh;
  if(!context) return <p role="alert">{t('这条链接缺少完整的检查来源，请从已保存结果重新打开。','Open the comparison from the saved result to identify its source.')}</p>;
  const raw=sourcePath(context,context.ref)!;
  const data=result.key===search?result.data:null;
  return <section className={styles.comparison} aria-label={t('本次检查引用的残基比较','Residue comparison cited by this run')}>
    <nav className={styles.links}><a href={returnToAgent(context)}>← {t('返回该条检查结果','Return to this review')}</a>
      <a href={raw} target="_blank" rel="noreferrer">{t('查看原始依据','Open the original source')}</a></nav>
    {!data ? <p role="status">{result.key===search && result.reason ?
      (result.reason==='UNVERIFIED'?t('未能核实这个构象配对及数据版本。可打开原始依据核对。','The pair and dataset could not be verified. Inspect the original source.'):result.reason) :
      t('正在核对本次检查引用的两个构象…','Verifying both poses in the saved source…')}</p> : <>
      {data.badge&&<p><strong>{data.badge}</strong></p>}
      <h2>{data.left.label} · {data.right.label}</h2>
      <p>{t('受体残基重原子距离接触比较','Receptor residue contacts by heavy-atom distance')} · {data.threshold.toFixed(1)} Å</p>
      <dl className={styles.metrics}>
        <div><dt>{t('共同可判定位点','Comparable positions')}</dt><dd>{data.domainCount}</dd></div>
        <div><dt>{t('交集 / 并集','Intersection / union')}</dt><dd>{data.intersection} / {data.union}</dd></div>
        <div><dt>Jaccard</dt><dd>{data.jaccard===null?t('未定义','Undefined'):data.jaccard.toFixed(4)}</dd></div>
      </dl>
      <p>{t('接触重叠只计两侧均可判定的残基。Jaccard 为交集除以并集，并集为空时未定义。','Overlap is measured on residues observable in both poses. Jaccard is the intersection divided by the union and is undefined for an empty union.')}</p>
      <h3>{t('接触残基 · 标准序号','Contact residues · canonical positions')}</h3>
      <table><thead><tr><th>{t('接触归属','Contacts')}</th><th>{t('数量','Count')}</th><th>{t('残基序号','Residue positions')}</th></tr></thead>
      <tbody>{[[t('双方共有','Shared'),data.shared],[data.left.label+' · '+t('独有','only'),data.uniqueLeft],[data.right.label+' · '+t('独有','only'),data.uniqueRight]].map(([label,list])=><tr key={String(label)}>
        <th scope="row">{label}</th><td>{(list as number[]).length}</td><td>{(list as number[]).join(', ')||t('无','None')}</td></tr>)}</tbody></table>
      {data.professionalHref&&<a href={data.professionalHref} target="_blank" rel="noreferrer">{t('在该数据版本的残基比较中定位构象','Locate the poses in the source residue viewer')} ↗</a>}
      <details><summary>{t('数据版本、构象和原件','Dataset, poses and original artifact')}</summary>
        <dl className={styles.provenance}>{[
          [t('研究','Study'),data.studyId],[t('检查记录','Review run'),data.runId],[t('数据版本','Dataset'),data.version],
          [t('分析任务','Analysis job'),data.jobId],[t('比较记录','Pair record'),data.pairId],
          [data.left.label,data.left.poseId],[data.right.label,data.right.poseId],['SHA-256',data.sha256]
        ].map(([label,value])=><div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl></details>
    </>}
  </section>;
}
