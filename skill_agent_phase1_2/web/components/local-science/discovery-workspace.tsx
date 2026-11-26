'use client';
import {useEffect,useRef,useState} from 'react';
import {explain,post} from './api-client';
import {useRecord} from './syncraft-data';
import type {Translate} from './science-types';
import {PublicStructures} from './public-structures';
import {MoleculeLibrary} from './molecule-library';

import {Funnel, Publications, ReferenceDetails, ReferenceTable, referenceRowKey, term} from './discovery-evidence';
import type {Evidence, Reference} from './discovery-evidence';

type Job={id:string;objective_version?:string;operation?:string;objective:string;execution:{status:string;stage:string;detail?:unknown}};
type List={items:Job[];latest:Evidence;study_objective?:string;nominations?:{reference_id:string;role:string;identity_key?:string;objective_version?:string}[]};
type LibraryView=Evidence & {objective_version?:string;view_hash?:string;latest_job?:string;default_objective_version?:string;default_intent?:string;
  objectives:{version:string;intent:string}[];snapshots:{job_id:string;objective:string;objective_version:string;artifact_hash:string;legacy:boolean}[];
  amendments?:{kind:string;source_sha256:string}[]};
const intents=[
 ['ANTAGONIST_INVERSE_AGONIST','拮抗与反向激动','Antagonism and inverse agonism'],
 ['ENZYME_INHIBITION_SELECTIVITY','酶抑制与选择性','Enzyme inhibition and selectivity'],
 ['ANTAGONIST','拮抗','Antagonism'],['AGONIST','激动','Agonism'],['GENERAL','一般药理','General pharmacology'],
];
export function DiscoveryWorkspace({base,study,t,initialSubject,initialRef,initialTab}:{base:string;study:string;t:Translate;initialSubject?:string;initialRef?:string;initialTab?:string}){
  const [revision,refresh]=useState(0),[intent,choose]=useState(''),[error,setError]=useState(''),[sending,send]=useState(false);
  const [tab,selectTab]=useState(initialTab==='comparison'?'comparison':initialTab==='references'?'references':'papers');
  const [group,setGroup]=useState('qualified');
  const [selected,pick]=useState(initialRef||''),[filter,setFilter]=useState(''),[reason,setReason]=useState('');
  const locked=useRef(false),[waiting,wait]=useState('');
  const list=useRecord<List>(base+'/evidence/discoveries',revision);
  const [archived,chooseSnapshot]=useState(''),[range,setRange]=useState('current'),[other,setOther]=useState('');
  const params=new URLSearchParams({scope:archived?'snapshot':range==='other'?'current':range});
  if(archived)params.set('snapshot_id',archived);
  if(intent)params.set('intent',intent);
  if(range==='other'&&other&&!archived)params.set('objective_version',other);
  const library=useRecord<LibraryView>(base+'/evidence/reference-library?'+params,revision);
  const view=library.data;
  const data=list.data,job=data?.items?.[0];
  const readJob=archived||view?.latest_job||'';
  const modern=!!readJob&&view?.snapshots.some(v=>v.job_id===readJob&&!v.legacy);
  const history=useRecord<{evidence:Evidence}>(modern?base+'/evidence/discoveries/'+readJob:'',revision);
  const doc=modern?history.data?.evidence:undefined;
  const active=!!job&&['QUEUED','RUNNING','INTERRUPTED'].includes(job.execution.status);
  const objective=intent||view?.default_intent||'';
  useEffect(()=>{
    if(!active&&(!waiting||waiting===job?.id))return;
    const id=setInterval(()=>refresh(x=>x+1),1200);return ()=>clearInterval(id);
  },[active,waiting,job?.id]);
  async function act(path:string,body:unknown){
    if(locked.current)return; locked.current=true;send(true);setError('');
    try{const resp=await post<{id:string}>(base+path,body,crypto.randomUUID());if(path.includes('discoveries')&&!path.endsWith('cancel'))wait(resp.id);refresh(x=>x+1);}
    catch(e){setError(explain(e,t('中','en')==='en'));}finally{locked.current=false;send(false);}
  }
  const all=view?.references||[];
  const outside=all.filter(r=>r.coverage_status==='OUTSIDE_LATEST_COVERAGE');
  const groups:Record<string,Reference[]>={
    qualified:all,
    pending:view?.pending_references||[],
    outside,
    unresolved:all.filter(r=>r.mechanism_status==='MECHANISM_UNRESOLVED'),
    conflict:[...(view?.conflicting_evidence||[]),...all.filter(r=>r.mechanism_status==='CONFLICTING_EVIDENCE')],
  };
  const query=filter.trim().toLowerCase();
  const refs=(groups[group]||[]).filter(r=>[r.name,r.id,r.mechanism].join(' ').toLowerCase().includes(query));
  const ref=refs.find(r=>referenceRowKey(r)===selected||r.id===selected)||refs[0];
  const qualified=!!ref?.identity_key&&!ref.evidence_row_id;
  const current=!archived&&qualified&&view?.objective_version===view?.default_objective_version&&ref?.objective_relevance==='CURRENT_OBJECTIVE';
  return <section className="panel"><h2>{t('研究级公开证据','Public evidence discovery')}</h2>
    <div className="fields"><label>{t('研究目标','Research objective')}<select value={objective} onChange={e=>{choose(e.target.value);chooseSnapshot('');setRange('current');pick('');}}><option value="" disabled>{t('选择研究目标','Choose research objective')}</option>{intents.map(([v,z,en])=><option key={v} value={v}>{t(z,en)}</option>)}</select></label>
    <button className="primary" disabled={active||sending||!data||!objective} onClick={()=>void act('/evidence/discoveries',{objective,stages:['literature','references']})}>{t('检索文献与参考物','Discover literature and references')}</button>
    {job&&['CANCELLED','FAILED','INTERRUPTED'].includes(job.execution.status)&&<button disabled={sending} onClick={()=>void act('/evidence/discoveries/'+job.id+'/resume',{})}>{t('继续已有任务','Resume task')}</button>}
    {doc?.job_id&&!archived&&<button disabled={active||sending} onClick={()=>void act('/evidence/discoveries/'+doc.job_id+'/updates',{})}>{t('更新证据','Update evidence')}</button>}
    {doc?.job_id&&!archived&&!doc?.references?.length&&job?.operation!=='RECOVER_REFERENCES'&&<button disabled={active||sending} onClick={()=>void act('/evidence/discoveries/'+doc.job_id+'/recover-references',{})}>{t('补全参考物证据','Recover reference evidence')}</button>}
    {active&&<button disabled={sending} onClick={()=>void act('/evidence/discoveries/'+job.id+'/cancel',{})}>{t('取消','Cancel discovery')}</button>}</div>
    {(error||list.error||library.error||history.error)&&<p role="alert">{error||list.error||library.error||history.error}</p>}
    {job&&<p role="status">{term(job.execution.status,t)}{job.execution.status==='RUNNING'?' · '+term(job.execution.stage,t):''}</p>}
    <div className="fields"><label>{t('证据版本','Evidence view')}<select value={archived?'snapshot:'+archived:range}
       onChange={e=>{const v=e.target.value;pick('');setReason('');if(v.startsWith('snapshot:')){chooseSnapshot(v.slice(9));return;}
         chooseSnapshot('');setRange(v);if(v==='other')setOther(view?.objectives.find(o=>o.version!==view.default_objective_version)?.version||'');}}>
      <option value="current">{t('当前目标累计库','Current objective library')}</option>
      <option value="latest">{t('最近一次发现或更新','Latest discovery / update')}</option>
      <option value="all">{t('全部已登记参考身份','All registered reference identities')}</option>
      {view?.objectives.some(o=>o.version!==view.default_objective_version)&&<option value="other">{t('其他研究目标','Other study objectives')}</option>}
      {view?.snapshots.map((v,i,arr)=><option key={v.job_id} value={'snapshot:'+v.job_id}>{t('历史快照','Snapshot')} {arr.length-i} · {term(v.objective,t)}</option>)}
    </select></label>{range==='other'&&!archived&&<label>{t('证据目标','Evidence objective')}<select value={other} onChange={e=>{setOther(e.target.value);pick('');}}>
      {view?.objectives.filter(o=>o.version!==view.default_objective_version).map(o=><option key={o.version} value={o.version}>{term(o.intent,t)} · {o.version.slice(0,8)}</option>)}</select></label>}</div>
    <nav className="sc-tabs">{[['papers','文献','Publications'],['references','参考物','References'],['comparison','分子比较','Compare molecules']].map(([v,z,e])=><button key={v} aria-pressed={tab===v} onClick={()=>selectTab(v)}>{t(z,e)}</button>)}</nav>
    {tab==='papers'&&<Publications papers={doc?.papers||[]} t={t}/>}
    {tab==='references'&&<>
      {!view?.objective_version&&range==='current'&&!archived&&!!view?.objectives.length&&<p role="status">{t('请选择要查看的研究目标。','Select the research objective to view.')}</p>}
      {!!view?.amendments?.length&&<details><summary>{t('证据更正与撤回','Corrections and withdrawals')}</summary>{view.amendments.map((a,i)=><p key={i}>{term(a.kind,t)} · {a.source_sha256.slice(0,12)}</p>)}</details>}
      <div className="fields"><label>{t('证据范围','Evidence group')}<select value={group} onChange={e=>{setGroup(e.target.value);pick('');setReason('');}}>
        {([['qualified',t('完整参考身份','Qualified identities')],['pending',t('身份待核验的药理','Pharmacology pending identity')],['unresolved',t('机制未决','Mechanism unresolved')],['outside',t('本次未覆盖','Outside latest coverage')],['conflict',t('冲突或排除','Conflicting or rejected')]]).map(([key,label])=><option key={key} value={key}>{label} ({groups[key].length})</option>)}</select></label>
      <label>{t('筛选参考物','Filter references')}<input value={filter} onChange={e=>setFilter(e.target.value)}/></label></div>
      {refs.length>0&&<ReferenceTable refs={refs} selected={ref&&referenceRowKey(ref)} pick={id=>{pick(id);setReason('');}} t={t}/>}
      {ref?<article><ReferenceDetails key={view?.view_hash+referenceRowKey(ref)} r={ref} t={t} base={base} job={qualified&&view?.snapshots.some(s=>s.job_id===ref.source_job_id&&!s.legacy)?ref.source_job_id:undefined} compare={qualified?()=>{pick(referenceRowKey(ref));selectTab('comparison');}:undefined}/>
        {!qualified&&<p>{term(ref.qualification_reason||ref.reason||ref.identity_status,t)}</p>}
        {current&&<details><summary>{t('用户提名','User nomination')}</summary><input aria-label={t('提名理由','Nomination rationale')} value={reason} onChange={e=>setReason(e.target.value)}/><button disabled={!reason.trim()||sending} onClick={()=>void act('/references/'+encodeURIComponent(ref.id)+'/roles',{role:'USER_NOMINATED_LEAD',reason,objective_version:view?.objective_version,identity_key:ref.identity_key})}>{t('提名先导物','Nominate lead')}</button>{data?.nominations?.filter(n=>n.reference_id===ref.id&&n.objective_version===view?.objective_version&&n.identity_key===ref.identity_key).map((n,i)=><p key={n.role+i}>{term(n.role,t)}</p>)}</details>}
        {current&&all.filter(r=>r.id===ref.id).length===1&&<PublicStructures key={ref.id} base={base} study={study} referenceId={ref.id} t={t}/>}</article>:<p>{t('此范围暂无已登记的科研证据。','No registered evidence in this scope.')}</p>}
    </>}
    {tab==='comparison'&&<MoleculeLibrary base={base} t={t} initialSubject={initialSubject} initialReference={all.find(r=>referenceRowKey(r)===selected||r.id===selected)?.catalog_id||initialRef} referenceObjective={view?.objective_version} referenceSnapshot={archived||undefined}/>}
    {tab==='papers'&&doc?.funnel&&<Funnel doc={doc} t={t}/>}
  </section>;
}

