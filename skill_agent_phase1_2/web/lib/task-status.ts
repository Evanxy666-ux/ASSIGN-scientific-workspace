export type TaskRun = {id:string;run_id:string;research_id:string;research_name?:string;recipe:string;status:string;desired_state:string;current_node?:string;created_at:string;updated_at:string;task_count:number;completed_tasks:number;hold_count:number;external_pending_count:number;allowed_actions:string[]};
export type TaskNode = {last_incident?:{stage:string;playbook_id:string|null}|null;id:string;node_key:string;kind:string;status:string;attempt_count:number;error_code?:string;seed?:number;molecule_id?:string;target_accession?:string;next_check_at?:string;external_state?:string;dependencies?:string[];attempts?:{ordinal:number;status:string;started_at?:string;ended_at?:string;reconciliation_count?:number}[];reserved_seconds?:number;settled_seconds?:number};
export type TaskPage = {research_id?:string;items:TaskRun[];total:number;limit:number;offset:number};
export type Activity = {id:number|string;run_id?:string;kind:string;created_at:string;state?:string;node_key?:string};
export type Workflow = {research_id:string;stages:{stage:number;key:string;state:string;current:boolean;action_path:string;completed?:number;total?:number|null}[];next_stage:string|null};

const names:Record<string,[string,string]> = {
 LEASE_EXPIRED_NEEDS_REVIEW:['租约已过期，待核对','Lease expired, review required'],STAGE_RECORDED:['历史阶段','Historical stage'],
 FAILED_OR_PAUSED:['失败或暂停','Failed or paused'],NO_PREDICTIONS:['尚无合格预测','No QC-qualified predictions'],
 study_created:['研究登记','Study registration'],molecular_input:['分子与初筛输入','Molecules and screening input'],
 identity_qc:['分子身份核验','Molecular identity QC'],target_preflight:['靶点与计算预检','Target and input checks'],
 literature:['文献与参考物','Literature and references'],on_target:['主靶预测','On-target predictions'],
 contact_analysis:['残基接触分析','Contact analysis'],candidate_screening:['筛选候选物','Candidate screening'],
 target_fishing:['靶点搜索交接','Target Fishing handoff'],off_target:['脱靶证据','Off-target evidence'],
 prioritization:['母体优选','Parent prioritization'],optimization:['结构改构','Molecular optimization'],
 derivative_evaluation:['衍生物评价','Derivative evaluation'],reports:['报告与证据','Reports and evidence'],
 ARCHIVED:['已归档','Archived'],NEEDS_ACTION:['需要操作','Needs action'],WAITING_APPROVAL:['等待批准','Awaiting approval'],PARTIAL:['部分完成','Partially complete'],RECONCILING:['正在对账','Reconciling'],NEEDS_REVIEW:['需要复核','Review required'],
 WAITING:['等待','Waiting'],WAITING_EXTERNAL:['等待云端状态','Waiting for cloud status'],EXTERNAL_JOB_UNKNOWN:['核对云端状态','Reconciling cloud status'],
 QUEUED:['已排队','Queued'],PENDING:['等待','Pending'],RUNNING:['运行中','Running'],IN_PROGRESS:['进行中','In progress'],
 COMPLETED:['已完成','Completed'],COMPLETE:['已完成','Complete'],AVAILABLE:['可继续','Available'],READY:['已就绪','Ready'],
 BLOCKED:['前置条件待满足','Waiting for prerequisites'],HOLD:['需要处理','Needs attention'],
 NOT_STARTED:['尚未开始','Not started'],FAILED:['失败','Failed'],PAUSED:['已暂停','Paused'],CANCELLED:['已取消','Cancelled'],
 CANCELED:['已取消','Canceled'],CANCEL_REQUESTED:['已请求取消','Cancellation requested'],PAUSE_REQUESTED:['已请求暂停','Pause requested'],
 REPLAY_A:['历史证据回放','Historical evidence replay'],LOCAL_PROFILE:['本地身份与性质分析','Local identity and property analysis'],
 LITERATURE_SEARCH:['公开文献检索','Public literature search'],SCIENCE_EVALUATION_V1:['科研评价','Scientific evaluation'],
 SCIENTIFIC_PREFLIGHT:['科研输入与证据准备','Scientific input and evidence preparation'],
 RESEARCH_CREATED:['研究已创建','Study created'],RESEARCH_CONTINUED:['继续已有研究','Existing study resumed'],
 RESEARCH_METADATA_UPDATED:['研究资料已更新','Study details updated'],RESEARCH_ARCHIVED:['研究已归档','Study archived'],
 RESEARCH_RESTORED:['研究已取消归档','Study restored'],RUN_CREATED:['运行已登记','Run registered'],
 RUN_COMPLETED:['运行已完成','Run completed'],TASK_STARTED:['任务开始执行','Task started'],TASK_COMPLETED:['任务已完成','Task completed'],
 pause:['暂停','Pause'],resume:['继续运行','Resume'],cancel:['取消运行','Cancel'],
 D2:['结合预测','Binding prediction'],QC:['结构质量核验','Structure QC'],PLIP:['PLIP 接触','PLIP contacts'],
};
export function taskLabel(code: string|undefined, english:boolean, fallback?:[string,string]) {
  return (names[code || ''] || names[code?.toUpperCase() || ''] || fallback || ['已登记','Registered'])[english ? 1 : 0];
}

export function nextStudyAction(record: Workflow['stages'][number], research:string) {
  if(['molecular_input','identity_qc'].includes(record.key))return '/candidates/?'+new URLSearchParams({research,candidateView:'import'})+'#screening-import';
  const url=new URL(record.action_path,'http://localhost');
  const allowed=['/','/tasks/','/literature/','/candidates/','/interactions/','/admet/','/target-fishing/','/syncraft/','/reports/','/nominations/'];
  if(url.origin!=='http://localhost'||!allowed.includes(url.pathname))return '/tasks/?'+new URLSearchParams({research});
  url.searchParams.set('research',research);
  return url.pathname+url.search+url.hash;
}

