'use client';
import {useRef,useState} from 'react';
import {api,mutate} from '@/lib/platform-api';
import type {AcceptedIdentity} from '@/lib/syncraft-autonomous';

export type CloudTaskActionBinding={root_id:string;slot_id:string;task_id:string;independent_execution_id:string;status:'PAUSED';attempt_count:0};
export type CloudPreparationResult={schema_version:'assign.cloud_preparation.v1';run_id:string;task_id:string;status:string;run_status:string;duplicate:boolean;request_sha256:string;root_id:string;slot_id:string;target_task_id:string;new_gpu_submissions:0;original_graph_changed:false};
const uuid=/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const states:Record<string,string>={QUEUED:'等待 Worker 准备',RUNNING:'正在准备已登记的输入',COMPLETED:'准备完成，D2 仍须通过服务端运行门禁',HOLD:'准备受阻，保留 HOLD 待复核',NEEDS_REVIEW:'需要复核',PAUSED:'已暂停',CANCELLED:'已取消',FAILED:'准备失败',BLOCKED:'依赖尚未就绪'};
const runStates:Record<string,string>={...states,PAUSED_REQUESTED:'暂停请求已登记',CANCELLED_REQUESTED:'取消请求已登记'};
const object=(value:unknown):Record<string,unknown>=>value!==null&&typeof value==='object'&&!Array.isArray(value)?value as Record<string,unknown>:{};
const isUuid=(value:unknown):value is string=>typeof value==='string'&&uuid.test(value);
const isState=(value:unknown):value is string=>typeof value==='string'&&Object.hasOwn(states,value);
const isRunState=(value:unknown):value is string=>typeof value==='string'&&Object.hasOwn(runStates,value);

export type SavedPreparation={task_id:string;status:string;reason:string|null};
export type PreparationIndex=Record<string,SavedPreparation>;

// Look up preparation Runs once per research. Their IDs differ from the D2 Run and Task.
export async function readPreparationIndex(research:string,items:AcceptedIdentity[],signal?:AbortSignal):Promise<PreparationIndex> {
 const targets=new Map(items.flatMap(item=>item.evaluation.branches.filter(b=>b.current_for_target)
  .flatMap(b=>b.tasks.filter(t=>t.kind==='d2').map(t=>[t.task_id,{run:b.run_id,task:t}] as const))));
 if(!targets.size)return {};
 const index=await api<{items:unknown[]}>(`/runs?research_id=${encodeURIComponent(research)}`,{signal});
 if(!Array.isArray(index.items))throw new Error('准备任务索引读取失败');
 const result:PreparationIndex={};
 const seen=new Set<string>();
 await Promise.all(index.items.map(async value=>{
  const summary=object(value),pin=object(summary.parameters),id=pin.target_task_id;
  if(pin.purpose!=='CLOUD_PREPARATION'||typeof id!=='string'||!targets.has(id))return;
  const target=targets.get(id)!;
  if(seen.has(id)||summary.research_id!==research||!isUuid(summary.id)||pin.target_run_id!==target.run||pin.root_id!==target.task.root_id)
   throw new Error('准备记录与当前研究或目标任务的对应关系不唯一');
  seen.add(id);
  const run=object(await api<unknown>(`/runs/${summary.id}`,{signal}));
  const binding=object(run.parameters),rows=Array.isArray(run.tasks)?run.tasks.map(object).filter(t=>t.kind==='cloud_prepare'):[];
  const task=rows[0]??{},p=object(task.parameters);
  if(run.id!==summary.id||run.research_id!==research||binding.purpose!=='CLOUD_PREPARATION'||binding.target_run_id!==target.run||
   binding.root_id!==target.task.root_id||binding.target_task_id!==id||rows.length!==1||!isUuid(task.id)||task.run_id!==run.id||
   !isState(task.status)||p.root_id!==target.task.root_id||p.target_task_id!==id||p.slot_id!==target.task.slot_id||
   p.independent_execution_id!==target.task.independent_execution_id||!Array.isArray(p.groups)||p.groups.length!==1||p.groups[0]!=='G-C')
   throw new Error('准备任务的研究、Run 或 Seed 绑定不一致');
  const outcome=object(task.result);
  const reason=[outcome.cause_code,outcome.error_code,task.error_code].find(x=>typeof x==='string'&&x.length>0);
  result[id]={task_id:task.id,status:task.status,reason:typeof reason==='string'?reason:null};
 }));
 return result;
}

export function SavedPreparationStatus({item,d2}:{item:SavedPreparation;d2:string}) {
 const cause=item.reason==='PREPARATION_INDEPENDENT_RESOURCE_REVIEW_REQUIRED'
  ? '缺少该分子和靶点的 Seed17 实测 GPU 资源独立复核记录。':item.reason;
 return <div role="status"><p>准备任务：{item.status} · {states[item.status]}</p>
  {cause?<p className="research-warning">{cause}</p>:null}
  {item.status==='COMPLETED'?<p>D2：{({PAUSED:'尚未放行',QUEUED:'已排队，等待 Worker',RUNNING:'Worker 正在执行',WAITING_EXTERNAL:'正在核对外部任务',COMPLETED:'计算结果已回收'} as Record<string,string>)[d2]??d2}。QC 和 PLIP 状态见本行。</p>:null}
  <p>准备 Task ID：<code>{item.task_id}</code></p></div>;
}