export function ResearchReports({base,t}:{base:string;t:Translate}){
  const [rev,refresh]=useState(0),[pending,setPending]=useState(false),[error,setError]=useState('');
  const [selection,select]=useState('');
  const options=useRecord<LibraryView>(base+'/evidence/reference-library',0);
  const list=useRecord<{items:{snapshot_id:string;source_hash:string}[]}>(base+'/evidence/reports',rev);
  async function save(){
    setPending(true);setError('');try{await post(base+'/reports',{scope:'RESEARCH',
      reference_objective_version:selection.startsWith('v:')?selection.slice(2):undefined,
      reference_snapshot_id:selection.startsWith('s:')?selection.slice(2):undefined},crypto.randomUUID());refresh(i=>i+1);}
    catch(e){setError(explain(e,true));}finally{setPending(false);}
  }
  return <section className="panel"><h2>{t('研究报告与证据档案','Scientific summary and evidence archive')}</h2><label>{t('参考证据','Reference evidence')}<select value={selection} onChange={e=>select(e.target.value)}>
      <option value="">{t('当前目标累计库','Current objective library')}</option>
      {options.data?.objectives.map(x=><option key={x.version} value={'v:'+x.version}>{term(x.intent,t)} · {x.version.slice(0,8)}</option>)}
      {options.data?.snapshots.map((x,i)=><option key={x.job_id} value={'s:'+x.job_id}>{t('历史快照','Snapshot')} {options.data!.snapshots.length-i} · {term(x.objective,t)}</option>)}
    </select></label><button disabled={pending} onClick={()=>void save()}>{t('冻结并生成双语报告','Generate bilingual research reports')}</button>{(error||list.error)&&<p role="alert">{error||list.error}</p>}
    {list.data?.items.map((r,i)=><article key={r.snapshot_id}><h3>{t('研究快照','Research snapshot')} {list.data!.items.length-i}</h3><div className="actions">{['zh','en'].flatMap(lang=>['summary.pdf','summary.html','archive.zip'].map(file=><a key={lang+file} download href={'/api/v1'+base+'/evidence/reports/'+r.snapshot_id+'/'+lang+'/'+file}>{lang.toUpperCase()} {file}</a>))}</div></article>)}</section>;
}
