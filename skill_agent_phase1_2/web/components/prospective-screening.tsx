'use client';
import {useEffect,useState} from 'react';
import {api,ApiError,mutate} from '@/lib/platform-api';
import {useWorkspaceLanguage} from './workspace-language';

type Preview={status:'READY_FOR_SCIENTIFIC_REVIEW'|'HOLD';missing:{molecule_id?:string;reason:string}[];new_computations:number;receipts:{id:string;candidate_count:number;status:string}[];reference_runs:{id:string;created_at:string}[];qualification?:{status:string;candidate_count:number;decisions:{molecule_id:string;decision:string}[]}|null;selectors:{run_id:string;reference_run_id?:string;reference:unknown;candidates:unknown[]}|null};
const gaps:Record<string,[string,string]>={
 FROZEN_EXECUTABLE_COHORT_AND_JACCARD_RULES_REQUIRED:['当前协议只评价预测，未冻结定量筛选规则。','This protocol covers predictions. Quantitative screening rules were not frozen.'],
 INCOMPLETE_OR_AMBIGUOUS_REGISTERED_SEED_CHAIN:['等待此执行范围内三个合格 Seed 的结构、QC 和 PLIP。','Awaiting three qualified structures, QC and PLIP for this execution.'],
 INCOMPLETE_OR_AMBIGUOUS_REGISTERED_PROPERTY_CHAIN:['需核对登记的分子身份与性质结果。','Verify registered identity and property results.'],
 REGISTERED_REFERENCE_BINDING_ASSAY_REVIEW_REQUIRED:['参考物尚缺合格的实测结合证据。','The reference needs qualified experimental binding evidence.'],
 };
export function ProspectiveScreening({study,policy,run}:{study:string;policy:string;run:string}){
 const en=useWorkspaceLanguage().language==='en';
 const [preview,setPreview]=useState<Preview|null>(null),[receipt,setReceipt]=useState(''),[busy,setBusy]=useState(false),[error,setError]=useState(false);
 const url='/researches/'+encodeURIComponent(study)+'/prospective-protocols/'+encodeURIComponent(policy);
 const [referenceRun,setReferenceRun]=useState('');
 const source=url+'/screening-preview?'+new URLSearchParams({run_id:run,...(referenceRun?{reference_run_id:referenceRun}:{})});
 const [open,setOpen]=useState(false),[hold,setHold]=useState('');
 useEffect(()=>{
  if(!open)return;
  const c=new AbortController();setError(false);setHold('');
  api<Preview>(source,{signal:c.signal}).then(v=>{if(!c.signal.aborted)setPreview(v);})
    .catch(e=>{if(!c.signal.aborted){if(e instanceof ApiError&&e.detailCode)setHold(e.detailCode);else setError(true);}});
  return()=>c.abort();
 },[source,open]);
 async function action(publish:boolean){
  setBusy(true);setError(false);setHold('');
  try{
   if(publish){
    if(preview?.status!=='READY_FOR_SCIENTIFIC_REVIEW'||preview.selectors?.run_id!==run||(preview.selectors.reference_run_id??'')!==referenceRun||preview.new_computations!==0)return;
    const r=await mutate<{id:string;sha256:string;result:{research_id:string;candidate_count:number}}>(url+'/screening-results',preview.selectors);
    if(!r.id||!r.sha256||r.result.research_id!==study||!Number.isInteger(r.result.candidate_count))throw Error();
    setReceipt(r.id);
   }else{
    const v=await api<Preview>(source);
    if(v.new_computations!==0||!['READY_FOR_SCIENTIFIC_REVIEW','HOLD'].includes(v.status))throw Error();
    setPreview(v);
   }
  }catch(e){if(e instanceof ApiError&&e.detailCode)setHold(e.detailCode);else setError(true);}finally{setBusy(false);}
 }
 const receipts=Array.from(new Set([...(preview?.receipts??[]).map(r=>r.id),...(receipt?[receipt]:[])]));
 const reason=(code:string)=>gaps[code]?.[en?1:0]??(en?'Scientific evidence needs verification.':'需要核验科学证据。');
 return <details className="research-limitations" onToggle={e=>setOpen(e.currentTarget.open)}><summary>{en?'Publish scientific screening results':'登记科研筛选结果'}</summary>
  <p>{en?'Review registered reference, three-seed contacts, molecular properties and target-specific thresholds before publishing the eligible cohort.':'登记合格母体集合前，先核对参考物、三 Seed 接触、分子性质及冻结的靶点筛选条件。'}</p>
  {preview?.reference_runs?.some(r=>r.id!==run)&&<label>{en?'Reference evaluation scope':'参考物评价范围'}<select value={referenceRun} onChange={e=>setReferenceRun(e.target.value)}>
    <option value="">{en?'Same execution as candidates':'与候选同一执行范围'}</option>
    {preview.reference_runs.filter(r=>r.id!==run).map((r,i)=><option key={r.id} value={r.id}>{en?'Reference evaluation':'参考物评价'} {i+1} · {new Date(r.created_at).toLocaleString(en?'en':'zh-CN')}</option>)}
  </select></label>}
  {!receipts.length&&<button className="research-button" disabled={busy} onClick={()=>void action(false)}>{en?'Check registered evidence':'核查登记证据'}</button>}
  {hold&&<p role="status">{reason(hold)}</p>}
  {preview?.status==='HOLD'&&<><p role="status">{en?'Screening is awaiting qualified evidence.':'筛选仍待合格证据。'}</p><ul>{Array.from(new Set(preview.missing.map(m=>reason(m.reason)))).map(r=><li key={r}>{r}</li>)}</ul></>}
  {preview?.status==='READY_FOR_SCIENTIFIC_REVIEW'&&preview.selectors&&!receipts.length&&<><p>{en?'Registered candidate evaluations':'已登记候选评价'} · {preview.selectors.candidates.length}</p>
   {preview.qualification&&<><p>{en?'Meet frozen thresholds':'达到冻结阈值'} · {preview.qualification.candidate_count}</p>
     <ul>{preview.qualification.decisions.map(d=><li key={d.molecule_id}>{d.molecule_id} · {d.decision==='MEETS_EXISTING_RULES'?(en?'Eligible':'合格'):d.decision==='THRESHOLDS_NOT_MET'?(en?'Below screening criteria':'未达到筛选标准'):(en?'Evidence pending':'待补证据')}</li>)}</ul></>}
   <button className="research-button" disabled={busy} onClick={()=>void action(true)}>{en?'Register screening result':'登记筛选结果'}</button></>}
  {receipts.map((id,i)=><a key={id} href={'/candidates/?'+new URLSearchParams({research:study,screening:id,candidateView:'selection'})}>{en?'Review the registered eligible parent cohort':'查看已登记合格母体集合'}{receipts.length>1?' '+(i+1):''} →</a>)}
  {error&&<p role="alert">{en?'The scientific evidence bindings could not be verified.':'科研证据绑定暂未通过核验。'}</p>}
 </details>;
}
