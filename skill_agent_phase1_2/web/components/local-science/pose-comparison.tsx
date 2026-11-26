'use client';
import {useEffect,useRef,useState} from 'react';
import {ApiError,explain,get,post} from './api-client';
import {CoordinateView,downloadJson,type ContactLine,type ResidueSite} from './coordinate-view';
import {updateLocation} from './research-context';
import type {Translate} from './science-types';

export type Contact=ResidueSite & {canonical_position:number;aa:string;interaction_type:string;protein_serial?:number;ligand_serial?:number};
export type Pose={id:string;label:string;source_type:string;provenance:string;scientific_status:string;accession:string;ligand_name:string;ligand_inchikey:string;identity_hash?:string;contact_status:string;construct:string;coverage:number[];contacts:Contact[];artifacts:Record<string,string>;limitations:string[];source_url?:string;receptor_context:string};
type Method='PLIP_CHEMICAL'|'HEAVY_ATOM_DISTANCE';
export type Row=ResidueSite&{canonical_position:number;aa:string;observed?:boolean;distance_angstrom?:number|null;protein_atom?:string;ligand_atom?:string;protein_serial?:number;ligand_serial?:number;reason?:string;states?:Record<string,string>};
export type Analysis={id:string;pose_id:string;review_id:string;method:Method;status:string;provenance:string;rows:Row[];contacts?:Contact[];reason?:string};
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
type Qualification={id:string;pose_id:string;method:Method;status:string;reason?:string};
type Dataset={analyses:Analysis[];qualifications:Qualification[]};
type Summary={id:string;result_sha256:string;threshold:number;jaccard:number|null;common_count:number;intersection_size:number;union_size:number;left:number[];right:number[]};
type Persisted=Comparison&{research_id:string;version_id:string;result_sha256:string;cache_hit:boolean};
type Lookup={comparison:Persisted|null;sensitivity:Summary[]};

function selectMethod(data:Dataset|undefined,method:Method){
  const review=data?.qualifications.filter(x=>x.method===method).at(-1);
  const analysis=data?.analyses.filter(x=>x.method===method&&x.review_id===review?.id).at(-1);
  return {review,analysis:analysis?.status==='COMPUTED'?analysis:undefined,failed:analysis?.status==='FAILED'};
}

function getAnalyses(base:string,id:string,signal:AbortSignal){
  return get<Dataset>(base+'/poses/'+id+'/analyses',signal);
}

function mappedSite(row:Row|undefined){
  if(!row || row.auth_seq_id==null || !row.chain || row.observed===false)return undefined;
  return row.observed===true || row.distance_angstrom!=null ? row : undefined;
}

function contactState(state:string,t:Translate){
  if(state==='OBSERVED_CONTACT')return t('已观测接触','Observed contact');
  if(state==='CONFIRMED_NON_CONTACT')return t('已确认无接触','Confirmed non-contact');
  return t('未知','Unknown');
}

function comparisonError(error:unknown,t:Translate){
  const code=errorCode(error);
  if(error instanceof Error && ['TimeoutError','AbortError'].includes(error.name))
    return t('本次请求已超时。','The request timed out.');
  if(code.includes('BUDGET')||code.includes('LIMIT'))return t('当前计算额度已用尽。','The calculation limit was reached.');
  if(code.includes('MISMATCH')||code.includes('DRIFT'))
    return t('科研证据身份、方法或来源校验未通过。','The evidence identity, method or source could not be verified.');
  if(error instanceof ApiError && error.status===422)return t('所选分析不符合该比较的科研条件。','The selected analyses do not qualify for this comparison.');
  return explain(error,t('中','en')==='en');
}

