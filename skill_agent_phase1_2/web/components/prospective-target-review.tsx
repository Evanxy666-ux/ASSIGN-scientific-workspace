'use client';
import {useEffect,useState} from 'react';
import {api,mutate} from '@/lib/platform-api';
import {useWorkspaceLanguage} from './workspace-language';
import {ProspectiveSourceUpload,prospectiveSourceFilename} from './prospective-source-upload';
import {ProspectiveReviewReceipt} from './prospective-review-receipt';

const sources={uniprot:['UniProt 身份','UniProt identity'],mapping:['构建体与残基映射','Construct and residue mapping'],msa_raw:['原始 MSA','Raw MSA'],msa_processed:['处理后的 MSA','Processed MSA'],d2_protocol:['D2 协议','D2 protocol'],structure:['结构证据','Structural evidence']} as const;
const notes={construct_rationale:['构建体边界依据','Construct boundary rationale'],reference_ligand:['参考配体','Reference ligand'],candidate_selection_rules:['候选筛选规则','Candidate selection rules'],jaccard_policy:['Jaccard 比较规则','Jaccard comparison policy'],comparison_scope:['可比较范围','Comparison scope'],stop_conditions:['停止条件','Stop conditions']} as const;
type Artifact={artifact_id:string;sha256:string;kind:string;name:string};
type Draft={draft_id:string;draft_sha256:string;status:string;reviewed_policy_id?:string};
type ReviewSet={artifacts:Artifact[];reviews:Draft[]};
type ReferenceOption={literature_result:{artifact_id:string;sha256:string};reference_activity_id:string;full_inchikey:string;molecule_ids:string[];molecule_chembl_id:string;endpoint:string;value:string|number;unit:string;document:string};

