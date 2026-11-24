'use client';
import {useEffect,useRef,useState} from 'react';
import {ApiError,get,post} from './api-client';
import {CoordinateView,downloadJson,type ContactLine,type ResidueSite} from './coordinate-view';
import {updateLocation} from './research-context';
import type {Translate} from './science-types';

export type Contact=ResidueSite & {canonical_position:number;aa:string;interaction_type:string;protein_serial?:number;ligand_serial?:number};
export type Pose={id:string;label:string;source_type:string;provenance:string;scientific_status:string;accession:string;ligand_name:string;ligand_inchikey:string;identity_hash?:string;contact_status:string;construct:string;coverage:number[];contacts:Contact[];artifacts:Record<string,string>;limitations:string[];source_url?:string;receptor_context:string};
type Method='PLIP_CHEMICAL'|'HEAVY_ATOM_DISTANCE';
export type Row=ResidueSite&{canonical_position:number;aa:string;distance_angstrom?:number|null;protein_atom?:string;ligand_atom?:string;protein_serial?:number;ligand_serial?:number;reason?:string;states?:Record<string,string>};
export type Analysis={id:string;pose_id:string;method:Method;status:string;provenance:string;rows:Row[];contacts?:Contact[];reason?:string};
type Side={analysis_id:string;pose_id:string;role:string;observable:number[];positive:number[];retained:number[];only:number[];retention_ratio:number|null};
export type Comparison={id:string;method:Method;threshold:number|null;comparison_role:string;status:string;reason?:string;jaccard:number|null;intersection_size:number;union_size:number;common_coverage:number[];shared:number[];left:Side;right:Side;matrix:{canonical_position:number;left:string;right:string;comparable:boolean;left_reason:string;right_reason:string}[]};
const phases=['3.5','4.0','4.5','5.0'];
const label=(s:string)=>s.replaceAll('_',' ').toLowerCase();
const errorCode=(e:unknown)=>e instanceof ApiError?e.code:e instanceof Error?e.message:'RESOURCE_UNAVAILABLE';
const decimal=(n:number|null|undefined)=>typeof n==='number'?n.toFixed(3):'—';
export function PoseArt({p,base,study,t,selected,links,method,threshold,analysis,compact=false}:{p:Pose;base:string;study:string;t:Translate;selected?:ResidueSite;links:ContactLine[];method?:string;threshold?:number|null;analysis?:string;compact?:boolean}){
  const resource=base+'/poses/'+p.id;
  return <CoordinateView auto compact={compact} path={resource+'/structure'} expected={p.artifacts.structure} coordinates={p.artifacts.coordinates?{path:resource+'/coordinates',sha:p.artifacts.coordinates}:undefined} t={t} links={links} selected={selected}
    evidence={{research:study,molecule:p.ligand_name,pose:p.id,label:p.label,source:p.source_type,method,threshold,analysis}}/>;
}
export function linesFor(contacts:Contact[]){
  return contacts.flatMap(r=>r.protein_serial&&r.ligand_serial?[{protein_serial:r.protein_serial,ligand_serial:r.ligand_serial,canonical_position:r.canonical_position}]:[]);
}
export function linksForDistance(rows:Row[],threshold:string,selected:number|null):ContactLine[]{
  return rows.filter(r=>r.states?.[threshold]==='OBSERVED_CONTACT'&&r.protein_atom&&r.ligand_atom&&(!selected||r.canonical_position===selected)).map(r=>({protein_serial:r.protein_serial??0,ligand_serial:r.ligand_serial??0,canonical_position:r.canonical_position,site:r.protein_serial&&r.ligand_serial?undefined:r,protein_atom:r.protein_atom,ligand_atom:r.ligand_atom}));
}
function oriented(c:Comparison,left:Pose,right:Pose){
  if(c.left.pose_id===left.id&&c.right.pose_id===right.id)return c;
  if(c.right.pose_id!==left.id||c.left.pose_id!==right.id)return null;
  return {...c,left:c.right,right:c.left,matrix:c.matrix.map(r=>({...r,left:r.right,right:r.left,left_reason:r.right_reason,right_reason:r.left_reason}))};
}
function getAnalyses(base:string,id:string){
  return get<{analyses:Analysis[];qualifications:unknown[]}>(base+'/poses/'+id+'/analyses');
}
export function ComparePoses({base,study,poses,left,right,t,search,saved}:{saved:Comparison[];base:string;study:string;poses:Pose[];left:Pose;right:Pose;t:Translate;search:URLSearchParams}){
  const path=base+'/contact-comparisons',method:Method=search.get('contactMethod')==='PLIP_CHEMICAL'?'PLIP_CHEMICAL':'HEAVY_ATOM_DISTANCE';
  const cut=phases.includes(search.get('threshold')||'')?search.get('threshold')!:'4.0';
  const [datasets,setDatasets]=useState<{a:Analysis[];b:Analysis[]}|null>(null),[comp,setComp]=useState<Comparison|null>(null);
  const [err,setErr]=useState(''),[busy,setBusy]=useState(false),[selected,select]=useState<number|null>(null),[single,setSingle]=useState<'both'|'left'|'right'>('both');
  const token=useRef(0);
  useEffect(()=>{
    const n=++token.current;setDatasets(null);setComp(null);setErr('');select(null);setBusy(false);
    Promise.all([getAnalyses(base,left.id),getAnalyses(base,right.id)]).then(([l,r])=>{
      if(token.current===n){setDatasets({a:l.analyses,b:r.analyses});const lver=l.analyses.filter(x=>x.status==='COMPUTED'&&x.method===method).at(-1),rver=r.analyses.filter(x=>x.status==='COMPUTED'&&x.method===method).at(-1);setComp(saved.map(c=>oriented(c,left,right)).find(c=>c && c.left.analysis_id===lver?.id && c.right.analysis_id===rver?.id && c.method===method && c.threshold===(method==='HEAVY_ATOM_DISTANCE'?Number(cut):null))||null);}
    }).catch(e=>{if(token.current===n)setErr(errorCode(e));});
    return()=>{token.current++;};
  },[base,left.id,right.id,method,cut]);
  const latest=(items:Analysis[]|undefined)=>items?.filter(x=>x.method===method&&x.status==='COMPUTED').at(-1);
  const a=latest(datasets?.a),b=latest(datasets?.b);
  const point=(p:Pose,r:Analysis|undefined)=>r?r.rows?.find(x=>x.canonical_position===selected&&x.auth_seq_id!=null&&x.chain):p.contacts.find(c=>c.canonical_position===selected);
  const compare=async()=>{
    if(!a||!b||busy)return;const n=token.current;setBusy(true);setErr('');setComp(null);
    try{const x=await post<Comparison>(path,{left_id:a.id,right_id:b.id,threshold:method==='HEAVY_ATOM_DISTANCE'?Number(cut):null},crypto.randomUUID());
      if(token.current===n){if(x.left?.pose_id!==left.id||x.right?.pose_id!==right.id)throw Error('COMPARISON_SCOPE_MISMATCH');setComp(x);}
    }catch(e){if(token.current===n)setErr(errorCode(e));}finally{if(token.current===n)setBusy(false);}
  };
  const side=(p:Pose,r:Analysis|undefined,role:string)=>{
    const src=method==='PLIP_CHEMICAL'?(r?r.contacts||[]:p.contacts).filter(c=>selected===null||c.canonical_position===selected):[];
    const site=point(p,r);
    return <section key={p.id} aria-label={role+' · '+p.label}><h4>{role} · {p.ligand_name}</h4><p className="mol-status-text">{p.label} · {label(p.source_type)}</p>
      <PoseArt p={p} base={base} study={study} t={t} compact selected={site} links={method==='HEAVY_ATOM_DISTANCE'?linksForDistance(r?.rows||[],cut,selected):linesFor(src)} analysis={r?.id} method={method} threshold={method==='HEAVY_ATOM_DISTANCE'?Number(cut):null}/>
      <a download href={'/api/v1'+base+'/poses/'+p.id+'/'+(p.artifacts.coordinates?'coordinates':'structure')}>{t('下载所选结构','Download selected structure')}</a>
    </section>;};
  const leftRole=left.source_type==='EXPERIMENTAL_COMPLEX'?t('参考','Reference'):t('候选','Candidate');
  const rightRole=right.source_type==='EXPERIMENTAL_COMPLEX'?t('参考','Reference'):t('候选','Candidate');
  return <section aria-label={t('双结构比较','Paired structures')}>
    <div className="mol-toggles"><label>{t('右侧结构','Right complex')}<select value={right.id} onChange={e=>updateLocation({comparePose:e.target.value})}>{poses.filter(p=>p.id!==left.id).map(p=><option value={p.id} key={p.id}>{p.label}</option>)}</select></label>
    <label>{t('视口','Viewports')}<select value={single} onChange={e=>setSingle(e.target.value as typeof single)}><option value="both">{t('并排','Side by side')}</option><option value="left">{t('仅左侧','Left only')}</option><option value="right">{t('仅右侧','Right only')}</option></select></label></div>
    <div className={single==='both'?'mol-pair':''}>{single!=='right'&&side(left,a,leftRole)}{single!=='left'&&side(right,b,rightRole)}</div>
    <div className="mol-toggles"><label>{t('方法','Method')}<select value={method} onChange={e=>updateLocation({contactMethod:e.target.value})}><option value="PLIP_CHEMICAL">PLIP</option><option value="HEAVY_ATOM_DISTANCE">{t('重原子最短距离','Heavy-atom distance')}</option></select></label>
    {method==='HEAVY_ATOM_DISTANCE'&&<label>{t('阈值','Threshold')}<select value={cut} onChange={e=>updateLocation({threshold:e.target.value})}>{phases.map(c=><option key={c}>{c}</option>)}</select> Å</label>}
    <button disabled={busy||!a||!b} onClick={()=>void compare()}>{t('比较残基','Compare residues')}</button></div>
    {err&&<p role="alert">{label(err)}</p>}
    {datasets&&(!a||!b)&&<p role="status">{t('当前方法缺少可配对的已登记分析。','No eligible pair of registered analyses for this method.')}</p>}
    {comp&&<div className="mol-comparison"><h3>{label(comp.comparison_role)} · {method==='PLIP_CHEMICAL'?'PLIP':'≤ '+cut+' Å'}</h3>
      <dl className="metrics">{[[t('残基 Jaccard','Residue Jaccard'),decimal(comp.jaccard)],[t('交集 / 并集','Shared / union'),comp.intersection_size+' / '+comp.union_size],[t('共同可比较','Common comparable'),comp.common_coverage.length]].map(([k,v])=><div key={k}><dt>{k}</dt><dd>{v}</dd></div>)}</dl>
      <table><thead><tr><th>{t('结构','Complex')}</th><th>{t('可观测','Observable')}</th><th>{t('保留阳性 / 所有阳性','Retained / all positive')}</th><th>{t('保留率','Contact retention')}</th></tr></thead><tbody>{[[left,comp.left],[right,comp.right]].map(([p,s])=>{const pose=p as Pose,row=s as Side;return <tr key={pose.id}><th>{pose.ligand_name}</th><td>{row.observable.length}</td><td>{row.retained.length} / {row.positive.length}</td><td>{decimal(row.retention_ratio)}</td></tr>;})}</tbody></table>
      {comp.reason&&<p>{label(comp.reason)}</p>}
      <details><summary>{t('残基集合与排除原因','Residue sets and exclusions')}</summary><p>{t('共享','Shared')} · {comp.shared.join(', ')||'∅'}</p>
        {[[left,comp.left],[right,comp.right]].map(([p,s])=><p key={(p as Pose).id}>{(p as Pose).ligand_name} · {t('单侧独有','Only')} · {(s as Side).only.join(', ')||'∅'}</p>)}
        <ul>{comp.matrix.filter(r=>!r.comparable).map(r=><li key={r.canonical_position}>{r.canonical_position} · {r.left_reason||r.left} / {r.right_reason||r.right}</li>)}</ul></details>
      {method==='HEAVY_ATOM_DISTANCE'&&<details><summary>{t('阈值敏感性','Threshold sensitivity')}</summary><table><thead><tr>{['Å','Jaccard',t('交 / 并','Shared / union'),t('共同覆盖','Common coverage'),left.ligand_name,right.ligand_name].map((v,i)=><th key={i}>{v}</th>)}</tr></thead><tbody>{phases.map(k=>{
        const s=Number(k)===comp.threshold?comp:saved.map(x=>oriented(x,left,right)).find(x=>x?.threshold===Number(k)&&x.method===method&&x.left.analysis_id===a?.id&&x.right.analysis_id===b?.id);
        return <tr key={k}><th>{k}</th><td>{decimal(s?.jaccard)}</td><td>{s?s.intersection_size+' / '+s.union_size:'—'}</td><td>{s?.common_coverage.length??'—'}</td><td>{s?s.left.retained.length+' / '+s.left.positive.length:'—'}</td><td>{s?s.right.retained.length+' / '+s.right.positive.length:'—'}</td></tr>;})}</tbody></table></details>}
      <div className="table-wrap" style={{maxHeight:325}}><table><thead><tr><th>{t('标准残基','Canonical residue')}</th><th>{left.ligand_name}</th><th>{right.ligand_name}</th></tr></thead>
      <tbody>{comp.matrix.map(r=><tr key={r.canonical_position}><th><button aria-pressed={selected===r.canonical_position} onClick={()=>select(selected===r.canonical_position?null:r.canonical_position)}>{r.canonical_position}</button></th>{[r.left,r.right].map((v,i)=><td key={i} className={v==='OBSERVED_CONTACT'?'mol-positive':v==='UNKNOWN'?'mol-unknown':undefined}>{label(v)}</td>)}</tr>)}</tbody></table></div></div>}
    <button onClick={()=>downloadJson({study,alignment:'none',left:{pose:left.id,source:left.source_type,hash:left.artifacts.coordinates||left.artifacts.structure},right:{pose:right.id,source:right.source_type,hash:right.artifacts.coordinates||right.artifacts.structure},method,threshold:method==='HEAVY_ATOM_DISTANCE'?Number(cut):null,comparison:comp},'ASSIGN-structure-comparison.json')}>{t('导出当前结构组合','Export structure comparison')}</button>
  </section>;
}
