'use client';
import {useEffect,useState} from 'react';
import {api,ApiError,mutate} from '@/lib/platform-api';

type Option={id:string;name:string};
type Preparation={preparation_task_id:string;status:string;operation:string;hold_reason?:string|null};
type Action='environment'|'resource'|'candidate'|'transfer'|'grant'|'activate';
const labels={
  draft_spec_artifact_id:['输入包 JobSpec','Packaged JobSpec'],measured_telemetry_artifact_id:['已登记设备实测证据','Measured resource evidence'],
  runtime_readiness_artifact_id:['运行环境审核','Runtime readiness proof'],
  resource_approval_id:['已签资源批准','Signed resource approval'],
  construct_artifact_id:['构建体','Construct'],structure_export_id:['配体结构导出','Ligand structure export'],
  activation_receipt_id:['精确输入批次回执','Exact input batch receipt'],
  stage_receipt_id:['远端暂存回执','Remote staging receipt'],cpu_receipt_id:['云端 CPU 预检回执','Remote CPU preflight receipt'],
  observation_id:['提交前资源观察','Pre-submission resource observation'],exact_approval_id:['精确任务批准','Exact job approval'],
} as const;
type Field=keyof typeof labels;
const steps:Record<Action,[string,string,Field[]]>={
  environment:['运行环境与独立资源适用性审核','Environment and resource applicability',['draft_spec_artifact_id','measured_telemetry_artifact_id']],
  resource:['GPU 资源授权','GPU resource authorization',['runtime_readiness_artifact_id']],
  candidate:['生成精确批次','Prepare exact batch',['construct_artifact_id','structure_export_id','runtime_readiness_artifact_id','resource_approval_id']],
  transfer:['精确文件传输授权','Exact file transfer authorization',['activation_receipt_id']],
  grant:['登记待审任务授权','Prepare exact job grant',['activation_receipt_id','stage_receipt_id','cpu_receipt_id','observation_id']],
  activate:['将已批准任务交给 Worker','Hand approved job to worker',['activation_receipt_id','stage_receipt_id','cpu_receipt_id','observation_id','exact_approval_id']],
};
const uuid=(v:unknown):v is string=>typeof v==='string'&&/^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(v);
function saveTemplate(doc:unknown,name:string){
  const url=URL.createObjectURL(new Blob([JSON.stringify(doc,null,2)+'\n'],{type:'application/json'}));
  const link=document.createElement('a');link.href=url;link.download=name;link.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
}
export function ProspectiveOperatorGrants({base,task,run,en,localPackage}:{
 base:string;task:string;run:string;en:boolean;localPackage?:string|null;
}){
 const [open,setOpen]=useState(false),[action,choose]=useState<Action>('environment');
 const [options,setOptions]=useState<Partial<Record<Field,Option[]>>>({}),[ids,select]=useState<Partial<Record<Field,string>>>({});
 const [preparations,setPreparations]=useState<Preparation[]>([]);
 const [expires,setExpires]=useState(''),[preparer,setPreparer]=useState(''),[signer,setSigner]=useState(''),[rationale,setRationale]=useState('');
 const [files,setFiles]=useState<File[]>([]),[error,setError]=useState(''),[result,setResult]=useState('');
 const [busy,setBusy]=useState(false),[reading,setReading]=useState(false),[rev,reload]=useState(0);
 const taskPath=base+'/tasks/'+encodeURIComponent(task),index=en?1:0;
 const environment=action==='environment',resource=action==='resource',transfer=action==='transfer';
 const signed=environment||resource||transfer;
 const path=environment?taskPath+'/runtime-review':resource?base+'/resource-authority':taskPath+'/input-transfer';
 const signerField=environment?'resource_reviewer':resource?'resource_authorizer':'transfer_authorizer';
 const schema=environment?'ProspectiveResourceApplicability.v1':resource?'ProspectiveResourceDecision.v1':'ProspectiveInputTransfer.v1';
 const fields=steps[action][2];
 const selected=fields.every(key=>uuid(ids[key])&&options[key]?.some(o=>o.id===ids[key]));
 const signatureLimit=transfer?262144:64000;
 const validFiles=files[0]?.size>0&&files[0].size<=signatureLimit&&[1,2].every(i=>files[i]?.size>0&&files[i].size<=8192);
 const signersValid=[preparer,signer].every(name=>/^[A-Za-z0-9][A-Za-z0-9_.@-]{0,99}$/.test(name))&&preparer.toLowerCase()!==signer.toLowerCase();
 const grantTermsValid=Boolean(expires)&&Date.parse(expires)>Date.now()&&(!environment||rationale.trim().length>=16);
 function matches(doc:Record<string,unknown>,decision:string){
   const scope=(environment?doc.inputs:doc) as Record<string,unknown>|undefined;
   return doc.schema===schema&&doc.decision===decision&&scope?.run_id===run&&
    (!environment||scope.task_id===task)&&(!transfer||doc.target_task_id===task);
 }
 useEffect(()=>{
  if(!open)return;
  const c=new AbortController();setReading(true);setOptions({});setPreparations([]);setError('');
  Promise.all([api<{items:Partial<Record<Field,Option[]>>;preparation_tasks:Preparation[]}>(taskPath+'/operator-inputs',{signal:c.signal}),
    api<{constructs:Option[];structures:Option[]}>(taskPath+'/package-inputs',{signal:c.signal}),
    environment?api<{items:Partial<Record<Field,Option[]>>}>(taskPath+'/runtime-review/options',{signal:c.signal}):Promise.resolve({items:{}})]).then(([registry,inputs,measurement])=>{
     if(c.signal.aborted)return;
     const data={...registry.items,...measurement.items,construct_artifact_id:inputs.constructs,structure_export_id:inputs.structures};
     if(!registry.items||Object.values(data).some(list=>!Array.isArray(list)||list.some(o=>!uuid(o?.id)||typeof o.name!=='string')))throw Error();
     setOptions(data);setPreparations(registry.preparation_tasks??[]);
  }).catch(()=>{if(!c.signal.aborted)setError(en?'Registered evidence is unavailable.':'暂时无法核验已登记证据。');})
  .finally(()=>{if(!c.signal.aborted)setReading(false);});
  return()=>c.abort();
 },[taskPath,open,rev,en,environment]);
 function reset(next:Action){choose(next);setFiles([]);setError('');setResult('');}
 async function perform(work:()=>Promise<void>){
   if(busy)return;setBusy(true);setError('');setResult('');
   try{await work();}catch(e){setError((en?'Server verification failed.':'服务器核验未通过。')+(e instanceof ApiError&&e.detailCode?' '+e.detailCode:''));}finally{setBusy(false);}
 }
 async function template(){
   if(!selected||!signersValid||!grantTermsValid)return;
   const evidence=Object.fromEntries(fields.map(key=>[key,ids[key]]));
   const terms={expires_at:new Date(expires).toISOString(),...(environment?{applicability_rationale:rationale.trim()}:{})};
   const doc=await mutate<Record<string,unknown>>(path+'/template',{...evidence,...terms,preparer_id:preparer,[signerField+'_id']:signer});
   if(!matches(doc,'PENDING')||(transfer&&(!Array.isArray(doc.files)||!doc.files.length||!doc.destination)))throw Error();
   saveTemplate(doc,environment?'runtime-applicability-review.json':resource?'gpu-resource-review.json':'exact-input-transfer-review.json');
   setResult(en?'Pending template downloaded for independent review.':'待签模板已下载，供独立核验。');
 }
 async function registerSigned(){
   if(!validFiles)return;
   const [original,first,second]=await Promise.all(files.map(f=>f.text()));
   const doc=JSON.parse(original);
   if(!matches(doc,'APPROVE'))throw Error();
   const out=await mutate<Record<string,unknown>>(path+(environment?'/signed-observe':'/signed-decision'),{original_json:original,preparer_signature:first,[signerField+'_signature']:second});
   if(environment){
     if(!uuid(out.preparation_task_id)||out.remote_writes!==0||out.gpu_jobs_created!==0||typeof out.status!=='string')throw Error();
     setResult((en?'Signed read-only environment observation registered. ':'已登记独立签署的环境只读观察。')+out.status);
   }else if(resource){
     if(out.status!=='RESOURCE_AUTHORITY_REGISTERED'||!uuid(out.resource_approval_id)||out.activation_changed!==false||out.gpu_jobs_created!==0)throw Error();
     setResult(en?'Signed GPU resource authority registered.':'已登记签署的 GPU 资源批准。');
   }else{
     if(!uuid(out.preparation_task_id)||!uuid(out.transfer_approval_id)||typeof out.status!=='string')throw Error();
     setResult((en?'Authorized file-transfer task registered. ':'已登记获批的文件传输任务。')+out.status);
   }
   reload(v=>v+1);
 }
 async function prepare(){
   if(!selected)return;
   const payload=Object.fromEntries(fields.map(key=>[key,ids[key]]));
   if(action==='candidate'&&!uuid(localPackage))throw Error();
   if(action==='candidate')payload.local_package_artifact_id=localPackage!;
   const route=action==='candidate'?'activation-candidate':action==='grant'?'prepare-exact-grant':'activate-approved';
   const out=await mutate<Record<string,unknown>>(taskPath+'/'+route,payload);
   if(action==='candidate'){
    if(out.status!=='EXACT_BATCH_PREPARED_NOT_ACTIVATED'||!uuid(out.artifact_id)||out.activation_changed!==false||out.execution_authorized!==false)throw Error();
    setResult(en?'Exact input batch registered for transfer review.':'精确输入批次已登记，可进入传输审核。');
   }else if(action==='grant'){
    if(out.task_id!==task||out.run_id!==run||out.status!=='EXACT_GRANT_PENDING'||out.execution_authorized!==false||!uuid(out.approval_id))throw Error();
    setResult(en?'Exact grant registered for approval.':'精确授权已登记，等待批准。');
   }else{
    if(out.execution_task_id!==task||!uuid(out.preparation_task_id)||typeof out.status!=='string')throw Error();
    setResult((en?'Approved execution registered with the worker. ':'已将获准任务交给执行器。')+out.status);
   }
   reload(v=>v+1);
 }
 return <details className="research-limitations" open={open} onToggle={e=>setOpen(e.currentTarget.open)}>
  <summary>{en?'Operator · resources and transfer':'运维 · 资源与文件传输'}</summary>
  {open&&<fieldset disabled={busy} className="selection-settings">
   <label>{en?'Operation':'操作'}<select value={action} onChange={e=>reset(e.target.value as Action)}>{Object.entries(steps).map(([key,v])=><option value={key} key={key}>{v[index]}</option>)}</select></label>
   {reading&&<p role="status">{en?'Reading registered evidence…':'正在读取已登记证据…'}</p>}
   {fields.map(key=><label key={key}>{labels[key][index]}<select value={ids[key]??''} onChange={e=>select(prev=>({...prev,[key]:e.target.value}))}>
    <option value="">{options[key]?.length?(en?'Choose registered evidence':'选择登记的证据'):(en?'No matching evidence':'暂无匹配的证据')}</option>
    {options[key]?.map(o=><option key={o.id} value={o.id}>{o.name}</option>)}</select></label>)}
   {signed?<><fieldset><legend>{en?'Prepare a signed decision':'准备签署原件'}</legend>
    <label>{en?'Registered preparer':'已注册准备人'}<input value={preparer} onChange={e=>setPreparer(e.target.value)}/></label>
    <label>{environment?(en?'Independent resource reviewer':'独立资源审核人'):resource?(en?'Independent resource authorizer':'独立资源批准人'):(en?'Independent transfer authorizer':'独立传输批准人')}<input value={signer} onChange={e=>setSigner(e.target.value)}/></label>
    {environment&&<label>{en?'Applicability rationale (16–3,000 characters)':'实测证据适用依据（16–3,000 字符）'}<textarea value={rationale} maxLength={3000} onChange={e=>setRationale(e.target.value)}/></label>}
    <label>{en?'Expires at (local time)':'到期时间（本地时间）'}<input type="datetime-local" value={expires} onChange={e=>setExpires(e.target.value)}/></label>
    <button type="button" disabled={!selected||!signersValid||!grantTermsValid} onClick={()=>void perform(template)}>{en?'Download pending template':'下载待签模板'}</button></fieldset>
    <fieldset key={action}><legend>{environment?(en?'Import signed applicability review':'导入签署的适用性审核'):resource?(en?'Import signed resource decision':'导入签署的资源决定'):(en?'Import signed transfer decision':'导入签署的文件传输决定')}</legend>
    {[(en?'Approved JSON document':'已批准的原件 JSON'),(en?'Preparer signature':'准备人签名'),(en?'Authorizer signature':'批准人签名')].map((label,i)=><label key={i}>{label}<input type="file" accept={i?'.sig':'.json'} onChange={e=>{const f=e.target.files?.[0];setFiles(old=>{const next=old.slice();if(f)next[i]=f;else delete next[i];return next;});setError('');setResult('');}}/></label>)}
    {action==='transfer'&&<p>{en?'A verified transfer decision queues only the files and destination in the signed manifest.':'核验签名后将按原件所列的文件和目的地登记传输任务。'}</p>}
    <button type="button" disabled={!validFiles} onClick={()=>void perform(registerSigned)}>{environment?(en?'Verify and queue read-only observation':'核验并登记只读观察'):resource?(en?'Verify resource signatures':'核验资源签名'):(en?'Verify and queue signed transfer':'核验并登记签署的传输任务')}</button></fieldset></>:
    <button type="button" disabled={!selected||(action==='candidate'&&!localPackage)} onClick={()=>void perform(prepare)}>{steps[action][index]}</button>}
   {error&&<p role="alert">{error}</p>}{result&&<p role="status">{result}</p>}
   {preparations.length>0&&<details><summary>{en?'Registered worker preparations':'已登记的后台准备任务'}</summary><ul>{preparations.map(p=><li key={p.preparation_task_id}>{p.operation} · {p.status}{p.hold_reason&&<> · <code>{p.hold_reason}</code></>}</li>)}</ul></details>}
   <button type="button" onClick={()=>reload(v=>v+1)}>{en?'Refresh registered evidence':'刷新已登记证据'}</button>
  </fieldset>}
 </details>;
}
