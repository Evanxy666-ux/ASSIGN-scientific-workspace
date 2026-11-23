import type {CatalogEntry,CatalogIdentity,DescriptorSet,SynCraftCatalog} from './syncraft-autonomous';

export type ProfileEndpoint={endpoint_id:string;raw_value:number|string|null;status:string;units:string;task_type:string;applicability:string;minimum?:string;maximum?:string};
export type CatalogProfileRow={catalog_entry_id:string;display_id:string;identity:CatalogIdentity;catalog_identity_hash?:string;binding_valid:boolean;descriptors?:DescriptorSet;admet?:{full_inchikey?:string;canonical_isomeric_smiles?:string;endpoints:Record<string,ProfileEndpoint>}};
export type CatalogProfile={run_id:string;status:string;catalog_artifact_id:string;catalog_sha256:string;source_snapshot_sha256:string;evidence_artifact_id?:string;evidence_sha256?:string;model:string;provenance?:unknown;records:CatalogProfileRow[]};
export type ProfilePair={profile:CatalogProfile;parent:CatalogProfileRow;product:CatalogProfileRow;endpoints:string[]};

function matchingIdentity(row:CatalogProfileRow,identity:CatalogIdentity):boolean {
 return row.binding_valid===true&&!!identity.full_inchikey&&!!identity.canonical_isomeric_smiles&&!!identity.identity_hash
  &&row.catalog_identity_hash===identity.identity_hash
  &&row.identity?.full_inchikey===identity.full_inchikey
  &&row.identity?.original_smiles===identity.canonical_isomeric_smiles
  &&!!row.identity?.canonical_isomeric_smiles
  &&row.admet?.full_inchikey===identity.full_inchikey&&row.admet?.canonical_isomeric_smiles===row.identity.canonical_isomeric_smiles;
}
export function catalogProfilePair(catalog:SynCraftCatalog,entry:CatalogEntry,profile:CatalogProfile):ProfilePair {
 if(profile.status!=='COMPLETED'||!profile.run_id)throw new Error('本地 ADMET 尚未完成');
 if(profile.catalog_artifact_id!==catalog.artifact_id||profile.catalog_sha256!==catalog.artifact_sha256||profile.source_snapshot_sha256!==catalog.source_snapshot_sha256)throw new Error('本地 ADMET 的目录或快照绑定不一致');
 if(!profile.evidence_artifact_id||!/^[a-f0-9]{64}$/.test(profile.evidence_sha256??''))throw new Error('本地 ADMET 缺少登记证据产物');
 const parents=profile.records.filter(row=>row.catalog_entry_id==='PARENT'),products=profile.records.filter(row=>row.catalog_entry_id===entry.catalog_entry_id);
 if(parents.length!==1||products.length!==1)throw new Error('本地 ADMET 母体或候选记录缺失 / 重复');
 const parent=parents[0],product=products[0];
 if(!matchingIdentity(parent,catalog.parent.identity)||!matchingIdentity(product,entry.identity))throw new Error('本地 ADMET 输入身份与目录不一致');
 return {profile,parent,product,endpoints:[...new Set([...Object.keys(parent.admet!.endpoints),...Object.keys(product.admet!.endpoints)])]};
}
export function pairedProfileEndpoint(parent:ProfileEndpoint|undefined,product:ProfileEndpoint|undefined) {
 if(!parent||!product)return {delta:null,status:'MISSING_ENDPOINT'};
 if(!parent.endpoint_id||parent.endpoint_id!==product.endpoint_id||!parent.units||parent.units!==product.units||!parent.task_type||parent.task_type!==product.task_type)return {delta:null,status:'NOT_COMPARABLE'};
 if(parent.status!=='RANGE_VALID'||product.status!=='RANGE_VALID'||typeof parent.raw_value!=='number'||typeof product.raw_value!=='number'||!Number.isFinite(parent.raw_value)||!Number.isFinite(product.raw_value))return {delta:null,status:'INVALID_PAIRED_ENDPOINT'};
 return {delta:product.raw_value-parent.raw_value,status:'DESCRIPTIVE_MODEL_DELTA'};
}
export function rawProfileValue(endpoint:ProfileEndpoint|undefined):string {
 if(endpoint?.raw_value===null||endpoint?.raw_value===undefined)return 'UNKNOWN';
 return typeof endpoint.raw_value==='number'&&Number.isFinite(endpoint.raw_value)?Number(endpoint.raw_value.toPrecision(6)).toString():String(endpoint.raw_value);
}
