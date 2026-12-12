'use client';

import Link from 'next/link';
import {useCallback,useEffect,useRef,useState} from 'react';
import {ApiError,get,post} from './api-client';
import {PoseArt,type Pose} from './pose-comparison';
import {updateLocation,useSearch} from './research-context';
import {destination} from './navigation';
import type {Translate} from './science-types';

type SelectionEvidence={role?:string;mapped_positions?:number;observed_positions?:number;short_segment?:boolean};
type Ligand={ccd:string;name:string;inchikey?:string;selection_evidence?:SelectionEvidence};
function roleText(role:string|undefined,t:Translate){
  const labels:Record<string,[string,string]>={
    REFERENCE_LIGAND:['已核验参考配体','Verified reference ligand'],ORGANIC_LIGAND:['有机配体','Organic ligand'],
    INORGANIC_ION:['无机离子','Inorganic ion'],METAL:['金属','Metal'],COFACTOR_COMPONENT:['辅因子组分','Cofactor component'],
    COMMON_ADDITIVE:['常见添加剂','Common additive'],UNCLASSIFIED:['角色待核验','Role unverified']};
  return t(...(labels[role||'']||labels.UNCLASSIFIED));
}
type Entry={id:string;entry:string;title:string;component_status?:string;resolution:number[]|null;experimental_method:string[];receptors:{construct:string;chains:string[]}[];ligands:Ligand[];source_url:string};
type Imported=Pose&{pdb_entry:string;source_metadata_id:string;receptor_chain:string;selection_evidence?:SelectionEvidence;instance:{ccd:string;auth_chain:string;auth_seq_id:number;insertion_code?:string;model?:number};qualifications:Record<string,string>};
type Task={id:string;operation:string;last_event?:{status:string;reason?:string;pose_id?:string;items?:number}};
type Link={pose_id:string;entry:string;status:string;reason:string;reference_id:string;reference_name:string;reference_role?:string;ligand_inchikey?:string;reference_inchikey?:string};
type Control={id:string;name:string;source_pose_id:string;identity:{full_inchikey:string}};
type Data={items:Entry[];poses:Imported[];tasks:Task[];associations:Link[];structural_controls?:Control[]};
type Props={base:string;study:string;t:Translate;referenceId?:string|null;contactsOnly?:boolean};
const err=(e:unknown)=>e instanceof ApiError?e.code:e instanceof Error?e.message:'LOCAL_SERVICE_UNAVAILABLE';

export function PublicStructures(props:Props){
  return <StructureLibrary key={props.base+'|'+props.study+'|'+(props.referenceId||'')} {...props}/>;
}

