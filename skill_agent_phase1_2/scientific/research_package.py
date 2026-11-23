"""Deterministic local D2 package compiler. No execution, approval or networking.

Input science comes from a verified original package and the frozen source
selection. Pending grants remain false; missing runtime observations are HOLD.
"""
from copy import deepcopy
from datetime import datetime, timezone
import base64
import csv
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import subprocess
import sys
from uuid import UUID, uuid5, NAMESPACE_URL

from .contracts import canonical_json, digest, file_hash
from . import cloud_job_contract as contract
from .cloud_identity import execution_identity
from .cloud_preflight import scientific_key, preflight_job
from .cloud_deployment import DEPLOYMENT
from .cloud_ssh import submission_key
from .msa_reference import produce_msa_binding
from . import remote_boltz_wrapper as remote
from ..run_paths import guarded

RDKIT = Path(os.environ.get('ASSIGN_RDKIT_PYTHON', ''))
VALIDATION = '05_manifest/PROTOCOL_D2_VALIDATION_MANIFEST.csv'


def need(condition, reason):
    if not condition:raise ValueError(reason)


def stable(key, suffix):
    return str(uuid5(NAMESPACE_URL,'assign-root-compiler:'+key+':'+suffix))


def planned_identity(spec):
    """Inert naming only. Execution identity keeps its strict approval gate."""
    namespace=spec['execution_namespace'];identifier=UUID(namespace['id'])
    need(namespace['purpose']=='INDEPENDENT_VALIDATION' and str(identifier)==namespace['id'],
         'COMPILER_PLANNED_NAMESPACE_INVALID')
    key=scientific_key(spec)
    result={'job_id':'d2-'+key+'-iv-'+identifier.hex,'attempt_id':'attempt_0001','scientific_key':key}
    if spec['grant']['explicit_authorization']:
        need(execution_identity(spec)==result,'COMPILER_EXECUTION_IDENTITY_DRIFT')
    return result


def put(path, raw):
    path=guarded(Path(path));path.parent.mkdir(parents=True,exist_ok=True)
    if path.exists():need(path.read_bytes()==raw,'IMMUTABLE_COMPILER_FILE_CONFLICT')
    else:
        with path.open('xb') as stream:stream.write(raw)
    return {'name':path.name,'sha256':hashlib.sha256(raw).hexdigest(),'size_bytes':len(raw)}


def put_json(path,value):
    return put(path,canonical_json(value).encode('utf8'))


def chemical_observation(payload):
    """Fixed RDKit worker; 2D source graphs do not become 3D evidence."""
    from rdkit import Chem
    from .rdkit_properties import identity
    from .input_binding_audit import audit_molecular_input
    raw=base64.b64decode(payload['sdf_base64'],validate=True)
    mol,ident=identity(payload['smiles'],payload['full_inchikey'])
    audit=audit_molecular_input(payload['smiles'],raw,expected_inchikey=payload['full_inchikey'],
        expected_input_sha256=payload['input_sha256'])
    need(ident['stereo_status']=='AS_REPRESENTED' and ident['fragment_count']==1
         and audit['input_comparison']['status']=='MATCH','COMPILER_SOURCE_GRAPH_OR_STEREO_NOT_QUALIFIED')
    atoms=[{'atom_index':a.GetIdx(),'CIP':a.GetProp('_CIPCode')} for a in mol.GetAtoms() if a.HasProp('_CIPCode')]
    bonds=[]
    for b in mol.GetBonds():
        label=str(b.GetStereo()).removeprefix('STEREO')
        if label in {'E','Z'}:
            bonds.append({'bond_index':b.GetIdx(),'atoms':[b.GetBeginAtomIdx(),b.GetEndAtomIdx()],
                'CIP':label,'controls':list(b.GetStereoAtoms()),
                'elements':b.GetBeginAtom().GetSymbol()+'='+b.GetEndAtom().GetSymbol()})
    return {'identity':ident,'heavy_atom_count':mol.GetNumHeavyAtoms(),'stereo':{'explicit_R_S':atoms,'explicit_E_Z':bonds},
        'input_sha256':payload['input_sha256'],'input_comparison':audit['input_comparison'],
        'source_only':True,'new_prediction_performed':False}


