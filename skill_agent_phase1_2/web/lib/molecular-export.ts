import type {Prediction} from './new-prediction';

type CommonBinding={runId:string;moleculeId:string;seed:number;structureArtifactId:string;mappingArtifactId:string};
export type ExportBinding=CommonBinding&(
 | {scope?:'HISTORICAL_SELECTED_AFFINITY_CROP'}
 | {scope:'NEW_PREDICTION_SELECTED_AFFINITY_CROP';snapshotId:string;mappingArtifactSha256:string;predictionRecordId?:string}
);
const sha=/^[a-f0-9]{64}$/;
const uuid=/^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/;

export function predictionExportBinding(record:Prediction,runId:string,snapshotId?:string):ExportBinding|undefined{
 const structure=record.structure;
 if(record.run_id!==runId||record.scientific_status!=='ELIGIBLE'||record.contact_status!=='CONTACT_MAPPING_ELIGIBLE'||!uuid.test(runId)||!snapshotId||!sha.test(snapshotId)||!structure?.id||!uuid.test(structure.id)||!structure.mapping_artifact_id||!uuid.test(structure.mapping_artifact_id)||!structure.mapping_artifact_sha256||!sha.test(structure.mapping_artifact_sha256)||!sha.test(structure.sha256)||!sha.test(structure.mapping_sha256))return;
 if(structure.url!==`/api/v1/artifacts/${structure.id}/download`)return;
 if(!record.artifacts.some(a=>a.id===structure.id&&a.sha256===structure.sha256&&a.kind==='CLOUD_SCIENTIFIC_PROVENANCE')||!record.artifacts.some(a=>a.id===structure.mapping_artifact_id&&a.sha256===structure.mapping_artifact_sha256&&a.kind==='SCIENTIFIC_NODE_RESULT'))return;
 if(record.record_id&&!sha.test(record.record_id))return;
 return {runId,moleculeId:record.molecule_id,seed:record.seed,structureArtifactId:structure.id,mappingArtifactId:structure.mapping_artifact_id,scope:'NEW_PREDICTION_SELECTED_AFFINITY_CROP',snapshotId,mappingArtifactSha256:structure.mapping_artifact_sha256,...(record.record_id?{predictionRecordId:record.record_id}:{})};
}

export function molecularExportScope(binding:ExportBinding){
 return binding.scope==='NEW_PREDICTION_SELECTED_AFFINITY_CROP'
  ?{scope:binding.scope,snapshot_id:binding.snapshotId,mapping_artifact_sha256:binding.mappingArtifactSha256,...(binding.predictionRecordId?{prediction_record_id:binding.predictionRecordId}:{})}
  :{scope:'HISTORICAL_SELECTED_AFFINITY_CROP'};
}
