'use client';
import {useEffect,useState} from 'react';
import {api,mutate} from '@/lib/platform-api';
import {ConstructDecision} from './construct-decision';
import {ProspectiveBatchApproval} from './prospective-batch-approval';
import {ProspectiveReviewReceipt} from './prospective-review-receipt';

type Entry={id:string;molecule_id:string;vina:string|null};
type Scope={status:string;revision:string|null;batch_id?:string;molecule_ids:string[];mode?:'RESEARCH'|'VALIDATION';task_status?:string;planner_status?:string|null;msa_task_state?:string;msa_can_recheck?:boolean;
  receipt?:{prediction_scope?:{policy_id:string;estimated_jobs:number;reused_count:number;maximum_total_seconds:number;run_id?:string;scope_sha256?:string;
    ligand_inputs?:Array<{molecule_id:string;name:string;status:string}>};
    materials?:{status:string;next_action:string;missing_roles:string[];draft_id?:string;
    evidence?:{target?:{structures:Array<{source:string;id:string}>}}}}};

function progress(scope:Scope,en:boolean){
  if(scope.status==='AWAITING_SELECTION')return en?'Select the compounds to prepare.':'请选择本轮准备计算的分子。';
  if(scope.status==='PREPARING')return en?'Preparing source evidence and scientific inputs in the background.':'正在后台准备来源证据和科学输入。';
  if(scope.task_status==='FAILED'||scope.task_status==='BLOCKED'||scope.task_status==='NEEDS_REVIEW')
    return en?'Preparation needs attention. Open the task center to inspect the recorded cause.':'科研准备需要处理，请在任务中心查看具体原因。';
  const materials=scope.receipt?.materials;
  if(materials?.next_action==='MSA_TRANSFER_AUTHORIZATION_REQUIRED')
    return en?'The sequence alignment service needs a transfer authorization for this exact construct. An authorized operator can register it.':'序列比对服务需要针对当前构建体的传输授权。请由有权限的操作员登记。';
  if(materials?.next_action==='MSA_PREPARATION_QUEUED'||materials?.next_action==='MSA_RECONCILIATION_REQUIRED'){
    if(scope.msa_task_state==='RECONCILING')return en?'The service submission is being reconciled. The original request remains reserved.':'正在核对比对服务的原始提交回执，保留原请求。';
    if(['NEEDS_REVIEW','FAILED','BLOCKED','HOLD'].includes(scope.msa_task_state||''))return en?'Sequence alignment requires attention. See the original task in the task center.':'序列比对任务需要处理，请在任务中心查看原任务。';
    if(scope.msa_task_state==='PAUSED')return en?'The sequence alignment task is paused.':'序列比对任务已暂停。';
    return en?'Preparing the explicit sequence alignment using the authorized service.':'正在使用已获授权的服务准备显式序列比对。';
  }
  if(materials?.status==='SCIENTIFICALLY_REVIEWED')return en?'Scientific review complete. Check resource and launch authorizations.':'科学审核已完成，请查看资源与启动授权。';
  if(materials?.status==='DRAFT_PREPARED')return en?'The scientific draft is ready for the authorized reviewer.':'科学草案已准备，请有权审核人核验。';
  const labels:Record<string,[string,string]>={uniprot:['蛋白序列来源','protein sequence'],structure:['受体结构','receptor structure'],
    construct:['构建体','construct'],mapping:['残基映射','residue mapping'],msa_raw:['原始 MSA','raw MSA'],
    msa_processed:['处理后 MSA','processed MSA'],d2_protocol:['预测协议','prediction protocol']};
  const needs=materials?.missing_roles?.flatMap(key=>labels[key]?[labels[key][en?1:0]]:[]);
  if(needs?.length)return (en?'Evidence needed: ':'尚待补齐的科学证据：')+needs.join(en?', ':'、');
  return en?'Check the evidence and outstanding scientific decision.':'请查看证据材料与待处理的科学判断。';
}

