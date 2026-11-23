'use client';

import {useEffect,useState} from 'react';
import {api} from '@/lib/platform-api';
type Prediction={seed:number;predicted_nm:number;predicted_binder_probability?:number|null;contact_events:number;canonical_residues:number;selected_structure_artifact_id:string};
type Result={molecule_id:string;target_accession:string;predicted_median_nm:number;predicted_range_nm:[number,number];
  seeds:Prediction[];common_coverage:number[];consensus_residues:number[];reference_status:'COMPARABLE'|'NOT_AVAILABLE'|'NOT_COMPARABLE';jaccard:number|null};
type Results={status:'WAITING'|'AVAILABLE';schema_version?:string;artifact_id?:string;package_artifact_id?:string|null;package_sha256?:string|null;summary_sha256?:string;scope_sha256?:string;molecules:Result[]};

function download(id:string){return '/api/v1/artifacts/'+encodeURIComponent(id)+'/download';}

function validSeed(seed:Prediction,requireProbability:boolean){
  if(!Number.isFinite(seed.predicted_nm)||seed.predicted_nm<=0)return false;
  const p=seed.predicted_binder_probability;
  return p==null?!requireProbability:Number.isFinite(p)&&p>=0&&p<=1;
}

export function ProspectiveSeedResults({base,scopeHash,en}:{base:string;scopeHash:string;en:boolean}){
  const [data,setData]=useState<Results|null>(null),[failed,setFailed]=useState(false);
  useEffect(()=>{
    const c=new AbortController();let timer:ReturnType<typeof setTimeout>;
    setData(null);setFailed(false);
    async function read(){
      try{
        const r=await api<Results>(base+'/results',{signal:c.signal});
        if(c.signal.aborted)return;
        if(!['WAITING','AVAILABLE'].includes(r.status)||!Array.isArray(r.molecules))throw Error();
        if(r.status==='AVAILABLE'&&(r.scope_sha256!==scopeHash||!r.artifact_id||!r.molecules.length||r.molecules.some(m=>
          !Number.isFinite(m.predicted_median_nm)||m.predicted_range_nm?.length!==2||!m.predicted_range_nm.every(Number.isFinite)||
          !Array.isArray(m.consensus_residues)||!Array.isArray(m.common_coverage)||
          [...m.seeds.map(s=>s.seed)].sort((a,b)=>a-b).join(',')!=='17,29,43'||
          !m.seeds.every(s=>validSeed(s,r.schema_version==='ProspectiveThreeSeedSummary.v2')))))throw Error();
        setData(r);setFailed(false);if(r.status==='AVAILABLE')return;
      }catch{if(c.signal.aborted)return;setFailed(true);}
      timer=setTimeout(read,15000);
    }
    void read();return ()=>{c.abort();clearTimeout(timer);};
  },[base,scopeHash]);
  const format=(v:number)=>v.toLocaleString(en?'en':'zh-CN',{maximumSignificantDigits:6});
  if(failed)return <p role="status">{en?'The registered summary is temporarily unavailable.':'暂时无法读取已登记的科研汇总。'}</p>;
  if(!data||data.status!=='AVAILABLE')return <p role="status">{en?'Waiting for the verified results package.':'正在等待核验后的三 Seed 结果包。'}</p>;
  return <section aria-label={en?'Three-seed results':'三 Seed 结果'}><h3>{en?'Three-seed results':'三 Seed 结果'}</h3>
    {data.molecules.map(m=><article key={m.molecule_id}><h4>{m.molecule_id} · {m.target_accession}</h4>
      <p>{en?'Predicted IC50-like median':'预测 IC50-like 中位数'} <strong>{format(m.predicted_median_nm)} nM</strong> · {en?'Range':'范围'} {m.predicted_range_nm.map(format).join(' – ')} nM</p>
      {m.predicted_range_nm[1]>0&&<figure className="seed-prediction-chart">
        <figcaption>{en?'Predicted IC50-like by seed (nM)':'逐 Seed 预测 IC50-like（nM）'}</figcaption>
        {m.seeds.map(s=><div key={s.seed}><span>Seed {s.seed}</span><span aria-hidden="true" className="seed-chart-track"><i style={{width:(100*s.predicted_nm/m.predicted_range_nm[1])+'%'}}/></span><span>{format(s.predicted_nm)}</span></div>)}
      </figure>}
      <div className="research-table-scroll"><table><caption>{en?'Predictions and contacts by seed':'逐 Seed 预测与接触'}</caption><thead><tr><th>Seed</th><th>{en?'Predicted IC50-like (nM)':'预测 IC50-like（nM）'}</th><th>{en?'Predicted binder probability':'预测结合概率'}</th><th>{en?'PLIP events':'PLIP 接触事件'}</th><th>{en?'Canonical residues':'不同规范残基'}</th><th>{en?'Selected complex':'选中复合物'}</th></tr></thead>
        <tbody>{m.seeds.map(s=><tr key={s.seed}><th scope="row">{s.seed}</th><td>{format(s.predicted_nm)}</td><td>{s.predicted_binder_probability==null?(en?'Unavailable in this snapshot':'此快照未登记'):format(s.predicted_binder_probability)}</td><td>{s.contact_events}</td><td>{s.canonical_residues}</td><td>{s.selected_structure_artifact_id?<a href={download(s.selected_structure_artifact_id)} download>{en?'Download structure':'下载结构'}</a>:'—'}</td></tr>)}</tbody></table></div>
      <p>{en?'Consensus contact residues':'共识接触残基'} · {m.common_coverage.length===0?(en?'No jointly evaluable residues':'无共同可评价残基'):m.consensus_residues.length?m.consensus_residues.join(', '):(en?'None observed within shared coverage':'共同覆盖范围内未观察到')}</p>
      <p>{m.reference_status==='COMPARABLE'&&Number.isFinite(m.jaccard)?'Jaccard · '+format(m.jaccard!):
        m.reference_status==='NOT_COMPARABLE'?(en?'Jaccard unavailable for the registered reference and coverage.':'当前参考物与残基覆盖不满足 Jaccard 比较条件。'):
        (en?'Jaccard unavailable until a comparable reference is registered.':'暂无合格参考物可用于 Jaccard 比较。')}</p></article>)}
    {data.package_artifact_id&&data.package_sha256&&/^[a-f0-9]{64}$/.test(data.package_sha256)&&<p><a href={download(data.package_artifact_id)} download>{en?'Download three-seed evidence (ZIP)':'下载三 Seed 科研证据包（ZIP）'}</a></p>}
    {data.summary_sha256&&/^[a-f0-9]{64}$/.test(data.summary_sha256)&&<p>{en?'Download results':'下载结果'}{' '}
      {(['csv','html','pdf'] as const).map(kind=><span key={kind}><a download href={'/api/v1'+base+'/results/report.'+kind+'?locale='+(en?'en':'zh')+'&summary_sha256='+data.summary_sha256}>{kind.toUpperCase()}</a>{' '}</span>)}</p>}
    {data.artifact_id&&<a href={download(data.artifact_id)} download>{en?'Download evidence manifest (JSON)':'下载科研证据清单（JSON）'}</a>}
  </section>;
}
