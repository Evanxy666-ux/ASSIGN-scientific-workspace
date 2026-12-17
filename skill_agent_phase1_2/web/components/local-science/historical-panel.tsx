'use client';
import {useEffect,useState} from 'react';
import {ApiError,get} from './api-client';
import {CoordinateView} from './coordinate-view';
import type {ContactLine} from './coordinate-view';
import type {Translate} from './science-types';

type Event=ContactLine&{aa:string;type:string;distance:number;ligand_atom:string;protein_atom:string};
type Evidence={
  origin:'HISTORICAL_REPLAY';candidate:string;seed:number;attempt:number;selected_index:number;
  crop:number;full:number;construct:string;identity_key:string;sequence_sha256:string;
  files:Record<string,string>;sources:Record<string,{source:string;sha256:string}>;
  contacts:Event[];mapping:{canonical_position:number;source_index:number;aa:string}[];
};
const labels:Record<string,[string,string]>={
  hydrophobic_interaction:['疏水接触','Hydrophobic contact'],hydrogen_bond:['氢键','Hydrogen bond']
};
export function HistoricalPanel({base,t}:{base:string;t:Translate}){
  const [record,setRecord]=useState<Evidence|null>(null),[pending,setPending]=useState(false),[status,setStatus]=useState('');
  const [active,setActive]=useState<number|null>(null);
  const url=base+'/historical/panel-c';
  const [available,setAvailable]=useState(false);
  useEffect(()=>{
    let current=true;
    void get<{available:boolean}>(url+'/availability')
      .then(info=>{if(current)setAvailable(info.available);})
      .catch(e=>{if(current&&e instanceof ApiError&&e.code==='HISTORICAL_REPLAY_BINDING_FAILED'){
        setAvailable(true);setStatus(e.code);
      }});
    return ()=>{current=false;};
  },[url]);
  async function load(){
    setPending(true);setStatus('');
    try{setRecord(await get<Evidence>(url));}
    catch(e){setStatus(e instanceof ApiError?e.code:'LOCAL_SERVICE_UNAVAILABLE');}
    finally{setPending(false);}
  }
  const contacts=record?.contacts||[];
  const positions=[...new Set(contacts.map(c=>c.canonical_position))].sort((a,b)=>a-b);
  const visible=contacts.filter(c=>active===null||active===c.canonical_position);
  if(!available)return null;
  return <section className="panel" data-testid="historical-panel-c"><h2>{t('历史结构回放 · Panel C','Historical structure replay · Panel C')}</h2>
    <p>{t('查看冻结的预测蛋白–配体构象及对应的 PLIP 接触。此示例独立于当前研究候选。','Inspect the frozen predicted protein–ligand pose and its PLIP contacts. This example is separate from the study candidates.')}</p>
    {!record&&<button type="button" disabled={pending} onClick={()=>void load()}>{pending?t('正在核验…','Verifying…'):t('打开历史构象','Open historical pose')}</button>}
    {status&&<p role="alert" className="error">{status==='HISTORICAL_REPLAY_BINDING_FAILED'?t('历史文件未通过来源校验，无法展示此构象。','Historical files failed verification. The pose is unavailable.'):
      status==='HISTORICAL_REPLAY_UNAVAILABLE'?t('本地实例尚未配置此回放资料。','The replay bundle is unavailable on this instance.'):t('无法读取此回放，请检查本地服务。','Unable to read the replay. Check the local service.')}</p>}
    {record&&<>
      <h3>{record.candidate} · {t('预测的选定构象','Selected predicted pose')}</h3>
      <p><strong>HISTORICAL_REPLAY</strong> · Seed {record.seed} · {t('尝试','Attempt')} {record.attempt} · {t('样本索引','Sample index')} {record.selected_index} ({t('从 0 开始','zero-based')})</p>
      <dl className="metrics"><div><dt>{t('亲和力裁剪覆盖','Affinity crop coverage')}</dt><dd>{record.crop} / {record.full}</dd></div>
        <div><dt>{t('构建体范围','Construct range')}</dt><dd>{record.construct}</dd></div>
        <div><dt>{t('接触事件','Contact events')}</dt><dd>{contacts.length}</dd></div>
        <div><dt>{t('接触残基','Contact residues')}</dt><dd>{positions.length}</dd></div></dl>
      <p>{t('三维坐标覆盖裁剪后保留的受体残基。接触来自该预测样本的冻结 XML。','The coordinates cover the receptor residues retained in the crop. Contacts come from this predicted sample’s frozen XML.')}</p>
      <label>{t('聚焦接触残基','Inspect contact residue')}<select value={active??''} onChange={e=>setActive(e.target.value?Number(e.target.value):null)}>
        <option value="">{t('全部接触残基','All contact residues')}</option>{positions.map(pos=><option key={pos} value={pos}>{contacts.find(c=>c.canonical_position===pos)?.aa} {pos}</option>)}</select></label>
      <div style={{display:"grid",gridTemplateColumns:"repeat(auto-fit,minmax(min(100%, 345px),1fr))",gap:20,alignItems:"start"}}><CoordinateView auto path={url+'/structure'} expected={record.files['structure.pdb']} t={t} links={visible} residues={active===null?positions:[active]} active={active}/>
      <div className="table-wrap" style={{maxHeight:460,marginTop:12}}><table><caption style={{textAlign:"left",fontWeight:650,marginBottom:8}}>{t('冻结 PLIP 接触事件','Frozen PLIP contact events')} · {visible.length}</caption>
        <thead><tr>{[t('残基（Q01973）','Residue (Q01973)'),t('作用类型','Interaction'),t('蛋白原子','Protein atom'),t('配体原子','Ligand atom'),t('距离 (Å)','Distance (Å)')].map(h=><th key={h}>{h}</th>)}</tr></thead>
        <tbody>{visible.map(c=><tr key={[c.type,c.protein_serial,c.ligand_serial].join('-')}>
          <td>{c.aa} {c.canonical_position}</td><td>{labels[c.type]?t(...labels[c.type]):c.type}</td>
          <td>{c.protein_atom} · {c.protein_serial}</td><td>{c.ligand_atom} · {c.ligand_serial}</td><td>{c.distance.toFixed(2)}</td></tr>)}</tbody></table></div></div>
      <details><summary>{t('残基映射与来源文件','Residue mapping and source files')}</summary>
        <p>InChIKey · {record.identity_key}</p><p>{t('构建体序列 SHA-256','Construct sequence SHA-256')} · <code>{record.sequence_sha256}</code></p>
        <div className="table-wrap"><table><thead><tr><th>{t('文件','File')}</th><th>SHA-256</th></tr></thead><tbody>
          {(['structure','xml','mapping'] as const).map((a,i)=>{const name=['structure.pdb','report.xml','mapping.csv'][i];return <tr key={a}><td><a download href={'/api/v1'+url+'/'+a}>{name}</a></td><td><code>{record.files[name]}</code></td></tr>;})}</tbody></table></div>
        <ul>{Object.values(record.sources).map(s=><li key={s.source}>{s.source} · <code>{s.sha256}</code></li>)}</ul>
        <details><summary>{t('已映射的受体残基','Mapped receptor residues')} ({record.mapping.length})</summary><div className="table-wrap"><table><thead><tr>
          <th>{t('构建体编号','Construct index')}</th><th>{t('受体链','Receptor chain')}</th><th>{t('参考编号','Canonical position')}</th><th>{t('残基','Residue')}</th>
        </tr></thead><tbody>{record.mapping.map(r=><tr key={r.canonical_position}><td>{r.source_index}</td><td>A</td><td>{r.canonical_position}</td><td>{r.aa}</td></tr>)}</tbody></table></div></details>
      </details>
    </>}
  </section>;
}
