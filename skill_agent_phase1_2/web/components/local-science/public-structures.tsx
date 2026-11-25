'use client';

import {useCallback,useEffect,useRef,useState} from 'react';
import {ApiError,get,post} from './api-client';
import {PoseArt,type Pose} from './pose-comparison';
import type {Translate} from './science-types';

type Ligand={ccd:string;name:string;inchikey?:string};
type Entry={id:string;entry:string;title:string;resolution:number[]|null;experimental_method:string[];receptors:{construct:string;chains:string[]}[];ligands:Ligand[];source_url:string};
type Imported=Pose&{pdb_entry:string;instance:{ccd:string;auth_chain:string;auth_seq_id:number};qualifications:Record<string,string>};
type Task={id:string;operation:string;last_event?:{status:string;reason?:string;pose_id?:string;items?:number}};
type Link={pose_id:string;entry:string;status:string;reference_id:string};
type Data={items:Entry[];poses:Imported[];tasks:Task[];associations:Link[]};
type Props={base:string;study:string;t:Translate;referenceId?:string|null};
const err=(e:unknown)=>e instanceof ApiError?e.code:e instanceof Error?e.message:'LOCAL_SERVICE_UNAVAILABLE';

export function PublicStructures(props:Props){
  return <StructureLibrary key={props.base+'|'+props.study+'|'+(props.referenceId||'')} {...props}/>;
}

function StructureLibrary({base,study,t,referenceId}:Props){
  const [data,setData]=useState<Data>(),[failure,setFailure]=useState(''),[busy,setBusy]=useState(false);
  const [entryId,setEntry]=useState(''),[ccd,setLigand]=useState(''),[chain,setChain]=useState('');
  const [poseId,setPose]=useState(''),[taskId,setTask]=useState('');
  const live=useRef(true),serial=useRef(0),lock=useRef(false);
  const refresh=useCallback(async()=>{
    const tag=++serial.current;
    try{
      const value=await get<Data>(base+'/public-structures');
      if(live.current&&tag===serial.current){setData(value);setFailure('');}
    }catch(e){if(live.current&&tag===serial.current)setFailure(err(e));}
  },[base]);
  useEffect(()=>{live.current=true;void refresh();return()=>{live.current=false;serial.current++;};},[refresh]);
  const task=data?.tasks.find(j=>j.id===taskId)||data?.tasks.at(-1);
  const running=(!!taskId&&!data?.tasks.some(j=>j.id===taskId))||!!task&&!['COMPLETED','FAILED','CANCELLED','INTERRUPTED'].includes(task.last_event?.status||'QUEUED');
  useEffect(()=>{if(!running)return;const timer=setInterval(()=>void refresh(),1600);return()=>clearInterval(timer);},[running,refresh]);
  const completedPose=task?.id===taskId?task.last_event?.pose_id:undefined;
  useEffect(()=>{if(completedPose)setPose(completedPose);},[completedPose]);
  async function run(path:string,payload:unknown){
    if(lock.current)return;
    lock.current=true;setBusy(true);setFailure('');
    try{
      const job=await post<Task>(base+path,payload,crypto.randomUUID());
      if(live.current){setTask(job.id);await refresh();}
    }catch(e){if(live.current)setFailure(err(e));}finally{lock.current=false;if(live.current)setBusy(false);}
  }
  async function cancel(id:string){
    if(lock.current)return;
    lock.current=true;setBusy(true);
    try{await post(base+'/public-structures/tasks/'+id+'/cancel',{},crypto.randomUUID());await refresh();}
    catch(e){if(live.current)setFailure(err(e));}
    finally{lock.current=false;if(live.current)setBusy(false);}
  }
  const entry=data?.items.find(e=>e.id===entryId)||data?.items[0];
  const ligand=entry?.ligands.find(l=>l.ccd===ccd)||entry?.ligands[0];
  const chains=Array.from(new Set(entry?.receptors.flatMap(r=>r.chains)||[]));
  const authChain=chains.includes(chain)?chain:chains[0];
  const associations=data?.associations||[];
  const links=referenceId?associations.filter(a=>a.reference_id===referenceId):[];
  const poses=(data?.poses||[]).filter(p=>!referenceId||links.some(l=>l.pose_id===p.id&&l.status==='EXACT_MATCH'));
  const pose=poses.find(p=>p.id===poseId)||poses.at(-1);
  return <section className="panel" aria-label={t('公开实验结构','Public experimental structures')}>
    <h2>{t('公开实验结构','Public experimental structures')}</h2>
    {!referenceId&&<div className="inline"><button type="button" disabled={busy||running} onClick={()=>void run('/public-structures',{update:false})}>{t('搜索公开结构','Search public structures')}</button>
      {!!data?.items.length&&<button type="button" disabled={busy||running} onClick={()=>void run('/public-structures',{update:true})}>{t('更新结构证据','Update structure evidence')}</button>}</div>}
    {failure&&<p role="alert">{failure}</p>}
    {!referenceId&&task&&<p role="status">{task.operation} · {task.last_event?.status||'QUEUED'} {task.last_event?.reason||''} {task.last_event?.items!==undefined?' · '+task.last_event.items+' PDB':''}</p>}
    {!referenceId&&task&&running&&<button type="button" disabled={busy} onClick={()=>void cancel(task.id)}>{t('取消任务','Cancel task')}</button>}
    {!referenceId&&task&&['FAILED','INTERRUPTED'].includes(task.last_event?.status||'')&&<button type="button" disabled={busy} onClick={()=>void run('/public-structures/tasks/'+task.id+'/resume',{})}>{t('继续任务','Resume task')}</button>}
    {!referenceId&&entry&&<><div className="fields">
      <label>{t('公开条目','Public entry')}<select value={entry.id} onChange={e=>{setEntry(e.target.value);setLigand('');setChain('');}}>{data?.items.map(row=><option key={row.id} value={row.id}>{row.entry} · {row.title}</option>)}</select></label>
      <label>{t('受体链','Receptor chain')}<select value={authChain||''} onChange={e=>setChain(e.target.value)}>{chains.map(c=><option key={c}>{c}</option>)}</select></label>
      {ligand&&<label>{t('配体','Ligand CCD')}<select value={ligand.ccd} onChange={e=>setLigand(e.target.value)}>{entry.ligands.map(l=><option key={l.ccd} value={l.ccd}>{l.ccd} · {l.name}</option>)}</select></label>}
    </div><p><a href={entry.source_url} target="_blank" rel="noreferrer">{entry.entry}</a> · {entry.experimental_method.join(', ')} {entry.resolution?.length?' · '+entry.resolution.join(', ')+' Å':''}</p>
    <p>{entry.receptors.find(r=>r.chains.includes(authChain))?.construct}</p>
    {ligand&&authChain?<button type="button" disabled={busy||running} onClick={()=>void run('/public-structures/'+entry.id+'/imports',{ccd:ligand.ccd,chain:authChain})}>{t('导入所选复合物','Import selected complex')}</button>:<p>{t('无登记非聚合物配体。','No nonpolymer ligand listed.')}</p>}</>}
    {referenceId&&!poses.length&&<p>{t('没有与此参考物完整身份相符的已核验复合物。','No verified complex matches this reference identity.')}</p>}
    {pose&&<><label>{t('已导入复合物','Imported complex')}<select value={pose.id} onChange={e=>setPose(e.target.value)}>{poses.map(p=><option key={p.id} value={p.id}>{p.label}</option>)}</select></label>
      <PoseArt key={pose.id} p={pose} base={base} study={study} t={t} links={[]}/>
      <p>{pose.accession} · {pose.construct} · {pose.instance.ccd} {pose.instance.auth_chain}{pose.instance.auth_seq_id}</p>
      <a href={'/api/v1'+base+'/poses/'+pose.id+'/coordinates'} download>{t('下载原始 mmCIF','Download deposited mmCIF')}</a>
      <ContactMethods key={pose.id} path={base+'/poses/'+pose.id+'/analyses'} t={t}/>
      <details><summary>{t('结构资格与来源','Qualification and provenance')}</summary><dl>{Object.entries(pose.qualifications).map(([k,v])=><div key={k}><dt>{k}</dt><dd>{v}</dd></div>)}</dl>{pose.limitations.map(s=><p key={s}>{s}</p>)}<a href={pose.source_url} target="_blank" rel="noreferrer">RCSB PDB</a></details></>}
    {links.some(l=>l.status!=='EXACT_MATCH')&&<details><summary>{t('待核实的配体关联','Other ligand associations')}</summary>{links.filter(l=>l.status!=='EXACT_MATCH').map(l=><p key={l.pose_id}>{l.entry} · {l.status}</p>)}</details>}
  </section>;
}

