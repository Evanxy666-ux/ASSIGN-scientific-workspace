'use client';
import {useEffect,useState} from 'react';
import {api,ApiError,mutate} from '@/lib/platform-api';

type NativePolicyFile={artifact_id:string;sha256:string};
type Signer={id:string;roles:('preparer'|'reviewer')[]};
const topics={
 target_and_source:['靶点身份及来源','Target identity and source'],
 structure_domain_and_binding_region:['结构域与结合区域','Structure, domain and binding region'],
 construct_and_mapping:['构建体与残基映射','Construct and residue mapping'],
 msa_and_protocol:['MSA 及计算协议','MSA and protocol'],
 references_and_comparison:['参考物与比较资格','Reference and comparability'],
 stopping_rules:['停止条件','Stopping rules']
} as const;
export function ProspectiveReviewReceipt({path,en,nativeFiles,onAccepted}:{path:string;en:boolean;nativeFiles:NativePolicyFile[];onAccepted:()=>void}){
  const [files,setFiles]=useState<Record<string,File|undefined>>({});
  const [nativeId,setNativeId]=useState('');
  const [open,setOpen]=useState(false),[roster,setRoster]=useState<Signer[]|null>(null),[rosterFailed,setRosterFailed]=useState(false);
  const [preparer,setPreparer]=useState(''),[reviewer,setReviewer]=useState('');
  const [rationale,setRationale]=useState<Record<string,string>>({});
  const [reviewed,setReviewed]=useState(false);
  useEffect(()=>{
    setRoster(null);setRosterFailed(false);setPreparer('');setReviewer('');
    if(!open)return;
    const controller=new AbortController();
    api<{items:Signer[]}>(path+'/review-signers',{signal:controller.signal}).then(result=>{
      if(!controller.signal.aborted)setRoster(result.items);
    }).catch(()=>{if(!controller.signal.aborted)setRosterFailed(true);});
    return ()=>controller.abort();
  },[open,path]);
  const [busy,setBusy]=useState(false),[error,setError]=useState(''),[saved,setSaved]=useState(false);
  const fields=[['original_json','审核原件','Review document','.json'],
    ['preparer_signature','准备人签名','Preparer signature','.sig'],
    ['reviewer_signature','独立审核人签名','Independent reviewer signature','.sig']];
  const ready=fields.every(([key])=>files[key]&&files[key]!.size>0&&files[key]!.size<=(key==='original_json'?64000:8192));
  async function download(){
    setError('');
    const query=new URLSearchParams();
    if(nativeId)query.set('native_policy_artifact_id',nativeId);
    if(preparer&&reviewer){query.set('preparer_id',preparer);query.set('reviewer_id',reviewer);}
    try{
      const template=await api<Record<string,unknown>>(path+'/review-template?'+query.toString());
      if(template.decision!=='PENDING'||template.preparer_id!==preparer||template.reviewer_id!==reviewer
        ||!reviewed||!Object.keys(topics).every(k=>rationale[k]?.trim()))throw Error();
      const documentToSign={...template,decision:'APPROVE',review_rationale:Object.fromEntries(Object.keys(topics).map(k=>[k,rationale[k].trim()]))};
      const url=URL.createObjectURL(new Blob([JSON.stringify(documentToSign,null,2)+'\n'],{type:'application/json'}));
      const anchor=document.createElement('a');anchor.href=url;anchor.download='scientific-review.json';
      document.body.append(anchor);anchor.click();anchor.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);
    }catch(e){setError(e instanceof ApiError?e.detailCode??'failed':'failed');}
  }
  async function submit(){
    setBusy(true);setError('');setSaved(false);
    try{
      const pairs=await Promise.all(fields.map(async ([key])=>[key,await files[key]!.text()]));
      const r=await mutate<{execution_authorized:boolean;reviewed_target_policy_id:string}>(path+'/signed-review',Object.fromEntries(pairs));
      if(!r.reviewed_target_policy_id||r.execution_authorized!==false)throw new Error();
      setSaved(true);onAccepted();
    }catch(e){setError(e instanceof ApiError?e.detailCode??'failed':'failed');}finally{setBusy(false);}
  }
  return <details className="research-limitations" onToggle={event=>setOpen(event.currentTarget.open)}><summary>{en?'Import an independently signed review':'导入独立签署的科学审核'}</summary>
    <p>{en?'Both enrolled reviewers sign the same completed document.':'准备人和独立审核人分别签署同一份已填写的审核原件。'}</p>
    {nativeFiles.length>0&&<label>{en?'Target policy for GPU evaluation':'GPU 评价使用的靶点规则'}
      <select value={nativeId} onChange={e=>setNativeId(e.target.value)}>
        <option value="">{en?'Review scientific inputs only':'仅审核科学输入'}</option>
        {nativeFiles.map((source,i)=><option key={source.artifact_id} value={source.artifact_id}>
          {en?'Target policy':'靶点规则'} {i+1} · {source.sha256.slice(0,10)}</option>)}
      </select></label>}
    <fieldset className="selection-settings"><legend>{en?'Assign review roles':'选择审核分工'}</legend>
      <label>{en?'Preparer':'准备人'}<select value={preparer} onChange={e=>{setPreparer(e.target.value);if(e.target.value===reviewer)setReviewer('');}}>
        <option value="">{en?'Select a registered preparer':'选择已登记的准备人'}</option>
        {roster?.filter(s=>s.roles.includes('preparer')).map(s=><option key={s.id}>{s.id}</option>)}
      </select></label>
      <label>{en?'Independent reviewer':'独立审核人'}<select value={reviewer} onChange={e=>setReviewer(e.target.value)}>
        <option value="">{en?'Select a registered reviewer':'选择已登记的审核人'}</option>
        {roster?.filter(s=>s.roles.includes('reviewer')&&s.id!==preparer).map(s=><option key={s.id}>{s.id}</option>)}
      </select></label>
      {rosterFailed||roster?.length===0?<p role="status">{en?'The signer directory is unavailable or empty. Ask the instance administrator to check the registered public keys.':'签署人目录不可用或尚无登记，请联系本机管理员核对受信公钥。'}</p>:null}
    </fieldset>
    <fieldset className="selection-settings"><legend>{en?'Scientific review findings':'科学审核意见'}</legend>
      {Object.entries(topics).map(([key,labels])=><label key={key}>{labels[en?1:0]}
        <textarea maxLength={3000} value={rationale[key]??''} onChange={e=>{setRationale({...rationale,[key]:e.target.value});setReviewed(false);}}/></label>)}
      <label><input type="checkbox" checked={reviewed} onChange={e=>setReviewed(e.target.checked)}/>
        {en?'Prepare an approval document for independent signature.':'将以上审核意见整理为待双方独立签署的批准原件。'}</label>
    </fieldset>
    <button type="button" className="research-button" disabled={!preparer||!reviewer||preparer===reviewer||!reviewed||!Object.keys(topics).every(k=>rationale[k]?.trim())} onClick={()=>void download()}>{en?'Download completed document for signature':'下载已填写的待签原件'}</button>
    <fieldset className="selection-settings" disabled={busy}>
      {fields.map(([key,zh,english,accept])=><label key={key}>{en?english:zh}<input type="file" accept={accept}
        onChange={e=>{const file=e.currentTarget.files?.[0];setFiles(prev=>({...prev,[key]:file}));setError('');setSaved(false);}}/></label>)}
      <button className="research-button" disabled={!ready} onClick={()=>void submit()}>{en?'Verify signed review':'核验签名与审核范围'}</button>
    </fieldset>
    {saved&&<p role="status">{en?'Scientific input review admitted.':'科学输入审核已登记。'}</p>}
    {error&&<p role="alert">{error==='INDEPENDENT_REVIEW_SIGNERS_NOT_CONFIGURED'
      ?(en?'This instance needs enrolled scientific reviewers.':'本实例尚需配置受信科学审核人。')
      :error==='INDEPENDENT_REVIEW_PAIR_INVALID'?(en?'Choose two eligible people with distinct registered keys.':'请选择两位具有相应权限且公钥不同的签署人。')
      :(en?'The signatures or scientific scope could not be verified. Check the original files and reviewer identities.':'签名或科学范围未通过核验，请检查原件及审核人身份。')}</p>}
  </details>;
}
