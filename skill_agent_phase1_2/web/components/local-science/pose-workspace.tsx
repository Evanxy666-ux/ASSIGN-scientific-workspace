'use client';
import Link from 'next/link';
import {useEffect,useState} from 'react';
import {get,explain} from './api-client';
import {updateLocation} from './research-context';
import {destination} from './navigation';
import {PoseArt,ComparePoses,linksForDistance,type Analysis,type Pose,type Contact,type Comparison} from './pose-comparison';
import {downloadJson,type ResidueSite} from './coordinate-view';
import type {Translate,Version,Selection,Workspace} from './science-types';
const siteKey=(r:ResidueSite)=>JSON.stringify([r.chain,r.auth_seq_id,r.insertion_code]);
function readable(code:string){return code.replace(/^PLIP_/,'').replaceAll('_',' ').toLowerCase();}
function ContactsView({p,base,t,study,tab,search,analyses,qualifications}:{p:Pose;base:string;t:Translate;study:string;tab:string;search:URLSearchParams;analyses:Analysis[];qualifications:Qualification[]}){
  const [kind,setKind]=useState(''),[selected,setSelected]=useState('');
  const geometry=search.get('singleMethod')==='distance', cut=['3.5','4.0','4.5','5.0'].includes(search.get('threshold')||'')?search.get('threshold')!:'4.0';
  const geom=analyses.filter(a=>a.pose_id===p.id&&a.method==='HEAVY_ATOM_DISTANCE'&&a.status==='COMPUTED').at(-1);
  const plip=analyses.filter(a=>a.pose_id===p.id&&a.method==='PLIP_CHEMICAL'&&a.status==='COMPUTED').at(-1);
  const [position,setPosition]=useState<number|null>(null),[stateFilter,setFilter]=useState('OBSERVED_CONTACT');
  const numeric=geom?.rows.find(r=>r.canonical_position===position&&r.auth_seq_id!=null&&r.chain);
  const qual=qualifications.filter(q=>q.pose_id===p.id&&q.method===(geometry?'HEAVY_ATOM_DISTANCE':'PLIP_CHEMICAL')).at(-1);
  const events=plip ? (plip.contacts || []) : p.contacts;
  const rows=events.filter(c=>!kind||c.interaction_type===kind);
  const sites=[...new Map(rows.map(c=>[siteKey(c),c])).values()];
  const active=sites.find(c=>siteKey(c)===selected);
  const select=(r:Contact)=>setSelected(r&&siteKey(r)===selected?'':siteKey(r));
  const links=rows.flatMap(r=>r.protein_serial&&r.ligand_serial?[{protein_serial:r.protein_serial,ligand_serial:r.ligand_serial,canonical_position:r.canonical_position}]:[]);
  return <><div className="inline">{p.receptor_context} · {p.provenance}</div>
    {p.source_url&&<a href={p.source_url} target="_blank" rel="noreferrer">RCSB PDB</a>}
    <div className="mol-toggles"><label>{t('接触方法','Contact method')}<select value={geometry?'distance':'plip'} onChange={e=>{setPosition(null);setSelected('');updateLocation({singleMethod:e.target.value});}}><option value="plip">PLIP</option><option value="distance">{t('重原子最短距离','Heavy-atom distance')}</option></select></label>
    {geometry&&<label>{t('阈值','Threshold')}<select value={cut} onChange={e=>{setPosition(null);updateLocation({threshold:e.target.value});}}>{['3.5','4.0','4.5','5.0'].map(v=><option key={v}>{v}</option>)}</select> Å</label>}</div>
    <PoseArt key={p.id} p={p} base={base} study={study} t={t} links={geometry?linksForDistance(geom?.rows||[],cut,position):links} selected={geometry?numeric:active} method={geometry?'HEAVY_ATOM_DISTANCE':'PLIP_CHEMICAL'} threshold={geometry?Number(cut):null} analysis={geometry?geom?.id:plip?.id||p.artifacts.contacts_xml}/>
    {geometry&&(geom?<><p>{geom.provenance} · ≤ {cut} Å · {t('几何邻近','Geometric proximity')}</p><label>{t('残基状态','Residue state')}<select value={stateFilter} onChange={e=>{setFilter(e.target.value);setPosition(null);}}>{['OBSERVED_CONTACT','CONFIRMED_NON_CONTACT','UNKNOWN','ALL'].map(v=><option key={v} value={v}>{readable(v)}</option>)}</select></label>
      <div className="table-wrap" style={{maxHeight:320}}><table><thead><tr>{[t('标准残基','Canonical residue'),t('最近原子对','Nearest heavy atoms'),'Å',t('状态','State')].map(s=><th key={s}>{s}</th>)}</tr></thead><tbody>{geom.rows.filter(r=>stateFilter==='ALL'||r.states?.[cut]===stateFilter).map(r=><tr key={r.canonical_position}><th><button type="button" aria-pressed={position===r.canonical_position} disabled={r.auth_seq_id==null||!r.chain} onClick={()=>setPosition(position===r.canonical_position?null:r.canonical_position)}>{r.aa}{r.canonical_position}</button></th><td>{r.protein_atom&&r.ligand_atom?r.protein_atom+' – '+r.ligand_atom:'—'}</td><td>{r.distance_angstrom?.toFixed(3)??'—'}</td><td>{readable(r.states?.[cut]||'UNKNOWN')}</td></tr>)}</tbody></table></div>
      <button onClick={()=>downloadJson({study,pose:p.id,structure_sha256:p.artifacts.coordinates||p.artifacts.structure,threshold:Number(cut),analysis:geom},'ASSIGN-heavy-atom-distances.json')}>{t('导出距离证据','Export distance evidence')}</button></>:<p role="status">{qual?.reason||t('尚无已登记的距离结果。','No registered distance result for this complex.')}</p>)}
    <p>{t('可观测并已映射的受体残基','Observable mapped receptor residues')} · {p.coverage.length}</p>
    {!geometry&&(p.contact_status==='QUALIFIED'||plip)&&tab!=='structure'?<>
      <label>{t('接触类型','Contact type')}<select value={kind} onChange={e=>{setKind(e.target.value);setSelected('');}}>
        <option value="">{t('全部','All')}</option>{[...new Set(events.map(c=>c.interaction_type))].map(k=><option key={k} value={k}>{readable(k)}</option>)}</select></label>
      {sites.length>0&&<svg viewBox={'0 0 700 '+Math.max(112,Math.ceil(sites.length/2)*42+24)} style={{width:'100%',maxWidth:700}} aria-label={t('配体与残基接触关系','Ligand–residue contact diagram')}>
        {sites.map((r,i)=>{const x=i%2?565:130,y=24+Math.floor(i/2)*42,center=Math.max(56,(Math.ceil(sites.length/2)*42+24)/2);return <g key={siteKey(r)}><line x1={350} x2={x} y1={center} y2={y} stroke="#6e8e92"/><g role="button" tabIndex={0} aria-label={r.aa+r.canonical_position} aria-pressed={siteKey(r)===selected} onClick={()=>select(r)} onKeyDown={e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();select(r);}}}><rect x={x-46} y={y-14} width={92} height={28} rx={5} fill={siteKey(r)===selected?'#bfe2df':'#eef5f5'}/><text x={x} y={y+4} textAnchor="middle">{r.chain} · {r.aa}{r.canonical_position}</text></g></g>;})}
        <rect x="294" y={Math.max(56,(Math.ceil(sites.length/2)*42+24)/2)-15} width="112" height="30" rx="5" fill="#f6ece2"/><text textAnchor="middle" x="350" y={Math.max(56,(Math.ceil(sites.length/2)*42+24)/2)+5}>{p.ligand_name}</text>
      </svg>}
      <div className="table-wrap"><table><thead><tr><th>{t('链 / 作者编号','Chain / author ID')}</th><th>{t('标准残基','Canonical residue')}</th><th>{t('接触类型','Contact type')}</th></tr></thead><tbody>{rows.map((r,i)=><tr key={i}><td><button type="button" aria-pressed={selected===siteKey(r)} className="quiet" onClick={()=>select(r)}>{r.chain} {r.auth_seq_id}{r.insertion_code}</button></td><td>{r.aa}{r.canonical_position}</td><td>{readable(r.interaction_type)}</td></tr>)}</tbody></table></div>
    </>:!geometry&&p.contact_status!=='QUALIFIED'&&tab!=='structure'?<p>{t('PLIP 接触尚未取得计算资格。','PLIP contacts have not qualified for calculation.')}</p>:null}
    {p.limitations.length>0&&<ul>{p.limitations.map(x=><li key={x}>{x}</li>)}</ul>}
    <div className="inline">{(['structure','coordinates','ligand','contacts_xml'] as const).filter(k=>p.artifacts[k]).map(k=><a key={k} download href={'/api/v1'+base+'/poses/'+p.id+'/'+k}>{({structure:'PDB',coordinates:'mmCIF',ligand:'SDF',contacts_xml:'PLIP XML'})[k]}</a>)}</div></>;
}

