'use client';
import {useEffect, useState} from 'react';
import {updateLocation} from './research-context';
import {get,post,explain} from './api-client';
import {CoordinateView,type ResidueSite} from './coordinate-view';
import type {Translate} from './science-types';

type Contact=ResidueSite & {canonical_position:number;aa:string;interaction_type:string;protein_serial?:number;ligand_serial?:number};
type Pose={id:string;label:string;source_type:string;provenance:string;scientific_status:string;ligand_name:string;ligand_inchikey:string;identity_hash?:string;contact_status:string;construct:string;coverage:number[];contacts:Contact[];artifacts:Record<string,string>;limitations:string[];source_url?:string;receptor_context:string};
type Audit={label:string;limitations:string[];source_url?:string};
type Comparison={id:string;input_ids:string[];j_res:number|null;intersection_size:number;union_size:number;reference_coverage:number[];candidate_coverage:number[];common_coverage:number[];shared:number[];reference_only:number[];candidate_only:number[];excluded:Record<string,number[]>};
type Result={poses:Pose[];limitations:Audit[];comparisons:Comparison[]};
type Reference={id:string;identity:{full_inchikey:string}};
const siteKey=(r:ResidueSite)=>JSON.stringify([r.chain,r.auth_seq_id,r.insertion_code]);
function readable(code:string){return code.replace(/^PLIP_/,'').replaceAll('_',' ').toLowerCase();}
function ContactsView({p,base,t}:{p:Pose;base:string;t:Translate}){
  const [kind,setKind]=useState(''),[selected,setSelected]=useState('');
  const rows=p.contacts.filter(c=>!kind||c.interaction_type===kind);
  const sites=[...new Map(rows.map(c=>[siteKey(c),c])).values()];
  const active=sites.find(c=>siteKey(c)===selected);
  const select=(r:Contact)=>setSelected(r&&siteKey(r)===selected?'':siteKey(r));
  const links=rows.flatMap(r=>r.protein_serial&&r.ligand_serial?[{protein_serial:r.protein_serial,ligand_serial:r.ligand_serial,canonical_position:r.canonical_position}]:[]);
  return <><div className="inline">{p.receptor_context} · {p.provenance}</div>
    {p.source_url&&<a href={p.source_url} target="_blank" rel="noreferrer">RCSB PDB</a>}
    <CoordinateView key={p.id} path={base+'/poses/'+p.id+'/structure'} expected={p.artifacts.structure} t={t} links={links} sites={sites} selected={active} active={active?.canonical_position??null} auto/>
    <p>{t('可观测并已映射的受体残基','Observable mapped receptor residues')} · {p.coverage.length}</p>
    {p.contact_status==='QUALIFIED'?<>
      <label>{t('接触类型','Contact type')}<select value={kind} onChange={e=>{setKind(e.target.value);setSelected('');}}>
        <option value="">{t('全部','All')}</option>{[...new Set(p.contacts.map(c=>c.interaction_type))].map(k=><option key={k} value={k}>{readable(k)}</option>)}</select></label>
      {sites.length>0&&<svg viewBox={'0 0 700 '+Math.max(112,Math.ceil(sites.length/2)*42+24)} style={{width:'100%',maxWidth:700}} aria-label={t('配体与残基接触关系','Ligand–residue contact diagram')}>
        {sites.map((r,i)=>{const x=i%2?565:130,y=24+Math.floor(i/2)*42,center=Math.max(56,(Math.ceil(sites.length/2)*42+24)/2);return <g key={siteKey(r)}><line x1={350} x2={x} y1={center} y2={y} stroke="#6e8e92"/><g role="button" tabIndex={0} aria-label={r.aa+r.canonical_position} aria-pressed={siteKey(r)===selected} onClick={()=>select(r)} onKeyDown={e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();select(r);}}}><rect x={x-46} y={y-14} width={92} height={28} rx={5} fill={siteKey(r)===selected?'#bfe2df':'#eef5f5'}/><text x={x} y={y+4} textAnchor="middle">{r.chain} · {r.aa}{r.canonical_position}</text></g></g>;})}
        <rect x="294" y={Math.max(56,(Math.ceil(sites.length/2)*42+24)/2)-15} width="112" height="30" rx="5" fill="#f6ece2"/><text textAnchor="middle" x="350" y={Math.max(56,(Math.ceil(sites.length/2)*42+24)/2)+5}>{p.ligand_name}</text>
      </svg>}
      <div className="table-wrap"><table><thead><tr><th>{t('链 / 作者编号','Chain / author ID')}</th><th>{t('标准残基','Canonical residue')}</th><th>{t('接触类型','Contact type')}</th></tr></thead><tbody>{rows.map((r,i)=><tr key={i}><td><button type="button" aria-pressed={selected===siteKey(r)} className="quiet" onClick={()=>select(r)}>{r.chain} {r.auth_seq_id}{r.insertion_code}</button></td><td>{r.aa}{r.canonical_position}</td><td>{readable(r.interaction_type)}</td></tr>)}</tbody></table></div>
    </>:<p>{t('PLIP 接触尚未取得计算资格。','PLIP contacts have not qualified for calculation.')}</p>}
    {p.limitations.length>0&&<ul>{p.limitations.map(x=><li key={x}>{x}</li>)}</ul>}
    <div className="inline">{(['structure','coordinates','ligand','contacts_xml'] as const).filter(k=>p.artifacts[k]).map(k=><a key={k} download href={'/api/v1'+base+'/poses/'+p.id+'/'+k}>{({structure:'PDB',coordinates:'mmCIF',ligand:'SDF',contacts_xml:'PLIP XML'})[k]}</a>)}</div></>;
}

