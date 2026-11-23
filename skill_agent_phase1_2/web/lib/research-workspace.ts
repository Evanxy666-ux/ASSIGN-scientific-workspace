import type {EvidenceScope,ResearchState,Overview} from './research-views';
export function scientificSelectorError(data:{target?:unknown;construct?:unknown;records?:Record<string,unknown>[]}|null,state:ResearchState):string{
 if(!data||![state.target,state.construct,state.protocol].some(Boolean))return '';
 const contexts=(data.records??[]).map(r=>r.scientific_context).filter((c):c is Record<string,unknown>=>typeof c==='object'&&c!==null);
 if(!contexts.length&&typeof data.target==='string'){
  const c=data.construct as {start?:number;end?:number}|undefined;
  contexts.push({target:data.target,construct:c?.start&&c?.end?`${c.start}-${c.end}`:null});
 }
 const normalize=(v:unknown)=>String(v??'').replace(/[–—]/g,'-');
 if(!contexts.some(c=>(!state.target||state.target===c.target)&&(!state.construct||[normalize(c.construct),c.construct_sha256].includes(normalize(state.construct)))&&(!state.protocol||[c.protocol,c.protocol_sha256].includes(state.protocol))))return '链接中的 Target、Construct 或 Protocol 与已核验快照不一致；未展示不匹配的证据。';
 return '';
}
export type CompatibleSnapshot={snapshot_id:string|null;run_id:string;scope:EvidenceScope;cohort_id:string;created_at:string;status:'AVAILABLE'|'HOLD';missing_reason:string|null};
export type Workspace={research:Overview['research'];schema_version:string;suggested_run_id:Record<EvidenceScope,string|null>;history_section:{source_class:'HISTORICAL_REFERENCE';snapshot_id:string|null;run_id:string|null;available:boolean};new_section:{source_class:'NEW_PREDICTION';run_ids:string[];available:boolean};compatible_snapshots:CompatibleSnapshot[];analysis_groups:{analysis_id:string;run_id:string;recipe:string;status:string;created_at:string;input_batch_id:string|null;available_scopes:string[];snapshots:CompatibleSnapshot[]}[];molecule_evaluations:Record<string,unknown>[]};
export function defaultWorkspaceId(workspaces:Workspace[]):string{
 return (workspaces.find(w=>w.new_section.available&&w.history_section.available)
  ??workspaces.find(w=>w.new_section.available)??workspaces.find(w=>w.history_section.available)
  ??workspaces[0])?.research.id??'';
}
export function compatibleSelection(workspace:Workspace,state:ResearchState):{run:string;snapshot:string;error:string}{
 const snapshots=workspace.compatible_snapshots.filter((s):s is CompatibleSnapshot&{snapshot_id:string}=>s.scope===state.scope&&s.status==='AVAILABLE'&&typeof s.snapshot_id==='string');
 if(state.snapshot){const selected=snapshots.find(s=>s.snapshot_id===state.snapshot);if(!selected||state.run&&state.run!==selected.run_id||state.cohort&&state.cohort!==selected.cohort_id)return {run:'',snapshot:'',error:'链接中的快照、Run 或队列与当前证据范围不兼容。'};return {run:selected.run_id,snapshot:selected.snapshot_id,error:''}}
 if(state.run){const group=workspace.analysis_groups.find(g=>g.run_id===state.run);if(!group||!group.available_scopes.includes(state.scope))return {run:'',snapshot:'',error:'所选 Run 没有发布当前范围的兼容证据。'};const selected=snapshots.find(s=>s.run_id===state.run&&(!state.cohort||s.cohort_id===state.cohort));if(state.cohort&&!selected)return {run:'',snapshot:'',error:'所选队列没有兼容快照。'};return {run:state.run,snapshot:selected?.snapshot_id??'',error:''}}
 const run=workspace.suggested_run_id[state.scope]??'',selected=snapshots.find(s=>s.run_id===run&&(!state.cohort||s.cohort_id===state.cohort));if(state.cohort&&!selected)return {run:'',snapshot:'',error:'所选队列没有兼容快照。'};return {run,snapshot:selected?.snapshot_id??'',error:''};
}
