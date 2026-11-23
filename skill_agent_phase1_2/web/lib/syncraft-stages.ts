export const syncraftStageDefinitions=[
 ['provider_call','Provider 调用'],['proposal_format','提案格式'],['reconstruction','化学重建'],
 ['identity_stereo_qc','身份与立体 QC'],['derivative_registration','衍生物登记'],['on_target_d2','On-target D2'],
 ['off_target_d2','Off-target D2'],['plip_admet','PLIP / ADMET'],['parent_derivative_comparison','母体–衍生物比较'],
] as const;
export type SynCraftStageStatus={mode?:string;source_class?:string;scientific_status:string;scientific_reason?:string|null;reconstruction_performed?:boolean;proposal_status?:string;execution_complete_is_scientific_success:false;automatic_regeneration:false;missing_reason?:string;result_artifact_id?:string;result_artifact_sha256?:string;request_id?:string;call_attempt_count?:number;received_proposal_count?:number;qualified_derivative_count?:number;derivative_record_id?:string;call_status?:string;budget_status?:string;reserved_usd?:string|null;http_status?:number;resubmission_allowed?:false;request_artifact_sha256?:string;transport_receipt_sha256?:string;stages:{id:string;status:string;dependencies:string[];reason?:string|null;scope?:string}[]};
export type StageRun={id:string;research_id:string;status:string;stage_status?:SynCraftStageStatus};
export function productionStageRuns(runs:StageRun[]){return runs.filter(r=>r.stage_status?.source_class==='REGISTERED_PRODUCTION'&&r.stage_status.mode==='REGISTERED_PRODUCTION')}
export function synCraftTotals(runs:StageRun[]){
 const unique=new Map<string,SynCraftStageStatus>();
 for(const run of productionStageRuns(runs)){const status=run.stage_status!;if(status.request_id&&!unique.has(status.request_id))unique.set(status.request_id,status)}
 const values=[...unique.values()],count=(key:'call_attempt_count'|'received_proposal_count'|'qualified_derivative_count')=>values.reduce((n,s)=>n+(s[key]===1?1:0),0);
 return {attempts:count('call_attempt_count'),proposals:count('received_proposal_count'),qualified:count('qualified_derivative_count'),derivativeIds:values.filter(s=>s.received_proposal_count===1&&s.derivative_record_id).map(s=>s.derivative_record_id!)};
}
export function displayedSynCraftStages(status:SynCraftStageStatus){
 if(status.source_class!=='REGISTERED_PRODUCTION'||status.mode!=='REGISTERED_PRODUCTION')return [];
 return syncraftStageDefinitions.map(([id,label])=>{const hits=status.stages.filter(s=>s.id===id);return {...(hits.length===1?hits[0]:{status:'NOT_REPORTED',dependencies:[],reason:'唯一阶段状态尚未发布'}),id,label}});
}
export function synCraftFailureExplanation(reason:string|undefined|null):string|null{
 if(reason==='DISCONNECTED_PRODUCT_OR_FRAGMENT_DISCARD_REQUIRES_REVIEW')return '化学重建已执行，但编辑后的产物出现断连或涉及片段丢弃，未通过结构连通性检查，已拒绝登记为合格衍生物。后续身份与立体 QC、D2、PLIP / ADMET 和母体–衍生物比较均未执行。';
 return reason?.includes('ATOM_MAP_IDS_MUST_BE_POSITIVE_INTEGERS')
  ?'提案中的原子映射编号必须为正整数；当前输出未满足格式要求，提案已被拒绝。化学重建及后续身份、立体 QC 均未执行。'
  :null;
}
