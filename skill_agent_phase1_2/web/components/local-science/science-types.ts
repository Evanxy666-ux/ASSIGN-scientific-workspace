export type SourceKind='CSV'|'SMILES'|'SDF';
export type Source={id:string;kind:SourceKind;filename:string;sha256:string;headers:string[]};
export type Identity={canonical_isomeric_smiles?:string;full_inchikey?:string;stereo_status?:string;molecular_formula?:string;formula?:string};
export type Site={atom_index:number;rule:string;element:string};
export type Candidate={tool_version?:string;input_hash?:string;artifact_hash?:string;identity_hash:string;mol_id:string;smiles:string;aliases:string[];identity:Identity;descriptors:Record<string,number|string|null>;svg?:string;edit_sites?:Site[]};
export type SourceRow={ordinal:number;mol_id:string;smiles:string;identity_hash?:string;vina?:string|null;drugclip?:string|null;status:string;error?:string|null};
export type Version={id:string;source_id:string;threshold:string|null;row_count:number;hit_count:number;unique_count:number;error_count:number;rows:SourceRow[];candidates:Candidate[]};
export type Selection={version_id:string;identity_hash:string;reason:string};
export type Report={snapshot_id:string;created_at?:string; version_id?:string;files?:Record<string,Record<string,string>>};
export type Demo={provenance:string;method:string;predicted_ic50_like_nm:number;binder_probability:number;scientific_status:string};
export type MoleculeProfile={svg?:string;highlighted_svg?:string;identity?:Identity & {identity_hash?:string};descriptors?:Record<string,number|string|null>};
export type Derivative={id:string;version_id:string;parent_identity_hash:string;child_identity_hash:string;rule:string;status:string;origin:string;method:string;atom_index:number;atom_mapping:{parent_index:number;child_index:number}[];element_change?:{before_atomic_number:number;after_atomic_number:number};parent?:MoleculeProfile;child?:MoleculeProfile};
export type Workspace={research_id:string;sources:Source[];versions:Version[];selections:Selection[];reports:Report[];demo:Demo|null;derivatives:Derivative[];ai_derivatives?:{generation_id:string;proposal_id:string;version_id:string;parent_identity_hash:string;child_identity_hash:string;proposal_provenance:string;response_model?:string;child?:MoleculeProfile}[];derived_candidate_sources?:{generation_id:string;proposal_id:string;version_id:string;candidate_id:string}[];contacts:unknown[];contact_comparisons?:unknown[];failures?:{reason:string;status:string;operation:string;guidance?:import('./api-client').Guidance}[];admet_results?:import('./admet-view').AdmetResult[]};
export type Translate=(zh:string,en:string)=>string;
export type Submit=(path:string,body:Record<string,unknown>,message:string)=>Promise<unknown>;
export const columns=['mol_id','smiles','vina_docking_score','drugclip_score'] as const;
export type Columns=Record<typeof columns[number],string>;
export function matchedColumns(headers:string[]):Columns {
  const aliases:Record<keyof Columns,string[]>={mol_id:['molid','moleculeid','compoundid','id'],smiles:['smiles','canonicalsmiles','isomericsmiles'],vina_docking_score:['vinadockingscore','vinascore','vina','dockingaffinity'],drugclip_score:['drugclipscore','drugclip','score']};
  const normalize=(s:string)=>s.trim().toLowerCase().replace(/[^a-z0-9]/g,'');
  const find=(n:keyof Columns)=>headers.find(h=>aliases[n].includes(normalize(h)))||'';
  return {mol_id:find('mol_id'),smiles:find('smiles'),vina_docking_score:find('vina_docking_score'),drugclip_score:find('drugclip_score')};
}
export function fileKind(name:string):SourceKind {const ext=name.toLowerCase().split('.').pop();return ext==='sdf'?'SDF':ext==='smi'||ext==='smiles'||ext==='txt'?'SMILES':'CSV';}
export async function filePayload(file:File) {
  const bytes=new Uint8Array(await file.arrayBuffer());let s='';
  for(let i=0;i<bytes.length;i+=8192)s+=String.fromCharCode(...bytes.subarray(i,i+8192));
  return btoa(s);
}
export function metric(v:unknown):string{
  if(typeof v==='number'&&Number.isFinite(v)){
    if(v!==0&&Math.abs(v)<0.0001)return v.toExponential(3);
    return Intl.NumberFormat('en',{maximumFractionDigits:4,useGrouping:false}).format(v);
  }
  return typeof v==='string'&&v.trim()?v:'—';
}
