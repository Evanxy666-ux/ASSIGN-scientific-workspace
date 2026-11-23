'use client';
import {useEffect,useState} from 'react';
import {api,ApiError,mutate} from '@/lib/platform-api';

type Purpose='sources'|'construct';
type Receipt={artifact_id:string;sha256:string};
type Signer={id:string;roles:string[]};
type ReviewDocument={schema:string;research_id:string;handoff_id:string;purpose:Purpose;decision:string;panel_id?:string;panel_sha256?:string;
  request_manifest_sha256:string;result_binding_sha256:string;preparer_id:string;reviewer_id:string};
type Template={document:ReviewDocument;signers:Signer[]};
type Panel={id:string;label:string};
const signatureFormat=/^-----BEGIN SSH SIGNATURE-----\r?\n[A-Za-z0-9+/=\r\n]+-----END SSH SIGNATURE-----\s*$/;
function download(name:string,value:unknown){
  const url=URL.createObjectURL(new Blob([JSON.stringify(value,null,2)+'\n'],{type:'application/json'}));
  const link=document.createElement('a');link.download=name;link.href=url;link.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
}
async function hash(bytes:ArrayBuffer){return Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',bytes)),b=>b.toString(16).padStart(2,'0')).join('');}
function sameScope(a:ReviewDocument,b:ReviewDocument){
  return a.schema===b.schema && a.research_id===b.research_id && a.handoff_id===b.handoff_id && a.purpose===b.purpose &&
    a.request_manifest_sha256===b.request_manifest_sha256 && a.result_binding_sha256===b.result_binding_sha256 &&
    (a.purpose==='sources'||(a.panel_id===b.panel_id&&a.panel_sha256===b.panel_sha256));
}
export function OffTargetReviewDocuments({study,handoff,panels,qualifiedPanel,onDone,en}:{study:string;handoff:string;panels:Panel[];
  qualifiedPanel:string|null;onDone:(panelId:string)=>void;en:boolean}){
  const path='/drugclip-handoffs/'+encodeURIComponent(handoff);
  const [purpose,setPurpose]=useState<Purpose>('sources'),[selected,setSelected]=useState('');
  const panel=panels.some(p=>p.id===selected)?selected:panels.find(p=>p.id===qualifiedPanel)?.id??(panels.length===1?panels[0].id:'');
  return <details className="research-limitations"><summary>{en?'Review returned protein sources and constructs':'审核返回蛋白来源与构建体'}</summary>
    <p>{en?'First register the observed structure and protein sources. Once a target is resolved, review its construct, sequence mapping and coverage. A signed review registers scientific evidence. GPU execution requires a separate approved scope.':'先登记真实结构与蛋白来源，再对已解析靶点审核构建体、序列映射及覆盖范围。双人签署用于登记科研证据，GPU 计算另需授权。'}</p>
    <label>{en?'Review stage':'审核阶段'}<select value={purpose} onChange={e=>setPurpose(e.target.value as Purpose)}>
      <option value="sources">{en?'Protein and structure sources':'蛋白与结构来源'}</option><option value="construct">{en?'Construct qualification':'构建体资格'}</option>
    </select></label>
    {purpose==='construct'&&<label>{en?'Resolved target':'已解析靶点'}<select value={panel} onChange={e=>setSelected(e.target.value)}>
      <option value="">{en?'Choose a resolved target':'选择已解析靶点'}</option>{panels.map(p=><option key={p.id} value={p.id}>{p.label}</option>)}</select></label>}
    {purpose==='construct'&&!panel?<p>{en?'Select a target with reviewed source evidence to prepare its construct dossier.':'请先选择来源核验已完成的靶点，再准备构建体材料。'}</p>:
      <ReviewForm key={[study,handoff,purpose,panel].join('/')} {...{study,handoff,purpose,panel,path,en,onDone}}/>}
  </details>;
}

function ReviewForm({study,handoff,purpose,panel,path,en,onDone}:{study:string;handoff:string;purpose:Purpose;panel:string;path:string;en:boolean;onDone:(id:string)=>void}){
  const [receipts,setReceipts]=useState<Receipt[]>([]),[loaded,setLoaded]=useState(false),[files,setFiles]=useState<File[]>([]);
  const [doc,setDoc]=useState<File|null>(null),[preparer,setPreparer]=useState<File|null>(null),[reviewer,setReviewer]=useState<File|null>(null);
  const [busy,setBusy]=useState(false),[message,setMessage]=useState(''),[error,setError]=useState('');
  const receiptPath=path+'/target-review-attachments';
  useEffect(()=>{const c=new AbortController();api<{items:Receipt[]}>(receiptPath,{signal:c.signal}).then(v=>{if(!c.signal.aborted){setReceipts(v.items);setLoaded(true);}})
    .catch(e=>{if(!c.signal.aborted)setError(e.message);});return()=>c.abort();},[receiptPath]);
  async function currentTemplate(){
    const data=await api<Template>(path+'/target-review-template/'+purpose+(purpose==='construct'?'?panel_id='+encodeURIComponent(panel):''));
    if(data.document.research_id!==study || data.document.handoff_id!==handoff || data.document.purpose!==purpose ||
      (purpose==='construct'&&data.document.panel_id!==panel))throw Error(en?'The returned template belongs to another selection.':'返回的模板与当前选择不匹配。');
    return data;
  }
  async function action(fn:()=>Promise<void>){setBusy(true);setError('');setMessage('');
    try{await fn();}catch(e){setError(e instanceof ApiError && e.detailCode==='DIFFERENT_TARGET_REVIEW_ALREADY_REGISTERED'?
      (en?'A different signed review is already registered for this return. Review its existing evidence.':'该回传已登记另一份签署记录，请核对已有证据。'):
      e instanceof Error?e.message:(en?'Review unavailable.':'审核暂不可用。'));}
    finally{setBusy(false);}}
  async function upload(){
    for(const f of files){
      if(!f.size||f.size>2_250_000)throw Error(en?'Each supporting file must be nonempty and at most 2.25 MB.':'每份佐证文件应非空且不超过 2.25 MB。');
      const raw=await f.arrayBuffer(),bytes=new Uint8Array(raw);
      if(/-----BEGIN [^-]*PRIVATE KEY-----/.test(new TextDecoder().decode(bytes)))throw Error(en?'This file contains a private key. Select a scientific source file.':'此文件含私钥，请选择科研来源文件。');
      const digest=await hash(raw);let data='';
      for(let i=0;i<bytes.length;i+=32768)data+=String.fromCharCode(...bytes.subarray(i,i+32768));
      const r=await mutate<Receipt>(receiptPath,{content_base64:btoa(data)},'offtarget-attachment-'+handoff+'-'+digest);
      if(r.sha256!==digest||!r.artifact_id)throw Error(en?'The server receipt does not match the selected file.':'服务端回执与所选文件不符。');
      setReceipts(old=>old.some(x=>x.artifact_id===r.artifact_id)?old:[...old,{artifact_id:r.artifact_id,sha256:r.sha256}]);
    }
    const saved=await api<{items:Receipt[]}>(receiptPath);setReceipts(saved.items);setLoaded(true);
    setMessage(en?'Supporting files registered. Download their receipt index for the reviewers.':'佐证材料已登记。请下载回执索引交给审核人。');
  }
  async function template(){
    const form=await currentTemplate();download('offtarget-'+purpose+'-template.json',form.document);
    setMessage(en?'Template downloaded. The reviewers fill in source references and sign the same final document.':'待填写的模板已下载。请两位审核人员补全来源依据并签署同一份最终原文。');
  }
  async function register(){
    if(!doc||!preparer||!reviewer)return;
    if(doc.size>256000||preparer.size>8192||reviewer.size>8192)throw Error(en?'The review document or signature exceeds its size limit.':'签署原文或签名超出大小限制。');
    const raw=await doc.arrayBuffer(),decode=new TextDecoder('utf-8',{fatal:true,ignoreBOM:true});
    const original=decode.decode(raw),[a,b]=await Promise.all([preparer.text(),reviewer.text()]);
    let d:ReviewDocument;
    try{d=JSON.parse(original);}catch{throw Error(en?'Select the original UTF-8 review document.':'请选择原始 UTF-8 审核文件。');}
    const form=await currentTemplate();
    if(!d||!sameScope(d,form.document)||d.decision!=='APPROVE'||original.length>64000||
      !d.preparer_id||!d.reviewer_id||d.preparer_id===d.reviewer_id||!form.signers.some(s=>s.id===d.preparer_id&&s.roles.includes('preparer'))||
      !form.signers.some(s=>s.id===d.reviewer_id&&s.roles.includes('reviewer'))){
      throw Error(en?'Check the selected return, target, decision and two distinct enrolled signers.':'请核对当前回传、靶点、审核决定以及两位不同的已登记签署人。');
    }
    if(!signatureFormat.test(a)||!signatureFormat.test(b)||a===b)throw Error(en?'Two distinct OpenSSH signature files are required.':'请分别选择两份不同的 OpenSSH 签名文件。');
    const body={original_json:original,preparer_signature:a,reviewer_signature:b};
    const key=await hash(new TextEncoder().encode(JSON.stringify(body)).buffer);
    const result=await mutate<{status:string;resolution?:{panel?:{id:string}}}>(path+'/target-reviews/'+purpose,body,'offtarget-review-'+handoff+'-'+key);
    if(result.status!=='REVIEW_REGISTERED')throw Error(en?'The server has not confirmed registration.':'服务端尚未确认登记。');
    setMessage(en?'Signed review registered. Target qualification has been refreshed.':'已登记签署材料并刷新靶点资格。');onDone(result.resolution?.panel?.id??panel);
  }
  return <fieldset className="research-native-form" disabled={busy}>
    <label>{en?'Scientific supporting files':'科研佐证文件'}<input type="file" multiple onChange={e=>setFiles(Array.from(e.target.files??[]))}/></label>
    <div className="research-actions"><button type="button" disabled={!files.length} onClick={()=>action(upload)}>{en?'Register supporting files':'登记佐证文件'}</button>
      <button type="button" disabled={!loaded||!receipts.length} onClick={()=>download('offtarget-material-receipts.json',{research_id:study,handoff_id:handoff,items:receipts})}>{en?'Download material receipt index':'下载材料回执索引'} ({receipts.length})</button>
      <button type="button" onClick={()=>action(template)}>{en?'Download review template':'下载审核模板'}</button></div>
    <p>{en?'The preparer and independent reviewer must sign identical UTF-8 bytes with namespace assign-offtarget-review-v1. Select the signed original and both detached signatures below.':'准备人与独立审核人须使用 assign-offtarget-review-v1 对相同 UTF-8 原文字节分别签署。请选择已签署的原文和两份独立签名。'}</p>
    <label>{en?'Reviewed source document':'审核原文'}<input type="file" accept=".json,application/json" onChange={e=>setDoc(e.target.files?.[0]??null)}/></label>
    <label>{en?'Preparer signature file':'准备人签名文件'}<input type="file" accept=".sig" onChange={e=>setPreparer(e.target.files?.[0]??null)}/></label>
    <label>{en?'Independent reviewer signature file':'独立审核人签名文件'}<input type="file" accept=".sig" onChange={e=>setReviewer(e.target.files?.[0]??null)}/></label>
    <button type="button" disabled={!doc||!preparer||!reviewer} onClick={()=>action(register)}>{en?'Verify signed target review':'核验靶点审核签署'}</button>
    {error&&<p role="alert">{error}</p>}{message&&<p role="status">{message}</p>}
  </fieldset>;
}