type Reference={id:string;name:string;identity:{full_inchikey:string}};
type Qualification={pose_id:string;method:string;status:string;reason?:string};
type Result={poses:Pose[];method_analyses?:Analysis[];method_qualifications?:Qualification[];limitations:{label:string;limitations:string[]}[];method_comparisons?:Comparison[]};
type Props={base:string;study:string;view:'constructs'|'interactions';search:URLSearchParams;t:Translate;versionRecord?:Version;selections?:Selection[];edits?:NonNullable<Workspace['ai_derivatives']>};
export function PoseWorkspace({base,study,view,search,t,versionRecord,selections=[],edits=[]}:Props){
  const version=search.get('version')||'',scope=[base,study,version].join('|');
  const [result,setResult]=useState<{scope:string;data:Result;refs:Reference[]}|null>(null),[error,setError]=useState('');
  useEffect(()=>{let alive=true;setError('');if(version)Promise.all([get<Result>(base+'/poses?version='+encodeURIComponent(version)),get<{items:Reference[]}>(base+'/references?version_id='+encodeURIComponent(version))]).then(([data,refs])=>{if(alive)setResult({scope,data,refs:refs.items});}).catch(e=>{if(alive)setError(explain(e,true));});return()=>{alive=false;};},[base,version,scope]);
  if(error)return <p role="alert">{error}</p>;
  if(!version)return null;
  if(!result||result.scope!==scope)return <p role="status">{t('正在读取结构证据…','Loading structural evidence…')}</p>;
  const {data,refs}=result,all=data.poses,candidates=versionRecord?.candidates||[],parents=selections.filter(s=>s.version_id===version),children=edits.filter(e=>e.version_id===version);
  const derivative=search.get('derivative'),candidate=search.get('candidate'),reference=search.get('reference'),parent=search.get('parent');
  const chosen=search.get('pose'),ref=refs.find(r=>r.id===reference);
  const mol=derivative||candidate||parent;
  const matching=all.filter(p=>reference?p.ligand_inchikey===ref?.identity.full_inchikey:mol?p.identity_hash===mol:true);
  const p=chosen?matching.find(x=>x.id===chosen):matching[0];
  const category=reference?'reference':derivative?'derivative':candidate?'candidate':parent?'parent':p?'pose':'';
  const val=category==='pose'?'pose:'+p?.id:category?category+':'+(reference||mol):'';
  const display=reference?ref?.name:derivative?children.find(x=>x.child_identity_hash===derivative)?.child?.identity?.full_inchikey:mol?candidates.find(c=>c.identity_hash===mol)?.mol_id:p?.ligand_name;
  const requestedTab=search.get('structureTab');
  const tab=view==='constructs'?'structure':requestedTab||'interactions';
  function choose(raw:string){
    const [role,id]=raw.split(':');const pose=role==='pose'?all.find(x=>x.id===id):null;
    const changes:Record<string,string|null>={candidate:null,derivative:null,reference:null,parent:null,pose:pose?.id||null,construct:pose?.construct||null,comparePose:null,generation:null,proposal:null,version};
    if(role!=='pose')changes[role]=id;
    updateLocation(changes);
  }
  const options=(rows:{id:string;name:string}[],role:string)=>rows.map(x=><option key={role+':'+x.id} value={role+':'+x.id}>{x.name}</option>);
  const alternatives=p?all.filter(x=>x.id!==p.id):[],compareId=search.get('comparePose');
  const right=compareId?alternatives.find(x=>x.id===compareId):alternatives[0];
  const tabs=[['structure',t('结构','Structure')],['interactions',t('相互作用','Interactions')],['residues',t('残基','Residues')],['comparison',t('接触比较','Contact comparison')]];
  const crossScope={version,pose:p?.id||null,construct:p?.construct||null,comparePose:compareId,
    contactMethod:search.get('contactMethod'),threshold:search.get('threshold'),singleMethod:search.get('singleMethod'),
    structureTab:requestedTab&&requestedTab!=='structure'?requestedTab:'interactions'};
  return <section className="panel"><h2>{view==='constructs'?t('构建体与结构文件','Construct and structure files'):t('结构与接触','Structure and contacts')}</h2>
    <div className="mol-identity"><strong>{p?.accession||all[0]?.accession}</strong><span>{display||'—'}</span>{p&&<span>{readable(p.source_type)}</span>}</div>
    <label>{t('分子 / 复合物','Molecule / complex')}<select value={val} onChange={e=>choose(e.target.value)}>
      {!val&&<option value="">—</option>}
      <optgroup label={t('筛选候选','Screened candidates')}>{options(candidates.map(c=>({id:c.identity_hash,name:c.mol_id})),'candidate')}</optgroup>
      <optgroup label={t('登记母体','Registered parents')}>{options([...new Set(parents.map(s=>s.identity_hash))].map(id=>({id,name:candidates.find(x=>x.identity_hash===id)?.mol_id||id})),'parent')}</optgroup>
      <optgroup label={t('登记衍生物','Registered derivatives')}>{options(children.map(e=>({id:e.child_identity_hash,name:e.child?.identity?.full_inchikey||'Registered derivative'})),'derivative')}</optgroup>
      <optgroup label={t('参考物','Reference compounds')}>{options(refs.map(r=>({id:r.id,name:r.name})),'reference')}</optgroup>
      <optgroup label={t('候选结构','Candidate structures')}>{options(all.filter(x=>x.source_type!=='EXPERIMENTAL_COMPLEX').map(p=>({id:p.id,name:p.label})),'pose')}</optgroup>
      <optgroup label={t('公开实验结构','Public experimental structures')}>{options(all.filter(x=>x.source_type==='EXPERIMENTAL_COMPLEX').map(p=>({id:p.id,name:p.label})),'pose')}</optgroup>
    </select></label>
    {view==='interactions'&&<div className="mol-toggles" aria-label={t('结构视图','Structure views')}>{tabs.map(([id,title])=><button key={id} aria-pressed={id===tab} onClick={()=>updateLocation({structureTab:id})}>{title}</button>)}</div>}
    {p&&<Link href={destination(view==='constructs'?'interactions':'constructs',study,crossScope)}>{view==='constructs'?t('查看结构接触','View structural contacts'):t('查看结构与构建体','View structure and construct')}</Link>}
    {!p?<><p>{t('此分子尚无合格的蛋白–配体复合物。','No qualified protein–ligand complex for this molecule.')}</p>
      <div className="inline"><Link href={destination('admet',study,{candidate:candidate||parent,derivative,reference,pose:null,construct:null})}>ADMET</Link>
      <Link href={destination('literature',study,{tab:'comparison',candidate:candidate||parent,derivative,reference,pose:null,construct:null})}>{t('参考物比较','Compare with references')}</Link></div></>
    :view==='constructs'?<>
      <p>{p.construct} · {p.label} · {readable(p.scientific_status)}</p>
      <PoseArt p={p} base={base} study={study} t={t} links={[]}/>
      <div className="inline">{(['structure','coordinates','ligand'] as const).filter(k=>p.artifacts[k]).map(k=><a key={k} download href={'/api/v1'+base+'/poses/'+p.id+'/'+k}>{({structure:'PDB',coordinates:'mmCIF',ligand:'SDF'})[k]}</a>)}</div>
    </>:tab==='comparison'?(right?<ComparePoses key={[scope,p.id,right.id].join(':')} base={base} study={study} version={version} poses={all} left={p} right={right} t={t} search={search}/>:<p>{t('无其他可用复合物。','No second complex available.')}</p>)
    :<ContactsView key={p.id} p={p} base={base} study={study} tab={tab} t={t} search={search} analyses={data.method_analyses||[]} qualifications={data.method_qualifications||[]}/>}
    {data.limitations.length>0&&<details><summary>{t('结构审查与来源','Structure review and provenance')}</summary>{data.limitations.map(a=><article key={a.label}><strong>{a.label}</strong>{a.limitations.map(x=><p key={x}>{x}</p>)}</article>)}</details>}
  </section>;
}
