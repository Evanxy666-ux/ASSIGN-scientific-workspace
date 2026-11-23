export type ParentDrawing={url:string;sha256:string;runId:string};
type ParentRow={run_id?:string;molecule_id?:string;molecule_external_id?:string;identity?:{full_inchikey?:string};payload?:{identity?:{full_inchikey?:string}};drawing?:{url?:string;sha256?:string}};
export function registeredParentDrawing(value:{run_id?:string;scope?:string;records?:ParentRow[]}&ParentRow,runId:string,newPrediction:boolean,registeredParent?:{id:string;key:string}):ParentDrawing|null{
 if(value.run_id!==runId)throw new Error('母体二维来源 Run 不一致');
 if(newPrediction&&value.scope!=='NEW_PREDICTION')throw new Error('母体二维来源范围不一致');
 if(!registeredParent||!registeredParent.id||!(/^[A-Z]{14}-[A-Z]{10}-[A-Z]$/).test(registeredParent.key))return null;
 const {id:parentId,key:parentKey}=registeredParent;
 const rows=newPrediction?value.records??[]:[value],drawings=new Map<string,ParentDrawing>();
 for(const row of rows){
  if(row.run_id!==runId||(row.molecule_id??row.molecule_external_id)!==parentId||(row.identity??row.payload?.identity)?.full_inchikey!==parentKey)continue;
  const drawing=row.drawing;
  if(drawing?.url&&/^\/api\/v1\/artifacts\/[a-f0-9-]+\/download$/.test(drawing.url)&&drawing.sha256&&/^[a-f0-9]{64}$/.test(drawing.sha256))drawings.set(drawing.url+':'+drawing.sha256,{url:drawing.url,sha256:drawing.sha256,runId});
 }
 return drawings.size===1?[...drawings.values()][0]:null;
}