function AnalysisAction({base,pose,review,refresh,t}:{base:string;pose:Pose;review:Qualification;refresh:()=>void;t:Translate}){
  const [status,setStatus]=useState(''),[issue,setIssue]=useState('');
  const key=useRef(''),lock=useRef(false);
  async function run(){
    if(lock.current)return;
    lock.current=true;setStatus('RUNNING');setIssue('');
    key.current ||= crypto.randomUUID();
    try{
      const receipt=await post<{status:string;reason?:string}>(base+'/poses/'+pose.id+'/analyses',{method:review.method},key.current,AbortSignal.timeout(310000));
      setStatus(receipt.status);
      if(receipt.status==='COMPUTED')refresh();
      else setIssue(receipt.reason||receipt.status);
    }catch(e){setIssue(comparisonError(e,t));setStatus('ERROR');}
    finally{lock.current=false;}
  }
  return <div><button disabled={status==='RUNNING'||status==='UNKNOWN'||status==='FAILED'||status==='COMPUTED'} onClick={()=>void run()}>
    {t('计算距离接触','Calculate distance contacts')} · {pose.ligand_name}</button>{issue&&<span role="status">{issue}</span>}</div>;
}

export function ComparePoses({base,study,version,poses,left,right,t,search}:{base:string;study:string;version:string;poses:Pose[];left:Pose;right:Pose;t:Translate;search:URLSearchParams}){
  const method:Method=search.get('contactMethod')==='PLIP_CHEMICAL'?'PLIP_CHEMICAL':'HEAVY_ATOM_DISTANCE';
  const cut=phases.includes(search.get('threshold')||'')?search.get('threshold')!:'4.0';
  const threshold=method==='HEAVY_ATOM_DISTANCE'?Number(cut):null;
  const [datasets,setDatasets]=useState<{left:Dataset;right:Dataset}|null>(null);
  const [revision,refresh]=useState(0),[loadError,setLoadError]=useState(''),[single,setSingle]=useState('both');
  const [highlight,setHighlight]=useState<{scope:string;position:number}|null>(null);
  useEffect(()=>{
    let live=true;
    const signal=AbortSignal.timeout(30000);
    setLoadError('');
    Promise.all([getAnalyses(base,left.id,signal),getAnalyses(base,right.id,signal)]).then(([l,r])=>{
      if(live)setDatasets({left:l,right:r});
    }).catch(e=>{if(live)setLoadError(errorCode(e));});
    return ()=>{live=false;};
  },[base,left.id,right.id,revision]);
  const l=selectMethod(datasets?.left,method),r=selectMethod(datasets?.right,method);
  const a=l.analysis,b=r.analysis;
  const scope=[study,version,left.id,right.id,a?.id,b?.id,method,threshold].join('/');
  const selected=highlight?.scope===scope?highlight.position:null;
  function select(position:number|null){setHighlight(position===null?null:{scope,position});}
  function side(p:Pose,analysis:Analysis|undefined){
    const role=p.source_type==='EXPERIMENTAL_COMPLEX'?t('参考','Reference'):t('候选','Candidate');
    const site=mappedSite(analysis?.rows.find(row=>row.canonical_position===selected));
    const contacts=(analysis?.contacts||p.contacts).filter(row=>selected===null||row.canonical_position===selected);
    return <section key={p.id} aria-label={role+' · '+p.label}><h4>{role} · {p.ligand_name}</h4>
      <p className="mol-status-text">{p.label} · {label(p.source_type)}</p>
      <PoseArt p={p} base={base} study={study} t={t} compact selected={site} links={method==='HEAVY_ATOM_DISTANCE'?linksForDistance(analysis?.rows||[],cut,selected):linesFor(contacts)} analysis={analysis?.id} method={method} threshold={threshold}/>
      <a download href={'/api/v1'+base+'/poses/'+p.id+'/'+(p.artifacts.coordinates?'coordinates':'structure')}>{t('下载所选结构','Download selected structure')}</a>
    </section>;
  }
  return <section aria-label={t('双结构比较','Paired structures')}>
    <div className="mol-toggles"><label>{t('右侧结构','Right complex')}<select value={right.id} onChange={e=>updateLocation({comparePose:e.target.value})}>{poses.filter(p=>p.id!==left.id).map(p=><option value={p.id} key={p.id}>{p.label}</option>)}</select></label>
      <button type="button" onClick={()=>updateLocation({pose:right.id,construct:right.construct,comparePose:left.id,candidate:null,parent:null,derivative:null,reference:null})}>{t('交换左右','Swap sides')}</button>
      <label>{t('视口','Viewports')}<select value={single} onChange={e=>setSingle(e.target.value)}><option value="both">{t('并排','Side by side')}</option><option value="left">{t('仅左侧','Left only')}</option><option value="right">{t('仅右侧','Right only')}</option></select></label></div>
    <div className={single==='both'?'mol-pair':''}>{single!=='right'&&side(left,a)}{single!=='left'&&side(right,b)}</div>
    <div className="mol-toggles"><label>{t('方法','Method')}<select value={method} onChange={e=>updateLocation({contactMethod:e.target.value})}><option value="PLIP_CHEMICAL">PLIP</option><option value="HEAVY_ATOM_DISTANCE">{t('重原子最短距离','Heavy-atom distance')}</option></select></label>
      {threshold!==null&&<label>{t('阈值','Threshold')}<select value={cut} onChange={e=>updateLocation({threshold:e.target.value})}>{phases.map(c=><option key={c}>{c}</option>)}</select> Å</label>}</div>
    {loadError&&<p role="alert">{t('无法读取分析记录。','Analysis records could not be loaded.')} <code>{loadError}</code></p>}
    {a&&b?<ComparisonPanel key={scope} base={base} study={study} version={version} left={left} right={right} a={a} b={b} method={method} threshold={threshold} selected={selected} select={select} t={t}/>
      :datasets?<><p role="status">{t('当前方法缺少可配对的已登记分析。','No eligible pair of registered analyses for this method.')}</p>
        {[[left,l],[right,r]].map(([p,state])=>{
          const pose=p as Pose, status=state as typeof l;
          return !status.analysis&&method==='HEAVY_ATOM_DISTANCE'&&status.review?.status==='QUALIFIED'&&!status.failed
            ? <AnalysisAction key={status.review.id} base={base} pose={pose} review={status.review} refresh={()=>refresh(n=>n+1)} t={t}/>
            : !status.analysis&&status.review?.reason?<details key={pose.id}><summary>{pose.ligand_name} · {t('科研资格','Qualification')}</summary>{status.review.reason}</details>:null;
        })}</>:!loadError&&<p role="status">{t('正在读取结构证据…','Loading structural evidence…')}</p>}
  </section>;
}


