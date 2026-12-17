import Link from 'next/link';
import type {Translate} from './science-types';
import type {View} from './navigation';
import {destination} from './navigation';

type HistoricalIdentity={id:string; label:string; source_id:string; role:string; full_inchikey:string};
type HistoricalProperty={id:string; molecule_id?:string; molecule:string; kind:string; status:string; reason?:string;
  source_sha256?:string; model?:string; values?:Record<string,string>;
  endpoints?:{endpoint:string;value:number;unit:string;applicability:string;range_status:string}[]};
export type HistoricalAssets={
  constructs:{id:string;type:string;accession:string;sequence_sha256:string;canonical_positions:(number|null)[]}[];
  molecules:HistoricalIdentity[];
  lineage:{id:string;parent_id:string;child_id:string;edit_sha256:string;operations:unknown[]}[];
  evidence:HistoricalProperty[];
};

export function historicalPage(data:HistoricalAssets|undefined,view:View){
  if(!data)return false;
  if(view==='nominations')return data.molecules.some(m=>m.role==='PARENT');
  if(view==='syncraft')return data.lineage.length>0;
  if(view==='admet')return data.evidence.some(e=>e.kind==='ADMET');
  return view==='constructs'&&data.constructs.length>0;
}

export function HistoricalEvidence({data,view,study,t}:{data:HistoricalAssets;view:View;study:string;t:Translate}){
  const lookup=new Map(data.molecules.map(m=>[m.id,m]));
  const binding=(m:HistoricalIdentity)=>destination('binding-predictions',study)+'&molecule='+encodeURIComponent(m.id);
  if(view==='admet')return <section className="panel"><h2>{t('已登记的历史 ADMET','Registered historical ADMET')}</h2>
    {data.evidence.filter(e=>e.kind==='ADMET').map(e=><details key={e.id}><summary>{lookup.get(e.molecule_id||'')?.label||e.molecule} · {e.model||t('来源待核验','Source pending')}</summary>
      {e.status==='HISTORICAL_SOURCE_VERIFIED'?<table><thead><tr>{[t('端点','Endpoint'),t('预测值','Prediction'),t('单位','Unit'),t('适用性','Applicability')].map(v=><th key={v}>{v}</th>)}</tr></thead>
        <tbody>{e.endpoints?.map(r=><tr key={r.endpoint}><td>{r.endpoint}</td><td>{r.value}</td><td>{r.unit}</td><td>{r.applicability}</td></tr>)}</tbody></table>:<p>{e.reason}</p>}
      <small>SHA-256 <code>{e.source_sha256}</code></small></details>)}</section>;
  if(view==='constructs')return <section className="panel"><h2>{t('历史预测构建体','Historical prediction constructs')}</h2>
    {data.constructs.map(c=><details key={c.id}><summary>{c.accession} · {c.type} · {c.canonical_positions.length} aa</summary><p>{t('标准残基映射','Canonical positions')} {c.canonical_positions.map(v=>v??'–').join(', ')}</p>
      <small>SHA-256 <code>{c.sequence_sha256}</code></small></details>)}</section>;
  if(view==='syncraft')return <section className="panel"><h2>{t('历史母体与衍生物','Historical parent–derivative records')}</h2>
    {data.lineage.map(e=>{const p=lookup.get(e.parent_id),c=lookup.get(e.child_id);return <details key={e.id}><summary>{p?.label} → {c?.label}</summary>
      <p><code>{p?.full_inchikey}</code> → <code>{c?.full_inchikey}</code></p><pre>{JSON.stringify(e.operations,null,2)}</pre>
      <small>SHA-256 <code>{e.edit_sha256}</code></small>{c&&<p><Link href={binding(c)}>{t('查看结合预测','View binding predictions')}</Link></p>}</details>;})}</section>;
  return <section className="panel"><h2>{t('历史母体','Historical parent molecules')}</h2>
    {data.molecules.filter(m=>m.role==='PARENT').map(m=><article key={m.id}><Link href={binding(m)}>{m.label}</Link><p><code>{m.full_inchikey}</code></p>
      {data.evidence.filter(e=>e.molecule_id===m.id&&e.kind==='PHYSICOCHEMICAL').map(e=><details key={e.id}><summary>{t('已登记理化性质','Registered properties')}</summary>
        {e.values?<dl>{Object.entries(e.values).map(([k,v])=><div key={k}><dt>{k}</dt><dd>{v}</dd></div>)}</dl>:<p>{e.reason}</p>}</details>)}</article>)}</section>;
}
