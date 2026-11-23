import {Structure,StructureElement,StructureProperties,Unit} from 'molstar/lib/mol-model/structure';
import {OrderedSet} from 'molstar/lib/mol-data/int';
import {atomicResidueMatches,type MappedResidue} from './structure-selection';

/** Exact model/author-chain/author-number/insertion/name match, no offset or fallback. */
export function exactResidueLoci(structure:Structure,key:MappedResidue):StructureElement.Loci|null {
 const elements:StructureElement.Loci['elements'][number][]=[],instances=new Set<string>();
 for(const unit of structure.units){
  if(!Unit.isAtomic(unit))continue;
  const location=StructureElement.Location.create(structure,unit),indices:number[]=[];
  for(let i=0;i<unit.elements.length;i++){
   location.element=unit.elements[i];
   if(atomicResidueMatches({chain:StructureProperties.chain.auth_asym_id(location),auth_seq_id:StructureProperties.residue.auth_seq_id(location),insertion_code:StructureProperties.residue.pdbx_PDB_ins_code(location),model_id:StructureProperties.unit.model_num(location),residue_name:StructureProperties.residue.auth_comp_id(location)},key)){
    indices.push(i);instances.add(`${unit.id}:${StructureProperties.residue.key(location)}`);
   }
  }
  if(indices.length)elements.push({unit,indices:OrderedSet.ofSortedArray(indices as StructureElement.UnitIndex[])});
 }
 if(instances.size!==1)return null;
 const loci=StructureElement.Loci(structure,elements);
 return StructureElement.Loci.isEmpty(loci)?null:loci;
}
