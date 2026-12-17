'use client';
import Link from 'next/link';
import {useEffect,useState} from 'react';
import {get,post,explain} from './api-client';
import {destination} from './navigation';
import type {Translate} from './science-types';

export type MolecularRow={id:string;name:string;role:string;full_inchikey:string;readonly:boolean;svg:string|null;
  properties:Record<string,number>;prediction:{predicted_ic50_like_nm:number|null;binder_probability:number|null;seed:number|null;run_id:string}|null;
  contacts:Record<string,{reference_jaccard?:number;parent_retention?:number;shared_count?:number}>;admet:Record<string,{value:number|null;units:string;status:string}>;
  vina:string|null;drugclip:string|null;edit_origin:string|null;fishing:{source_kind:string;row_count:number}|null};
type History={id:string;nominated_molecule_ids:string[];primary_lead_id?:string;nomination_sha256:string;created_at:string;rationale:string};
const number=(n:number|null|undefined)=>n==null?'—':Intl.NumberFormat(undefined,{maximumSignificantDigits:4}).format(n);
export function ExperimentalNominationPanel({base,study,en,t}:{base:string;study:string;en:boolean;t:Translate}){
  const [rows,setRows]=useState<MolecularRow[]>([]),[ids,setIds]=useState<string[]>([]),[primary,setPrimary]=useState(''),[history,setHistory]=useState<History[]>([]),[reason,setReason]=useState('');
  const [sort,setSort]=useState('ic50'),[error,setError]=useState(''),[busy,setBusy]=useState(false),[loaded,setLoaded]=useState(false);
  const endpoint=base+'/nominations';
  useEffect(()=>{
    setIds([]);setPrimary('');setReason('');setHistory([]);setRows([]);setError('');setLoaded(false);
  },[endpoint]);
  useEffect(()=>{
    let request:AbortController|undefined;
    const refresh=()=>{
      request?.abort();
      const ctl=new AbortController();
      request=ctl;
      get<{molecules:MolecularRow[];history:History[]}>(endpoint,ctl.signal).then(m=>{
        if(ctl.signal.aborted)return;
        const eligible=new Set(m.molecules.filter(row=>!row.readonly).map(row=>row.id));
        setRows(m.molecules);setHistory(m.history);setLoaded(true);setError('');
        setIds(previous=>previous.filter(id=>eligible.has(id)));
        setPrimary(previous=>eligible.has(previous)?previous:'');
      }).catch(error=>{if(!ctl.signal.aborted)setError(explain(error,en));});
    };
    const changed=(event:Event)=>{if((event as CustomEvent<string>).detail===study)refresh();};
    window.addEventListener('assign-study-updated',changed);
    refresh();
    return ()=>{request?.abort();window.removeEventListener('assign-study-updated',changed);};
  },[endpoint,en,study]);
  function value(r:MolecularRow){const contact=r.contacts.HEAVY_ATOM_DISTANCE;
    if(sort==='ic50')return r.prediction?.predicted_ic50_like_nm;
    if(sort==='retention')return contact?.parent_retention;
    if(sort==='jaccard')return contact?.reference_jaccard;
    return r.properties.QED;}
  const ordered=[...rows].sort((a,b)=>{const x=value(a),y=value(b);return x==null||y==null?(x==null?1:0)-(y==null?1:0):sort==='ic50'?x-y:y-x;});
  async function save(){setBusy(true);setError('');
    try{const item=await post<History>(endpoint,{nominated_molecule_ids:ids,primary_lead_id:primary||null,rationale:reason},crypto.randomUUID());setHistory(h=>[item,...h.filter(x=>x.id!==item.id)]);
      window.dispatchEvent(new CustomEvent('assign-nomination-saved',{detail:{study,id:item.id}}));}
    catch(e){setError(explain(e,en));}finally{setBusy(false);}}
  return <section className="panel" id="experimental-candidates" data-testid="experimental-nomination"><h2>{t('选择实验化合物候选','Experimental candidate nomination')}</h2>
    {history[0]&&<div className="locked-nomination"><h3>{t('已锁定实验候选清单','Experimental nomination saved')}</h3>
      <ul>{rows.filter(r=>history[0].nominated_molecule_ids.includes(r.id)).map(r=><li key={r.id}><b>{r.name}</b> · {r.id===history[0].primary_lead_id?t('优先验证','Primary'):t('已提名','Nominated')}</li>)}</ul>
      <p>{history[0].rationale}</p></div>}
    <details key={history[0]?.id||'new'} open={!history[0]}><summary>{history[0]?t('展开修改提名','Edit nomination'):t('选择与比较化合物','Compare and choose compounds')}</summary>
    <label>{t('排序指标','Sort by')}<select value={sort} onChange={e=>setSort(e.target.value)}><option value="ic50">Predicted IC50-like (nM)</option><option value="retention">{t('母体接触保留率','Parent contact retention')}</option><option value="jaccard">{t('参考结构 Jaccard','Reference Jaccard')}</option><option>QED</option></select></label>
    <div className="table-wrap"><table><thead><tr>{[t('提名','Nominate'),t('分子','Molecule'),'InChIKey','Vina / DrugCLIP','Predicted IC50-like (nM)','P(binder)','4.0 Å Jaccard',t('母体保留率','Parent retention'),'QED','ADMET','Target Fishing'].map(k=><th key={k}>{k}</th>)}</tr></thead>
    <tbody>{ordered.map(r=><tr key={r.id}><td>{r.readonly?t('参考','Reference'):<input type="checkbox" aria-label={r.name} disabled={busy||!ids.includes(r.id)&&ids.length>=12} checked={ids.includes(r.id)} onChange={e=>{if(!e.target.checked&&primary===r.id)setPrimary('');setIds(s=>e.target.checked?[...s,r.id]:s.filter(x=>x!==r.id));}}/>}</td>
      <th>{r.svg&&<img width={80} alt={r.name} src={'data:image/svg+xml;charset=utf-8,'+encodeURIComponent(r.svg)}/>} {r.name}<small>{r.role==='PARENT'?t('母体','Parent'):r.role==='REFERENCE'?t('参考物','Reference'):r.role==='DERIVATIVE'?(r.edit_origin==='LOCAL_RULE'?t('规则衍生物','Local derivative'):t('AI 衍生物','AI derivative')):t('初筛候选','Candidate')}</small></th><td><details className="provenance-drawer"><summary>{t('溯源','Source')}</summary>{r.full_inchikey}</details></td><td>{r.vina??'—'} / {r.drugclip??'—'}</td>
      <td>{number(r.prediction?.predicted_ic50_like_nm)}</td><td>{number(r.prediction?.binder_probability)}</td><td>{number(r.contacts.HEAVY_ATOM_DISTANCE?.reference_jaccard)}</td><td>{r.contacts.HEAVY_ATOM_DISTANCE?.parent_retention!=null?number(r.contacts.HEAVY_ATOM_DISTANCE.parent_retention*100)+'%':'—'}</td>
      <td>{number(r.properties.QED)}</td><td><details><summary>{Object.keys(r.admet).length}</summary>{Object.entries(r.admet).map(([k,v])=><p key={k}>{k} · {number(v.value)} {v.units} · {v.status}</p>)}</details></td><td>{r.fishing?r.fishing.source_kind+' · '+r.fishing.row_count:'—'}</td></tr>)}</tbody></table></div>
    {loaded&&!rows.length&&<p>{t('尚无具备化学身份的分子。','No registered molecular identities yet.')}</p>}
    <label>{t('优先验证分子（可选）','Primary candidate (optional)')}<select value={primary} onChange={e=>setPrimary(e.target.value)}><option value="">—</option>{rows.filter(r=>ids.includes(r.id)).map(r=><option key={r.id} value={r.id}>{r.name}</option>)}</select></label>
    <label>{t('实验遴选依据','Experimental nomination rationale')}<textarea maxLength={4000} value={reason} onChange={e=>setReason(e.target.value)}/></label>
    <button disabled={busy||!ids.length||!reason.trim()} onClick={()=>void save()}>{t('保存实验候选提名清单','Save experimental candidate nomination')}</button>
    </details>
    {error&&<p role="alert">{error}</p>}
      {history[0]&&<details className="provenance-drawer"><summary>{t('数据溯源与校验哈希（点击展开）','Provenance and checksums')}</summary>{history[0].nomination_sha256}</details>}
  </section>;
}