export function ScientificPreflight({study,batch,en,onRevision}:{study:string;batch?:string;en:boolean;onRevision?:(r:string|null)=>void}){
  const path='/researches/'+encodeURIComponent(study);
  const [items,setItems]=useState<Entry[]>([]),[scope,setScope]=useState<Scope|null>(null);
  const [busy,setBusy]=useState(false),[error,setError]=useState(false),[count,setCount]=useState(1);
  const [mode,setMode]=useState<'RESEARCH'|'VALIDATION'>('RESEARCH');
  useEffect(()=>{
    const controller=new AbortController();
    setScope(null);setItems([]);setError(false);setMode('RESEARCH');
    async function restore(){
      try{
        const state=await api<Scope>(path+'/preflight',{signal:controller.signal});
        if(controller.signal.aborted)return;
        setScope(state);
        if(state.batch_id===batch&&state.mode)setMode(state.mode);
      }catch{if(!controller.signal.aborted)setError(true);}
    }
    if(batch)api<{items:Entry[]}>(path+'/screening-versions/'+batch+'/identities',{signal:controller.signal})
      .then(r=>{if(!controller.signal.aborted)setItems(r.items);}).catch(()=>{if(!controller.signal.aborted)setError(true);});
    void restore();
    return ()=>controller.abort();
  },[path,batch]);
  useEffect(()=>{
    const controller=new AbortController();
    const poll=()=>{if(document.visibilityState==='hidden')return;
      void api<Scope>(path+'/preflight',{signal:controller.signal})
      .then(s=>{if(!controller.signal.aborted){setScope(s);setError(false);}}).catch(()=>{if(!controller.signal.aborted)setError(true);});};
    const timer=setInterval(poll,scope?.status==='PREPARING'?5000:15000);
    document.addEventListener('visibilitychange',poll);
    return ()=>{controller.abort();clearInterval(timer);document.removeEventListener('visibilitychange',poll);};
  },[path,scope?.status]);
  const selected=scope?.batch_id===batch?scope?.molecule_ids??[]:[];
  async function save(ids:string[],value:typeof mode){
    if(!scope||!batch)return;
    setBusy(true);setError(false);
    try{
      const saved=await mutate<Scope>(path+'/calculation-scope',{batch_id:batch,molecule_ids:ids,mode:value,expected_revision:scope.revision});
      setScope(saved);onRevision?.(saved.revision);
      setMode(value);window.dispatchEvent(new Event('research-workflow-updated'));
    }catch{
      setError(true);
      try{setScope(await api<Scope>(path+'/preflight'));}catch{/* Preserve last confirmed state. */}
    }finally{setBusy(false);}
  }
  if(!batch&&!scope?.revision)return null;
  const materials=scope?.receipt?.materials,target=materials?.evidence?.target;
  const checkTransfer=materials?.next_action==='MSA_TRANSFER_AUTHORIZATION_REQUIRED'||scope?.msa_can_recheck;
  const prediction=scope?.receipt?.prediction_scope;
  return <section id={batch?'scientific-preflight':undefined} aria-label={en?'Scientific preparation':'科研准备'}>
    {batch&&<fieldset disabled={!scope||busy}><legend>{en?'Calculation scope':'本轮计算范围'}</legend>
      <label>{en?'Prediction mode':'预测模式'}<select value={mode} onChange={e=>{
        const value=e.target.value as typeof mode;if(selected.length)void save(selected,value);else setMode(value);
      }}><option value="RESEARCH">{en?'Research · 3 seeds':'科研 · 3 个 Seed'}</option>
        <option value="VALIDATION">{en?'Validation · Seed 17':'验证 · Seed 17'}</option></select></label>
      {items.map(item=><label key={item.id}><input type="checkbox" checked={selected.includes(item.id)} onChange={e=>
        void save(e.target.checked?[...selected,item.id]:selected.filter(id=>id!==item.id),mode)}/>{item.molecule_id} · Vina {item.vina??'—'}</label>)}
      {items.length>1&&<div><label>{en?'First N by ascending Vina score':'按 Vina 分值升序取前 N 个'}<input type="number" min={1} max={Math.min(100,items.length)} value={count} onChange={e=>setCount(Number(e.target.value))}/></label>
        <button type="button" disabled={!Number.isInteger(count)||count<1||count>Math.min(100,items.length)} onClick={()=>void save(items.slice(0,count).map(v=>v.id),mode)}>{en?'Select first N':'选取前 N 个'}</button>
        <button type="button" disabled={items.length>100} onClick={()=>void save(items.map(v=>v.id),mode)}>{en?'Select all eligible':'选择全部合格分子'}</button></div>}
      <p>{selected.length} {en?'selected · preparation starts automatically':'个已选 · 自动开始科研准备'}</p>
    </fieldset>}
    {scope&&<p role="status">{progress(scope,en)}</p>}
    {materials?.status==='DRAFT_PREPARED'&&materials.draft_id&&
      <ProspectiveReviewReceipt key={materials.draft_id} path={path+'/prospective-protocols/reviews/'+encodeURIComponent(materials.draft_id)}
        en={en} nativeFiles={[]} onAccepted={async()=>{try{setScope(await api<Scope>(path+'/preflight'));}catch{setError(true);}}}/>}
    {scope?.revision&&checkTransfer&&
      <button type="button" disabled={busy} onClick={async()=>{
        setBusy(true);setError(false);
        try{setScope(await mutate<Scope>(path+'/preflight/recheck-msa-transfer',{revision:scope.revision}));}
        catch{setError(true);}finally{setBusy(false);}
      }}>{en?'Check registered transfer authorization':'核验已登记的传输授权'}</button>}
    {scope?.revision&&['NO_MODEL_AUTHORIZATION','NO_MATCHING_MODEL_AUTHORIZATION'].includes(scope.planner_status||'')&&
      <p>{en?'Deterministic preparation is available. Model-assisted assessment requires an authorization for this scope.':'系统可自动完成确定性准备。模型辅助研判需要与本轮选区匹配的授权。'}</p>}
    {prediction&&(!batch||scope?.batch_id===batch)&&<section aria-label={en?'Prediction scope':'预测范围'}>
      {prediction.ligand_inputs?.filter(item=>item.status!=='QUALIFIED').map(item=><p key={item.molecule_id}>{item.name} · {
        item.status==='CHOOSE_SOURCE'?(en?'Choose the qualified 3D source in batch authorization.':'请在整批授权中选择本轮使用的合格三维结构。'):
        item.status==='REVIEW_HISTORICAL_SOURCE'?(en?'Confirm the registered historical conformer and its provenance.':'请核实历史构象与来源，再登记本研究的三维配体。'):
        (en?'Review the ligand identity, 3D coordinates and their source before calculation.':'请先核对配体身份、三维坐标和来源。')}</p>)}
      <p>{prediction.estimated_jobs} {en?'new GPU jobs':'项新增 GPU 任务'} · {prediction.reused_count} {en?'reused':'项复用'} · {prediction.maximum_total_seconds} s</p>
      {prediction.run_id&&prediction.scope_sha256&&
        <ProspectiveBatchApproval key={prediction.run_id} study={study} policy={prediction.policy_id} run={prediction.run_id}
          base={path+'/prospective-protocols/'+encodeURIComponent(prediction.policy_id)+'/executions/'+encodeURIComponent(prediction.run_id)}
          scopeHash={prediction.scope_sha256} en={en} onApproved={()=>window.dispatchEvent(new Event('research-workflow-updated'))}/>}
    </section>}
    {scope?.revision&&materials?.status==='ACTION_REQUIRED'&&
      ['REVIEW_STRUCTURE_AND_CONSTRUCT','REVIEW_BINDING_REGION_AND_RECEPTOR_STATE','REVIEW_CONSTRUCT_MAPPING'].includes(materials.next_action)&&target&&Boolean(target.structures?.length)&&
      <ConstructDecision researchId={study} revision={scope.revision} target={target} en={en}
        onSaved={async()=>{try{setScope(await api<Scope>(path+'/preflight'));}catch{setError(true);}}}/>}
    {batch&&scope?.revision&&<a className="research-link" href={'/tasks/?research='+encodeURIComponent(study)}>{en?'Research and Task Center':'研究与任务中心'}</a>}
    {error&&<p role="alert">{checkTransfer?
      (en?'A current signed grant for this construct could not be verified. Contact the instance operator.':'尚未核验到当前构建体的有效传输签署，请联系实例操作员。'):
      (en?'The latest selection could not be confirmed. Review the saved scope before continuing.':'未能确认最新选区，请核对已保存的研究范围。')}</p>}
  </section>;
}
