'use client';
import {useEffect,useState} from 'react';
import {get,post,explain,ApiError} from './api-client';
import type {Translate} from './science-types';

type Row={source_selected_pose_id?:string;layer?:string;id:string;method:string;pose_id:string;left_pose:string;right_pose:string;threshold:number|null;job_id:string;status:string;stages?:{reason?:string;input_reviews?:{pose:string;reason:string}[]}[]};
type Catalog={jobs:Row[];receipts:Row[];analyses:Row[];pairs:Row[];groups:Row[];cancellations:Row[]};
type Cell={left_id:string;right_id:string;jaccard:number|null;intersection_size:number;union_size:number;shared?:number[];union?:number[];parent_change?:{ratio:number|null;lost:number[];gained:number[]}};
type Result={contacts?:{canonical_position:number;interaction_type:string}[];layer?:string;xml_sha256?:string;scope_kind:string;method:string;jaccard?:number|null;shared?:number[];common_coverage?:number[];intersection_size?:number;union_size?:number;left?:{label:string;only:number[];retention_ratio:number|null};right?:{label:string;only:number[];retention_ratio:number|null};parent_change?:{ratio:number|null;lost:number[];gained:number[]};layers?:{threshold:number|null;common:number[];pairs:Cell[]}[]};
const number=(x:number|null|undefined)=>typeof x==='number'?Number(x.toPrecision(5)).toString():'—';

