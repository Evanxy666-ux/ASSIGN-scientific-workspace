"""Non-scientific immutable evidence binding; no prediction or chemistry imports."""
import os,json,hashlib,csv
from pathlib import Path
MANIFEST='05_manifest/PROTOCOL_D2_VALIDATION_MANIFEST.csv'
def need(ok,why):
 if not ok: raise ValueError(why)
def sha(path):
 h=hashlib.sha256()
 with Path(path).open('rb') as f:
  for b in iter(lambda:f.read(8*1024*1024),b''): h.update(b)
 return h.hexdigest()
def canonical(obj):return json.dumps(obj,sort_keys=True,separators=(',',':'),allow_nan=False).encode()
def objsha(obj):return hashlib.sha256(canonical(obj)).hexdigest()
def path(root,relative):
 root=Path(root).resolve();p=(root/relative).resolve()
 need(not Path(relative).is_absolute() and p.is_relative_to(root) and p!=root,'UNSAFE_PACKAGE_PATH')
 return p
def exclusive_json(p,obj):
 p=Path(p);tmp=p.with_name(p.name+'.writing')
 raw=canonical(obj)+b'\n'
 with tmp.open('xb') as f: f.write(raw);f.flush();os.fsync(f.fileno())
 # link publishes complete bytes atomically and refuses an existing final file.
 os.link(tmp,p);tmp.unlink()
def binding(root,row):
 return dict(job_id=row['job_id'],record_id=row['input_record_id'],compound=row['compound'],seed=str(row['seed']),
  manifest_sha256=sha(Path(root)/MANIFEST),
  input_hashes={k:row[k] for k in ('input_yaml_hash','sdf_hash','raw_msa_sha256','protein_sequence_sha256')},
  source_hashes={k:row[k] for k in ('source_main_hash','source_model_hash','remap_module_hash','featurizer_hook_hash','trace_module_hash')})
def validate_remap(root,row):
 p=path(root,row['provenance_dir'])/'D2_REMAP_PROVENANCE.json'
 data=json.loads(p.read_text())
 need(data.get('status')=='PASS' and data.get('schema_version')==1,'REMAP_PROVENANCE_NOT_PASS')
 need(data['binding']==binding(root,row),'REMAP_BINDING_MISMATCH')
 need(data['record_id']==row['input_record_id'] and data['job_id']==row['job_id'],'REMAP_ID_MISMATCH')
 need(data['non_index_feature_hash_before']==data['non_index_feature_hash_after'],'NON_INDEX_DRIFT')
 need(data['ONE_TO_ONE']==data['affinity_real_atom_count'] and data['AMBIGUOUS']==0 and data['UNRESOLVED']==0,'CROSSWALK_NOT_BIJECTIVE')
 for k in ('rdkit_bounds_index','chiral_atom_index','stereo_bond_index','planar_bond_index','connected_atom_index','planar_ring_5_index','planar_ring_6_index'):
  c=data['constraints'][k]
  need(c['cardinality_preserved'] and c['identity_match'] and c['out_of_range_count']==0,'CONSTRAINT_QC_FAILED:'+k)
  need(c['source_tuple_count']==c['target_tuple_count'],'CONSTRAINT_COUNT_MISMATCH')
  need(c['status'] in ('PASS','NOT_APPLICABLE'),'CONSTRAINT_STATUS_INVALID')
 if row['compound']=='PV-ENT-008': need(data.get('PV_ENT_008_Z',{}).get('semantic_status')=='Z_PRESERVED','008_Z_SEMANTIC_UNRESOLVED')
 return data,p
def bind_completed_job(root,row):
 data,p=validate_remap(root,row)
 trace=path(root,row['trace_dir'])/'affinity_trace_manifest.json'
 tm=json.loads(trace.read_text())
 need(tm.get('status')=='COMPLETE' and tm.get('d2_binding')==binding(root,row),'TRACE_BINDING_NOT_COMPLETE')
 need(tm['job_id']==row['job_id'] and tm['record_id']==row['input_record_id'],'TRACE_JOB_MISMATCH')
 need(not (trace.parent/'TRACE_ERROR.json').exists(),'TRACE_ERROR')
 for rel,v in tm['payloads'].items():
  q=path(trace.parent,rel);need(sha(q)==v['sha256'] and q.stat().st_size==v['size_bytes'],'TRACE_PAYLOAD_MISMATCH')
 affinity=path(root,row['output_dir'])/row['affinity_relative_path']
 obj=json.loads(affinity.read_text())
 import math
 for k in ('affinity_pred_value','affinity_probability_binary'):
  need(type(obj.get(k)) in (int,float) and math.isfinite(obj[k]),'AFFINITY_MISSING_NONFINITE:'+k)
 result=dict(schema_version=1,status='BOUND_PENDING_SCIENTIFIC_QC',binding=binding(root,row),
  remap_provenance_sha256=sha(p),affinity_trace_manifest_sha256=sha(trace),output_affinity_json_sha256=sha(affinity))
 dest=p.parent/'D2_JOB_EVIDENCE_MANIFEST.json'
 if dest.exists(): need(json.loads(dest.read_text())==result,'EXISTING_JOB_EVIDENCE_CONFLICT')
 else: exclusive_json(dest,result)
 return result
