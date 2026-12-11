'use client';
import {useEffect,useState} from 'react';
import {get} from './api-client';
import type {AdmetResult} from './admet-view';
import {metric} from './science-types';
import type {Submit,Translate,Version} from './science-types';

type Summary={computed_count:number;skipped_count:number;remaining_count:number;elapsed_ms:number};
export function BatchAdmet({base,version,results,available,submit,busy,t}:{base:string;version:Version;results:AdmetResult[];available:boolean;submit:Submit;busy:boolean;t:Translate}){
  const [summary,setSummary]=useState<Summary|null>(null),[open,setOpen]=useState(false),[running,setRunning]=useState(false);
  type Subject={role:string;version_id:string;identity_hash:string;name:string};
  const [children,setChildren]=useState<{identity_hash:string;mol_id:string}[]>([]),[selected,setSelected]=useState<string[]>([]),[loadError,setLoadError]=useState(false);
  useEffect(()=>{const controller=new AbortController();setSelected([]);setChildren([]);setLoadError(false);
    get<Subject[]>(base+'/fishing/handoffs/subjects',controller.signal).then(rows=>{if(!controller.signal.aborted)setChildren(rows.filter(s=>s.role==='DERIVATIVE'&&s.version_id===version.id).map(s=>({identity_hash:s.identity_hash,mol_id:s.name})));}).catch(()=>{if(!controller.signal.aborted)setLoadError(true);});
    return ()=>controller.abort();
  },[base,version.id,results.length]);
  const molecules=Array.from(new Map([...version.candidates,...children].map(c=>[c.identity_hash,c])).values());
  const byIdentity=new Map<string,AdmetResult>();
  for(const r of results){
    if(r.version_id===version.id && r.execution_origin==='LOCAL_CPU_INFERENCE' && r.model_version==='2.0.1' && r.provenance==='REAL_COMPUTED' && !byIdentity.has(r.identity_hash))byIdentity.set(r.identity_hash,r);
  }
  const measured=molecules.flatMap(c=>{const r=byIdentity.get(c.identity_hash);return r?[{c,r}]:[];});
  const remaining=molecules.length-measured.length;
  const endpoints=measured[0]?.r.endpoints??[];
  async function run(selection?:string[]){
    setRunning(true);
    try{const done=await submit('/admet-predictions/batch',{version_id:version.id,...(selection?{identity_hashes:selection,include_derivatives:true}:{include_uncomputed:true,include_derivatives:true})},t('批量预测已登记。','Batch predictions saved.')) as Summary|undefined;
      if(done){setSummary(done);setOpen(true);}
    }finally{setRunning(false);}
  }
  function csv(){
    const rows=[['endpoint','units',...measured.flatMap(({c})=>[c.mol_id+' value',c.mol_id+' status',c.mol_id+' source SHA-256'])],
      ...endpoints.map(e=>[e.endpoint_id,e.units,...measured.flatMap(({r})=>{const v=r.endpoints.find(x=>x.endpoint_id===e.endpoint_id);return [v?.value??'',v?.status??'NOT_AVAILABLE',r.source_sha256];})])];
    const quote=(v:string|number)=>'"'+String(typeof v==='string'&&/^[=+@-]/.test(v)?"'"+v:v).replaceAll('"','""')+'"';
    const url=URL.createObjectURL(new Blob(['\uFEFF'+rows.map(row=>row.map(quote).join(',')).join('\r\n')],{type:'text/csv;charset=utf-8'}));
    const a=document.createElement('a');a.href=url;a.download='admet-comparison.csv';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
  }
  return <section aria-label={t('批量 ADMET','Batch ADMET')} data-testid="batch-admet">
    <details><summary>{t('选择母体与衍生物','Select parent and derivatives')}</summary>
      {loadError&&<p role="alert">{t('衍生物列表读取失败。','Could not load derivatives.')}</p>}
      {molecules.map(m=><label key={m.identity_hash}><input type="checkbox" checked={selected.includes(m.identity_hash)} disabled={!selected.includes(m.identity_hash)&&selected.length>=20} onChange={e=>setSelected(s=>e.target.checked?[...s,m.identity_hash]:s.filter(v=>v!==m.identity_hash))}/>{m.mol_id}</label>)}
      <button disabled={busy||running||!available||!selected.length} onClick={()=>void run(selected)}>{t('计算所选分子 ADMET','Predict ADMET for selected molecules')}</button></details>
    <div className="actions"><button className="primary" disabled={busy||running||!available||!remaining} onClick={()=>void run()}>
      {t('一键批量计算未测合格分子 ADMET','Batch ADMET')} ({remaining})</button>
      {!!measured.length&&<button aria-expanded={open} onClick={()=>setOpen(!open)}>{t('多分子横向对比','Compare molecules')}</button>}</div>
    <p aria-live="polite">{running?t('正在本机加载模型并逐分子推理…','Loading the local model and predicting each molecule…'):summary?
      t('本批新增 '+summary.computed_count+' 个结果，跳过 '+summary.skipped_count+' 个已有结果。','Computed '+summary.computed_count+' results and skipped '+summary.skipped_count+' existing results.') :
      remaining>20?t('每批最多计算 20 个身份。','Each batch computes up to 20 identities.'):null}</p>
    {open&&measured.length>0&&<><button onClick={csv}>{t('导出对比 CSV','Export comparison CSV')}</button>
    <div className="table-wrap"><table data-testid="batch-admet-comparison"><caption>{t('ADMET-AI 2.0.1 模型预测','ADMET-AI 2.0.1 model predictions')}</caption>
    <thead><tr><th>Endpoint</th><th>{t('单位','Units')}</th>{measured.map(({c})=><th key={c.identity_hash}>{c.mol_id}</th>)}</tr></thead>
    <tbody>{endpoints.map(e=><tr key={e.endpoint_id}><th>{e.endpoint_id}</th><td>{e.units}</td>{measured.map(({c,r})=>{const v=r.endpoints.find(x=>x.endpoint_id===e.endpoint_id);return <td key={c.identity_hash}>{metric(v?.value)}{v?.status!=='SOURCE_RANGE_VALID'&&<small>{v?.status??'NOT_AVAILABLE'}</small>}</td>;})}</tr>)}</tbody></table></div></>}
  </section>;
}
