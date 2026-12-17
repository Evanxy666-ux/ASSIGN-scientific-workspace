"""One-pass worker observation of REVIEWED remap; returns original result/crosswalk.
No RNG calls, additional featurization, selection, tensor writes or model calls.
"""
import os,json,hashlib
from pathlib import Path
import d2_evidence as ev
def fingerprint(value):
 if hasattr(value,'detach'):
  v=value.detach().cpu().contiguous().numpy()
  return {'dtype':str(v.dtype),'shape':list(v.shape),'sha256':hashlib.sha256(v.tobytes()).hexdigest()}
 if hasattr(value,'dtype') and hasattr(value,'tobytes'):
  return {'dtype':str(value.dtype),'shape':list(value.shape),'sha256':hashlib.sha256(value.tobytes()).hexdigest()}
 if isinstance(value,dict):return {str(k):fingerprint(v) for k,v in value.items()}
 if isinstance(value,(tuple,list)):return [fingerprint(v) for v in value]
 if value is None or isinstance(value,(str,int,float,bool)):return value
 raise ValueError('UNSUPPORTED_NON_INDEX_FEATURE:'+type(value).__name__)
def z_anchor(data,mols,features,result,cw,row):
 from rdkit import Chem
 auth=Chem.MolFromSmiles(row['frozen_isomeric_smiles'])
 ev.need(auth.GetBondBetweenAtoms(12,13).GetStereo()==Chem.BondStereo.STEREOZ,'AUTHORITY_008_NN_NOT_Z')
 tokens=[t for t in data.tokens if t['affinity_mask']]
 names={str(t['res_name']) for t in tokens};ev.need(len(names)==1,'LIGAND_SCOPE_AMBIGUOUS')
 lm=Chem.RemoveHs(mols[next(iter(names))])
 matches=lm.GetSubstructMatches(auth,uniquify=False,useChirality=True,maxMatches=10000)
 ev.need(0<len(matches)<10000,'008_GRAPH_MAPPING_UNRESOLVED')
 atom_names=[]
 for i in (11,12,13,14):
  options={lm.GetAtomWithIdx(m[i]).GetProp('name') for m in matches}
  ev.need(len(options)==1,'008_ANCHOR_AMBIGUOUS');atom_names.append(next(iter(options)))
 chain=int(tokens[0]['asym_id']);old=[]
 for name in atom_names:
  idx=[i for i,k in enumerate(cw.source) if k[2]==chain and k[8]==name]
  ev.need(len(idx)==1,'008_ATOM_IDENTITY_AMBIGUOUS');old.append(idx[0])
 new=[cw.mapping[i] for i in old]
 cols=[i for i,col in enumerate(features['stereo_bond_index'].T.tolist()) if col==old]
 ev.need(len(cols)==1,'008_CONSTRAINT_CONTROL_ORDER_UNRESOLVED')
 i=cols[0]
 ev.need(not bool(features['stereo_bond_orientations'][i]) and not bool(result['stereo_bond_orientations'][i]),'008_Z_ORIENTATION_CHANGED')
 ev.need(result['stereo_bond_index'][:,i].tolist()==new,'008_ORDER_CHANGED')
 return dict(authoritative_bond=[12,13],full_indices=old[1:3],affinity_indices=new[1:3],
  control_full_indices=[old[0],old[3]],control_affinity_indices=[new[0],new[3]],ordered_atom_names=atom_names,semantic_status='Z_PRESERVED')
def install(root,row,hook):
 import affinity_atom_remap as remap
 ev.need(not getattr(hook,'_d2_observer_installed',False),'OBSERVER_ALREADY_INSTALLED')
 original=hook.apply_to_boltz
 target=ev.path(root,row['provenance_dir'])
 bound=ev.binding(root,row)
 def observed(data,molecules,features,record_id,processed):
  try:
   from torch.utils.data import get_worker_info
   wi=get_worker_info()
   ev.need(wi is not None and wi.num_workers==2,'REQUIRES_REAL_TWO_WORKER_PATH')
   ev.need(record_id==row['input_record_id'] and hook._ACTIVE.get()==record_id,'RECORD_CONTEXT_MISMATCH')
   target.mkdir(parents=True,exist_ok=False)  # invocation claim, never overwrite/retry automatically
   before={k:fingerprint(v) for k,v in features.items() if k not in remap.ARITIES}
   result,cw=original(data,molecules,features,record_id,processed)  # exactly ONE reviewed remap
   after={k:fingerprint(v) for k,v in result.items() if k not in remap.ARITIES}
   ev.need(before==after,'NON_INDEX_FEATURE_CHANGED')
   ev.need(all(result[k] is features[k] for k in before),'NON_INDEX_OBJECT_CHANGED')
   n=len(cw.target);summaries={}
   for key in remap.ARITIES:
    a=remap.as_numpy(features[key]);b=remap.as_numpy(result[key])
    remap.validate_mapped_identity(a,b,cw)
    invalid=int(((b<0)|(b>=n)).sum())
    ev.need(a.shape==b.shape and invalid==0,'CONSTRAINT_COUNT_OR_RANGE_INVALID')
    summaries[key]=dict(source_tuple_count=a.shape[1],target_tuple_count=b.shape[1],
     cardinality_preserved=True,min_index=int(b.min()) if b.size else None,max_index=int(b.max()) if b.size else None,
     out_of_range_count=invalid,identity_match=True,status='PASS' if b.size else 'NOT_APPLICABLE')
   doc=dict(schema_version=1,status='PASS',job_id=row['job_id'],record_id=record_id,compound=row['compound'],seed=str(row['seed']),
    worker_pid=os.getpid(),worker_id=wi.id,source_full_atom_count=len(cw.source),affinity_real_atom_count=n,
    ONE_TO_ONE=cw.statuses.count('ONE_TO_ONE'),DROPPED=cw.statuses.count('DROPPED'),AMBIGUOUS=cw.statuses.count('AMBIGUOUS'),UNRESOLVED=cw.statuses.count('UNRESOLVED'),
    constraints=summaries,crosswalk_sha256=ev.objsha({'source':cw.source,'target':cw.target,'mapping':sorted(cw.mapping.items())}),
    remapped_constraint_sha256=ev.objsha({k:fingerprint(result[k]) for k in remap.ARITIES}),
    non_index_feature_hash_before=ev.objsha(before),non_index_feature_hash_after=ev.objsha(after),binding=bound,
    input_features_unchanged=True,observer_rng_calls=0)
   if row['compound']=='PV-ENT-008':doc['PV_ENT_008_Z']=z_anchor(data,molecules,features,result,cw,row)
   ev.exclusive_json(target/'D2_REMAP_PROVENANCE.json',doc)
   ev.validate_remap(root,row)
   return result,cw
  except BaseException as exc:
   if isinstance(exc,(KeyboardInterrupt,SystemExit)):raise
   raise remap.RemapQCError('D2_GATE_B_FAIL_CLOSED:'+type(exc).__name__+':'+str(exc)) from exc
 hook.apply_to_boltz=observed
 hook._d2_observer_installed=True
