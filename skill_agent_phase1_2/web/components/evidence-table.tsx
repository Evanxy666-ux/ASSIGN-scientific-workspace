'use client';
import Link from '@/components/static-link';
import { useEffect, useState } from 'react';
import type { Candidate } from '@/lib/api';
import { formatNumber } from '@/lib/api';
import { Empty, Gate } from './ui';
import { Icon } from './icons';
type Filters={q:string;pool:string;tier:string;gate:string};
const defaults:Filters={q:'',pool:'all',tier:'all',gate:'all'};
export function EvidenceTable({records}:{records:Candidate[]}) {
  const [filters,setFilters]=useState<Filters>(defaults);
  const [exportStatus,setExportStatus]=useState('');
  useEffect(()=>{
    const read=()=>{const p=new URLSearchParams(window.location.search);setFilters({q:p.get('q')??'',pool:p.get('pool')==='current4'?'current4':'all',tier:['TIER1','TIER2_CONDITIONAL'].includes(p.get('tier')??'')?p.get('tier')!:'all',gate:['PASS','BOUNDARY_PASS','FAIL'].includes(p.get('gate')??'')?p.get('gate')!:'all'});};
    read();window.addEventListener('popstate',read);return()=>window.removeEventListener('popstate',read);
  },[]);
  const update=(patch:Partial<Filters>)=>{
    const next={...filters,...patch};setFilters(next);setExportStatus('');
    const url=new URL(window.location.href);
    for(const [key,value] of Object.entries(next)){if(value===''||value==='all')url.searchParams.delete(key);else url.searchParams.set(key,value);}
    window.history.replaceState(null,'',url);
  };
  const visible=records.filter(r=>(r.id+' '+r.identity.inchikey).toLowerCase().includes(filters.q.trim().toLowerCase())&&(filters.pool==='all'||r.selected)&&(filters.tier==='all'||r.tier===filters.tier)&&(filters.gate==='all'||r.gate===filters.gate));
  const exportCsv=()=>{
    const quote=(v:unknown)=>'"'+String(v??'NOT_RECORDED').replaceAll('"','""')+'"';
    const rows=[['id','Current4_non_ranked','predicted_IC50_like_nM_3_seed_median','best_J_RES','anchors_retained','gate','tier','experimental_validation','scope'],...visible.map(r=>[r.id,r.selected,r.predictedAffinityRaw,r.bestJres,r.anchors,r.gate,r.tier,r.experimentalValidation,'FROZEN_READ_ONLY'])];
    const blob=new Blob(['\uFEFF'+rows.map(row=>row.map(quote).join(',')).join('\r\n')],{type:'text/csv;charset=utf-8'});
    const url=URL.createObjectURL(blob);const a=document.createElement('a');a.href=url;a.download='ASSIGN_frozen_evidence_view.csv';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);setExportStatus(`已导出 ${visible.length} 行冻结证据`);
  };
  return <section className="panel evidence-panel"><div className="table-toolbar"><label className="search"><Icon name="search" size={17}/><input aria-label="搜索分子 ID 或 InChIKey" placeholder="搜索分子 ID / InChIKey" value={filters.q} onChange={e=>update({q:e.target.value})}/></label>
      <label className="filter-label">候选池<select aria-label="候选池" value={filters.pool} onChange={e=>update({pool:e.target.value})}><option value="all">全部 18 个候选</option><option value="current4">仅 Current4</option></select></label>
      <label className="filter-label">证据级别<select aria-label="证据级别" value={filters.tier} onChange={e=>update({tier:e.target.value})}><option value="all">全部 Tier</option><option value="TIER1">Tier 1</option><option value="TIER2_CONDITIONAL">Tier 2 · 条件证据</option></select></label>
      <label className="filter-label">Gate<select aria-label="Gate 状态" value={filters.gate} onChange={e=>update({gate:e.target.value})}><option value="all">全部 Gate</option><option value="PASS">通过</option><option value="BOUNDARY_PASS">边界通过</option><option value="FAIL">未通过</option></select></label>
      <button className="button" onClick={exportCsv} disabled={!visible.length}><Icon name="download" size={16}/>导出 CSV</button></div>
    <div className="table-summary"><span role="status" data-testid="result-count">显示 {visible.length} / {records.length} 个候选</span><span>按 ID 展示 · 不构成候选排名</span><button className="text-button" onClick={()=>update(defaults)}>重置筛选</button></div>
    {visible.length?<div className="table-scroll" tabIndex={0} role="region" aria-label="候选证据表，可横向滚动"><table><caption className="sr-only">historical-study 冻结候选证据；数值为预测 IC50-like，不是实验活性。</caption><thead><tr><th scope="col">分子 / 候选池</th><th scope="col">Predicted IC50-like<small>nM · 3-seed median</small></th><th scope="col">Best J_RES</th><th scope="col">保留锚点</th><th scope="col">Gate V2</th><th scope="col">证据级别</th><th scope="col">实验验证</th><th scope="col"><span className="sr-only">详情</span></th></tr></thead>
      <tbody>{visible.map(r=><tr key={r.id} data-testid="evidence-row"><th scope="row"><Link href={`/candidates/${r.id}/`} className="candidate-id">{r.id}</Link>{r.selected?<small className="pool-label">Current4</small>:<small className="muted">冻结候选</small>}</th><td className="numeric" title={r.predictedAffinityRaw}>{formatNumber(r.predictedAffinity,6)}</td><td><div className="mini-bar"><i style={{width:`${r.bestJres*100}%`}}/><span className="numeric">{r.bestJres.toFixed(4)}</span></div></td><td className="numeric">{r.anchors} <span className="muted">/ {r.anchorTotal}</span></td><td><Gate value={r.gate}/></td><td><span className={r.tier==='TIER1'?'tier':'tier conditional'}>{r.tier==='TIER1'?'Tier 1':'Tier 2 · 条件'}</span></td><td className="muted">未建立</td><td><Link href={`/candidates/${r.id}/`} aria-label={`查看 ${r.id} 详情`} className="icon-button"><Icon name="arrow" size={17}/></Link></td></tr>)}</tbody></table></div>:<Empty title="没有匹配的冻结候选" description="请调整分子 ID、候选池或证据级别；缺失记录不会补为 0。"/>}
    <p className="table-foot">数值来自同一历史 Construct / D2 Protocol。Best J_RES 表示与两项参考接触集合的最高相似度，不证明相同结合模式。</p><span className="sr-only" role="status">{exportStatus}</span>
  </section>;
}
