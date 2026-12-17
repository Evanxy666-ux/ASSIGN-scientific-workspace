'use client';
import {useRef,useState} from 'react';
import {useRecord} from './syncraft-data';
import {ApiError,post} from './api-client';
import type {Translate} from './science-types';
type Result={model:string;model_version:string;provenance:string;contract_sha256?:string;endpoints:unknown[]};
type Endpoint={endpoint_id:string;group:string;task_type:string;units:string;parent_value:number|null;child_value:number|null;delta:number|null;delta_units:string;status:string};
type Comparison={rows:Endpoint[];parent:Result|null;child:Result|null;applicability:string;comparable:boolean};
const number=(v:number|null)=>v==null?'—':Intl.NumberFormat('en',{maximumSignificantDigits:5}).format(v);
export function AdmetComparison({path,available,t}:{path:string;available:boolean;t:Translate}){
  const [revision,refresh]=useState(0),[group,setGroup]=useState(''),[busy,setBusy]=useState(''),[error,setError]=useState('');
  const pending=useRef<Record<string,string>>({}),lock=useRef(false);
  const record=useRecord<Comparison>(path+'/admet',revision);
  async function run(role:'parent'|'child'){
    if(lock.current)return;lock.current=true;setBusy(role);setError('');
    try{pending.current[role]??=crypto.randomUUID();await post(path+'/admet',{role},pending.current[role]);delete pending.current[role];refresh(n=>n+1);}
    catch(err){setError(err instanceof ApiError?err.code:'LOCAL_SERVICE_UNAVAILABLE');}
    finally{lock.current=false;setBusy('');}
  }
  const d=record.data;
  if(!d)return <p role={record.error?'alert':'status'}>{record.error??t('读取 ADMET 结果…','Loading ADMET results…')}</p>;
  const groups=Array.from(new Set(d.rows.map(e=>e.group)));
  const selected=group||groups[0],rows=d.rows.filter(e=>e.group===selected);
  return <section className="panel" data-testid="admet-comparison"><header className="sc-title"><div><h2>{t('ADMET 母子比较','ADMET comparison')}</h2><p>{t('概率变化以百分点表示。连续指标沿用模型端点单位。','Classification changes are in percentage points. Continuous endpoints retain their model units.')}</p></div><a download href={'/api/v1'+path+'/admet.csv'}>{t('下载完整表格','Download full table')}</a></header>
    <div className="sc-models">{(['parent','child'] as const).map(role=><div key={role}><strong>{role==='parent'?t('母体','Parent'):t('衍生物','Derivative')}</strong>{d[role]?<p>{d[role].model} {d[role].model_version} · {d[role].endpoints.length} {t('项端点','endpoints')} · {d[role].provenance}</p>:<p>NOT_AVAILABLE</p>}
    {!d[role]&&<button disabled={!available||!!busy} onClick={()=>void run(role)}>{busy===role?t('正在本地计算…','Computing locally…'):t('运行 CPU 预测','Run CPU prediction')}</button>}</div>)}</div>
    {error&&<p role="alert">{error}</p>}<p>{t('适用域','Applicability domain')} · {d.applicability}</p>
    <div className="sc-tabs" aria-label={t('端点分类','Endpoint group')}>{groups.map(g=><button key={g} aria-pressed={selected===g} onClick={()=>setGroup(g)}>{g}</button>)}</div>
    <div className="table-wrap"><table><thead><tr>{[t('端点','Endpoint'),t('预测类型','Prediction'),t('母体','Parent'),t('衍生物','Derivative'),'Δ',t('单位','Unit'),t('比较资格','Comparison status')].map(k=><th key={k}>{k}</th>)}</tr></thead>
    <tbody>{rows.map(r=><tr key={r.endpoint_id}><th>{r.endpoint_id}</th><td>{r.task_type}</td><td>{number(r.parent_value)}</td><td>{number(r.child_value)}</td><td>{r.delta!=null&&r.delta>0?'+':''}{number(r.delta)} {r.delta!=null?r.delta_units:''}</td><td>{r.units}</td><td>{r.status}</td></tr>)}</tbody></table></div></section>;
}