export function BindingContacts({base,names,t,en,revision}:{base:string;names:Record<string,string>;t:Translate;en:boolean;revision:number}){
  const endpoint=base+'/binding-predictions/analysis-jobs';
  const [catalog,setCatalog]=useState<Catalog|null>(null),[choice,choose]=useState(''),[method,setMethod]=useState('HEAVY_ATOM_DISTANCE'),[threshold,setThreshold]=useState(4);
  const [selected,setSelected]=useState<{key:string;data:Result}|null>(null),[fault,setFault]=useState(''),[refresh,setRefresh]=useState(0);
  useEffect(()=>{
    const controller=new AbortController();let timer:ReturnType<typeof setTimeout>|undefined;
    async function update(){
      try{
        const c=await get<Catalog>(endpoint,controller.signal);
        if(controller.signal.aborted)return;
        setCatalog(c);
        if(c.jobs.some(j=>j.status==='QUEUED'||j.status==='RUNNING'))timer=setTimeout(update,2500);
      }catch(e){if(!controller.signal.aborted)setFault(explain(e,en));}
    }
    void update();return ()=>{controller.abort();clearTimeout(timer);};
  },[endpoint,revision,refresh,en]);
  useEffect(()=>{
    if(!choice)return;
    const controller=new AbortController();
    get<Result>(endpoint+'/results/'+choice,controller.signal).then(data=>{if(!controller.signal.aborted)setSelected({key:choice,data});}).catch(e=>{if(!controller.signal.aborted)setFault(explain(e,en));});
    return ()=>controller.abort();
  },[choice,endpoint,en]);
  const name=(id:string)=>names[id]||id.slice(0,8);
  function reset(){choose('');setSelected(null);setFault('');}
  async function action(id:string,op:string){
    try{await post(endpoint+'/'+id+'/'+op,{},crypto.randomUUID());setRefresh(n=>n+1);}
    catch(e){setFault(explain(e,en)+(e instanceof ApiError?' · '+e.code:''));}
  }
  const result=selected&&choice===selected.key?selected.data:null;
  const groupLayer=result?.layers?.find(layer=>layer.threshold===(method==='HEAVY_ATOM_DISTANCE'?threshold:null));
  const availablePairs=catalog?.pairs.filter(x=>x.method===method&&(method!=='HEAVY_ATOM_DISTANCE'||x.threshold===threshold))||[];
  const [excluded,setExcluded]=useState<string[]>([]);
  const members=Array.from(new Set(availablePairs.flatMap(p=>[p.left_pose,p.right_pose])));
  const pairs=availablePairs.filter(p=>!excluded.includes(p.left_pose)&&!excluded.includes(p.right_pose));
  const allMembers=members.every(p=>!excluded.includes(p));
  return <section className="panel"><h2>{t('残基比较与改构','Residue comparisons and parent edits')}</h2>
    {catalog?.jobs.map(job=>{
      const end=catalog.receipts.find(r=>r.job_id===job.id),active=job.status==='QUEUED'||job.status==='RUNNING';
      return <div key={job.id}><span>{active?t('已排队或正在分析','Queued or running'):job.status==='PARTIAL'?t('部分完成','Partially completed'):job.status==='CANCELLED'?t('已取消','Cancelled'):t('已完成','Completed')}</span>
        {job.status!=='COMPLETED'&&<button onClick={()=>void action(job.id,'resume')}>{t('恢复分析','Resume analysis')}</button>}
        {active&&<button onClick={()=>void action(job.id,'cancel')}>{t('取消分析','Cancel analysis')}</button>}
        {end?.stages?.some(s=>s.reason)&&<details><summary>{t('阶段限制','Stage limitations')}</summary>{Array.from(new Set(end.stages.map(s=>s.reason).filter(Boolean))).join(' · ')}{end.stages.flatMap(s=>s.input_reviews||[]).map((v,i)=><p key={i}>{name(v.pose)} · {v.reason}</p>)}</details>}</div>;
    })}
    <label>{t('方法','Method')}<select value={method} onChange={e=>{reset();setMethod(e.target.value);}}><option value="HEAVY_ATOM_DISTANCE">{t('重原子最短距离','Heavy-atom distance')}</option><option value="PLIP_CHEMICAL">{t('历史 PLIP','Historical PLIP')}</option></select></label>
    {method==='HEAVY_ATOM_DISTANCE'&&<label>{t('距离阈值','Distance threshold')}<select value={threshold} onChange={e=>{reset();setThreshold(Number(e.target.value));}}>{[3.5,4,4.5,5].map(n=><option key={n} value={n}>{n.toFixed(1)} Å</option>)}</select></label>}
    {members.length>1&&<details><summary>{t('显示的结构','Displayed structures')} · {members.filter(p=>!excluded.includes(p)).length}/{members.length}</summary>
      {members.map(p=><label key={p}><input type="checkbox" checked={!excluded.includes(p)} onChange={()=>{reset();setExcluded(old=>old.includes(p)?old.filter(x=>x!==p):[...old,p]);}}/>{name(p)}</label>)}
      {!allMembers&&<p>{t('各配对使用双方共同可判定位置。','Each pair uses its own common decidable positions.')}</p>}</details>}
    <label>{t('比较与范围','Comparison and scope')}<select value={choice} onChange={e=>{reset();choose(e.target.value);}}><option value="">{t('选择结果','Select result')}</option>
      {pairs.map(p=><option key={p.id} value={'pair/'+p.id}>{name(p.left_pose)} ↔ {name(p.right_pose)}</option>)}
      {allMembers&&catalog?.groups.filter(g=>g.method===method).map(g=><option key={g.id} value={'group/'+g.id}>{t('四方共同范围','Four-member common scope')}</option>)}</select></label>
    {result?.left&&result.right&&<><h3>{result.left.label} ↔ {result.right.label}</h3><p>Jaccard {number(result.jaccard)} · {result.intersection_size}/{result.union_size} · {t('共同可判定残基','Common decidable residues')} {result.common_coverage?.length}</p><p>{t('共有','Shared')} {(result.shared||[]).join(', ')||'—'}</p><p>{result.left.label} {t('独有','only')} {result.left.only.join(', ')||'—'} · {result.right.label} {t('独有','only')} {result.right.only.join(', ')||'—'}</p><p>{t('两侧阳性接触覆盖率','Positive-contact coverage retention')} {number(result.left.retention_ratio)} / {number(result.right.retention_ratio)}</p></>}
    {result?.parent_change&&<p>{t('母体接触保留率','Parent contact retention')} {number(result.parent_change.ratio)} · {t('丢失','Lost')} {result.parent_change.lost.join(', ')||'—'} · {t('新增','Gained')} {result.parent_change.gained.join(', ')||'—'}</p>}
    {groupLayer&&<table><caption>{t('四方共同可判定残基','Four-member common decidable positions')} {groupLayer.common.length}</caption><thead><tr><th>{t('配对','Pair')}</th><th>Jaccard</th><th>∩ / ∪</th></tr></thead><tbody>{groupLayer.pairs.map(c=>{
      const label=(a:string)=>name(catalog?.analyses.find(r=>r.id===a)?.pose_id||a);
      return <tr key={c.left_id+c.right_id}><td>{label(c.left_id)} ↔ {label(c.right_id)}</td><td><details><summary>{number(c.jaccard)}</summary><p>{t('共有','Shared')} {(c.shared||[]).join(', ')||'—'}</p><p>{t('并集','Union')} {(c.union||[]).join(', ')||'—'}</p>
        {c.parent_change&&<p>{t('母体接触保留率','Parent contact retention')} {number(c.parent_change.ratio)} · {t('丢失','Lost')} {c.parent_change.lost.join(', ')||'—'} · {t('新增','Gained')} {c.parent_change.gained.join(', ')||'—'}</p>}</details></td><td>{c.intersection_size} / {c.union_size}</td></tr>;
    })}</tbody></table>}
    {result&&<details><summary>{t('残基矩阵、范围及科研来源','Residue matrix, scope and provenance')}</summary><a href={'/api/v1'+endpoint+'/results/'+choice} download="contact-comparison.json">{t('下载 JSON','Download JSON')}</a><pre>{JSON.stringify(result,null,2)}</pre></details>}
    {catalog?.analyses.filter(a=>a.method==='NEW_PLIP').map(row=><div key={row.id}><button onClick={()=>{reset();choose('analysis/'+row.id);}}>{t('本次 PLIP 分析','New PLIP analysis')} · {name(row.source_selected_pose_id||row.pose_id)} · {row.layer==='STRUCTURE_STAGE_MODEL_0'?t('结构阶段','Structure stage'):t('亲和力选中构象','Selected affinity pose')}</button> <a href={'/api/v1'+endpoint+'/analyses/'+row.id+'/interaction-xml'} download>{t('下载原始 PLIP XML','Download original PLIP XML')}</a></div>)}
    {result?.contacts&&<table><caption>PLIP · {result.contacts.length}</caption><thead><tr><th>{t('标准残基','Canonical residue')}</th><th>{t('相互作用','Interaction')}</th></tr></thead><tbody>{result.contacts.map((v,i)=><tr key={i}><td>{v.canonical_position}</td><td>{v.interaction_type}</td></tr>)}</tbody></table>}
    {fault&&<p role="alert">{fault}</p>}
  </section>;
}