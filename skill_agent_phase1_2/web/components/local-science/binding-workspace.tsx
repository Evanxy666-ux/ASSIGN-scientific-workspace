'use client';
import Link from 'next/link';
import {destination} from './navigation';
import {useCallback,useEffect,useRef,useState} from 'react';
import {ApiError,explain,get,post} from './api-client';
import type {Translate} from './science-types';
import {BindingPackages} from './binding-packages';
import {BindingContacts} from './binding-contacts';
import {BindingOverlay,type BindingRunSource} from './binding-overlay';


import {BindingOverview,seedEstimateLabel} from './binding-overview';
import {BindingOptimization} from './binding-optimization';
import {BindingJobs} from './binding-jobs';
import {CloudBoltzPlanCard} from './cloud-boltz-plan-card';
import {useBindingPreference} from './binding-preferences';
import './binding-ui.css';

const tabs=[
  ['overview','预测总览','Prediction overview'],['tasks','发起预测 (云端/导入)','Run prediction'],
  ['structure','三维口袋','3D pocket'],['residues','残基与 PLIP 相互作用','Residues & PLIP'],
  ['optimization','改构前后对比','Compare derivatives']
] as const;

type Kind='historical_research_assets'|'boltz_native'|'historical_d2';
type Selected={name:string;size:number;sha256:string};
type Session={id:string;kind:Kind;files:Selected[];part_bytes:number};
type Receipt={id:string;preview_sha256:string;preview:Record<string,unknown>};
type Item=BindingRunSource&{id?:string;label?:string;name?:string;ligand_name?:string;role?:string;full_inchikey?:string;job_id?:string;historical_run?:string;accession?:string};
type Workspace={research_id:string;assets:{molecules:Item[];constructs:Item[];lineage:unknown[];evidence:unknown[]};predictions:{runs:Item[];summaries:unknown[]}};
const MIB=1024*1024;

async function sha(data:ArrayBuffer){
  return Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',data)),v=>v.toString(16).padStart(2,'0')).join('');
}
function encode(data:ArrayBuffer){
  const bytes=new Uint8Array(data);
  let binary='';
  for(let index=0;index<bytes.length;index+=32768)binary+=String.fromCharCode(...bytes.subarray(index,index+32768));
  return btoa(binary);
}

