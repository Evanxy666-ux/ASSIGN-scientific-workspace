"""D2 execution wrapper. Import inert; default package is NOT authorized.
Only production main controls seeding/featurization/sampling. Never prefetch.
"""
import os,sys,json,csv,importlib,importlib.util,argparse
from pathlib import Path
import d2_evidence as ev
import launch_protocol_d as legacy
ROOT=Path(__file__).resolve().parents[1]
CORE={'source_main_hash':'main_protocol_d.py','source_model_hash':'boltz2_overlay.py',
 'remap_module_hash':'affinity_atom_remap.py','featurizer_hook_hash':'featurizer_d2_hook.py','trace_module_hash':'affinity_trace.py'}
def require_authorization(row,mode='EXECUTE'):
 if mode=='STATIC_PREFLIGHT':
  ev.need(row['execution_authorized']=='NO','STATIC_TEST_REQUIRES_UNAUTHORIZED_ROW')
  ev.need(os.environ.get('BOLTZ_PROTOCOL_D2_EXECUTION_AUTHORIZED')!='1','STATIC_TEST_ENV_MUST_NOT_AUTHORIZE')
  return 'NOT_AUTHORIZED_STATIC_ONLY'
 ev.need(mode=='EXECUTE' and row['execution_authorized']=='YES','NO_MANIFEST_AUTHORIZATION')
 ev.need(os.environ.get('BOLTZ_PROTOCOL_D2_EXECUTION_AUTHORIZED')=='1','NO_EXECUTION_ENV_AUTHORIZATION')
 ev.need(os.environ.get('BOLTZ_AFFINITY_TRACE')=='1','TRACE_OPT_IN_REQUIRED')
 return 'AUTHORIZED_EXECUTION'
def gate_a(root,job_id,mode='EXECUTE'):
 root=Path(root).resolve()
 rows=list(csv.DictReader((root/ev.MANIFEST).open()))
 expected={(c,s) for c in ('PV-ENT-005','PV-ENT-008','PV-ENT-011','PV-ENT-010') for s in ('17','29','43')}
 ev.need(len(rows)==12 and len({r['job_id'] for r in rows})==12 and {(r['compound'],r['seed']) for r in rows}==expected,'MANIFEST_COVERAGE')
 found=[r for r in rows if r['job_id']==job_id];ev.need(len(found)==1,'JOB_NOT_UNIQUE');row=found[0]
 auth=require_authorization(row,mode)
 ev.need(row['status']=='NOT_STARTED' and row['protocol']=='D2_IDENTITY_CONSTRAINT_REMAP','STATUS_OR_PROTOCOL_INVALID')
 ev.need(row['target_accession']=='Q01973' and row['construct']=='ROR1-PSEUDOKINASE-FULL' and (row['canonical_start'],row['canonical_end'])==('473','746'),'CONSTRUCT_SCOPE')
 for key in ('output_dir','trace_dir','log_dir','provenance_dir'):
  ev.need(not ev.path(root,row[key]).exists(),'EXISTING_JOB_DIRECTORY:'+key)
 ev.need(row['trace_dir']==f"11_future_trace/{job_id}/attempt_0001",'TRACE_PATH_LAYOUT')
 required=[ev.MANIFEST,'01_source_baseline/EXPECTED_PRODUCTION_ASSETS.json']+['02_protocol_d_overlay/'+n for n in CORE.values()]
 pkg_hash=legacy.verify_source_manifest(root,required)
 reviewed=json.loads((root/'01_source_baseline/REVIEWED_D2_CORE_HASHES.json').read_text())
 for key,name in CORE.items():
  ev.need(row[key]==reviewed[name]==ev.sha(root/'02_protocol_d_overlay'/name),'CORE_HASH_MISMATCH:'+name)
 for key,h in [('input_yaml','input_yaml_hash'),('authoritative_sdf','sdf_hash'),('raw_msa_relative_path','raw_msa_sha256')]:
  legacy.check_hash(ev.path(root,row[key]),row[h])
 msa=legacy.validate_msa_binding(root,row,ev.path(root,row['input_yaml']))
 expected_assets=json.loads((root/'01_source_baseline/EXPECTED_PRODUCTION_ASSETS.json').read_text())
 assets=legacy.verify_assets(expected_assets)
 modules={name:importlib.import_module(name) for name in ('boltz','torch','numpy','rdkit')}
 versions=legacy.distribution_versions();runtime=legacy.runtime_metadata(modules,versions)
 legacy.verify_runtime(runtime,expected_assets)
 ev.need(versions['boltz']=='2.2.1' and sys.executable=='/data/miniforge3/envs/boltz/bin/python','RUNTIME_NOT_FROZEN')
 ev.need(runtime['python_version']==expected_assets['python_version'],'PYTHON_VERSION_DRIFT')
 for p in runtime['module_origins'].values():ev.need(p.startswith(str(legacy.SITE)+'/'),'MODULE_ORIGIN_DRIFT')
 from rdkit import Chem
 sdf=Chem.SDMolSupplier(str(ev.path(root,row['authoritative_sdf'])),removeHs=False)
 ev.need(len(sdf)==1 and sdf[0] is not None,'SDF_RECORD_INVALID')
 a=Chem.MolFromSmiles(row['frozen_isomeric_smiles']);m=Chem.RemoveHs(sdf[0])
 ev.need(Chem.MolToSmiles(a)==Chem.MolToSmiles(m) and Chem.MolToInchiKey(a)==row['expected_inchikey'],'SDF_SMILES_IDENTITY_MISMATCH')
 argv=legacy.expand_argv(json.loads(row['expected_argv_json']),root)
 ev.need(argv[0]=='predict' and Path(argv[1])==ev.path(root,row['input_yaml']),'CLI_INPUT_MISMATCH')
 checks={'--seed':row['seed'],'--out_dir':str(ev.path(root,row['output_dir'])),'--cache':'/data/boltz/weights',
 '--accelerator':'gpu','--devices':'1','--model':'boltz2','--recycling_steps':'3','--sampling_steps':'200',
 '--diffusion_samples':'1','--step_scale':'1.5','--sampling_steps_affinity':'200','--diffusion_samples_affinity':'5','--num_workers':'2'}
 for key,value in checks.items():ev.need(legacy.option(argv,key)==value,'SCIENTIFIC_CLI_DRIFT:'+key)
 for flag in ('--use_potentials','--affinity_use_physical_guidance','--affinity_mw_correction'):ev.need(argv.count(flag)==1,'MISSING_FLAG:'+flag)
 allowed=set(checks)|{'--use_potentials','--affinity_use_physical_guidance','--affinity_mw_correction','--use_msa_server'}
 ev.need(all(not a.startswith('--') or a in allowed for a in argv),'UNREGISTERED_OPTION')
 ev.need(row['affinity_fk_steering']=='FALSE' and row['affinity_contact_guidance_update']=='FALSE' and row['affinity_physical_guidance_update']=='TRUE','GUIDANCE_FIELDS_DRIFT')
 hashes={'boltz2_original':row['original_boltz2_hash'],'main_original':row['source_original_hash'],
  'boltz2_overlay':row['source_model_hash'],'main_overlay':row['source_main_hash'],'trace_helper':row['trace_module_hash'],
  'launcher':ev.sha(root/'02_protocol_d_overlay/launch_protocol_d2.py'),
  'remap_module':row['remap_module_hash'],'featurizer_hook':row['featurizer_hook_hash'],
  'remap_observer':ev.sha(root/'02_protocol_d_overlay/d2_remap_provenance_observer.py')}
 pre=dict(job_id=job_id,manifest_sha256=ev.sha(root/ev.MANIFEST),input_yaml_sha256=row['input_yaml_hash'],authoritative_sdf_sha256=row['sdf_hash'],
  msa_binding=msa,source_hash_manifest_sha256=pkg_hash,verified_production_assets=assets,gate_a='PASS',authorization=auth)
 ctx=dict(job_id=job_id,cli=dict(argv=argv,input=str(ev.path(root,row['input_yaml'])),out_dir=str(ev.path(root,row['output_dir'])),seed=int(row['seed'])),
  source_hashes=hashes,preflight=pre,runtime=runtime,d2_binding=ev.binding(root,row))
 return row,ctx
