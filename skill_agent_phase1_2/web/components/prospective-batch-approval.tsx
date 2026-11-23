'use client';

import {useEffect,useRef,useState} from 'react';
import {api,ApiError,mutate} from '@/lib/platform-api';

type Option={id:string;name:string};
type Parent={molecule_id:string;name:string;structures:Option[];constructs:Option[];hold_reasons?:string[]};
type Inputs={
  molecules:Parent[];measurement_artifacts:Option[];signers:{id:string;roles:string[]}[];
  approval_id?:string|null;status:string;scope_sha256:string;hold_reasons?:string[];
  launch_state:'NOT_SIGNED'|'READY'|'LAUNCHED'|'BLOCKED';signed_sha256?:string|null;launch_blocker?:string|null;
};
type ParentChoices={construct_artifact_id:string;structure_export_id:string;measured_telemetry_artifact_id:string};
const roles=[
  ['preparer','准备人','Preparer'],
  ['resource_reviewer','资源适用性审核人','Resource applicability reviewer'],
  ['resource_authorizer','GPU 资源批准人','GPU resource authorizer'],
  ['transfer_authorizer','文件传输批准人','File transfer authorizer'],
] as const;
const fileFields=[['original_json','已批准的原件 JSON','Approved original JSON'],
  ...roles.map(([role,zh,en])=>[role+'_signature',zh+'签名',en+' signature'])];

function option(label:string,value:string,choices:Option[],set:(value:string)=>void,empty:string){
  return <label>{label}<select aria-label={label} value={value} onChange={e=>set(e.target.value)}>
    <option value="">{empty}</option>{choices.map(item=><option value={item.id} key={item.id}>{item.name}</option>)}
  </select></label>;
}