export function BindingWorkspace({base,study,t,en}:{base:string;study:string;t:Translate;en:boolean}){
  const endpoint=base+'/binding-predictions', storage='assign-m2/upload/'+study;
  const [kind,setKind]=useState<Kind>('historical_research_assets');
  const [nativeDistance,setNativeDistance]=useState(false),[nativePlip,setNativePlip]=useState(false);
  const [files,setFiles]=useState<File[]>([]),[session,setSession]=useState<Session|null>(null);
  const [receipt,setReceipt]=useState<Receipt|null>(null),[data,setData]=useState<Workspace|null>(null);
  const [busy,setBusy]=useState(false),[status,setStatus]=useState(''),[error,setError]=useState<unknown>(null);
  const [completed,setCompleted]=useState(0),[total,setTotal]=useState(0);
  const ctrl=useRef<AbortController|null>(null),alive=useRef(true),uploadId=useRef(''),locked=useRef(false);
  const fallback=data?.predictions.runs.length?'overview':'tasks';
  const [requestedTab,setTab]=useBindingPreference(study,'bpTab',fallback);
  const active=tabs.some(([id])=>id===requestedTab)?requestedTab:fallback;
  const displayError=(e:unknown)=>e instanceof ApiError?explain(e,en)+' ('+e.code+')':String(e instanceof Error?e.message:e);
  const reload=useCallback(async(signal?:AbortSignal)=>{
    const result=await get<Workspace>(endpoint+'/workspace',signal);
    if(alive.current&&!signal?.aborted&&result.research_id===study){setData(result);setError(null);}
  },[study,endpoint]);
  useEffect(()=>{
    alive.current=true;
    const abort=new AbortController();
    void reload(abort.signal).catch(e=>{if(!abort.signal.aborted)setError(e);});
    const saved=localStorage.getItem(storage);
    if(saved)void get<Session & {session_id:string}>(endpoint+'/uploads/'+encodeURIComponent(saved),abort.signal)
      .then(row=>{if(!abort.signal.aborted){setSession({...row,id:row.session_id});setKind(row.kind);uploadId.current=row.session_id;}})
      .catch(e=>{if(!abort.signal.aborted&&e instanceof ApiError&&[404,409,410].includes(e.status))localStorage.removeItem(storage);});
    return ()=>{alive.current=false;abort.abort();ctrl.current?.abort();};
  },[reload,endpoint,storage]);
  const changeFiles=(list:FileList|null)=>{setFiles(Array.from(list||[]));setReceipt(null);setError(null);setStatus('');};
  async function perform(action:(signal:AbortSignal)=>Promise<void>){
    if(locked.current)return;
    locked.current=true;setBusy(true);setError(null);
    const abort=new AbortController();ctrl.current=abort;
    try{await action(abort.signal);}catch(e){if(alive.current&&!abort.signal.aborted)setError(e);}
    finally{if(ctrl.current===abort)ctrl.current=null;locked.current=false;if(alive.current)setBusy(false);}
  }
  async function validate(signal:AbortSignal){
    if(!files.length)throw Error(t('请选择原始文件。','Choose source files.'));
    if(files.length>2048||files.reduce((n,f)=>n+f.size,0)>256*MIB)throw Error(t('本次上传超过容量限制。','Upload exceeds the session limit.'));
    setStatus(t('校验原件','Checking source files'));setReceipt(null);
    const spec:Selected[]=[];
    for(const file of files){
      const buffer=await file.arrayBuffer();
      spec.push({name:file.webkitRelativePath||file.name,size:file.size,sha256:await sha(buffer)});
      signal.throwIfAborted();
    }
    let current=session;
    if(current&&JSON.stringify(current.files.map(f=>[f.name,f.size,f.sha256]))!==JSON.stringify(spec.map(f=>[f.name,f.size,f.sha256])))
      throw Error(t('请选择原会话的文件，或取消后开始新的导入。','Select the original session files or cancel to start a new import.'));
    if(!current){
      current=await post<Session>(endpoint+'/uploads',{kind,files:spec},crypto.randomUUID(),signal);
      signal.throwIfAborted();setSession(current);uploadId.current=current.id;localStorage.setItem(storage,current.id);
    }
    const root=endpoint+'/uploads/'+current.id;
    const state=await get<{received:[number,number][]}>(root,signal);
    const received=new Set(state.received.map(([i,j])=>i+'-'+j));
    let count=0;
    setTotal(files.reduce((n,f)=>n+Math.ceil(f.size/current!.part_bytes),0));setCompleted(0);
    setStatus(t('上传原件','Uploading source files'));
    for(const [i,file] of files.entries()){
      for(let offset=0,part=0;offset<file.size;offset+=current.part_bytes,part++){
        if(!received.has(i+'-'+part)){
          const buffer=await file.slice(offset,offset+current.part_bytes).arrayBuffer();
          await post(root+'/parts',{file_index:i,part,sha256:await sha(buffer),content:encode(buffer)},crypto.randomUUID(),signal);
        }
        signal.throwIfAborted();setCompleted(++count);
      }
    }
    setStatus(t('核验研究与科研身份','Validating study and scientific identity'));
    const result=await post<Receipt>(endpoint+'/imports/'+current.id+'/validate',{},crypto.randomUUID(),signal);
    signal.throwIfAborted();setReceipt(result);
    setStatus(result.preview.input_validation_only
      ? result.preview.input_binding==='REGISTERED_SPECIFICATION'
        ? t('原始输入已核验并匹配本研究预测规格。等待外部预测结果。','Original input matched this study’s specification. Awaiting external results.')
        : t('原始输入格式已核验。本研究尚无匹配的预测规格。','Original input format verified. No matching specification in this study.')
      : t('请核对预览并确认登记。','Review the preview and confirm registration.'));
  }
  async function confirm(signal:AbortSignal){
    if(!receipt||!session)return;
    const confirmed=await post<{result:{analysis_restriction?:{reason?:string}}}>(endpoint+'/imports/'+session.id+'/commit',{preview_id:receipt.id,preview_sha256:receipt.preview_sha256,
      ...(session.kind==='boltz_native'?{native_methods:[...(nativeDistance?['HEAVY_ATOM_DISTANCE']:[]),...(nativePlip?['PLIP_CHEMICAL']:[])]}:{})},crypto.randomUUID(),signal);
    signal.throwIfAborted();localStorage.removeItem(storage);uploadId.current='';setSession(null);setReceipt(null);setFiles([]);
    const reason=confirmed.result.analysis_restriction?.reason;
    setNativeDistance(false);setNativePlip(false);setCompleted(0);setTotal(0);
    setStatus(t('科研资产已登记。','Scientific assets registered.')+(reason?' '+t('分析受限','Analysis restricted')+' · '+reason:''));
    await reload(signal);
  }
  async function cancel(){
    ctrl.current?.abort();
    const id=uploadId.current;
    try{
      if(id)await post(endpoint+'/uploads/'+id+'/cancel',{},crypto.randomUUID());
      if(!alive.current)return;
      setSession(null);setReceipt(null);setFiles([]);setCompleted(0);setTotal(0);uploadId.current='';
      localStorage.removeItem(storage);setStatus(t('已取消导入。','Import cancelled.'));
    }catch(e){if(alive.current)setError(e);}
  }
  const names=Object.fromEntries((data?.predictions.runs||[]).flatMap(r=>[r.pose_id,...(r.poses||[]).map(p=>p.pose_id)].filter(Boolean).map(id=>[id,r.ligand_name||r.label||''])));
  if(!data)return error?<div role="alert">{displayError(error)} <button onClick={()=>{setError(null);void reload().catch(setError);}}>{t('重试','Retry')}</button></div>:<p role="status">{t('正在读取预测工作台','Loading binding workspace')}</p>;
  const switchTab=(id:string)=>{setTab(id);window.scrollTo({top:0,behavior:'instant'});};
  return <div className="binding-ui" data-bp-tab={active}>
    <nav className="bp-tabs" role="tablist" aria-label={t('结合预测工作区','Binding prediction workspace')}>
      {tabs.map(([id,zh,label],index)=><button type="button" key={id} role="tab" id={'bp-tab-'+id}
        aria-selected={active===id} aria-controls={'bp-panel-'+id} tabIndex={active===id?0:-1}
        onClick={()=>switchTab(id)} onKeyDown={ev=>{
          const directions:Record<string,number>={ArrowRight:(index+1)%tabs.length,ArrowLeft:(index+tabs.length-1)%tabs.length,Home:0,End:tabs.length-1};
          const target=directions[ev.key];if(target===undefined)return;
          ev.preventDefault();const next=tabs[target][0];switchTab(next);document.getElementById('bp-tab-'+next)?.focus();
        }}>{t(zh,label)}</button>)}
    </nav>
    <div className="bp-content" role="tabpanel" id={'bp-panel-'+active} aria-labelledby={'bp-tab-'+active} tabIndex={0}>
    {active==='overview'&&<BindingOverview {...{base,study,t,en}}/>}
    {active==='tasks'&&<div className="bp-tasks">
    <div className="bp-task-actions">
    <details className="bp-operation"><summary>{t('导入科研资产或预测结果','Import assets or prediction results')}</summary>
      <fieldset disabled={busy||!!session}><label>{t('资料类型','Source type')}
        <select value={kind} onChange={e=>{setKind(e.target.value as Kind);setReceipt(null);}}>
          <option value="historical_research_assets">{t('历史科研资产','Historical research assets')}</option>
          <option value="boltz_native">{t('标准 Boltz-2 原生结果','Standard Boltz-2 output')}</option>
          <option value="historical_d2">{t('历史 D2 结果','Historical D2 results')}</option>
        </select></label></fieldset>
      <fieldset disabled={busy}><label>{t('结果包或原始文件','Package or source files')}<input type="file" multiple onChange={e=>changeFiles(e.target.files)}/></label>
        <details><summary>{t('选择输出目录','Select output directory')}</summary><input ref={el=>{el?.setAttribute('webkitdirectory','');}} type="file" multiple aria-label={t('输出目录','Output directory')} onChange={e=>changeFiles(e.target.files)}/></details></fieldset>
      {session&&!receipt&&!files.length&&<p>{t('重新选择以下文件以恢复上传。','Reselect these files to resume the upload.')} {session.files.map(f=>f.name).join(', ')}</p>}
      <div className="actions"><button className="primary" disabled={busy||!files.length} onClick={()=>void perform(validate)}>{t('校验并预览','Validate and preview')}</button>
        {(session||busy)&&<button onClick={()=>void cancel()}>{t('取消导入','Cancel import')}</button>}</div>
      {kind==='boltz_native'&&receipt&&!receipt.preview.input_validation_only&&<fieldset disabled={busy}>
        <legend>{t('登记后运行合格分析','Run eligible analyses after registration')}</legend>
        <label><input type="checkbox" checked={nativeDistance} onChange={e=>setNativeDistance(e.target.checked)}/>{t('重原子距离','Heavy-atom distance')}</label>
        <label><input type="checkbox" checked={nativePlip} onChange={e=>setNativePlip(e.target.checked)}/>PLIP</label>
      </fieldset>}
      {total>0&&<progress aria-label={t('文件分段上传','File upload')} value={completed} max={total}/>}
      {status&&<p role="status">{status}</p>}
      {receipt&&<section><h3>{receipt.preview.input_validation_only?t('预测输入核验','Prediction input verification'):t('登记预览','Registration preview')}</h3>
        <ResultRows values={receipt.preview} t={t}/>
        {!receipt.preview.input_validation_only&&<button className="primary" disabled={busy||Array.isArray(receipt.preview.conflicts)&&receipt.preview.conflicts.length>0} onClick={()=>void perform(confirm)}>{t('确认登记','Confirm registration')}</button>}</section>}
      {error!=null&&<p role="alert">{displayError(error)}</p>}
    </details>
    <details className="bp-operation"><summary>{t('准备和下载预测输入','Prepare and download prediction inputs')}</summary>
      <BindingPackages base={base} study={study} registryRevision={data.assets.molecules.length+data.predictions.runs.length} t={t} en={en}/>
    </details></div>
    <CloudBoltzPlanCard study={study} en={en}/>
    <BindingJobs base={base} t={t} en={en} runs={data?.predictions.runs||[]}/>
    <section className="bp-card"><h2>{t('已登记预测任务','Registered prediction runs')} · {data.predictions.runs.length}</h2>
      {data.predictions.runs.length?<ResultRows values={{runs:data.predictions.runs}} t={t}/>:<p>{t('尚无已登记的预测任务。','No registered prediction runs.')}</p>}
    </section>
    <details className="bp-operation"><summary>{t('历史登记与来源','Historical registration and sources')}</summary>
      <ResultRows values={data.assets} t={t}/>
    </details></div>}
    {active==='structure'&&<BindingOverlay base={base} study={study} runs={data.predictions.runs} registryRevision={data.predictions.runs.length} t={t} en={en}/>}
    {active==='residues'&&<BindingContacts base={base} study={study} runs={data.predictions.runs} names={names} t={t} en={en} revision={data.predictions.runs.length}/>}
    {active==='optimization'&&<BindingOptimization {...{base,study,t,en}}/>}
    {requestedTab==='outputs'&&<Link className="primary" href={destination('reports',study,{bpSnapshot:typeof window==='undefined'?null:new URLSearchParams(window.location.search).get('bpSnapshot')})+'#legacy-reports'}>{t('前往报告中心查看历史快照','Open archived snapshots in the report center')}</Link>}
    </div>
  </div>;
}
function ResultRows({values,t}:{values:Record<string,unknown>;t:Translate}){
  type Prediction={ligand_name?:string;molecule_label?:string;full_inchikey?:string;seed?:number;selected_index?:number;affinity?:{ic50_like_nm?:number;raw?:{affinity_pred_value?:number;affinity_probability_binary?:number}};display_iptm?:number|null;adapter?:string};
  type Summary={full_inchikey:string;valid_seed_count:number;seeds:number[];median_ic50_like_nm:number|null;minimum_ic50_like_nm:number|null;maximum_ic50_like_nm:number|null};
  const runs=(values.runs||[]) as Prediction[],summaries=(values.summaries||[]) as Summary[];
  const format=(n:number|null|undefined)=>typeof n==='number'?Number(n.toPrecision(6)).toString():'—';
  return <div>{summaries.length>0&&<table><caption>{t('按有效 Seed 汇总','Summary by valid seed')}</caption><thead><tr><th>{t('分子','Molecule')}</th><th>n</th><th>{t('预测 IC50-like','Predicted IC50-like')} (nM)</th></tr></thead><tbody>{summaries.map((s,i)=><tr key={i}><td>{runs.find(r=>r.full_inchikey===s.full_inchikey)?.ligand_name||t('分子','Molecule')+' '+(i+1)}</td><td>{s.valid_seed_count}</td><td>{format(s.median_ic50_like_nm)} · {seedEstimateLabel(s,t)}{s.valid_seed_count>=2&&<small> ({format(s.minimum_ic50_like_nm)}–{format(s.maximum_ic50_like_nm)} nM)</small>}</td></tr>)}</tbody></table>}
    {runs.length>0&&<table><caption>{t('各次预测及选中样本','Prediction runs and selected samples')}</caption><thead><tr><th>{t('分子','Molecule')}</th><th>Seed</th><th>{t('亲和力样本','Affinity sample')}</th><th>{t('模型原始输出','Raw model output')}</th><th>IC50-like (nM)</th><th>{t('结合概率','Binder probability')}</th><th>iPTM</th></tr></thead><tbody>{runs.map((r,i)=><tr key={i}><td>{r.ligand_name||r.molecule_label}</td><td>{r.seed??'—'}</td><td>{r.selected_index??'—'}</td><td>{format(r.affinity?.raw?.affinity_pred_value)}</td><td>{format(r.affinity?.ic50_like_nm)}</td><td>{format(r.affinity?.raw?.affinity_probability_binary)}</td><td>{format(r.display_iptm)}</td></tr>)}</tbody></table>}
    {Object.entries(values).filter(([k,v])=>Array.isArray(v)&&!['runs','summaries'].includes(k)).map(([key,value])=><details key={key} open={key==='conflicts'&&(value as unknown[]).length>0}><summary>{key} ({(value as unknown[]).length})</summary><pre>{JSON.stringify(value,null,2)}</pre></details>)}
    <details><summary>{t('完整来源与校验记录','Full provenance and validation')}</summary><pre>{JSON.stringify(values,null,2)}</pre></details></div>;
}
