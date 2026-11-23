'use client';
import {useState} from 'react';
import {api,mutate} from '@/lib/platform-api';

type Signer={id:string;roles:string[]};
type Receipt={artifact_id:string;sha256:string;binding_artifact_id:string;binding_sha256:string};
const roles=['submission','job_record','query_structure','result_download'] as const;
const names=[['网站提交记录 JSON','Website submission record JSON'],['网站任务记录 JSON','Website job record JSON'],
  ['实际提交的 SDF','Submitted SDF'],['原始下载的 CSV','Original downloaded CSV']];

export function WebsiteReviewDocuments({path,en,refresh}:{path:string;en:boolean;refresh:()=>Promise<void>}){
  const [template,setTemplate]=useState<Record<string,unknown>|null>(null),[receipts,setReceipts]=useState<Receipt[]>([]);
  const [signers,setSigners]=useState<Signer[]>([]),[preparer,setPreparer]=useState(''),[reviewer,setReviewer]=useState('');
  const [files,setFiles]=useState<Record<string,File>>({}),[error,setError]=useState(''),[busy,setBusy]=useState(false);
  async function inspect(){
    const [form,raw]=await Promise.all([api<Record<string,unknown>&{signers:Signer[]}>(path+'/review-template'),api<{items:Receipt[]}>(path+'/raw-receipts')]);
    const {signers:roster,...fields}=form;
    setTemplate(fields);setSigners(roster);setReceipts(raw.items);
  }
  async function action(fn:()=>Promise<void>){
    setBusy(true);setError('');try{await fn();}catch(e){setError(e instanceof Error?e.message:(en?'Review unavailable.':'暂时无法核验。'));}finally{setBusy(false);}
  }
  function input(key:string,label:string){
    return <label key={key}>{label}<input type="file" onChange={e=>{const file=e.target.files?.[0];setFiles(old=>{const next={...old};if(file)next[key]=file;else delete next[key];return next;});}}/></label>;
  }
  async function prepare(){
    const hashes:Record<string,string>={};
    for(const role of roles){
      if(files[role].size>2_000_000)throw Error(en?'Each capture must fit within 2 MB.':'每份捕获原件上限为 2 MB。');
      const digest=await crypto.subtle.digest('SHA-256',await files[role].arrayBuffer());
      hashes[role]=Array.from(new Uint8Array(digest),v=>v.toString(16).padStart(2,'0')).join('');
    }
    const body={...template,preparer_id:preparer,reviewer_id:reviewer,decision:'APPROVE',capture_sha256:hashes,
      original_receipts:receipts.map(({artifact_id,sha256,binding_artifact_id,binding_sha256})=>({artifact_id,sha256,binding_artifact_id,binding_sha256}))};
    const url=URL.createObjectURL(new Blob([JSON.stringify(body,null,2)],{type:'application/json'}));
    const link=document.createElement('a');link.href=url;link.download='website-review.json';link.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
  }
  async function admit(){
    if(files.preparer.size>8192||files.reviewer.size>8192||files.document.size>256000)throw Error(en?'The signature or review document exceeds its allowed size.':'签名或审核原文超出允许大小。');
    const [preparerSignature,reviewerSignature]=await Promise.all([files.preparer.text(),files.reviewer.text()]);
    const signature=/^-----BEGIN SSH SIGNATURE-----\r?\n[A-Za-z0-9+/=\r\n]+-----END SSH SIGNATURE-----\s*$/;
    if(!signature.test(preparerSignature)||!signature.test(reviewerSignature)||preparerSignature===reviewerSignature)throw Error(en?'Select the two different detached OpenSSH signature files.':'请选择两份不同的 OpenSSH 独立签名文件。');
    const original=new TextDecoder('utf-8',{fatal:true,ignoreBOM:true}).decode(await files.document.arrayBuffer());
    if(original.length>64000||!original.trimStart().startsWith('{')||original.includes('PRIVATE KEY-----'))throw Error(en?'Select the exact signed JSON document.':'请选择已签署的 JSON 原文。');
    const captures:Record<string,string>={};
    for(const role of roles){
      const bytes=new Uint8Array(await files[role].arrayBuffer());
      let binary='';for(let i=0;i<bytes.length;i+=32768)binary+=String.fromCharCode(...bytes.subarray(i,i+32768));
      captures[role]=btoa(binary);
    }
    const body={original_json:original,captures,preparer_signature:preparerSignature,reviewer_signature:reviewerSignature};
    if(new TextEncoder().encode(JSON.stringify(body)).length>4*1024*1024)throw Error(en?'These original captures exceed the 4 MiB submission limit together. Keep the originals and request a larger-file review.':'这些原件编码后的总大小超出 4 MiB 提交上限。请保留原件并申请大文件审核。');
    await mutate(path+'/signed-website-review',body);
    await refresh();
  }
  const ready=roles.every(role=>files[role]&&files[role].size>0&&files[role].size<=2_000_000);
  return <details><summary>{en?'Independent website evidence review':'网站原始证据独立审核'}</summary>
    <p>{en?'Attach the observed submission and job records, original files, and a website receipt. Each enrolled signer reviews and signs the same exact document using the namespace assign-drugclip-website-review-v1.':'使用网站实际提交与任务记录、原始文件及已上传的网站回执。两位登记人员独立核验原件，使用 assign-drugclip-website-review-v1 签署同一份文档。'}</p>
    <button disabled={busy} onClick={()=>action(inspect)}>{en?'Load signers and receipts':'读取签署人与原始回执'}</button>
    {template&&<fieldset disabled={busy}>
      {([[preparer,setPreparer,'preparer'],[reviewer,setReviewer,'reviewer']] as const).map(([value,set,role])=>
        <label key={role}>{role==='preparer'?(en?'Preparer':'准备人'):(en?'Independent reviewer':'独立审核人')}
          <select value={value} onChange={e=>set(e.target.value)}><option value="">—</option>{signers.filter(s=>s.roles.includes(role)).map(s=><option key={s.id}>{s.id}</option>)}</select></label>)}
      {roles.map((role,i)=>input(role,names[i][en?1:0]))}
      <p>{en?'Original receipts available':'已登记原始回执'} · {receipts.length}</p>
      <button disabled={!ready||!receipts.length||!preparer||!reviewer||preparer===reviewer} onClick={()=>action(prepare)}>{en?'Download document for signature':'下载待签文件'}</button>
      {input('document',en?'Exact signed document':'已签署的原文')}{input('preparer',en?'Preparer signature':'准备人签名')}{input('reviewer',en?'Reviewer signature':'独立审核人签名')}
      <button disabled={!ready||!files.document||!files.preparer||!files.reviewer} onClick={()=>action(admit)}>{en?'Verify and register signatures':'核验并登记签署'}</button>
    </fieldset>}{error&&<p role="alert">{error}</p>}
  </details>;
}