export function ProspectiveTargetReview({study,onAdmitted}:{study:string;onAdmitted:()=>void}){
 const en=useWorkspaceLanguage().language==='en',i=en?1:0;
 const [open,setOpen]=useState(false),[data,setData]=useState<ReviewSet|null>(null),[rev,refresh]=useState(0);
 const [returns,setReturns]=useState<{id:string;accession:string;query_molecule:string}[]>([]),[handoff,setHandoff]=useState('');
 const [ids,setIds]=useState<Record<string,string>>({}),[fields,setFields]=useState<Record<string,string>>({}),[region,setRegion]=useState('');
 const [typed,setTyped]=useState(false),[mols,setMols]=useState<{id:string;external_id:string}[]>([]),[candidateIds,setCandidateIds]=useState<string[]>([]);
 const [reference,setReference]=useState(''),[literature,setLiterature]=useState(''),[activity,setActivity]=useState('');
 const [options,setOptions]=useState<ReferenceOption[]|null>(null);
 const [median,setMedian]=useState(''),[jaccard,setJaccard]=useState(''),[anchors,setAnchors]=useState('');
 const [draftContent,setDraftContent]=useState<{draft_id:string;draft_sha256:string;scientific_inputs:unknown;required_review_topics:string[]}|null>(null);
 const [draft,setDraft]=useState(''),[proof,setProof]=useState(''),[error,setError]=useState(false),[working,setWorking]=useState(false);
 const path='/researches/'+encodeURIComponent(study)+'/prospective-protocols/reviews';
 useEffect(()=>{
  if(!open)return;
  const c=new AbortController();setError(false);
  api<{research_id:string;items:typeof returns}>(path.replace(/\/reviews$/,'/returned-target-options'),{signal:c.signal}).then(v=>{
    if(!c.signal.aborted&&v.research_id===study)setReturns(v.items);
  }).catch(()=>{if(!c.signal.aborted)setReturns([]);});
  api<ReviewSet>(path,{signal:c.signal}).then(v=>{if(!c.signal.aborted){setData(v);setDraft(prev=>v.reviews.some(r=>r.draft_id===prev)?prev:'');}})
   .catch(()=>{if(!c.signal.aborted)setError(true);});
  return()=>c.abort();
 },[path,open,rev]);
 useEffect(()=>{
  if(!open||!typed)return;
  const c=new AbortController();
  setOptions(null);
  api<{research_id:string;items:ReferenceOption[]}>(path.replace(/\/reviews$/,'/reference-options'),{signal:c.signal}).then(r=>{
   if(!c.signal.aborted&&r.research_id===study)setOptions(r.items);
  }).catch(()=>{if(!c.signal.aborted)setError(true);});
  api<{items:{id:string;external_id:string}[]}>('/molecules?research_id='+encodeURIComponent(study),{signal:c.signal}).then(r=>{if(!c.signal.aborted)setMols(r.items);}).catch(()=>{if(!c.signal.aborted)setError(true);});
  return()=>c.abort();
 },[study,typed,open,path,rev]);
 useEffect(()=>{
  setDraftContent(null);if(!open||!draft)return;
  const c=new AbortController();api<NonNullable<typeof draftContent>>(path+'/'+encodeURIComponent(draft),{signal:c.signal}).then(r=>{
   if(!c.signal.aborted&&r.draft_id===draft&&r.draft_sha256===data?.reviews.find(d=>d.draft_id===draft)?.draft_sha256)setDraftContent(r);
  }).catch(()=>{if(!c.signal.aborted)setError(true);});
  return()=>c.abort();
 },[data,draft,open,path]);
 const byId=(id:string)=>data?.artifacts.find(a=>a.artifact_id===id);
 const positions=region.trim().split(/[\s,，]+/).map(Number);
 const ready=data&&new Set(Object.values(ids)).size===Object.keys(sources).length&&Object.keys(sources).every(k=>byId(ids[k]))&&Object.keys(notes).every(k=>typed&&['candidate_selection_rules','jaccard_policy','reference_ligand'].includes(k)||fields[k]?.trim())
  &&(!typed||(candidateIds.length&&reference&&!candidateIds.includes(reference)&&byId(literature)&&activity.trim()&&median!==''&&Number(median)>0&&[jaccard,anchors].every(v=>v!==''&&Number(v)>=0&&Number(v)<=1)))
  &&positions.length>0&&positions.every(n=>Number.isInteger(n)&&n>0)&&new Set(positions).size===positions.length;
 async function perform(fn:()=>Promise<void>){setWorking(true);setError(false);try{await fn();}catch{setError(true);}finally{setWorking(false);}}
 const sourceKinds:Record<string,string>={uniprot:'PROTEIN_TARGET_SOURCE_RAW_RESPONSE',mapping:'TARGET_RESIDUE_MAPPING',msa_raw:'TARGET_MSA_RAW',msa_processed:'TARGET_MSA_PROCESSED_REFERENCE',d2_protocol:'SCIENTIFIC_PROTOCOL',structure:'TARGET_STRUCTURE'};
 const opts=(kind:string,role?:string)=>data?.artifacts.filter(a=>a.kind===kind||role!==undefined&&a.kind==='PROSPECTIVE_SCIENTIFIC_INPUT'&&a.name===prospectiveSourceFilename[role]).map(a=><option key={a.artifact_id} value={a.artifact_id}>{a.name||a.kind} · {a.sha256.slice(0,10)}</option>);
 return <details className="research-limitations" open={open} onToggle={e=>setOpen(e.currentTarget.open)}>
  <summary>{en?'Review scientific inputs for this target':'审核本研究靶点的科学输入'}</summary>
  {open&&<fieldset className="selection-settings" disabled={working}>
   {!data&&!error&&<p role="status">{en?'Reading registered source artifacts…':'正在读取登记的输入产物…'}</p>}
   {data&&<>
    {returns.length>0&&<label>{en?'Target and query scope':'本次审核的靶点与查询分子'}<select value={handoff} onChange={e=>{
      setHandoff(e.target.value);setIds({});setFields({});setRegion('');setTyped(false);setDraft('');setProof('');
    }}><option value="">{en?'Primary research target':'当前研究主靶'}</option>
      {returns.map(r=><option key={r.id} value={r.id}>{r.accession} · {r.query_molecule} · {en?'verified website return':'已核验网站回传'}</option>)}</select></label>}
    <ProspectiveSourceUpload key={study} study={study} en={en} onSaved={()=>refresh(v=>v+1)}/>
    <p role="status">{en?'Registered input roles for scientific review':'已登记靶点科学审核材料'} · {Object.keys(sources).filter(k=>data.artifacts.some(a=>a.kind===sourceKinds[k]||a.kind==='PROSPECTIVE_SCIENTIFIC_INPUT'&&a.name===prospectiveSourceFilename[k])).length} / {Object.keys(sources).length}</p>
    {!data.artifacts.length?<p>{en?'Register the source artifacts and independent review evidence for this study first.':'请先登记本研究的原始输入产物与独立审核证据。'}</p>:<>
     {Object.entries(sources).map(([k,n])=><label key={k}>{n[i]}<select value={ids[k]??''} onChange={e=>setIds({...ids,[k]:e.target.value})}><option value="">{en?'Select source':'选择来源'}</option>{opts(sourceKinds[k],k)}</select></label>)}
     <label>{en?'Binding-region positions (comma separated)':'结合区域残基位置（逗号分隔）'}<input value={region} onChange={e=>setRegion(e.target.value)}/></label>
     {!handoff&&<label><input type="checkbox" checked={typed} onChange={e=>setTyped(e.target.checked)}/>{en?'Freeze quantitative screening rules':'冻结定量筛选规则'}</label>}
     {typed&&<fieldset><legend>{en?'Prospective screening criteria':'前瞻性筛选条件'}</legend>
      <label>{en?'Candidates':'候选分子'}<select multiple value={candidateIds} onChange={e=>setCandidateIds(Array.from(e.target.selectedOptions,o=>o.value))}>{mols.map(m=><option key={m.id} value={m.id}>{m.external_id}</option>)}</select></label>
      <label>{en?'Reference molecule and measured binding evidence':'参考分子与实测结合证据'}<select value={reference?[reference,literature,activity].join('|'):''}
        onChange={e=>{const [m='',a='',id='']=e.target.value.split('|');setReference(m);setLiterature(a);setActivity(id);}}>
        <option value="">{en?'Select a verified assay and registered structure':'选择符合资格的实验记录及登记结构'}</option>
        {options?.flatMap(o=>o.molecule_ids.map(m=>{const v=[m,o.literature_result.artifact_id,o.reference_activity_id].join('|');return <option value={v} key={v}>
          {mols.find(row=>row.id===m)?.external_id} · {o.molecule_chembl_id} · {o.endpoint} {o.value} {o.unit} · {o.document} · {o.reference_activity_id}</option>;}))}
      </select></label>
      {options?.length===0&&<p role="status">{en?'This study has no registered matching quantitative binding assay. You can review prediction-only inputs.':'当前研究未登记符合条件的定量结合实验，可继续审核预测所需材料。'}</p>}
      {options?.some(o=>!o.molecule_ids.length)&&<details><summary>{en?'Reference structures awaiting identity registration':'待登记身份的参考物结构'}</summary><ul>
        {Array.from(new Set(options.filter(o=>!o.molecule_ids.length).map(o=>o.molecule_chembl_id+' · '+o.full_inchikey))).map(v=><li key={v}>{v}</li>)}</ul>
        <a href={'/candidates/?research='+encodeURIComponent(study)}>{en?'Register the documented reference structure':'登记有来源的参考物结构'}</a></details>}
      <label>{en?'Maximum median predicted IC50-like (nM)':'预测 IC50-like 中位数上限（nM）'}<input type="number" min={0} step="any" value={median} onChange={e=>setMedian(e.target.value)}/></label>
      <label>{en?'Minimum consensus Jaccard':'最低共识 Jaccard'}<input type="number" min={0} max={1} step="any" value={jaccard} onChange={e=>setJaccard(e.target.value)}/></label>
      <label>{en?'Minimum anchor coverage fraction':'最低锚点覆盖比例'}<input type="number" min={0} max={1} step="any" value={anchors} onChange={e=>setAnchors(e.target.value)}/></label>
     </fieldset>}
     {Object.entries(notes).filter(([k])=>!typed||!['candidate_selection_rules','jaccard_policy','reference_ligand'].includes(k)).map(([k,n])=><label key={k}>{n[i]}<textarea value={fields[k]??''} onChange={e=>setFields({...fields,[k]:e.target.value})}/></label>)}
     <button className="research-button" disabled={!ready} onClick={()=>void perform(async()=>{
      const source_bindings=Object.fromEntries(Object.keys(sources).map(k=>{const a=byId(ids[k])!;return [k,{artifact_id:a.artifact_id,sha256:a.sha256}];}));
      const a=byId(literature);
      const rule=typed&&a?{schema_version:'ProspectiveScreeningRules.v2',candidate_ids:candidateIds,reference_molecule_id:reference,
       literature_result:{artifact_id:a.artifact_id,sha256:a.sha256},reference_activity_id:activity.trim(),
       maximum_median_nm:Number(median),minimum_consensus_jaccard:Number(jaccard),minimum_anchor_fraction:Number(anchors)}:fields.candidate_selection_rules;
      const r=await mutate<Draft>(path,{source_bindings,binding_region:positions,...fields,...(handoff?{returned_target_handoff_id:handoff}:{}),...(typed?{reference_ligand:reference,jaccard_policy:'COMMON_COVERAGE_2_OF_3_DISTINCT_SEEDS'}:{}),candidate_selection_rules:rule});
      if(!r.draft_id)throw Error();setDraft(r.draft_id);refresh(v=>v+1);
     })}>{en?'Register target review draft':'登记靶点审核草案'}</button></>}
    {data.reviews.length>0&&<><label>{en?'Review draft':'审核草案'}<select value={draft} onChange={e=>{setDraft(e.target.value);setProof('');}}><option value="">{en?'Select a draft':'选择草案'}</option>{data.reviews.map((r,j)=><option key={r.draft_id} value={r.draft_id}>{j+1} · {r.draft_sha256.slice(0,10)}</option>)}</select></label>
     {draftContent&&<details><summary>{en?'Frozen inputs and required review topics':'冻结输入与审核范围'}</summary><ul>{draftContent.required_review_topics.map(t=><li key={t}>{t}</li>)}</ul><pre className="platform-json">{JSON.stringify(draftContent.scientific_inputs,null,2)}</pre></details>}
     <label>{en?'Independently reviewed source proof':'独立审核的来源证明'}<select value={proof} onChange={e=>setProof(e.target.value)}><option value="">{en?'Select registered proof':'选择登记证明'}</option>{opts('PROSPECTIVE_PROTOCOL_SOURCE_REVIEW')}</select></label>
     <p>{en?'Admission checks the original independent review, source hashes and scientific identity.':'准入须核验已有的独立审核记录、来源哈希及科学身份。'}</p>
     <button className="research-button" disabled={!draft||!draftContent||!byId(proof)} onClick={()=>void perform(async()=>{
      const a=byId(proof)!;const r=await mutate<{reviewed_target_policy_id:string;reviewed_policy_sha256:string}>(path+'/'+encodeURIComponent(draft)+'/admit',{proof_artifact_id:a.artifact_id,proof_sha256:a.sha256});
      if(!r.reviewed_target_policy_id||!r.reviewed_policy_sha256)throw Error();refresh(v=>v+1);onAdmitted();
     })}>{en?'Verify independent review for admission':'核对独立审核并申请准入'}</button></>}
   </>}
   {draft&&draftContent&&<ProspectiveReviewReceipt key={draft} path={path+'/'+encodeURIComponent(draft)} en={en}
     nativeFiles={data?.artifacts.filter(a=>a.kind==='PROSPECTIVE_SCIENTIFIC_INPUT'&&a.name===prospectiveSourceFilename.native_policy)??[]}
     onAccepted={()=>{refresh(v=>v+1);onAdmitted();}}/>}
  </fieldset>}
  {error&&<p role="alert">{en?'The target sources or independent review could not be verified.':'当前无法核验靶点来源或独立审核。'} <button onClick={()=>refresh(v=>v+1)}>{en?'Reload':'重新读取'}</button></p>}
 </details>;
}