type PanelProps={base:string;study:string;version:string;left:Pose;right:Pose;a:Analysis;b:Analysis;method:Method;threshold:number|null;selected:number|null;select:(position:number|null)=>void;t:Translate};
function ComparisonPanel({base,study,version,left,right,a,b,method,threshold,selected,select,t}:PanelProps){
  const path=base+'/contact-comparisons';
  const query=new URLSearchParams({left_id:a.id,right_id:b.id});
  if(threshold!==null)query.set('threshold',String(threshold));
  const lookupPath=path+'?'+query;
  const [comp,setComp]=useState<Persisted|null>(null),[sensitivity,setSensitivity]=useState<Summary[]>([]);
  const [readPending,waitRead]=useState(true),[busy,setBusy]=useState(false),[error,setError]=useState<unknown>(null);
  const [filter,setFilter]=useState('contacts');
  const live=useRef(false),pending=useRef(false),key=useRef('');
  const operation=useRef(0);
  function checked(value:Persisted){
    if(value.research_id!==study||value.version_id!==version||value.method!==method||value.threshold!==threshold||
       value.left?.analysis_id!==a.id||value.right?.analysis_id!==b.id||value.left.pose_id!==left.id||
       value.right.pose_id!==right.id||!value.result_sha256)throw Error('COMPARISON_SCOPE_MISMATCH');
    return value;
  }
  useEffect(()=>{
    let active=true;live.current=true;
    get<Lookup>(lookupPath,AbortSignal.timeout(30000)).then(doc=>{
      if(!active)return;
      if(doc.comparison){
        const verified=checked(doc.comparison);
        setComp(previous=>previous||verified);
      }
      setSensitivity(doc.sensitivity);
    }).catch(e=>{if(active&&operation.current===0)setError(e);}).finally(()=>{if(active)waitRead(false);});
    return ()=>{active=false;live.current=false;};
  },[lookupPath]); // The parent keys this component by the complete oriented evidence selection.
  async function compare(){
    if(pending.current)return;
    pending.current=true;operation.current++;setBusy(true);setError(null);
    key.current ||= crypto.randomUUID();
    try{
      if(operation.current>1&&key.current&&uncertain.current){
        const stored=await get<Lookup>(lookupPath,AbortSignal.timeout(30000));
        if(!live.current)return;
        if(stored.comparison)setComp(checked(stored.comparison));
      }
      const reply=await post<Persisted>(path,{left_id:a.id,right_id:b.id,threshold},key.current,AbortSignal.timeout(30000));
      if(!live.current)return;
      setComp(checked(reply));key.current='';uncertain.current=false;
    }catch(e){
      if(live.current){
        uncertain.current=!(e instanceof ApiError)||e.status>=500;
        if(!uncertain.current)key.current='';
        setError(e);
      }
    }finally{if(live.current)setBusy(false);pending.current=false;}
  }
  const uncertain=useRef(false);
  const rows=comp?.matrix.filter(row=>{
    if(filter==='all')return true;
    if(filter==='unknown')return !row.comparable;
    if(!row.comparable)return false;
    if(filter==='shared')return row.left==='OBSERVED_CONTACT'&&row.right==='OBSERVED_CONTACT';
    if(filter==='left')return row.left==='OBSERVED_CONTACT'&&row.right==='CONFIRMED_NON_CONTACT';
    if(filter==='right')return row.right==='OBSERVED_CONTACT'&&row.left==='CONFIRMED_NON_CONTACT';
    return row.left==='OBSERVED_CONTACT'||row.right==='OBSERVED_CONTACT';
  })||[];
  const lrows=new Map(a.rows.map(row=>[row.canonical_position,row]));
  const rrows=new Map(b.rows.map(row=>[row.canonical_position,row]));
  function evidenceSite(analysisRow:Row|undefined){
    const site=mappedSite(analysisRow);
    return site?site.chain+' '+site.auth_seq_id+(site.insertion_code||''):'—';
  }
  return <>
    <button disabled={busy} onClick={()=>void compare()}>{t('比较残基','Compare residues')}</button>
    {busy?<p role="status">{t('正在比较…','Comparing…')}</p>:error?<><p role="alert">{comparisonError(error,t)} {comp&&t('已保留上次成功结果。','The last verified result is retained.')}</p><details><summary>{t('技术详情','Technical details')}</summary><code>{errorCode(error)}</code></details></>
      :<p role="status">{comp?(comp.cache_hit?t('使用已有结果','Saved result'):t('已计算','Computed')):readPending?t('正在读取比较记录…','Reading comparison…'):t('当前组合待计算','Ready to compare')}</p>}
    {comp&&<div className="mol-comparison"><h3>{comp.comparison_role==='REFERENCE_REFERENCE'?t('参考物与参考物','Reference–reference'):comp.comparison_role==='CANDIDATE_REFERENCE'?t('候选物与参考物','Candidate–reference'):t('母体与衍生物','Parent–derivative')} · {threshold===null?'PLIP':'≤ '+threshold.toFixed(1)+' Å'}</h3>
      <dl className="metrics">{[[t('残基 Jaccard','Residue Jaccard'),decimal(comp.jaccard)],[t('交集 / 并集','Shared / union'),comp.intersection_size+' / '+comp.union_size],[t('共同可比较','Common comparable'),comp.common_coverage.length]].map(([k,v])=><div key={k}><dt>{k}</dt><dd>{v}</dd></div>)}</dl>
      <table><thead><tr><th>{t('结构','Complex')}</th><th>{t('可观测','Observable')}</th><th>{t('保留阳性 / 所有阳性','Retained / all positive')}</th><th>{t('保留率','Contact retention')}</th></tr></thead><tbody>{[comp.left,comp.right].map((row,i)=><tr key={row.pose_id}><th>{i===0?left.ligand_name:right.ligand_name}</th><td>{row.observable.length}</td><td>{row.retained.length} / {row.positive.length}</td><td>{decimal(row.retention_ratio)}</td></tr>)}</tbody></table>
      {comp.reason&&<p>{comp.reason==='NO_COMMON_DECIDABLE_SCOPE'?t('没有共同可判定范围。','No common decidable scope.'):comp.reason==='EMPTY_POSITIVE_UNION'?t('可比较范围内的阳性并集为空。','The comparable positive union is empty.'):label(comp.reason)}</p>}
      <div className="mol-toggles"><label>{t('残基集合','Residue set')}<select value={filter} onChange={e=>{setFilter(e.target.value);select(null);}}>
        {[[ 'contacts',t('接触残基','Contact residues')],['shared',t('共有','Shared')],['left',t('仅左侧','Left only')],['right',t('仅右侧','Right only')],['unknown',t('未知与排除原因','Unknown and excluded')],['all',t('完整矩阵','Full matrix')]].map(([k,title])=><option key={k} value={k}>{title}</option>)}</select></label></div>
      <div className="table-wrap" style={{maxHeight:325}}><table><thead><tr><th>{t('标准残基','Canonical residue')}</th><th>{left.ligand_name}</th><th>{right.ligand_name}</th></tr></thead>
        <tbody>{rows.map(row=>{
          const pos=row.canonical_position,lrow=lrows.get(pos),rrow=rrows.get(pos);
          const aa=lrow?.aa&&rrow?.aa&&lrow.aa!==rrow.aa?lrow.aa+'/'+rrow.aa:lrow?.aa||rrow?.aa||'';
          return <tr key={pos} data-canonical-position={pos}><th><button type="button" aria-pressed={selected===pos} disabled={!mappedSite(lrow)&&!mappedSite(rrow)} onClick={()=>select(selected===pos?null:pos)}>{aa}{pos}</button></th>
            {[[row.left,row.left_reason,evidenceSite(lrow)],[row.right,row.right_reason,evidenceSite(rrow)]].map(([state,reason,site],i)=><td key={i} className={state==='OBSERVED_CONTACT'?'mol-positive':state==='UNKNOWN'?'mol-unknown':undefined}>{contactState(state,t)} · {site}{state==='UNKNOWN'&&reason&&<small> · {label(reason)}</small>}</td>)}</tr>;
        })}</tbody></table></div>
      {threshold!==null&&<details><summary>{t('阈值敏感性','Threshold sensitivity')}</summary><table><thead><tr>{['Å','Jaccard',t('交 / 并','Shared / union'),t('共同覆盖','Common coverage'),left.ligand_name,right.ligand_name].map((v,i)=><th key={i}>{v}</th>)}</tr></thead><tbody>{phases.map(k=>{
        const row=Number(k)===threshold?{jaccard:comp.jaccard,intersection_size:comp.intersection_size,union_size:comp.union_size,common_count:comp.common_coverage.length,left:[comp.left.retained.length,comp.left.positive.length],right:[comp.right.retained.length,comp.right.positive.length]}:sensitivity.find(s=>s.threshold===Number(k));
        return <tr key={k}><th>{k}</th><td>{decimal(row?.jaccard)}</td><td>{row?row.intersection_size+' / '+row.union_size:'—'}</td><td>{row?.common_count??'—'}</td><td>{row?.left.join(' / ')??'—'}</td><td>{row?.right.join(' / ')??'—'}</td></tr>;})}</tbody></table></details>}
      <button onClick={()=>downloadJson({study,version,alignment:'none',left:{pose:left.id,analysis:a.id,molecule:left.ligand_name,source:left.source_type,hash:left.artifacts.coordinates||left.artifacts.structure},right:{pose:right.id,analysis:b.id,molecule:right.ligand_name,source:right.source_type,hash:right.artifacts.coordinates||right.artifacts.structure},method,threshold,comparison:comp},'ASSIGN-structure-comparison.json')}>{t('导出当前结构组合','Export structure comparison')}</button>
    </div>}
  </>;
}
