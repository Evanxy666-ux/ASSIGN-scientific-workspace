'use client';
import {useEffect,useRef,useState} from 'react';
import {explain,post} from './api-client';
import {useRecord} from './syncraft-data';
import type {Translate} from './science-types';
import {PublicStructures} from './public-structures';
import {MoleculeLibrary} from './molecule-library';

import {Funnel, Publications, ReferenceDetails, ReferenceTable, term} from './discovery-evidence';
import type {Evidence, Reference} from './discovery-evidence';

type Job={id:string;operation?:string;objective:string;execution:{status:string;stage:string;detail?:unknown}};
type List={items:Job[];latest:Evidence;study_objective?:string;nominations?:{reference_id:string;role:string}[]};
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
  const [archived,chooseSnapshot]=useState('');
  const history=useRecord<{evidence:Evidence}>(archived?base+'/evidence/discoveries/'+archived:'',revision);
  const data=list.data,job=data?.items?.[0];
  const doc=archived?history.data?.evidence:data?.latest;
  const active=!!job&&['QUEUED','RUNNING','INTERRUPTED'].includes(job.execution.status);
  const objective=intent||(/enzyme|酶抑制/i.test(data?.study_objective||'')?'ENZYME_INHIBITION_SELECTIVITY':/antagon|拮抗/i.test(data?.study_objective||'')?'ANTAGONIST_INVERSE_AGONIST':'GENERAL');
  useEffect(()=>{
    if(!active&&(!waiting||waiting===job?.id))return;
    const id=setInterval(()=>refresh(x=>x+1),1200);return ()=>clearInterval(id);
  },[active,waiting,job?.id]);
  async function act(path:string,body:unknown){
    if(locked.current)return; locked.current=true;send(true);setError('');
    try{const resp=await post<{id:string}>(base+path,body,crypto.randomUUID());if(path.includes('discoveries')&&!path.endsWith('cancel'))wait(resp.id);refresh(x=>x+1);}
    catch(e){setError(explain(e,t('中','en')==='en'));}finally{locked.current=false;send(false);}
  }
  const all=doc?.references||[];
  const groups:Record<string,Reference[]>={
    qualified:all,
    pending:doc?.pending_references||[],
    unresolved:all.filter(r=>r.mechanism_status==='MECHANISM_UNRESOLVED'),
    conflict:doc?.conflicting_evidence||[],
  };
  const query=filter.trim().toLowerCase();
  const refs=(groups[group]||[]).filter(r=>[r.name,r.id,r.mechanism].join(' ').toLowerCase().includes(query));
  const ref=refs.find(r=>r.id===selected)||refs[0];
  const qualified=group==='qualified'||group==='unresolved';
  const current=archived===''&&qualified;
  return <section className="panel"><h2>{t('研究级公开证据','Public evidence discovery')}</h2>
    <div className="fields"><label>{t('研究目标','Research objective')}<select value={objective} onChange={e=>choose(e.target.value)}>{intents.map(([v,z,en])=><option key={v} value={v}>{t(z,en)}</option>)}</select></label>
    <button className="primary" disabled={active||sending||!data} onClick={()=>void act('/evidence/discoveries',{objective,stages:['literature','references']})}>{t('检索文献与参考物','Discover literature and references')}</button>
    {job&&['CANCELLED','FAILED','INTERRUPTED'].includes(job.execution.status)&&<button disabled={sending} onClick={()=>void act('/evidence/discoveries/'+job.id+'/resume',{})}>{t('继续已有任务','Resume task')}</button>}
    {doc?.job_id&&!archived&&<button disabled={active||sending} onClick={()=>void act('/evidence/discoveries/'+doc.job_id+'/updates',{})}>{t('更新证据','Update evidence')}</button>}
    {doc?.job_id&&!archived&&!all.length&&job?.operation!=='RECOVER_REFERENCES'&&<button disabled={active||sending} onClick={()=>void act('/evidence/discoveries/'+doc.job_id+'/recover-references',{})}>{t('补全参考物证据','Recover reference evidence')}</button>}
    {active&&<button disabled={sending} onClick={()=>void act('/evidence/discoveries/'+job.id+'/cancel',{})}>{t('取消','Cancel discovery')}</button>}</div>
    {(error||list.error)&&<p role="alert">{error||list.error}</p>}
    {job&&<p role="status">{term(job.execution.status,t)}{job.execution.status==='RUNNING'?' · '+term(job.execution.stage,t):''}</p>}
    {data&&data.items.filter(j=>j.execution.status==='COMPLETED').length>1&&<label>{t('证据版本','Evidence version')}<select value={archived} onChange={e=>chooseSnapshot(e.target.value)}><option value="">{t('最新结果','Latest results')}</option>{data.items.filter(j=>j.execution.status==='COMPLETED').map((j,i,arr)=><option key={j.id} value={j.id}>{arr.length-i} · {j.objective}</option>)}</select></label>}
    <nav className="sc-tabs">{[['papers','文献','Publications'],['references','参考物','References'],['comparison','分子比较','Compare molecules']].map(([v,z,e])=><button key={v} aria-pressed={tab===v} onClick={()=>selectTab(v)}>{t(z,e)}</button>)}</nav>
    {tab==='papers'&&<Publications papers={doc?.papers||[]} t={t}/>}
    {tab==='references'&&<>
      <div className="fields"><label>{t('证据范围','Evidence group')}<select value={group} onChange={e=>{setGroup(e.target.value);pick('');setReason('');}}>
        {([['qualified',t('完整参考身份','Qualified identities')],['pending',t('身份待核验的药理','Pharmacology pending identity')],['unresolved',t('机制未决','Mechanism unresolved')],['conflict',t('冲突或排除','Conflicting or rejected')]]).map(([key,label])=><option key={key} value={key}>{label} ({groups[key].length})</option>)}</select></label>
      <label>{t('筛选参考物','Filter references')}<input value={filter} onChange={e=>setFilter(e.target.value)}/></label></div>
      {refs.length>0&&<ReferenceTable refs={refs} selected={ref?.id} pick={id=>{pick(id);setReason('');}} t={t}/>}
      {ref?<article><ReferenceDetails key={ref.id} r={ref} t={t} base={base} job={qualified?doc?.job_id:undefined} compare={current?()=>{pick(ref.id);selectTab('comparison');}:undefined}/>
        {!qualified&&<p>{term(ref.qualification_reason||ref.reason||ref.identity_status,t)}</p>}
        {current&&<details><summary>{t('用户提名','User nomination')}</summary><input aria-label={t('提名理由','Nomination rationale')} value={reason} onChange={e=>setReason(e.target.value)}/><button disabled={!reason.trim()||sending} onClick={()=>void act('/references/'+encodeURIComponent(ref.id)+'/roles',{role:'USER_NOMINATED_LEAD',reason})}>{t('提名先导物','Nominate lead')}</button>{data?.nominations?.filter(n=>n.reference_id===ref.id).map(n=><p key={n.role}>{term(n.role,t)}</p>)}</details>}
        {current&&<PublicStructures key={ref.id} base={base} study={study} referenceId={ref.id} t={t}/>}</article>:<p>{t('此范围暂无已登记的科研证据。','No registered evidence in this scope.')}</p>}
    </>}
    {tab==='comparison'&&<MoleculeLibrary base={base} t={t} initialSubject={initialSubject} initialReference={all.some(r=>r.id===selected)?selected:initialRef}/>}
    {doc?.funnel&&<Funnel doc={doc} t={t}/>}
  </section>;
}