function binding(value:unknown):CloudTaskActionBinding {
 const row=object(value),keys=['root_id','slot_id','task_id','independent_execution_id','status','attempt_count'];
 if(Object.keys(row).length!==keys.length||!keys.every(key=>Object.hasOwn(row,key))||
  !isUuid(row.root_id)||!isUuid(row.task_id)||!isUuid(row.independent_execution_id)||
  typeof row.slot_id!=='string'||row.slot_id.length>200||!/^G-C:[A-Za-z0-9_-]+:[0-9]+$/.test(row.slot_id)||
  row.status!=='PAUSED'||row.attempt_count!==0)throw new Error('未执行 D2 的精确任务绑定不可用');
 return row as CloudTaskActionBinding;
}

function receipt(value:unknown,action:CloudTaskActionBinding):CloudPreparationResult {
 const row=object(value);
 if(row.schema_version!=='assign.cloud_preparation.v1'||row.root_id!==action.root_id||row.slot_id!==action.slot_id||
  row.target_task_id!==action.task_id||!isUuid(row.run_id)||!isUuid(row.task_id)||row.task_id===action.task_id||
  !isState(row.status)||!isRunState(row.run_status)||typeof row.duplicate!=='boolean'||
  typeof row.request_sha256!=='string'||!/^[a-f0-9]{64}$/.test(row.request_sha256)||
  row.new_gpu_submissions!==0||row.original_graph_changed!==false)throw new Error('准备回执与原目标任务不一致');
 return row as CloudPreparationResult;
}

export async function requestCloudPreparation(value:unknown,idempotencyKey:string):Promise<CloudPreparationResult> {
 const action=binding(value);
 const result=await mutate<unknown>(`/research-execution/${encodeURIComponent(action.root_id)}/gpu-slots/${encodeURIComponent(action.slot_id)}/prepare`,
  {groups:['G-C'],task_id:action.task_id,independent_execution_id:action.independent_execution_id},idempotencyKey);
 return receipt(result,action);
}

export async function refreshCloudPreparation(value:unknown,prepared:CloudPreparationResult):Promise<CloudPreparationResult> {
 const action=binding(value),saved=receipt(prepared,action);
 const run=object(await api<unknown>(`/runs/${encodeURIComponent(saved.run_id)}`));
 const runBinding=object(run.parameters),tasks=Array.isArray(run.tasks)?run.tasks.map(object):[];
 const matches=tasks.filter(task=>task.id===saved.task_id),task=matches[0]??{},request=object(task.parameters);
 if(run.id!==saved.run_id||!isRunState(run.status)||runBinding.root_id!==action.root_id||runBinding.target_task_id!==action.task_id||
  matches.length!==1||task.kind!=='cloud_prepare'||task.run_id!==saved.run_id||!isState(task.status)||
  request.root_id!==action.root_id||request.slot_id!==action.slot_id||request.target_task_id!==action.task_id||
  request.independent_execution_id!==action.independent_execution_id||
  !Array.isArray(request.groups)||request.groups.length!==1||request.groups[0]!=='G-C')throw new Error('准备状态与原目标任务绑定不一致');
 return {...saved,status:task.status,run_status:run.status};
}

function BoundCloudTaskAction({action,onPrepared}:{action:CloudTaskActionBinding;onPrepared?:(value:CloudPreparationResult)=>void}) {
 const [prepared,setPrepared]=useState<CloudPreparationResult|null>(null),[busy,setBusy]=useState(false),[error,setError]=useState('');
 const inFlight=useRef(false),key=useRef<string|null>(null);
 async function act(refresh=false) {
  if(inFlight.current||(!refresh&&prepared))return;
  inFlight.current=true;setBusy(true);setError('');
  try {
   if(refresh&&prepared)setPrepared(await refreshCloudPreparation(action,prepared));
   else {
    key.current??=crypto.randomUUID();
    const result=await requestCloudPreparation(action,key.current);
    setPrepared(result);onPrepared?.(result);
   }
  } catch(error) {setError(error instanceof Error?error.message:'请求未确认，请核对实际任务状态');}
  finally {inFlight.current=false;setBusy(false);}
 }
 return <div className="cloud-task-action" data-testid="cloud-task-action">
  <button type="button" className="research-button" disabled={busy||prepared!==null} onClick={()=>act()}>{busy&&!prepared?'正在提交准备任务…':'准备并运行'}</button>
  <p className="research-muted">单个 Job 最多 4 小时；限原批准范围，不新增费用额度。先提交准备 Task，科学、预算与依赖条件由服务端核验。</p>
  {prepared?<div role="status"><p>准备 Task：{prepared.status} · {states[prepared.status]}{prepared.duplicate?'（复用已有准备任务）':''}</p>{prepared.run_status!==prepared.status?<p>Run：{prepared.run_status} · {runStates[prepared.run_status]}</p>:null}<p><code>{prepared.task_id}</code></p><button type="button" className="research-button" disabled={busy} onClick={()=>act(true)}>刷新准备状态</button></div>:null}
  {error?<p role="alert" className="research-error">{error}。未确认 D2 已运行；请核对原任务状态。</p>:null}
 </div>;
}

export function CloudTaskAction({action,onPrepared}:{action:CloudTaskActionBinding|null|undefined;onPrepared?:(value:CloudPreparationResult)=>void}) {
 let checked:CloudTaskActionBinding;
 try {checked=binding(action);} catch {return <p className="research-muted">准备入口不可用：缺少已登记的未执行 D2 绑定。</p>;}
 return <BoundCloudTaskAction key={[checked.root_id,checked.slot_id,checked.task_id,checked.independent_execution_id].join('|')} action={checked} onPrepared={onPrepared}/>;
}
