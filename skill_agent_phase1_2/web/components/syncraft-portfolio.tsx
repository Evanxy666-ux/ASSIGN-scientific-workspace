'use client';
import {useEffect,useState} from 'react';
import {api,mutate} from '@/lib/platform-api';
import type {Decision,Parent} from '@/lib/candidate-prioritization';
import {useWorkspaceLanguage} from './workspace-language';
import {ResearchWorkspace} from './research-workspace';

const root=(study:string)=>'/researches/'+encodeURIComponent(study);
type Capability={objective:string;role:string;endpoint:string;unit:string;property_evaluation_ready:boolean;molecular_editing_ready:boolean;optimization_validated:boolean};
type FrozenParent={molecule_id:string;batch_id?:string|null;batch_status?:string;display_name?:string;max_generated:number;max_accepted:number;max_evaluated:number;objective_plan?:{capabilities:Capability[]};registered_origins?:number;bound_evaluations?:number;hold_reason?:string;evaluation_previews?:{derivative_record_id:string;target_policy_id:string;evaluation_run_id?:string;worker_run_status?:string;status:string}[]};
type Envelope={id:string;sha256:string;status:string;contract:{parents:FrozenParent[];limits:{max_candidates:number;gpu_jobs:number;gpu_seconds?:number;per_job_seconds?:number;provider_calls:number;provider_usd:string|number}};parents?:FrozenParent[];lineages?:Record<string,unknown>[];evaluations?:Record<string,unknown>[];resource_holds?:unknown[]};
type DraftParent={parent:Parent;catalog:string;maps:number[];mode:string;generated:number;accepted:number;endpoint:string;role:string;threshold:number;batch:string;targets:string[];evaluated:number};
type ParentResources={selection_decision_id:string;parents:Record<string,{batch_id:string;catalog_artifact_id:string;modes:string[]}[]>;target_policies:{id:string;accession:string;seeds:number[]}[];execution_authorized:false};
const additionalObjectives:Record<string,[string,string,string]>={
  LOWER_CLOGP:['降低 cLogP','Lower cLogP','logP'],IMPROVE_SOLUBILITY:['改善水溶性预测','Improve predicted solubility','log(mol/L)'],
  IMPROVE_CACO2_PERMEABILITY:['改善 Caco-2 通透性预测','Improve predicted Caco-2 permeability','log(10⁻⁶ cm/s)'],
  REDUCE_MICROSOMAL_CLEARANCE:['降低微粒体清除率预测','Reduce predicted microsomal clearance','µL/min/mg'],REDUCE_HERG_RISK:['降低 hERG 预测风险','Reduce predicted hERG risk',''],
};
export function SynCraftPortfolioPage(){
  const en=useWorkspaceLanguage().language==='en';
  const [params,setParams]=useState<URLSearchParams|null>(null);
  useEffect(()=>{
    const update=()=>setParams(new URLSearchParams(location.search));
    update();window.addEventListener('popstate',update);window.addEventListener('research-state',update);
    return()=>{window.removeEventListener('popstate',update);window.removeEventListener('research-state',update);};
  },[]);
  const current=params?.get('portfolioView')==='portfolio';
  function switchView(portfolio:boolean){
    const url=new URL(location.href);
    if(portfolio)url.searchParams.set('portfolioView','portfolio');else url.searchParams.delete('portfolioView');
    history.pushState(history.state,'',url);window.dispatchEvent(new Event('research-state'));
  }
  if(!params)return <p role="status">{en?'Loading study…':'正在读取研究…'}</p>;
  return <div className="candidate-page"><nav className="selection-tabs" aria-label={en?'Optimization views':'优化视图'}>
    <button aria-current={!current?'page':undefined} onClick={()=>switchView(false)}>{en?'Structures and evidence':'结构与证据'}</button>
    <button aria-current={current?'page':undefined} onClick={()=>switchView(true)}>{en?'Optimization portfolio':'优化组合'}</button></nav>
    {current?<Portfolio key={[params.get('research'),params.get('decision')].join('|')} study={params.get('research')??''} decisionId={params.get('decision')??''}/>:<ResearchWorkspace view="syncraft"/>}
  </div>;
}
function Portfolio({study,decisionId}:{study:string;decisionId:string}){
  const en=useWorkspaceLanguage().language==='en';
  const [all,setAll]=useState<Envelope[]>([]),[item,setItem]=useState<Envelope|null>(null),[decision,setDecision]=useState<Decision|null>(null);
  const [loading,setLoading]=useState(true),[error,setError]=useState(false),[revision,reload]=useState(0),[choosing,setChoosing]=useState(false);
  const candidates='/candidates/?'+new URLSearchParams({research:study,candidateView:'selection'}).toString();
  useEffect(()=>{
    if(!study){setLoading(false);return;}
    const ctrl=new AbortController();setError(false);setLoading(true);
    const requests=[api<{portfolios:Envelope[]}>(root(study)+'/optimization-portfolios',{signal:ctrl.signal}),
      decisionId?api<Decision>(root(study)+'/selection-decisions/'+encodeURIComponent(decisionId),{signal:ctrl.signal}):Promise.resolve(null)] as const;
    Promise.all(requests).then(([list,selection])=>{if(!ctrl.signal.aborted){
      const pin=new URLSearchParams(location.search).get('portfolio');
      setAll(list.portfolios);setDecision(selection);setItem(pin?list.portfolios.find(p=>p.id===pin)??null:null);
      if(pin&&!list.portfolios.some(p=>p.id===pin))setError(true);
      setLoading(false);
    }})
      .catch(()=>{if(!ctrl.signal.aborted){setError(true);setLoading(false);}});
    return()=>ctrl.abort();
  },[study,decisionId,revision]);
  function show(row:Envelope|null){
    const url=new URL(location.href);
    if(row)url.searchParams.set('portfolio',row.id);else url.searchParams.delete('portfolio');
    history.replaceState(history.state,'',url);setItem(row);
  }
  async function select(id:string){
    setChoosing(true);setError(false);
    try{show(id?await api<Envelope>(root(study)+'/optimization-portfolios/'+encodeURIComponent(id)):null);}catch{setError(true);}finally{setChoosing(false);}
  }
  return <section className="parent-selection"><header className="selection-header"><h1>{en?'Optimization portfolio':'优化组合'}</h1></header>
    {!study?<a href={candidates}>{en?'Choose a study and parents':'选择研究与母体'}</a>:loading?<p role="status">{en?'Loading registered portfolios…':'正在读取已登记的组合…'}</p>:<>
      {error&&<p role="alert">{en?'Portfolio records could not be loaded.':'暂时无法读取优化组合。'} <button onClick={()=>reload(revision+1)}>{en?'Reload':'重新读取'}</button></p>}
      {all.length>0&&<label className="selection-source">{en?'Registered portfolios':'已登记组合'}<select value={item?.id??''} disabled={choosing} onChange={e=>void select(e.target.value)}>
        <option value="">{en?'Select portfolio':'选择组合'}</option>{all.map((p,i)=><option key={p.id} value={p.id}>{en?'Portfolio':'组合'} {i+1} · {p.contract.parents.length} {en?'parents':'个母体'}</option>)}</select></label>}
      {item?<PortfolioSummary item={item} study={study} onApproved={show}/>:decision?<PortfolioDraft key={decision.id} study={study} decision={decision} onSaved={p=>{show(p);setAll(old=>[p,...old.filter(q=>q.id!==p.id)]);}}/>:!error&&<div className="selection-empty">
        <p>{en?'Choose and record parents to prepare an optimization portfolio.':'先登记母体选择，再准备本次优化组合。'}</p><a href={candidates}>{en?'Select parents':'选择母体'} →</a></div>}
    </>}
  </section>;
}
function PortfolioDraft({study,decision,onSaved}:{study:string;decision:Decision;onSaved:(item:Envelope)=>void}){
  const en=useWorkspaceLanguage().language==='en';
  const [parents,setParents]=useState<DraftParent[]>(()=>decision.payload.selected_ids.map(id=>{
    const parent=decision.payload.selected_parents?.find(r=>r.molecule_id===id);
    if(!parent)return null;
    const catalog=parent.catalog_bindings?.find(c=>c.editable_maps?.length);
    return {parent,catalog:catalog?.artifact_id??'',maps:catalog?.editable_maps??[],mode:'RULE_ENUMERATED_MODEL_SELECTED',generated:1,accepted:1,endpoint:'',role:'EVALUATE_ONLY',threshold:0,batch:'',targets:[] as string[],evaluated:0};
  }).filter((p):p is DraftParent=>!!p));
  const [index,setIndex]=useState(0),[busy,setBusy]=useState(false),[error,setError]=useState(false);
  const [resources,setResources]=useState<ParentResources|null>(null),[resourceError,setResourceError]=useState(false);
  const [globalGoal,setGlobalGoal]=useState('LOWER_MW');
  const [extended,setExtended]=useState(false),[seedCount,setSeedCount]=useState(1);
  const [jobLimit,setJobLimit]=useState(0),[perJob,setPerJob]=useState(0),[totalSeconds,setTotalSeconds]=useState(0);
  const [calls,setCalls]=useState(0),[dollars,setDollars]=useState('0');
  useEffect(()=>{
    if(!extended)return;
    const controller=new AbortController();setResourceError(false);
    api<ParentResources>(root(study)+'/optimization-portfolios/parent-resources?selection_decision_id='+encodeURIComponent(decision.id),{signal:controller.signal})
      .then(r=>{if(!controller.signal.aborted){if(r.selection_decision_id!==decision.id||r.execution_authorized!==false)throw Error();setResources(r);}})
      .catch(()=>{if(!controller.signal.aborted)setResourceError(true);});
    return()=>controller.abort();
  },[study,decision.id,extended]);
  const active=parents[index],total=parents.reduce((sum,p)=>sum+p.generated,0);
  const expandedJobCount=parents.reduce((n,p)=>n+p.evaluated*p.targets.length*seedCount,0);
  const seeds=seedCount===1?[17]:[17,29,43];
  const authorizedPolicies=resources?.target_policies.filter(t=>seeds.every(x=>t.seeds.includes(x)))??[];
  const selectedResourcesValid=!!resources&&parents.every(p=>{
    const batches=resources.parents[p.parent.molecule_id]??[];
    return (!p.batch||batches.some(b=>b.batch_id===p.batch&&b.catalog_artifact_id===p.catalog&&b.modes.includes(p.mode)))&&(p.mode==='RULE_ENUMERATED_MODEL_SELECTED'||Boolean(p.batch))
      &&Number.isInteger(p.evaluated)&&p.evaluated>=0&&p.evaluated<=p.accepted
      &&Boolean(p.targets.length)===Boolean(p.evaluated)&&p.targets.every(id=>authorizedPolicies.some(t=>t.id===id));
  });
  const budgetValid=[jobLimit,perJob,totalSeconds,calls].every(n=>Number.isSafeInteger(n)&&n>=0)
    && Number.isFinite(Number(dollars))&&Number(dollars)>=0&&Boolean(calls)===Boolean(Number(dollars))
    && Boolean(jobLimit)===Boolean(totalSeconds&&perJob)&&totalSeconds>=perJob&&(!expandedJobCount||jobLimit>0);
  const valid=Boolean(globalGoal||parents.every(p=>p.endpoint))&&(!extended||(selectedResourcesValid&&budgetValid))&&parents.length>0&&parents.length===decision.payload.selected_ids.length&&parents.every(p=>p.catalog&&p.maps.length>0&&
    Number.isInteger(p.generated)&&p.generated>=1&&p.generated<=1000&&Number.isInteger(p.accepted)&&p.accepted>=0&&p.accepted<=p.generated&&Number.isFinite(p.threshold)&&p.threshold>=0);
  function update(fields:Partial<DraftParent>){setParents(old=>old.map((p,i)=>i===index?{...p,...fields}:p));}
  async function freeze(){
    if(!valid)return;
    setBusy(true);setError(false);
    try{
      const envelope=await mutate<Envelope>(root(study)+'/optimization-portfolios',{
        selection_decision_id:decision.id,global_objectives:globalGoal?[globalGoal]:[],seeds:extended?seeds:[17],
        parents:parents.map(p=>({molecule_id:p.parent.molecule_id,catalog_artifact_id:p.catalog,allowed_edit_maps:p.maps,...(extended&&p.batch?{batch_id:p.batch}:{}),
          modes:[extended?p.mode:'RULE_ENUMERATED_MODEL_SELECTED'],objectives:p.endpoint?[{objective:p.endpoint,role:p.role,minimum_improvement:p.threshold}]:[],max_generated:p.generated,max_accepted:p.accepted,max_evaluated:extended?p.evaluated:0,target_policy_ids:extended?p.targets:[]})),
        limits:{max_candidates:total,gpu_jobs:extended?jobLimit:0,gpu_seconds:extended?totalSeconds:0,per_job_seconds:extended?perJob:0,gpu_concurrency:1,provider_calls:extended?calls:0,provider_usd:extended?dollars:'0'},
      });
      onSaved(envelope);
    }catch{setError(true);}finally{setBusy(false);}
  }
  return <section><h2>{extended?(en?'Evaluation scope':'再评价范围'):(en?'Property-only scope':'性质优化范围')}</h2>
    <label className="selection-choice"><input type="checkbox" checked={extended} onChange={e=>setExtended(e.target.checked)}/>{en?'Configure registered evaluation resources':'配置已登记的评价资源'}</label>
    <label className="selection-source">{en?'Shared optimization objective':'公共优化目标'}<select value={globalGoal} onChange={e=>setGlobalGoal(e.target.value)}>
      <option value="LOWER_MW">{en?'Lower molecular weight':'降低分子量'}</option><option value="LOWER_CLOGP">{en?'Lower cLogP':'降低 cLogP'}</option>
      <option value="">{en?'Use individual parent objectives':'分别使用母体目标'}</option></select></label>
    {extended?<p>{en?'Review the exact evaluation and provider limits before registering this proposal. Execution requires the original resource grants.':'登记前请核对评价范围及模型调用上限。执行仍需相应的原始资源授权。'}</p>:<p>{en?'This property-only scope reserves zero GPU jobs and zero model calls.':'此性质范围内的 GPU 任务与模型调用均为零。'}</p>}
    {active&&<div className="portfolio-controls"><fieldset disabled={busy} className="selection-settings"><legend>{en?'Parent-specific editing scope':'每个母体的编辑范围'}</legend>
      <label>{en?'Parent':'母体'}<select value={index} onChange={e=>setIndex(Number(e.target.value))}>{parents.map((p,i)=><option key={p.parent.molecule_id} value={i}>{p.parent.display_name}</option>)}</select></label>
      <label>{en?'Rule catalog':'规则目录'}<select value={active.catalog} onChange={e=>{
        const next=active.parent.catalog_bindings?.find(c=>c.artifact_id===e.target.value);update({catalog:e.target.value,maps:next?.editable_maps??[],batch:'',mode:'RULE_ENUMERATED_MODEL_SELECTED'});
      }}><option value="">{en?'Select qualified catalog':'选择合格目录'}</option>{active.parent.catalog_bindings?.filter(c=>c.editable_maps?.length).map((c,i)=><option key={c.artifact_id} value={c.artifact_id}>{en?'Catalog':'目录'} {i+1} · {c.editable_maps.length} {en?'mapped atoms':'个映射原子'}</option>)}</select></label>
      <label>{en?'Additional parent objective':'母体附加目标'}<select value={active.endpoint} onChange={e=>update({endpoint:e.target.value,threshold:0})}>
        <option value="">{en?'Shared goal only':'仅使用公共目标'}</option>{Object.entries(additionalObjectives).map(([id,n])=><option key={id} value={id}>{n[en?1:0]}</option>)}</select></label>
      {active.endpoint&&<><label>{en?'Objective role':'目标用途'}<select value={active.role} onChange={e=>update({role:e.target.value})}>
        <option value="EVALUATE_ONLY">{en?'Evaluate if qualified':'有资格时评价'}</option><option value="EDIT_GOAL">{en?'Editing goal':'改构目标'}</option>
        <option value="HARD_CONSTRAINT">{en?'Required constraint':'必要约束'}</option></select></label>
        <label>{en?'Minimum improvement':'最小改善量'} {additionalObjectives[active.endpoint][2]}<input type="number" min={0} step="any" value={active.threshold} onChange={e=>update({threshold:e.target.valueAsNumber})}/></label></>}
      <label>{en?'Maximum generated':'最多生成数'}<input type="number" min={1} max={1000} value={active.generated} onChange={e=>update({generated:Number(e.target.value)})}/></label>
      <label>{en?'Maximum accepted':'最多接受数'}<input type="number" min={0} max={active.generated} value={active.accepted} onChange={e=>update({accepted:Number(e.target.value)})}/></label>
    </fieldset><fieldset disabled={busy} className="selection-settings"><legend>{en?'Permitted atom maps':'允许编辑的原子映射'}</legend>
      {active.parent.catalog_bindings?.find(c=>c.artifact_id===active.catalog)?.editable_maps.map(n=><label key={n}>
        <input type="checkbox" checked={active.maps.includes(n)} onChange={e=>update({maps:e.target.checked?[...active.maps,n]:active.maps.filter(m=>m!==n)})}/>{n}</label>)}
    </fieldset></div>}
    {extended&&<fieldset className="selection-settings" disabled={busy}><legend>{en?'Evaluation and resource limits':'评价与资源上限'}</legend>
      {resourceError?<p role="alert">{en?'Registered resources could not be verified.':'当前无法核验已登记的资源。'}</p>:!resources?<p role="status">{en?'Loading registered resources…':'正在读取已登记资源…'}</p>:active&&<>
        <label>{en?'Generation mode for this parent':'当前母体生成模式'}<select value={active.mode} onChange={e=>update({mode:e.target.value,batch:''})}>
          <option value="RULE_ENUMERATED_MODEL_SELECTED">{en?'B · Rule enumeration and model selection':'B · 规则生成与模型选择'}</option>
          <option value="LLM_PROPOSED_BOUNDED_EDIT" disabled={!resources.parents[active.parent.molecule_id]?.some(b=>b.catalog_artifact_id===active.catalog&&b.modes.includes('LLM_PROPOSED_BOUNDED_EDIT'))}>{en?'C · Independently qualified constrained edits':'C · 独立具备资格的受限编辑'}</option></select></label>
        <label>{en?'Prepared batch for this parent':'当前母体已有的准备批次'}<select value={active.batch} onChange={e=>update({batch:e.target.value})}>
          <option value="">{en?'No generation batch':'不绑定生成批次'}</option>{resources.parents[active.parent.molecule_id]?.filter(b=>b.catalog_artifact_id===active.catalog&&b.modes.includes(active.mode)).map((b,i)=><option key={b.batch_id} value={b.batch_id}>{en?'Qualified batch':'合格批次'} {i+1}</option>)}</select></label>
        <label>{en?'Seed protocol':'Seed 协议'}<select value={seedCount} onChange={e=>setSeedCount(Number(e.target.value))}><option value={1}>17</option><option value={3}>17 / 29 / 43</option></select></label>
        <fieldset><legend>{en?'Frozen target protocols for this parent':'当前母体可选的冻结靶点协议'}</legend>{authorizedPolicies.length===0&&<p>{en?'No compatible target protocol is registered.':'尚无匹配的冻结靶点协议。'}</p>}
          {authorizedPolicies.map((t,i)=><label key={t.id}><input type="checkbox" checked={active.targets.includes(t.id)} onChange={e=>update({targets:e.target.checked?[...active.targets,t.id]:active.targets.filter(k=>k!==t.id)})}/>{t.accession} · {en?'Protocol':'协议'} {i+1}</label>)}</fieldset>
        <label>{en?'Maximum derivatives to evaluate for this parent':'当前母体最多再评价的衍生物数'}<input type="number" min={0} max={active.accepted} value={active.evaluated} onChange={e=>update({evaluated:e.target.valueAsNumber})}/></label>
      </>}
      <p>{en?'Potential target–seed evaluations before strict reuse':'严格复用核验前的靶点与 Seed 评价数'} · {expandedJobCount}</p>
      {expandedJobCount>jobLimit&&<p role="status">{en?'The scope exceeds the job ceiling before reuse. Evaluations requiring an additional reservation will wait for a scope amendment.':'复用核验前的评价数超过执行上限。需要额外预留的评价将等待增量授权。'}</p>}
      <label>{en?'GPU job limit':'GPU 任务上限'}<input type="number" min={0} value={jobLimit} onChange={e=>setJobLimit(e.target.valueAsNumber)}/></label>
      <label>{en?'Seconds per job':'单任务秒数上限'}<input type="number" min={0} value={perJob} onChange={e=>setPerJob(e.target.valueAsNumber)}/></label>
      <label>{en?'Total GPU seconds':'GPU 总秒数上限'}<input type="number" min={0} value={totalSeconds} onChange={e=>setTotalSeconds(e.target.valueAsNumber)}/></label>
      <label>{en?'Model call limit':'模型调用上限'}<input type="number" min={0} value={calls} onChange={e=>setCalls(e.target.valueAsNumber)}/></label>
      <label>{en?'Model budget (USD)':'模型预算（USD）'}<input type="number" min={0} step="any" value={dollars} onChange={e=>setDollars(e.target.value)}/></label>
    </fieldset>}
    <p>{en?'Maximum candidates across parents':'组合候选总上限'} · {total}</p>
    {!valid&&<p role="status">{en?'Each selected parent needs a qualified editing region and valid limits.':'每个入选母体都需要合格编辑区域和有效数量上限。'}</p>}
    {error&&<p role="alert">{en?'The server could not validate this envelope. Check the catalog, edit region and selection.':'组合核验未通过，请核查目录、编辑区域和选择来源。'}</p>}
    <button className="selection-primary" disabled={!valid||busy} onClick={freeze}>{en?'Register portfolio scope':'登记组合范围'}</button>
  </section>;
}
function PortfolioSummary({item,study,onApproved}:{item:Envelope;study:string;onApproved:(item:Envelope)=>void}){
  const en=useWorkspaceLanguage().language==='en';
  const [busy,setBusy]=useState(false),[error,setError]=useState(false),[confirmed,setConfirmed]=useState(false);
  const resourceScope=item.contract.parents.some(p=>p.batch_id)||item.contract.limits.gpu_jobs>0||item.contract.limits.provider_calls>0||Number(item.contract.limits.provider_usd)>0;
  useEffect(()=>setConfirmed(false),[item.sha256]);
  async function approve(){
    if(!['PENDING','APPROVED'].includes(item.status)||resourceScope&&!confirmed)return;
    setBusy(true);setError(false);
    try{
      const action=item.status==='APPROVED'?'activate':'approve';
      onApproved(await mutate<Envelope>(root(study)+'/optimization-portfolios/'+encodeURIComponent(item.id)+'/'+action,{contract_sha256:item.sha256}));
      setConfirmed(false);
      window.dispatchEvent(new Event('research-workflow-updated'));
    }
    catch{setError(true);}finally{setBusy(false);}
  }
  return <section><h2>{en?'Registered scope':'已登记范围'}</h2>
    <dl className="selection-counts"><div><dt>{en?'Parents':'母体'}</dt><dd>{item.contract.parents.length}</dd></div>
      <div><dt>{en?'GPU job limit':'GPU 任务上限'}</dt><dd>{item.contract.limits.gpu_jobs}</dd></div><div><dt>{en?'Model call limit':'模型调用上限'}</dt><dd>{item.contract.limits.provider_calls}</dd></div></dl>
    {(item.parents??item.contract.parents).map((p,i)=><details className="selection-row" key={p.molecule_id}><summary>{p.display_name??((en?'Parent ':'母体 ')+(i+1))}</summary>
      <p>{en?'Maximum generated / accepted / evaluated':'最多生成 / 接受 / 评价'} · {p.max_generated} / {p.max_accepted} / {p.max_evaluated}</p>
      <p>{en?'Registered origins / bound evaluations':'已登记来源 / 已绑定评价'} · {p.registered_origins??0} / {p.bound_evaluations??0}</p>
      {p.hold_reason&&<p>{p.hold_reason==='SEPARATE_EXACT_PROVIDER_GRANT_REQUIRED'?(en?'Waiting for the generation batch resource approval.':'等待本生成批次的模型资源批准。'):
        p.hold_reason==='BOUND_GENERATION_BATCH_REQUIRED'?(en?'Prepare a generation batch for this parent.':'请先准备本母体的生成批次。'):(en?'This parent requires scientific or resource review.':'本母体需要科研或资源复核。')}</p>}
      {p.evaluation_previews?.map(s=><p key={s.derivative_record_id+'|'+s.target_policy_id}>{s.evaluation_run_id?
        <a href={'/interactions/?'+new URLSearchParams({research:study,run:s.evaluation_run_id})}>{en?'View registered derivative evaluation':'查看已登记的衍生物评价'}</a>:
        s.status==='HOLD'?(en?'Derivative evaluation requires action.':'衍生物评价需要处理。'):(en?'Derivative evaluation is awaiting execution qualification.':'衍生物评价待执行资格。')}</p>)}
      {p.objective_plan?.capabilities.map(c=><div key={c.objective}><b>{c.objective==='LOWER_MW'?(en?'Lower MW':'降低 MW'):additionalObjectives[c.objective]?.[en?1:0]??c.endpoint}</b>
        <p>{en?'Evaluator ready / editing ready / optimization validated':'可评价 / 可改构 / 优化已验证'} · {[c.property_evaluation_ready,c.molecular_editing_ready,c.optimization_validated].map(a=>a?(en?'Yes':'是'):(en?'Unverified':'尚未验证')).join(' / ')}</p></div>)}</details>)}
    <p>{en?'Registered parent–derivative links':'已登记母体—衍生物关系'} · {item.lineages?.length??0}</p>
    {!!item.resource_holds?.length&&<p>{en?'Resource qualification is pending.':'资源执行资格待核验。'}</p>}
    {item.status==='PENDING'&&(resourceScope?<fieldset className="selection-settings"><legend>{en?'Confirm registered resource scope':'确认已登记资源范围'}</legend>
      <p>{en?'GPU seconds in total / per job':'GPU 累计秒数 / 单任务上限'} · {item.contract.limits.gpu_seconds??0} / {item.contract.limits.per_job_seconds??0} · {en?'Provider budget':'模型预算'} USD {item.contract.limits.provider_usd}</p>
      <label><input type="checkbox" checked={confirmed} onChange={e=>setConfirmed(e.target.checked)}/>{en?'I approve these registered parents, editing limits and resource ceilings.':'我确认本组合登记的母体、编辑范围及资源上限。'}</label>
      <p>{en?'Previously authorized work may proceed after all scientific and resource gates pass.':'科学及资源门禁均通过后，原授权任务可继续执行。'}</p>
      <button className="selection-primary" disabled={busy||!confirmed} onClick={approve}>{en?'Approve this frozen portfolio scope':'批准本次冻结的组合范围'}</button>
    </fieldset>:<button className="selection-primary" disabled={busy} onClick={approve}>{en?'Confirm zero-cost scientific scope':'确认零费用科学范围'}</button>)}
    {error&&<p role="alert">{en?'The frozen scope could not be confirmed.':'冻结范围确认失败。'}</p>}
    {item.status==='APPROVED'&&item.parents?.some(p=>p.batch_status==='PREPARED')&&<fieldset className="selection-settings">
      <label><input type="checkbox" checked={confirmed} onChange={e=>setConfirmed(e.target.checked)}/>{en?'Use the existing exact resource approvals for pending parents.':'按已登记的精确资源批准推进待执行母体。'}</label>
      <button disabled={busy||!confirmed} onClick={approve}>{en?'Continue approved batches':'继续已批准批次'}</button>
    </fieldset>}
    {item.status==='APPROVED'&&<a href={'/reports/?'+new URLSearchParams({research:study})}>{en?'View portfolio results and reports':'查看组合结果与报告'}</a>}
    <details><summary>{en?'Evidence and approval record':'证据和批准记录'}</summary><p>{item.status}</p><code>{item.id} · {item.sha256}</code></details>
  </section>;
}