export function ResearchReports({base,t}:{base:string;t:Translate}){
  const [rev,refresh]=useState(0),[pending,setPending]=useState(false),[error,setError]=useState('');
  const list=useRecord<{items:{snapshot_id:string;source_hash:string}[]}>(base+'/evidence/reports',rev);
  async function save(){
    setPending(true);setError('');try{await post(base+'/reports',{scope:'RESEARCH'},crypto.randomUUID());refresh(i=>i+1);}
    catch(e){setError(explain(e,true));}finally{setPending(false);}
  }
  return <section className="panel"><h2>{t('研究报告与证据档案','Scientific summary and evidence archive')}</h2><button disabled={pending} onClick={()=>void save()}>{t('冻结并生成双语报告','Generate bilingual research reports')}</button>{(error||list.error)&&<p role="alert">{error||list.error}</p>}
    {list.data?.items.map((r,i)=><article key={r.snapshot_id}><h3>{t('研究快照','Research snapshot')} {list.data!.items.length-i}</h3><div className="actions">{['zh','en'].flatMap(lang=>['summary.pdf','summary.html','archive.zip'].map(file=><a key={lang+file} download href={'/api/v1'+base+'/evidence/reports/'+r.snapshot_id+'/'+lang+'/'+file}>{lang.toUpperCase()} {file}</a>))}</div></article>)}</section>;
}
