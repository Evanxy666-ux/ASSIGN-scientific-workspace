export type Stage = 'EARLY'|'EVIDENCE_INFORMED';
export type Mode = 'MANUAL'|'RECOMMENDED'|'HYBRID';
export type Objective = 'BALANCED_OPTIMIZATION'|'TARGET_EVIDENCE_PRIORITY'|'DEVELOPABILITY_OPPORTUNITY'|'CHEMICAL_DIVERSITY';
export type Fact = {value:number|null;unit:string;scope:string;source:string;status:string};
export type Source = {artifact_id:string;snapshot_id:string;sha256:string;run_id:string|null;target_policy_id?:string};
export type Parent = {
  molecule_id:string; display_name:string; full_inchikey:string; canonical_isomeric_smiles:string;
  screening_eligible:boolean;optimization_editable:boolean;eligibility_reasons:string[];editability_reasons:string[];
  metrics:Record<string,Fact>;source_artifact_ids:string[];structure_2d_url?:string|null;off_target_evidence?:{status:string;scope?:string}|null;
  catalog_bindings?:{artifact_id:string;mode:string;editable_maps:number[];sha256:string}[];scientific_limits?:string[];invalid_admet_endpoints?:string[];
  aliases?:string[];alias_ids?:string[];
};
export type Decision = {id:string;created_at:string;payload:{mode:Mode;stage:Stage;selected_ids:string[];selected_parents?:Parent[];source:Source;recommendation_id?:string;reason?:string}};
export type ParentCollection = { collections:{artifact_id:string;run_id:string|null;created_at:string}[];source:Source|null;candidates:Parent[];latest_decision:Decision|null };
export type RankingRow = {molecule_id:string;reason_codes:string[];front:number|null;nearest_selected:{molecule_id:string;tanimoto:number}|null;facts:Record<string,Fact>};
export type Recommendation = {id:string;created_at:string;payload:{
  k:number;objective:Objective;stage:Stage;source:Source;status:string;recommended_ids:string[];locked_ids:string[];shortfall:number;
  candidates:RankingRow[];robustness?:{scenario_count:number;candidates:{molecule_id:string;selected_count:number;front_changed_count:number;alternatives:string[]}[]};
}};
export const objectives = {BALANCED_OPTIMIZATION:'balanced',TARGET_EVIDENCE_PRIORITY:'targetPriority',DEVELOPABILITY_OPPORTUNITY:'opportunity',CHEMICAL_DIVERSITY:'diversity'} as const;
export function groupParents(input:Parent[]):Parent[]{
  const groups=new Map<string,Parent[]>();
  for(const p of [...input].sort((a,b)=>a.molecule_id<b.molecule_id?-1:a.molecule_id>b.molecule_id?1:0)){
    const key=p.full_inchikey||p.molecule_id;
    const group=groups.get(key);
    if(group)group.push(p);else groups.set(key,[p]);
  }
  return Array.from(groups.values(),group=>{
    const first=group[0];if(group.length===1)return first;
    const signature=(r:Parent)=>JSON.stringify([r.canonical_isomeric_smiles,r.screening_eligible,r.optimization_editable,
      r.off_target_evidence?.scope??null,Object.entries(r.metrics??{}).sort(([a],[b])=>a.localeCompare(b)).map(([k,v])=>[k,v.value,v.status,v.unit,v.scope])]);
    const conflict=group.some(p=>signature(p)!==signature(first));
    return {...first,aliases:group.slice(1).map(p=>p.display_name),alias_ids:group.slice(1).map(p=>p.molecule_id),optimization_editable:!conflict&&first.optimization_editable,
      editability_reasons:conflict?[...(first.editability_reasons??[]),'ALIAS_EVIDENCE_CONFLICT']:first.editability_reasons};
  });
}
export function canSelect(parent:Parent,stage:Stage){
  return parent.screening_eligible&&parent.optimization_editable&&(stage==='EARLY'||parent.off_target_evidence?.status==='QUALIFIED');
}
export function sameSelectionSource(a:Source|null|undefined,b:Source|null|undefined){
  return !!a?.artifact_id&&!!a.snapshot_id&&a.artifact_id===b?.artifact_id&&a.snapshot_id===b.snapshot_id;
}
export function restoreSelectedIds(ids:string[],parents:Parent[]){
  const map=new Map<string,string>();
  for(const row of parents.filter(p=>p.screening_eligible&&p.optimization_editable)){
    for(const id of [row.molecule_id,...(row.alias_ids??[])])map.set(id,row.molecule_id);
  }
  return [...new Set(ids.map(id=>map.get(id)).filter((id):id is string=>!!id))];
}
export function validCount(value:string,total:number) {
  return /^\d+$/.test(value)&&Number.isSafeInteger(Number(value))&&Number(value)<=total;
}
export function selectionTab(params:URLSearchParams){
  const explicit=params.get('candidateView');
  if(explicit==='selection'||explicit==='evidence'||explicit==='import')return explicit;
  if(['run','scope','snapshot','molecule','seed'].some(k=>params.get(k)))return 'evidence';
  if(params.get('screening')||params.get('selectionStage'))return 'selection';
  return params.get('research')?'auto':'import';
}
const metricNames:Record<string,readonly [string,string]>={
  predicted_median_nm:['预测 IC50-like 中位数','Median predicted IC50-like'],seed_spread_nm:['Seed 间预测范围','Across-seed spread'],
  reference_jaccard:['参考物接触 Jaccard','Reference contact Jaccard'],anchor_coverage:['关键残基覆盖','Anchor residue coverage'],
  editable_property_opportunity:['目录支持的减重空间','Catalog-supported MW reduction'],
};
const reasons:Record<string,readonly [string,string]>={
  SCREENING_INELIGIBLE:['不满足筛选资格','Screening qualification missing'],EDITABILITY_UNVERIFIED:['编辑策略待核验','Editing strategy unverified'],
  MISSING_METRIC:['指标缺失','Missing metric'],INVALID_METRIC:['指标无效','Invalid metric'],APPLICABILITY_UNVERIFIED:['适用范围待核验','Applicability unverified'],
  INCOMPARABLE_SCOPE:['计算范围不具可比性','Incomparable evaluation scope'],PARETO_DIVERSITY_SELECTED:['依 Pareto 分层和结构差异入选','Selected by Pareto front and structural diversity'],
  DIVERSITY_PRIORITY_SELECTED:['符合科学资格且增加结构覆盖','Adds structural coverage among qualified parents'], USER_LOCKED:['研究人员锁定','Locked by the researcher'],
  OUTSIDE_REQUESTED_COUNT:['超出本次选择数','Outside the requested count'],OFF_TARGET_EVIDENCE_UNQUALIFIED:['缺少合格脱靶证据','Off-target evidence unqualified'],
  STRUCTURE_IDENTITY_UNVERIFIED:['结构身份待核验','Structure identity unverified'], ALIAS_EVIDENCE_CONFLICT:['别名记录证据冲突','Conflicting evidence for aliases'],
  NO_BOUND_QUALIFIED_EDIT_STRATEGY:['缺少已绑定的合格编辑策略','No qualified editing strategy is bound'],
  MODEL_DOMAIN_UNVERIFIED:['模型适用范围待核验','Model applicability unverified'],
  TRAINING_RANGE_HEAVY_ATOM_COUNT_UNAVAILABLE:['缺少重原子计数，模型范围待核验','Heavy-atom count unavailable. Model range unverified.'],
  ABOVE_REPORTED_TRAINING_MAX_56_HEAVY_ATOMS:['重原子数超出模型已报告的训练范围','Heavy-atom count exceeds the reported training range'],
  QUALIFIED_OFFTARGET_PANEL_EVIDENCE_MISSING:['缺少已核验的脱靶证据','Qualified off-target evidence is missing'],
  SOURCE_GATE0_EXPLICIT_CONDITIONAL:['查询归属待核验','Query provenance remains conditional'],
};
export function metricLabel(key:string,lang:'en'|'zh-CN'){return metricNames[key]?.[lang==='en'?1:0]??(lang==='en'?'Registered metric':'登记指标');}
export function reasonLabel(key:string,lang:'en'|'zh-CN'){
  const [code,axis]=key.split(':');
  const base=reasons[code]?.[lang==='en'?1:0]??(lang==='en'?'See registered evidence':'见登记证据');
  return axis?base+' · '+metricLabel(axis,lang):base;
}
export function registeredDrawing(path?:string|null){
  return path&&/^\/api\/v1\/artifacts\/[a-zA-Z0-9-]+\/(?:download|content)(?:\?|$)/.test(path)?path:null;
}