def inspect_ligand(source, raw):
    rdkit=Path(os.environ.get('ASSIGN_RDKIT_PYTHON',str(RDKIT)))
    need(rdkit.is_absolute() and rdkit.is_file(),'COMPILER_EXISTING_RDKIT_RUNTIME_REQUIRED')
    payload={'smiles':source['canonical_isomeric_smiles'],'full_inchikey':source['full_inchikey'],
        'input_sha256':source['input_sha256'],'sdf_base64':base64.b64encode(raw).decode('ascii')}
    result=subprocess.run([str(rdkit),'-B','-m','skill_agent_phase1_2.scientific.research_package','--chemical-worker'],
        input=canonical_json(payload).encode(),capture_output=True,timeout=60,
        cwd=Path(__file__).resolve().parents[2],creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    need(result.returncode==0,'COMPILER_SOURCE_CHEMISTRY_WORKER_FAILED')
    observed=json.loads(result.stdout)
    need(observed['input_sha256']==source['input_sha256']
         and observed['identity']['full_inchikey']==source['full_inchikey'], 'COMPILER_SOURCE_CHEMISTRY_BINDING_DRIFT')
    return observed


def compile_package(*, folder, root, approval, run, task, source, sdf, target, original,
                    chemistry, runtime=None):
    """Build actual input files and a bounded draft or derived JobSpec.

    A current reviewed runtime is optional for preparation, never assumed from
    old Pilot flags. This function does not create an approval or activate it.
    """
    folder=guarded(Path(folder));package=folder/'package'
    need(hashlib.sha256(sdf).hexdigest()==source['input_sha256'],'COMPILER_SOURCE_SDF_DRIFT')
    old=original['spec'];policy=target['policy'];construct=target['construct'];mapping=target['mapping']
    need(digest(policy)==target['policy_sha256'] and construct['policy_sha256']==digest(policy),
         'COMPILER_TARGET_POLICY_DRIFT')
    if 'execution_seeds' in target:
        seeds=target['execution_seeds']
        need((original.get('prospective_input_draft') is True or original.get('prospective_reviewed_input') is True)
             and 'seeds' not in policy and seeds in ([17],[17,29,43]) and all(type(s) is int for s in seeds)
             and task['parameters']['seed'] in seeds,'COMPILER_FROZEN_EXECUTION_SEED_DRIFT')
        policy={**policy,'seeds':list(seeds)}
    files={}
    def add(name,raw):
        put(package/name,raw);files[name]={'name':name,'sha256':hashlib.sha256(raw).hexdigest(),'size_bytes':len(raw)}
    for name,expected in ({'02_protocol_d_overlay/'+name:remote.CORE_HASHES[key] for key,name in remote.CORE.items()} | remote.V2_HELPER_HASHES).items():
        raw=original['inputs'][name].read_bytes()
        need(hashlib.sha256(raw).hexdigest()==expected,'COMPILER_FROZEN_D2_SOURCE_DRIFT');add(name,raw)
    raw_msa,processed=target['raw_msa'],target['processed_msa']
    msa=produce_msa_binding(raw_msa,processed,query_sequence=construct['sequence'],
        expected_raw_sha256=target['raw_msa_sha256'],expected_reference_sha256=target['processed_msa_sha256'])
    msa['raw_relative_path']=contract.RAW_MSA_V2
    add(contract.RAW_MSA_V2,raw_msa.read_bytes());add('input/processed_msa.npz',processed.read_bytes())
    add('input/molecule.sdf',sdf)
    # JSON is a strict YAML subset and avoids interpolating molecular text.
    yaml={'version':1,'sequences':[{'protein':{'id':'A','msa':contract.RAW_MSA_V2,'sequence':construct['sequence']}},
        {'ligand':{'id':'B','smiles':source['canonical_isomeric_smiles']}}], 'properties':[{'affinity':{'binder':'B'}}]}
    add('input/input.yaml',canonical_json(yaml).encode())
    constraint={'user_pocket_contact':'NONE','automatic_chemistry':'D2_IDENTITY_REMAP',
        'd2_sources':policy['protocol']['source_hashes'],'molecule_sdf_sha256':source['input_sha256'],
        'mapping_sha256':digest(mapping),'runtime_consumption':'NOT_YET_GENERATED','new_prediction_performed':False}
    draft=original.get('prospective_input_draft') is True
    reviewed=original.get('prospective_reviewed_input') is True
    need(not draft or approval['status']=='PENDING' and runtime is None,'PROSPECTIVE_DRAFT_CANNOT_AUTHORIZE_EXECUTION')
    need(not reviewed or not draft and runtime is not None and approval['status']=='APPROVED' and
         approval['decision'].get('explicit_resource_authorization') is True,'PROSPECTIVE_REVIEWED_RUNTIME_AND_PERMIT_REQUIRED')
    new_input=draft or reviewed
    original_constraint=None if new_input else original['inputs']['input/constraint-binding.json'].read_bytes()
    if original_constraint is not None and json.loads(original_constraint)==constraint:
        constraint_raw=original_constraint  # Required for strict original-seed reuse.
    else:constraint_raw=canonical_json(constraint).encode()
    add('input/constraint-binding.json',constraint_raw)
    authorized=(approval['status']=='APPROVED' and approval['decision'].get('explicit_resource_authorization') is True)
    scope=approval['scope'];namespace={'purpose':'INDEPENDENT_VALIDATION','id':str(run['id'])}
    origin='SCOPE' if new_input else 'ROOT'
    executor='ASSIGN_'+origin+'_'+str(root['id']).replace('-','')
    grant={'grant_id':origin+'-'+str(root['id'])+'-'+str(task['id']), 'explicit_authorization':authorized,
        'backend_id':'OPERATOR_EXISTING_BOLTZ','executor':executor,'expires_at':scope.get('expires_at'),
        'cost_mode':contract.INSTANCE_TIME_MODE,'max_jobs':1,'max_cost':None,'currency':None,'max_seconds':14400,
        'instance_time_accepted':authorized,'existing_instance_only':True,'existing_instance_host':DEPLOYMENT.host_alias,
        'new_instance_authorized':False,'instance_shutdown_authorized':False,'max_scientific_retries':0,
        'includes_model_loading':True,'cancellation_authorized':authorized,
        'authorization_artifact_sha256':root['contract_sha256'],'run_id':str(run['id']),
        'execution_namespace':namespace,'scientific_keys':[]}
    environment={**deepcopy(old['environment']),'status':'CURRENT_ATTESTATION_REQUIRED' if draft else 'HISTORICAL_VERIFIED_NOT_CURRENT'}
    telemetry=deepcopy(old['resource_telemetry']);profile=deepcopy(old['execution_profile'])
    registration={'production_enabled':False,'transport_qualified':False,
        'read_only_verification_status':'CURRENT_REVIEWED_RUNTIME_REQUIRED'}
    if runtime:
        environment=deepcopy(runtime['environment']);telemetry=deepcopy(runtime['resource_telemetry'])
        profile=deepcopy(runtime['execution_profile']);registration=deepcopy(runtime['registration'])
    if task['parameters'].get('independent_execution_id') and task['parameters']['seed']==17:
        from .resource_policy import bounded_profile
        profile=bounded_profile(profile['gpu_uuid'])
    need(profile['global_concurrency']==profile['physical_gpu_concurrency']==1,'COMPILER_SINGLE_GPU_CONCURRENCY_REQUIRED')
    stereo=chemistry['stereo']
    if (not new_input and source['full_inchikey']==old['molecule']['inchikey'] and source['input_sha256']==old['molecule']['sdf_sha256']
            and source['canonical_isomeric_smiles']==old['molecule']['isomeric_smiles']):stereo=deepcopy(old['molecule']['stereo'])
    spec={'job_contract_version':contract.VERSION,'execution_namespace':namespace,
        'molecule':{'molecule_id':source['molecule_id'],'isomeric_smiles':source['canonical_isomeric_smiles'],
            'inchikey':source['full_inchikey'],'sdf_sha256':source['input_sha256'],'stereo':stereo,
            'identity_registry_sha256':source['identity_hash']},
        'target':{'accession':policy['accession'],'isoform':policy['isoform'],'sequence_sha256':policy['canonical_sequence_sha256']},
        'construct':deepcopy(construct),'mapping_manifest':deepcopy(mapping),'mapping_sha256':digest(mapping),
        'policy_sha256':digest(policy),'binding_region':deepcopy(target['binding_region']),
        'seed':task['parameters']['seed'],'protocol':deepcopy(old['protocol']),'msa':msa,'templates':{'mode':'NONE'},
        'constraints':{'user_pocket_contact':'NONE','status':'BOUND','manifest_sha256':files['input/constraint-binding.json']['sha256']},
        'model_weights':deepcopy(old['model_weights']),'d2_sources':policy['protocol']['source_hashes'],
        'environment':environment,'resource_telemetry':telemetry,'execution_profile':profile,
        'grant':grant,'executor':executor,
        'budget':{'cost_mode':contract.INSTANCE_TIME_MODE,'estimated_cost':None,'estimated_seconds':14400,'currency':None}}
    need(spec['d2_sources']==old['d2_sources'],'COMPILER_FROZEN_PROTOCOL_CANNOT_CHANGE')
    if task['parameters'].get('independent_execution_id'):
        spec['independent_execution']={k:task['parameters'][k] for k in (
            'independent_execution_id','independent_contract_sha256','independent_selection_sha256',
            'research_root_id','execution_track','query_provenance','formal_optimization_ready',
            'original_pocket_reproduction_status')}
    key=scientific_key(spec);grant['scientific_keys']=[key]
    identity=planned_identity(spec);remote_job=PurePosixPath(DEPLOYMENT.job_root)/identity['job_id']/'attempt_0001'
    spec['output_directory']=str(remote_job/'outputs')
    if new_input:
        row={'protocol':'D2_IDENTITY_CONSTRAINT_REMAP','msa_binding_status':'FROZEN_EXPLICIT',
             'msa_remote_generation_allowed':'NO',**remote.CORE_HASHES}
    else:
        row=next(csv.DictReader(io.StringIO(original['inputs'][VALIDATION].read_text(encoding='utf-8-sig'))))
    start,end=construct['segments'][0]
    row.update(job_id=identity['job_id'],compound=source['molecule_id'],target_accession=policy['accession'],
        canonical_start=str(start),canonical_end=str(end),protein_length=str(len(construct['sequence'])),
        seed=str(spec['seed']),input_record_id='input',input_yaml='input/input.yaml',authoritative_sdf='input/molecule.sdf',
        frozen_isomeric_smiles=source['canonical_isomeric_smiles'],expected_inchikey=source['full_inchikey'],
        expected_explicit_R_S=canonical_json(stereo['explicit_R_S']),expected_explicit_E_Z=canonical_json(stereo['explicit_E_Z']),
        expected_stereo=canonical_json({**stereo,'unspecified':[]}),explicit_R_S=canonical_json(stereo['explicit_R_S']),
        explicit_E_Z=canonical_json(stereo['explicit_E_Z']),source_registry_sha256=source['identity_hash'],
        protein_sequence_sha256=construct['sequence_sha256'],input_yaml_hash=files['input/input.yaml']['sha256'],
        sdf_hash=source['input_sha256'],raw_msa_relative_path=contract.RAW_MSA_V2,raw_msa_sha256=msa['raw_sha256'],
        raw_msa_source_B_sha256=msa['raw_sha256'],frozen_raw_msa=contract.RAW_MSA_V2,frozen_raw_msa_sha256=msa['raw_sha256'],
        processed_msa_reference_path='input/processed_msa.npz',processed_msa_reference_sha256=msa['processed_reference_sha256'],
        output_dir='outputs',trace_dir=remote.frozen_trace_directory(identity['job_id']),provenance_dir='provenance',log_dir='logs',
        expected_argv_json=canonical_json(remote.single_boltz_argv(remote_job,spec['seed'])),
        execution_authorized='YES' if authorized else 'NO_PENDING_ROOT_APPROVAL',status='NOT_STARTED',
        baseline_job_id='',baseline_output_dir='',preaffinity_relative_path='',
        raw_model_relative_path='boltz_results_input/predictions/input/input_model_0.cif',
        affinity_relative_path='boltz_results_input/predictions/input/affinity_input.json',
        processed_mol_relative_path='boltz_results_input/processed/mols/input.pkl')
    output=io.StringIO(newline='');writer=csv.DictWriter(output,fieldnames=list(row),lineterminator='\n')
    writer.writeheader();writer.writerow(row);add(VALIDATION,output.getvalue().encode())
    manifest=[files[name] for name in sorted(files)]
    approval_id=stable(str(folder),'planned-approval')
    entry=contract.make_entry(spec,run_id=run['id'],task_id=task['id'],execution_id=task['execution_id'],
        node_key=task['node_key'],stage=task['parameters']['stage'],registered_molecule_id=task['parameters']['molecule_id'],
        chemical_identity=source['identity'],scientific_key=key,input_manifest_sha256=digest(manifest),
        approval_id=approval_id,policy_registration_id=target['policy_registration_id'],policy_version=target['policy_version'])
    return {'folder':folder,'package':package,'spec':spec,'input_files':manifest,'entry':entry,
        'registration':registration,'target_policy':policy,'source':source,'runtime_present':runtime is not None}


def finish_batch(jobs, *, run, batch_id, reused_first_seeds=(), completed_first_seed=None,
                 verified_offline_observation=False):
    from ..backend.cloud_runtime import ResolvedCloudJob
    from .cloud_stage import prepare_batch_job_staging
    entries=[j['entry'] for j in jobs]
    if completed_first_seed:
        # Reference the exact original entry only. Never mutate/re-emit its
        # spec, grant or registration with this new phase's batch hash.
        entries=[completed_first_seed['entry'],*entries]
    batch=contract.make_batch(run_id=run['id'],research_id=run['research_id'],source_manifest_sha256=run['source_manifest_sha256'],
        batch_id=batch_id,jobs=entries,max_cost_cny=None,max_seconds=14400*len(entries),
        cost_mode=contract.INSTANCE_TIME_MODE,reused_first_seeds=reused_first_seeds)
    reports=[]
    for job in jobs:
        spec=job['spec'];spec['grant']['batch_manifest_sha256']=digest(batch)
        reg=job['registration'];entry=job['entry'];identity=planned_identity(spec)
        reg.update(batch_manifest=batch,batch_task_id=entry['task_id'],target_policy=job['target_policy'],
            target_policy_sha256=spec['policy_sha256'],input_files=job['input_files'],input_manifest_sha256=digest(job['input_files']),
            cost_mode=contract.INSTANCE_TIME_MODE,batch_contract_module_sha256=file_hash(contract.__file__),
            wrapper_sha256=file_hash(remote.__file__),approved_spec_sha256=digest(spec),
            approved_submission_key=submission_key(identity),package_artifacts={f['name']:f['sha256'] for f in job['input_files']},
            backend_id=spec['grant']['backend_id'],executor=spec['executor'],
            authorization_artifact_sha256=spec['grant']['authorization_artifact_sha256'],existing_instance_host=DEPLOYMENT.host_alias)
        binding=ResolvedCloudJob(spec,job['package'],tuple(job['input_files']),entry['approval_id'],batch,job['target_policy'])
        if reused_first_seeds:
            reuse=contract.reused_first_seed(batch,entry)
            if reuse:
                reg['first_seed_gate_receipt']={'batch_manifest_sha256':digest(batch),'run_id':batch['run_id'],
                    **reuse['original_binding'],'original_run_id':reuse['original_run_id'],
                    'scientific_contract_sha256':reuse['scientific_contract_sha256'],'artifacts':reuse['artifacts'],
                    'scope':'REGISTERED_CROSS_RUN_SEED_REUSE','scientific_status':'ELIGIBLE','mode':'REGISTERED_PRODUCTION','status':'PASS'}
        if completed_first_seed:
            first=completed_first_seed['entry'];phase=completed_first_seed['binding']
            reg['first_seed_gate_receipt']={'batch_manifest_sha256':digest(batch),'run_id':batch['run_id'],
                'job_id':first['job_id'],'scientific_key':first['scientific_key'],'scientific_status':'ELIGIBLE',
                'mode':'REGISTERED_PRODUCTION','status':'PASS','qc_artifact_sha256':phase['qc']['sha256']}
        checked_at=None
        if verified_offline_observation:
            # This report belongs to the immutable local package. Staging and the
            # original D2 Worker each obtain a distinct live observation.
            checked_at=datetime.fromisoformat(spec['resource_telemetry']['observed_at'])
            expiry=datetime.fromisoformat(spec['grant']['expires_at'])
            need(job['runtime_present'] and checked_at.tzinfo and expiry.tzinfo
                 and reg['observed_at']==spec['resource_telemetry']['observed_at']
                 and checked_at<=datetime.now(timezone.utc)<expiry,'SIGNED_OFFLINE_PACKAGE_WINDOW_INVALID')
        preflight=preflight_job(spec,reg,target_policy=job['target_policy'],now=checked_at)
        reasons=[];staging={'status':'HOLD','network_performed':False,'execution_authorized':False}
        if not spec['grant']['explicit_authorization']:reasons.append('EXPLICIT_ROOT_RESOURCE_APPROVAL_REQUIRED')
        if not job['runtime_present']:reasons.append('CURRENT_REVIEWED_RUNTIME_ATTESTATION_REQUIRED')
        if spec['seed']!=17 and not reused_first_seeds and not completed_first_seed:reasons.append('REGISTERED_FIRST_SEED_QC_REQUIRED')
        if preflight['status']!='PASS':reasons.append('EXACT_PRODUCTION_PREFLIGHT_NOT_PASSED')
        if not reasons:
            try:
                staged=prepare_batch_job_staging(binding,reg)
                put_json(job['folder']/'OFFLINE_STAGING.json',staged)
                staging={'status':'OFFLINE_PAYLOAD_PREPARED','payload_sha256':staged['payload_sha256'],
                    'network_performed':False,'execution_authorized':False}
            except ValueError:reasons.append('EXACT_OFFLINE_STAGING_PREFLIGHT_NOT_PASSED')
        put_json(job['folder']/'JOB_SPEC.json',spec);put_json(job['folder']/'INPUT_MANIFEST.json',job['input_files'])
        put_json(job['folder']/'BATCH_MANIFEST.json',batch);put_json(job['folder']/'REGISTRATION.LOCAL_ONLY.json',reg)
        # checked_at is observation time; exclude it from immutable preparation.
        preflight={k:v for k,v in preflight.items() if k!='checked_at'}
        put_json(job['folder']/'PREFLIGHT.json',preflight)
        reports.append({'task_id':entry['task_id'],'seed':spec['seed'],'job_id':identity['job_id'],
            'job_spec_sha256':digest(spec),'input_manifest_sha256':digest(job['input_files']),
            'batch_manifest_sha256':digest(batch),'planned_approval_id':entry['approval_id'],
            'package':str(job['package']),'job_spec':str(job['folder']/'JOB_SPEC.json'),
            'status':'HOLD' if reasons else 'LOCAL_PACKAGE_READY_NOT_ACTIVATED','hold_reasons':sorted(set(reasons)),
            'staging':staging,'new_prediction_performed':False,'execution_authorized':False})
    return reports


if __name__=='__main__':
    need(sys.argv[1:]==['--chemical-worker'],'FIXED_CHEMICAL_WORKER_ONLY')
    print(canonical_json(chemical_observation(json.load(sys.stdin))))