type Review={method:string;status:string;reason?:string};
type MethodResults={qualifications:Review[];analyses:Review[]};
function ContactMethods({path,t}:{path:string;t:Translate}){
  const [result,setResult]=useState<MethodResults>(),[error,setError]=useState(''),[busy,setBusy]=useState(false);
  const mounted=useRef(true);
  useEffect(()=>{mounted.current=true;get<MethodResults>(path).then(r=>{
    if(mounted.current)setResult(r);
  }).catch(e=>{if(mounted.current)setError(err(e));});return()=>{mounted.current=false;};},[path]);
  async function analyze(method:string){
    if(busy)return;
    setBusy(true);setError('');
    try{
      const receipt=await post<Review>(path,{method},crypto.randomUUID());
      const r=await get<MethodResults>(path);
      if(mounted.current){setResult(r);if(receipt.status!=='COMPUTED')setError(receipt.reason||receipt.status);}
    }catch(e){if(mounted.current)setError(err(e));}
    finally{if(mounted.current)setBusy(false);}
  }
  return <details><summary>{t('残基分析','Residue analyses')}</summary>{error&&<p role="alert">{error}</p>}
    {['HEAVY_ATOM_DISTANCE','PLIP_CHEMICAL'].map(m=>{
      const q=result?.qualifications.filter(r=>r.method===m).at(-1),a=result?.analyses.filter(r=>r.method===m).at(-1);
      return <p key={m}>{m==='PLIP_CHEMICAL'?'PLIP':t('重原子最短距离','Heavy-atom distance')} · {a?.status||q?.status||t('待独立方法审核','Awaiting independent method review')}
        {q?.reason&&' · '+q.reason}{q?.status==='QUALIFIED'&&!a&&<button type="button" disabled={busy} onClick={()=>void analyze(m)}>{t('执行分析','Run analysis')}</button>}</p>;
    })}</details>;
}