export function ProspectiveBatchApproval({base,run,study,policy,scopeHash,en,onApproved}:{
  base:string;run:string;study:string;policy:string;scopeHash:string;en:boolean;onApproved:()=>void;
}){
  const text=(zh:string,english:string)=>en?english:zh;
  const [inputs,setInputs]=useState<Inputs|null>(null),[revision,reload]=useState(0);
  const [parents,setParents]=useState<Record<string,ParentChoices>>({});
  const [signers,setSigners]=useState<Record<string,string>>({});
  const [expires,setExpires]=useState(''),[rationale,setRationale]=useState('');
  const [files,setFiles]=useState<Record<string,File|undefined>>({});
  const [error,setError]=useState(''),[busy,setBusy]=useState(false),[readFailed,setReadFailed]=useState(false);
  const [templateSaved,setTemplateSaved]=useState(false);
  const [draft,setDraft]=useState<Record<string,unknown>|null>(null);
  const locked=useRef(false),path=base+'/batch';
  useEffect(()=>{
    const c=new AbortController();setReadFailed(false);
    api<Inputs>(path+'/inputs',{signal:c.signal}).then(response=>{
      if(c.signal.aborted)return;
      if(response.scope_sha256!==scopeHash||!['NOT_SIGNED','READY','LAUNCHED','BLOCKED'].includes(response.launch_state)||!Array.isArray(response.molecules)
        ||!Array.isArray(response.measurement_artifacts)||!Array.isArray(response.signers))throw Error();
      if(response.launch_state==='LAUNCHED')setError('');
      setInputs(response);
      setParents(old=>Object.fromEntries(response.molecules.map(m=>[m.molecule_id,old[m.molecule_id]??{
        construct_artifact_id:m.constructs.length===1?m.constructs[0].id:'',
        structure_export_id:m.structures.length===1?m.structures[0].id:'',
        measured_telemetry_artifact_id:response.measurement_artifacts.length===1?response.measurement_artifacts[0].id:'',
      }])));
    }).catch(()=>{if(!c.signal.aborted){setReadFailed(true);setInputs(null);}});
    return ()=>c.abort();
  },[path,scopeHash,revision]);
  function matches(doc:Record<string,unknown>,decision:string){
    return doc.research_id===study&&doc.run_id===run&&doc.policy_id===policy&&doc.scope_sha256===scopeHash&&doc.decision===decision;
  }
  async function action(fn:()=>Promise<void>){
    if(locked.current)return;
    locked.current=true;setBusy(true);setError('');
    try{await fn();}catch(e){
      setError(e instanceof ApiError?e.message:text('文件、签名或研究范围未通过核验。','The file, signatures or study scope could not be verified.'));
      // An interrupted response can follow a committed approval. Read the receipt before offering another submit.
      setInputs(null);reload(v=>v+1);
    }finally{setBusy(false);locked.current=false;}
  }
  async function download(){
    if(!inputs)return;
    const body={
      parents:inputs.molecules.map(m=>({molecule_id:m.molecule_id,...parents[m.molecule_id]})),
      expires_at:new Date(expires).toISOString(),applicability_rationale:rationale.trim(),
      ...Object.fromEntries(roles.map(([role])=>[role+'_id',signers[role]])),
    };
    const doc=await mutate<Record<string,unknown>>(path+'/template',body);
    if(!matches(doc,'PENDING'))throw Error();
    setDraft(doc);setTemplateSaved(false);
  }
  function saveDecision(){
    if(!draft||!matches(draft,'PENDING'))return;
    const url=URL.createObjectURL(new Blob([JSON.stringify({...draft,decision:'APPROVE'},null,2)+'\n'],{type:'application/json'}));
    const a=document.createElement('a');a.href=url;a.download='research-batch-review.json';a.click();
    setTimeout(()=>URL.revokeObjectURL(url),1000);setTemplateSaved(true);
  }
  async function approve(){
    const body=Object.fromEntries(await Promise.all(fileFields.map(async ([key])=>[key,await files[key]!.text()])));
    if(!matches(JSON.parse(body.original_json),'APPROVE'))throw Error();
    const result=await mutate<{approval_id:string;status:string;task_count:number}>(path+'/signed-decision',body);
    if(!result.approval_id||result.status!=='APPROVED'||!Number.isInteger(result.task_count))throw Error();
    setInputs(null);reload(v=>v+1);onApproved();
  }
  async function launch(){
    if(inputs?.launch_state!=='READY'||!inputs.approval_id||!inputs.signed_sha256)return;
    const result=await mutate<{status:string;scope_sha256:string;run_id:string}>('/researches/'+encodeURIComponent(study)+'/prediction-launch',{
      run_id:run,policy_id:policy,batch_approval_id:inputs.approval_id,scope_sha256:scopeHash,signed_sha256:inputs.signed_sha256
    });
    if(result.status!=='LAUNCHED'||result.run_id!==run||result.scope_sha256!==scopeHash)throw Error();
    setInputs(null);reload(v=>v+1);onApproved();
  }
  const completeFiles=fileFields.every(([key])=>{
    const f=files[key];return f&&f.size>0&&f.size<=(key==='original_json'?2*1024*1024:8192);
  });
  const parentsReady=Boolean(inputs?.molecules.length)&&inputs!.molecules.every(m=>{
    const p=parents[m.molecule_id];return p&&m.constructs.some(o=>o.id===p.construct_artifact_id)
      &&m.structures.some(o=>o.id===p.structure_export_id)&&inputs!.measurement_artifacts.some(o=>o.id===p.measured_telemetry_artifact_id);
  });
  const signersReady=roles.every(([role])=>inputs?.signers.some(s=>s.id===signers[role]&&s.roles.includes(role)))
    &&roles.slice(1).every(([role])=>signers[role]!==signers.preparer);
  const canPrepare=parentsReady&&signersReady&&Date.parse(expires)>Date.now()&&rationale.trim().length>=16;
  const holds=new Set([...(inputs?.hold_reasons??[]),...(inputs?.molecules??[]).flatMap(m=>m.hold_reasons??[])]);
  const missingSigners=roles.filter(([role])=>!inputs?.signers.some(person=>person.roles.includes(role)));
  function changeChoice(parent:string,field:keyof ParentChoices,value:string){
    setParents(old=>({...old,[parent]:{...old[parent],[field]:value}}));setTemplateSaved(false);
  }
  const empty=text('选择登记记录','Select a registered record');
  return <section className="research-native-form" aria-label={text('整批运行授权','Batch execution authorization')}>
    <h3>{text('整批运行授权','Batch execution authorization')}</h3>
    {readFailed&&<p role="alert">{text('未能确认当前批次授权状态。','The current batch authorization could not be confirmed.')} <button type="button" onClick={()=>reload(v=>v+1)}>{text('重新读取','Reload')}</button></p>}
    {!inputs&&!readFailed&&<p role="status">{text('正在核对授权账本…','Checking the approval ledger…')}</p>}
    {error&&<p role="alert">{error}</p>}
    {inputs?.launch_state==='READY'&&<><p role="status">{text('整批授权已登记，等待您确认开始计算。','Batch authorization registered. Ready for your confirmation.')}</p>
      <button type="button" className="research-button research-primary" disabled={busy} onClick={()=>void action(launch)}>{text('确认开始计算','Calculate Predicted IC50')}</button></>}
    {inputs?.launch_state==='LAUNCHED'&&<p role="status">{text('已启动本批计算，可在上方查看逐 Seed 进度。','Calculation started. Follow each seed in the progress table.')}</p>}
    {inputs?.launch_state==='BLOCKED'&&<p role="status">{inputs.launch_blocker==='PREPARATION_REVISION_CHANGED'?
      text('研究范围已更新，请打开当前选区的预检。','The calculation scope changed. Open preflight for the current selection.'):
      inputs.launch_blocker==='BATCH_AUTHORITY_EXPIRED_OR_SOURCE_CHANGED'?
      text('批准已到期或软件版本已变更，请复核当前版本的授权。','The approval expired or the software changed. Review authorization for this version.'):
      text('当前授权或科学输入需要复核。请在研究任务中心查看此批次。','Review the authorization and scientific inputs for this batch in the task center.')}</p>}
    {inputs?.status==='NOT_REGISTERED'&&<fieldset className="selection-settings" disabled={busy}>
      {inputs.measurement_artifacts.length===0&&<p role="status">{text('尚无可引用的已登记 GPU 实测证据。请在资源审核中登记或核对测量记录。','No registered GPU measurement is available. Check the measurement record in resource review.')}</p>}
      {holds.size>0&&<p role="status">{holds.has('EXACT_INSTANCE_REQUIRES_14400_SECOND_SLOT')?
        text('当前设备只接受每个任务 14,400 秒的冻结范围。','This device requires a frozen limit of 14,400 seconds per job.'):
        holds.has('PROSPECTIVE_EXISTING_JOB_RECONCILE_OR_REUSE')?text('已有外部运行记录，须先完成对账或核验复用。','An external job exists. Reconcile its status or verify reuse first.'):
        text('请核对与本研究匹配的构建体、靶点协议和配体结构。','Check the matching construct, target policy and ligand structure for this study.')}</p>}
      {missingSigners.length>0&&<p role="status">{text('需管理员登记具备相应权限的签署人','Signer enrollment is required for')} · {missingSigners.map(r=>r[en?2:1]).join(', ')}</p>}
      <details onChange={()=>{setDraft(null);setTemplateSaved(false);}}><summary>{text('准备整批签署原件','Prepare the batch document for signature')}</summary>
        {inputs.molecules.map(m=><fieldset key={m.molecule_id}><legend>{m.name}</legend>
          {option(text('蛋白构建体','Protein construct'),parents[m.molecule_id]?.construct_artifact_id??'',m.constructs,v=>changeChoice(m.molecule_id,'construct_artifact_id',v),empty)}
          {option(text('合格配体结构','Qualified ligand structure'),parents[m.molecule_id]?.structure_export_id??'',m.structures,v=>changeChoice(m.molecule_id,'structure_export_id',v),empty)}
          {option(text('设备实测证据','Measured GPU evidence'),parents[m.molecule_id]?.measured_telemetry_artifact_id??'',inputs.measurement_artifacts,v=>changeChoice(m.molecule_id,'measured_telemetry_artifact_id',v),empty)}
        </fieldset>)}
        {roles.map(([role,zh,english])=><label key={role}>{text(zh,english)}<select aria-label={text(zh,english)} value={signers[role]??''} onChange={e=>{setSigners(old=>({...old,[role]:e.target.value}));setTemplateSaved(false);}}>
          <option value="">{text('选择受信登记人','Select an enrolled signer')}</option>
          {inputs.signers.filter(s=>s.roles.includes(role)).map(s=><option key={s.id}>{s.id}</option>)}</select></label>)}
        <label>{text('设备实测证据的适用依据','Applicability of the measured GPU evidence')}<textarea minLength={16} maxLength={3000} aria-describedby="batch-rationale-length" value={rationale} onChange={e=>{setRationale(e.target.value);setTemplateSaved(false);}}/></label>
        <small id="batch-rationale-length">{text('请用至少 16 个字符说明实测环境与本研究输入的关系。','Use at least 16 characters to explain how the measured environment applies to these inputs.')}</small>
        <label>{text('批准到期时间（本地）','Authorization expiry (local time)')}<input type="datetime-local" value={expires} onChange={e=>{setExpires(e.target.value);setTemplateSaved(false);}}/></label>
        <button type="button" disabled={!canPrepare||holds.size>0} onClick={()=>void action(download)}>{text('查看整批待签范围','Review batch signature scope')}</button>
        {draft&&<><p>{text('已编译任务数','Compiled jobs')} · {Array.isArray(draft.slots)?draft.slots.length:0}</p>
          <details><summary>{text('核对预算、文件清单和目的地','Inspect budget, file manifest and destination')}</summary><pre>{JSON.stringify(draft,null,2)}</pre></details>
          <button type="button" onClick={saveDecision}>{text('确认上述范围，下载待签批准原件','Confirm this scope and download the approval document')}</button></>}
        {templateSaved&&<p role="status">{text('请由各登记角色分别签署同一份已下载原件，再导入签名。','Each enrolled role must sign the same downloaded file. Then import the signatures below.')}</p>}
      </details>
      <details><summary>{text('登记审核签名','Register review signatures')}</summary>
        {fileFields.map(([key,zh,english])=><label key={key}>{text(zh,english)}<input type="file" accept={key==='original_json'?'.json':'.sig'} onChange={e=>{const file=e.target.files?.[0];setFiles(old=>({...old,[key]:file}));}}/></label>)}
        <button type="button" className="research-button" disabled={!completeFiles||holds.size>0||missingSigners.length>0} onClick={()=>void action(approve)}>{text('核验并登记签名','Verify and register signatures')}</button>
      </details>
    </fieldset>}
  </section>;
}