function StructureLibrary({base,study,t,referenceId,contactsOnly=false}:Props){
  const [data,setData]=useState<Data>(),[failure,setFailure]=useState(''),[busy,setBusy]=useState(false);
  const query=new URLSearchParams(useSearch());
  const entryId=query.get('publicEntry'),ccd=query.get('publicLigand'),chain=query.get('publicChain');
  const poseId=query.get('publicPose');
  const [taskId,setTask]=useState(''),[controlId,setControl]=useState('');
  const intent=useRef(0),importIntent=useRef(-1);
  function selectPose(p:Imported){
    intent.current++;
    updateLocation({publicPose:p.id,publicEntry:p.source_metadata_id,publicLigand:p.instance.ccd,publicChain:p.receptor_chain});
  }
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
  useEffect(()=>{
    if(!completedPose||importIntent.current!==intent.current)return;
    const imported=data?.poses.find(p=>p.id===completedPose);
    if(imported){importIntent.current=-1;selectPose(imported);}
  },[completedPose,data]);
  async function run(path:string,payload:unknown){
    if(lock.current)return;
    lock.current=true;setBusy(true);setFailure('');
    importIntent.current=path.endsWith('/imports')?intent.current:-1;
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
  async function registerControl(id:string){
    if(lock.current)return;
    lock.current=true;setBusy(true);setFailure('');
    try{
      await post<Control>(base+'/public-structures/'+id+'/structural-reference',{},crypto.randomUUID());
      if(live.current)await refresh();
    }catch(e){if(live.current)setFailure(err(e));}
    finally{lock.current=false;if(live.current)setBusy(false);}
  }
  function statusText(status:string){
    const names:Record<string,[string,string]>={
      EXACT_MATCH:['精确匹配','Exact match'],CANDIDATE_MATCH:['身份待核验','Identity review required'],
      CONFLICT:['完整身份冲突','Conflicting identities'],NO_VERIFIED_MATCH:['无精确匹配','No verified match']
    };
    const label=names[status];return label?t(label[0],label[1]):status;
  }
  const associations=data?.associations||[];
  const selectedReference=referenceId||controlId;
  const links=selectedReference?associations.filter(a=>a.reference_id===selectedReference):[];
  const poses=(data?.poses||[]).filter(p=>!selectedReference||links.some(l=>l.pose_id===p.id&&l.status==='EXACT_MATCH'));
  const pose=poses.find(p=>(!poseId||p.id===poseId)&&(!entryId||p.source_metadata_id===entryId)&&
    (!ccd||p.instance.ccd===ccd)&&(!chain||p.receptor_chain===chain));
  const entry=data?.items.find(e=>e.id===(entryId||pose?.source_metadata_id))||(pose&&data?.items.find(e=>e.entry===pose.pdb_entry))||(!entryId?data?.items[0]:undefined);
  const ligand=entry?.ligands.find(l=>l.ccd===(ccd||pose?.instance.ccd))||(!ccd?entry?.ligands[0]:undefined);
  const chains=Array.from(new Set(entry?.receptors.flatMap(r=>r.chains)||[]));
  const authChain=chain&&chains.includes(chain)?chain:chains[0];
  function selectComponent(entry:string,ligand:string|null,receptor:string|null){
    intent.current++;
    updateLocation({publicEntry:entry,publicLigand:ligand,publicChain:receptor,publicPose:null});
  }
  const instanceLabel=pose?pose.instance.ccd+' '+pose.instance.auth_chain+pose.instance.auth_seq_id+(pose.instance.insertion_code||''):'';
  return <section className="panel" aria-label={t('公开实验结构','Public experimental structures')}>
    <h2>{t('公开实验结构','Public experimental structures')}</h2>
    {!referenceId&&!contactsOnly&&<div className="inline"><button type="button" disabled={busy||running} onClick={()=>void run('/public-structures',{update:false})}>{t('搜索公开结构','Search public structures')}</button>
      {!!data?.items.length&&<button type="button" disabled={busy||running} onClick={()=>void run('/public-structures',{update:true})}>{t('更新结构证据','Update structure evidence')}</button>}</div>}
    {failure&&<p role="alert">{failure}</p>}
    {poseId&&!referenceId&&query.get('version')&&<Link href={destination(contactsOnly?'interactions':'constructs',study,{publicPose:null,publicEntry:null,publicLigand:null,publicChain:null})}>{t('查看研究分子结构','View study molecule structures')}</Link>}
    {poseId&&data&&!pose&&<p role="status">{t('当前选择没有匹配的已导入复合物。','No imported complex matches this selection.')}</p>}
    {!referenceId&&!contactsOnly&&task&&<p role="status">{task.operation} · {task.last_event?.status||'QUEUED'} {task.last_event?.reason||''} {task.last_event?.items!==undefined?' · '+task.last_event.items+' PDB':''}</p>}
    {!referenceId&&!contactsOnly&&task&&running&&<button type="button" disabled={busy} onClick={()=>void cancel(task.id)}>{t('取消任务','Cancel task')}</button>}
    {!referenceId&&!contactsOnly&&task&&['FAILED','INTERRUPTED'].includes(task.last_event?.status||'')&&<button type="button" disabled={busy} onClick={()=>void run('/public-structures/tasks/'+task.id+'/resume',{})}>{t('继续任务','Resume task')}</button>}
    {!referenceId&&!contactsOnly&&entry&&<><div className="fields">
      <label>{t('公开条目','Public entry')}<select value={entry.id} onChange={e=>selectComponent(e.target.value,null,null)}>{data?.items.map(row=><option key={row.id} value={row.id}>{row.entry} · {row.title}</option>)}</select></label>
      <label>{t('受体链','Receptor chain')}<select value={authChain||''} onChange={e=>selectComponent(entry.id,ligand?.ccd||null,e.target.value)}>{chains.map(c=><option key={c}>{c}</option>)}</select></label>
      {ligand&&<label>{t('配体','Ligand CCD')}<select value={ligand.ccd} onChange={e=>selectComponent(entry.id,e.target.value,authChain||null)}>{entry.ligands.map(l=><option key={l.ccd} value={l.ccd}>{l.ccd} · {l.name} · {roleText(l.selection_evidence?.role,t)}</option>)}</select></label>}
    </div><p><a href={entry.source_url} target="_blank" rel="noreferrer">{entry.entry}</a> · {entry.experimental_method.join(', ')} {entry.resolution?.length?' · '+entry.resolution.join(', ')+' Å':''}</p>
    <p>{entry.receptors.find(r=>r.chains.includes(authChain))?.construct}
      {ligand?.selection_evidence?.short_segment&&' · '+t('靶点短片段','Short target segment')+' ('+ligand.selection_evidence.mapped_positions+')'}</p>
    {ligand&&authChain?<button type="button" disabled={busy||running} onClick={()=>void run('/public-structures/'+entry.id+'/imports',{ccd:ligand.ccd,chain:authChain})}>{t('导入所选复合物','Import selected complex')}</button>:<p>{entry.component_status==='APO_REPORTED'?t('条目报告为无配体结构。','Deposited as apo.'):t('无登记非聚合物配体。','No nonpolymer ligand listed.')}</p>}</>}
    {!referenceId&&!contactsOnly&&!!data?.structural_controls?.length&&<label>{t('结构身份对照','Structural identity control')}<select value={controlId} onChange={e=>{intent.current++;setControl(e.target.value);updateLocation({publicPose:null,publicEntry:null,publicLigand:null,publicChain:null});}}>
      <option value="">{t('全部已导入结构','All imported structures')}</option>
      {data.structural_controls.map(r=><option key={r.id} value={r.id}>{r.name}</option>)}</select></label>}
    {selectedReference&&!poses.length&&<p>{t('没有与此参考物完整身份相符的已核验复合物。','No verified complex matches this reference identity.')}</p>}
    {poses.length>0&&<label>{t('已导入复合物','Imported complex')}<select value={pose?.id||''} onChange={e=>{const p=poses.find(v=>v.id===e.target.value);if(p)selectPose(p);}}>{!pose&&<option value="">{t('选择已导入复合物','Choose imported complex')}</option>}{poses.map(p=><option key={p.id} value={p.id}>{p.label}{poses.filter(other=>other.label===p.label).length>1?' · '+(p.qualifications.ligand_identity==='QUALIFIED'?t('已核验配体身份','Verified ligand identity'):t('仅坐标展示','Coordinates only')):''}</option>)}</select></label>}
      {pose&&<><PoseArt key={pose.id} p={pose} base={base} study={study} t={t} links={[]}/>
      <p>{pose.accession} · {pose.construct} · {instanceLabel} · {roleText(pose.selection_evidence?.role,t)}{pose.selection_evidence?.short_segment&&' · '+t('靶点短片段','Short target segment')}
        {pose.selection_evidence?.observed_positions!=null&&' · '+pose.selection_evidence.observed_positions+' '+t('个已观测靶点位置','observed target positions')}</p>
      {!referenceId&&<Link href={destination(contactsOnly?'constructs':'interactions',study,{publicPose:pose.id,publicEntry:pose.source_metadata_id,publicLigand:pose.instance.ccd,publicChain:pose.receptor_chain})}>
        {contactsOnly?t('结构来源与构建体','Structure source and construct'):t('查看此复合物的接触证据','View contacts for this complex')}</Link>}
      <a href={'/api/v1'+base+'/poses/'+pose.id+'/coordinates'} download>{t('下载原始 mmCIF','Download deposited mmCIF')}</a>
      {!referenceId&&!contactsOnly&&<section aria-label={t('配体与参考证据','Ligand and reference evidence')}>
        <h3>{t('配体与参考证据','Ligand and reference evidence')}</h3>
        {pose.qualifications.ccd_descriptor==='VERIFIED_DESCRIPTOR_SOURCE'&&!data?.structural_controls?.some(r=>r.source_pose_id===pose.id)&&
          <button type="button" disabled={busy||running} onClick={()=>void registerControl(pose.id)}>{t('登记公开 CCD 结构对照','Register public CCD structural control')}</button>}
        {associations.filter(a=>a.pose_id===pose.id).map(a=><details key={pose.id+'|'+a.reference_id}>
          <summary>{t('对照','Compared with')} {a.reference_name} · {statusText(a.status)}</summary>
          <dl><div><dt>{t('配体实例','Ligand instance')}</dt><dd>{pose.instance.ccd} {pose.instance.auth_chain}{pose.instance.auth_seq_id}</dd></div>
          <div><dt>{t('配体 InChIKey','Ligand InChIKey')}</dt><dd>{a.ligand_inchikey||'—'}</dd></div>
          <div><dt>{t('参考物 InChIKey','Reference InChIKey')}</dt><dd>{a.reference_inchikey||'—'}</dd></div></dl>
          {a.reference_role==='STRUCTURAL_AUTHORITY_CONTROL'
            ?<button type="button" onClick={()=>{intent.current++;setControl(a.reference_id);updateLocation({publicPose:null,publicEntry:null,publicLigand:null,publicChain:null});}}>{t('查看该 CCD 对应复合物','View complexes for this CCD control')}</button>
            :<Link href={'/literature?study='+encodeURIComponent(study)+'&tab=references&reference='+encodeURIComponent(a.reference_id)}>{t('查看参考药理与来源','View reference pharmacology and sources')}</Link>}
          <p>{a.reason}</p>
        </details>)}
      </section>}
      {contactsOnly&&<ContactMethods key={pose.id} path={base+'/poses/'+pose.id+'/analyses'} t={t}/>}
      <details><summary>{t('结构资格与来源','Qualification and provenance')}</summary><dl>{Object.entries(pose.qualifications).map(([k,v])=><div key={k}><dt>{k}</dt><dd>{v}</dd></div>)}</dl>{pose.limitations.map(s=><p key={s}>{s}</p>)}<a href={pose.source_url} target="_blank" rel="noreferrer">PDB</a></details></>}
    {links.some(l=>['CONFLICT','CANDIDATE_MATCH'].includes(l.status))&&<details><summary>{t('待核实的配体关联','Other ligand associations')}</summary>{links.filter(l=>['CONFLICT','CANDIDATE_MATCH'].includes(l.status)).map(l=><p key={l.pose_id}>{l.entry} · {statusText(l.status)}</p>)}</details>}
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