export function PoseWorkspace({base,study,view,search,t}:{base:string;study:string;view:'constructs'|'interactions';search:URLSearchParams;t:Translate}){
  const params=search;
  const version=params.get('version')||'', candidate=params.get('derivative')||params.get('candidate')||'';
  const ref=params.get('reference')||'',chosen=params.get('pose')||'';
  const scope=[study,base,version,ref].join('|');
  const [result,setResult]=useState<{scope:string;data:Result;refs:Reference[]}|null>(null),[error,setError]=useState('');
  const [right,setRight]=useState(''),[comp,setComp]=useState<Comparison|null>(null),[failure,setFailure]=useState('');
  useEffect(()=>{let live=true;setError('');setResult(null);
    if(version)void Promise.all([get<Result>(base+'/poses?version='+encodeURIComponent(version)),ref?get<{items:Reference[]}>(base+'/references?version_id='+encodeURIComponent(version)):Promise.resolve({items:[]})])
      .then(([data,refs])=>{if(live)setResult({scope,data,refs:refs.items});}).catch(e=>{if(live)setError(explain(e,true));});
    return()=>{live=false;};
  },[base,version,scope,ref]);
  const data=result?.scope===scope?result.data:undefined;
  const refKey=result?.refs.find(x=>x.id===ref)?.identity.full_inchikey;
  const poses=(data?.poses||[]).filter(p=>candidate?p.identity_hash===candidate:ref?p.ligand_inchikey===refKey:true);
  const p=chosen?poses.find(x=>x.id===chosen):poses[0];
  function changePose(id:string){const selected=poses.find(x=>x.id===id);if(selected)updateLocation({pose:id,construct:selected.construct,version});}
  useEffect(()=>{setRight('');setComp(null);setFailure('');},[scope,chosen,candidate,view]);
  if(error)return <p role="alert">{error}</p>;
  if(!version)return null;
  if(!data)return <p role="status">{t('正在读取结构证据…','Loading structural evidence…')}</p>;
  const comparable=p&&p.contact_status==='QUALIFIED'?data.poses.filter(x=>x.id!==p.id&&x.contact_status==='QUALIFIED'): [];
  const comparison=comp&&comp.input_ids.includes(p?.id||'')?comp:data.comparisons.find(c=>c.input_ids.includes(p?.id||''));
  return <section className="panel"><h2>{t('结构证据与残基','Structural evidence and residues')}</h2>
    {(candidate||ref)&&data.poses.length>0&&<button type="button" onClick={()=>updateLocation({candidate:null,reference:null,derivative:null,pose:null,construct:null,generation:null,proposal:null,version})}>
      {t('浏览本研究全部复合物','Browse all study complexes')}</button>}
    {!!poses.length&&<label>{t('复合物','Complex')}<select value={p?.id||''} onChange={e=>changePose(e.target.value)}>{!p&&<option value="">{t('选择结构','Choose structure')}</option>}{poses.map(x=><option key={x.id} value={x.id}>{x.label}</option>)}</select></label>}
    {p?<ContactsView key={p.id} p={p} base={base} t={t}/>:<p>{t('此选择尚无可归属的合格复合物。','No qualified complex is bound to this selection.')}</p>}
    {p&&comparable.length>0&&<div><label>{t('比较接触','Compare contacts')}<select value={right} onChange={e=>{setRight(e.target.value);setFailure('');}}><option value="">—</option>{comparable.map(x=><option key={x.id} value={x.id}>{x.label}</option>)}</select></label>
      <button type="button" disabled={!right} onClick={()=>{setFailure('');void post<Comparison>(base+'/poses/compare',{left_id:p.id,right_id:right},crypto.randomUUID()).then(setComp).catch(e=>setFailure(explain(e,true)));}}>{t('检查可比性','Check comparability')}</button>{failure&&<p role="alert">{failure}</p>}</div>}
    {p&&comparable.length===0&&<p>{t('目前尚无两项可比较的合格接触分析。','Two comparable, qualified contact analyses are not available.')}</p>}
    {comparison&&<details open><summary>Jaccard · {comparison.j_res?.toFixed(3)??t('并集为空','Empty union')}</summary><dl>{Object.entries(comparison).filter(([k])=>['reference_coverage','candidate_coverage','common_coverage','shared','reference_only','candidate_only','intersection_size','union_size','excluded','contact_types','source_context'].includes(k)).map(([k,v])=><div key={k}><dt>{readable(k)}</dt><dd>{Array.isArray(v)&&v.every(i=>typeof i==='number')?v.join(', ')||'∅':typeof v==='number'?v:JSON.stringify(v)}</dd></div>)}</dl></details>}
    {data.limitations.length>0&&<details><summary>{t('公开结构审查','Public structure review')} ({data.limitations.length})</summary>{data.limitations.map(a=><article key={a.label}><strong>{a.label}</strong>{a.limitations.map(x=><p key={x}>{x}</p>)}</article>)}</details>}
  </section>;
}