def load_overlay(name,p):
 spec=importlib.util.spec_from_file_location(name,p);mod=importlib.util.module_from_spec(spec);sys.modules[name]=mod;spec.loader.exec_module(mod);return mod
def bind_execution(root,row,ctx):
 """No batches taken here. Same reviewed hook entry, installed before CLI."""
 root=Path(root);here=root/'02_protocol_d_overlay';sys.dont_write_bytecode=True
 ev.need('boltz.main' not in sys.modules and 'boltz.model.models.boltz2' not in sys.modules,'OVERLAY_ALREADY_IMPORTED')
 model=load_overlay('boltz.model.models.boltz2',here/'boltz2_overlay.py')
 main=load_overlay('boltz.main',here/'main_protocol_d.py')
 ev.need(main.Boltz2 is model.Boltz2,'MODEL_NOT_OVERLAY')
 import featurizer_d2_hook as hook
 import d2_remap_provenance_observer as observer
 observer.install(root,row,hook)
 hook.install_for_job(root,row)
 legacy.install_msa_guards(main,root,row)
 modules={n:importlib.import_module(n) for n in ('boltz','torch','numpy','rdkit')}
 modules.update(boltz_main=main,boltz2_loaded=model)
 ctx['runtime']=legacy.runtime_metadata(modules,legacy.distribution_versions())
 return main,ctx
def execute(job):
 row,ctx=gate_a(ROOT,job,mode='EXECUTE')
 main,ctx=bind_execution(ROOT,row,ctx)
 log=ev.path(ROOT,row['log_dir']);log.mkdir(parents=True,exist_ok=False)
 ev.exclusive_json(log/'GATE_A.json',ctx)
 os.environ['BOLTZ_AFFINITY_TRACE_JOB_ID']=row['job_id']
 os.environ['BOLTZ_AFFINITY_TRACE_ROOT']=str(ev.path(ROOT,row['trace_dir']))
 os.environ['BOLTZ_AFFINITY_TRACE_CONTEXT']=json.dumps(ctx,sort_keys=True)
 os.chdir(ROOT)
 main.cli.main(args=ctx['cli']['argv'],standalone_mode=False)
 ev.bind_completed_job(ROOT,row)
def main(argv=None):
 ap=argparse.ArgumentParser();ap.add_argument('--job-id',required=True);ap.add_argument('--static-preflight',action='store_true');a=ap.parse_args(argv)
 if a.static_preflight:
  row,ctx=gate_a(ROOT,a.job_id,mode='STATIC_PREFLIGHT');print(json.dumps({'GATE_A':'PASS','EXECUTION_AUTHORIZED':False,'job_id':row['job_id']}));return
 execute(a.job_id)
if __name__=='__main__':main()
