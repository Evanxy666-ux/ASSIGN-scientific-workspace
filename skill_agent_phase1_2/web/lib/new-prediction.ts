import type {MappedResidue} from './structure-selection';
export type PredictionArtifact={id:string;kind:string;sha256:string;url:string};
export type PredictionContact={canonical_position?:number;canonical_residue?:number;residue_name?:string;interaction_type?:string;type?:string;[key:string]:unknown};
export type EvaluationBinding={run_id:string;molecule_id:string;full_inchikey:string;target_accession:string;construct_sha256:string;protocol_sha256:string;seed:number;job_id:string;attempt_id:string;scientific_key:string};
export type Prediction={record_id?:string;evaluation_binding?:EvaluationBinding;display_binding?:{run_id:string;derivative_record_id:string;full_inchikey:string;display_alias:string};run_id?:string;molecule_id:string;seed:number;job_id:string;attempt_id:string;scientific_status:string;selected_index:number;qualification_scope:string;
 scientific_context?:{target:string;construct:string|null;construct_sha256:string;construct_length?:number;protocol:string;protocol_sha256:string};
 affinity:{predicted_ic50_like_nm:number;raw_affinity:Record<string,number>};checks:Record<string,{status:string;scope?:string}>;
 drawing?:{url:string;sha256:string};structure?:{id?:string;url:string;sha256:string;mapping_sha256:string;mapping_artifact_id?:string;mapping_artifact_sha256?:string;residues:MappedResidue[]};contacts:PredictionContact[];contact_status:string;
 model_warning:{heavy_atoms:number;training_max:number|null;status?:string};limitations:string[];artifacts:PredictionArtifact[]};
export type ChainStatus={task_id:string;node_key:string;molecule_id:string;seed:number;target_accession:string;status:'QUALIFIED'|'PENDING'|'HOLD';reason?:string};
export type SeedGroup={binding:Pick<EvaluationBinding,'molecule_id'|'full_inchikey'|'target_accession'|'construct_sha256'|'protocol_sha256'>;qualified_new_seeds:number[];verified_reused_seeds:number[];unverified_reused_seeds?:number[];missing_seeds:number[];status:string;reference_comparison:string};
export type PredictionResult={run_id:string;snapshot_id?:string;scope:string;execution_status:string;formal_comparison:{status:string;reason:string;groups?:SeedGroup[]};records:Prediction[];chain_statuses?:ChainStatus[];reused_evidence?:{molecule_id:string;seed:number;target_accession:string;original_run_id:string;status:string;new_prediction_claim:false}[]};
export function predictionKey(record:Prediction){return record.record_id??JSON.stringify([record.run_id,record.molecule_id,record.seed,record.job_id,record.attempt_id,record.scientific_context?.target,record.scientific_context?.construct_sha256,record.scientific_context?.protocol_sha256]);}
export function evidenceRevision(tasks:{id:string;status:string;result?:{artifact_id?:string}}[]=[],artifacts:{id:string;sha256:string}[]=[]){return JSON.stringify([tasks.map(t=>[t.id,t.status,t.result?.artifact_id]).sort((a,b)=>String(a[0]).localeCompare(String(b[0]))),artifacts.map(a=>[a.id,a.sha256]).sort((a,b)=>a[0].localeCompare(b[0]))]);}
export function pendingPredictionError(error:unknown){return String(error).includes('NEW_PREDICTION_CHAIN_PENDING');}
export function predictionName(row:Pick<Prediction,'molecule_id'|'display_binding'|'evaluation_binding'>,runId:string,en:boolean){
 const id=row.molecule_id,alias=row.display_binding,b=row.evaluation_binding;
 if(!/^derivative-[0-9a-f]{64}$/.test(id))return id;
 if(alias&&b&&alias.run_id===runId&&b.run_id===runId&&alias.derivative_record_id===id&&b.molecule_id===id&&
    alias.full_inchikey&&alias.full_inchikey===b.full_inchikey&&alias.display_alias.trim())return alias.display_alias;
 return (en?'Derivative':'衍生物')+' · '+id.slice(11,19);
}
export function predictionMatchesContext(record:Prediction,target='',construct='',protocol=''){const c=record.scientific_context;const normalize=(s:string)=>s.replace(/[–—]/g,'-');return (!target||c?.target===target)&&(!construct||[c?.construct,c?.construct_sha256].some(v=>v&&normalize(v)===normalize(construct)))&&(!protocol||[c?.protocol,c?.protocol_sha256].includes(protocol));}
export function contactSummary(contacts:PredictionContact[]){
 const residues=new Map<number,{position:number;label:string;events:number;types:string[]}>();let unmapped=0;
 for(const c of contacts){const position=c.canonical_position??c.canonical_residue;if(typeof position!=='number'||!Number.isInteger(position)){unmapped++;continue}const item=residues.get(position)??{position,label:`${c.residue_name??''}${position}`,events:0,types:[]};item.events++;const type=String(c.interaction_type??c.type??'未记录');if(!item.types.includes(type))item.types.push(type);residues.set(position,item)}
 return {eventCount:contacts.length,residueCount:residues.size,unmapped,rows:[...residues.values()].sort((a,b)=>a.position-b.position)};
}
export function predictionRecords(result:PredictionResult,runId:string,snapshotId=''):Prediction[]{
 if(result.run_id!==runId||result.scope!=='NEW_PREDICTION')throw new Error('新预测 Run 绑定不一致');
 if(snapshotId&&result.snapshot_id!==snapshotId)throw new Error('新预测 snapshot 绑定不一致');
 const keys=new Set<string>();for(const r of result.records){const key=predictionKey(r);if(keys.has(key))throw new Error('新预测完整证据绑定重复，需核验聚合来源');if(r.evaluation_binding&&(r.evaluation_binding.run_id!==runId||r.evaluation_binding.molecule_id!==r.molecule_id||r.evaluation_binding.seed!==r.seed||r.evaluation_binding.job_id!==r.job_id||r.evaluation_binding.attempt_id!==r.attempt_id||r.evaluation_binding.target_accession!==r.scientific_context?.target||r.evaluation_binding.construct_sha256!==r.scientific_context?.construct_sha256||r.evaluation_binding.protocol_sha256!==r.scientific_context?.protocol_sha256))throw new Error('新预测完整证据绑定不一致');keys.add(key)}return result.records;
}
