"""Compile an exact frozen prospective slot on CPU. A draft cannot authorize transport."""
import csv
import json
from pathlib import PurePosixPath
from uuid import UUID

from fastapi import HTTPException

from .artifacts import artifact_path, register, verified_bytes
from .candidate_selection import require
from .cloud_runtime import CloudDisabled, ResolvedCloudJob, verify_input_package
from .config import PLATFORM_ROOT, PROJECT
from .db import json_value
from .external_handoffs import Strict, registered_molecule, identity_blockers
from .independent_target_registry import artifact
from .optimization_portfolio import validate_child_job
from .prospective_protocols import load_frozen, ProtocolFreeze, _reviewed_protocol
from .structure_exports import get_export, export_sdf
from ..scientific import remote_boltz_wrapper as wrapper
from ..scientific.cloud_deployment import DEPLOYMENT
from ..scientific.contracts import ScientificError, digest, file_hash, sequence_hash
from ..scientific.msa_binding import validate_msa_binding
from ..scientific.research_package import VALIDATION, compile_package, inspect_ligand, planned_identity, put_json


class PackageInputs(Strict):
    construct_artifact_id: UUID
    structure_export_id: UUID


def _context(conn,rid,pid,run_id,task_id):
    from .prospective_execution import _scope
    scope=_scope(conn,rid,pid,run_id)
    run=conn.execute('SELECT * FROM runs WHERE id=%s',(run_id,)).fetchone()
    task=conn.execute("SELECT * FROM tasks WHERE id=%s AND run_id=%s AND kind='d2'",(task_id,run_id)).fetchone()
    frozen=load_frozen(conn,rid,pid)
    seeds=({'VALIDATION':[17],'RESEARCH':[17,29,43]}).get(frozen['mode'])
    require(task and seeds and frozen['seeds']==seeds and task['parameters'].get('seed') in seeds,
            'PROSPECTIVE_FROZEN_D2_SLOT_REQUIRED')
    mol=registered_molecule(conn,rid,task['parameters']['registry_molecule_id'])
    require(not identity_blockers(conn,mol) and any(s['seed']==task['parameters']['seed'] and s['molecule_id']==str(mol['id'])
            and s['identity_hash']==mol['identity']['identity_hash'] for s in scope['scope']['slots']),
            'PROSPECTIVE_PREPARATION_MOLECULE_DRIFT')
    return scope,run,task,mol,frozen


def _json_candidates(conn,rid,kinds,expected):
    rows=conn.execute("""SELECT a.* FROM artifacts a JOIN runs r ON r.id=a.run_id
        WHERE r.research_id=%s AND a.kind=ANY(%s) AND a.size_bytes<=4194304 ORDER BY a.id""",(rid,kinds)).fetchall()
    for row in rows:
        try:
            content=json.loads(verified_bytes(row))
        except (UnicodeDecodeError,json.JSONDecodeError):
            continue
        if isinstance(content,dict) and digest(content)==expected:
            yield row,content


def package_inputs(conn,rid,pid,run_id,task_id):
    scope,_,_,mol,frozen=_context(conn,rid,pid,run_id,task_id)
    constructs=[{'id':str(a['id']),'name':PurePosixPath(a['relative_path']).name} for a,_ in _json_candidates(
        conn,rid,['TARGET_CONSTRUCT','PROSPECTIVE_SCIENTIFIC_INPUT'],frozen['construct_sha256'])]
    structures=[{'id':str(r['id']),'name':mol['external_id']+' · '+r['manifest_sha256'][:8]} for r in conn.execute(
        """SELECT id,manifest_sha256 FROM structure_exports WHERE research_id=%s AND molecule_id=%s
        AND status='READY_FOR_MANUAL_UPLOAD' AND manifest->'molecule_identity'->>'identity_hash'=%s ORDER BY created_at,id""",
        (rid,mol['id'],mol['identity']['identity_hash'])).fetchall()]
    reasons=[]
    if conn.execute('SELECT 1 FROM external_jobs WHERE task_id=%s',(task_id,)).fetchone():
        reasons.append('PROSPECTIVE_EXISTING_JOB_RECONCILE_OR_REUSE')
    if scope['scope']['limits']['per_job_seconds']!=14400:
        reasons.append('EXACT_INSTANCE_REQUIRES_14400_SECOND_SLOT')
    if not constructs: reasons.append('REGISTER_MATCHING_CONSTRUCT_PLAN')
    if not structures: reasons.append('REGISTER_QUALIFIED_LIGAND_SDF')
    if constructs:
        first=conn.execute('SELECT * FROM artifacts WHERE id=%s',(constructs[0]['id'],)).fetchone()
        try:
            _native_policy(conn,rid,frozen,json.loads(verified_bytes(first)))
        except HTTPException as exc:
            reasons.append(exc.detail)
    return {'constructs':constructs,'structures':structures,'hold_reasons':reasons,'execution_authorized':False}


def _native_policy(conn,rid,frozen,construct):
    reviewed=conn.execute('SELECT policy FROM target_policies WHERE id=%s',(frozen['reviewed_policy_id'],)).fetchone()['policy']
    pin=reviewed.get('cloud_policy_binding')
    if pin:
        row=conn.execute("""SELECT * FROM target_policies WHERE id=%s AND target_accession=%s AND status='APPROVED'
            AND policy->>'research_id'=%s""",(pin['id'],frozen['accession'],str(rid))).fetchone()
        require(row and digest(row['policy'])==pin['sha256']==construct['policy_sha256'],
                'PROSPECTIVE_PHYSICAL_TARGET_POLICY_MISMATCH')
        return row['id'],row['version'],row['policy']
    for row,policy in _json_candidates(conn,rid,['TARGET_NATIVE_POLICY','PROSPECTIVE_SCIENTIFIC_INPUT'],construct['policy_sha256']):
        # An input artifact is suitable for offline compilation only. It never
        # substitutes for an independently reviewed physical runtime policy.
        return 'draft-policy-'+str(row['id']),'draft',policy
    raise HTTPException(409,'REGISTER_MATCHING_NATIVE_TARGET_POLICY')


def execution_policy(native, frozen):
    """A structural policy may predate cloud seed fields. Keep its registered bytes intact."""
    seeds=frozen['seeds']
    expected={'VALIDATION':[17],'RESEARCH':[17,29,43]}.get(frozen['mode'])
    require(expected is not None and seeds==expected and all(type(s) is int for s in seeds),
            'FROZEN_PROTOCOL_SEED_SET_REQUIRED')
    if 'seeds' in native:
        registered=native['seeds']
        require(isinstance(registered,list) and all(type(s) is int for s in registered)
                and set(seeds)<=set(registered),'NATIVE_POLICY_SEED_SCOPE_MISMATCH')
        return native
    return {**native,'seeds':list(seeds)}


def verify_compiled_slot(job, frozen, seed):
    """Check the serialized CPU package before READY, using the execution consumer's rules."""
    spec, policy = job['spec'], job['target_policy']
    seeds = policy.get('seeds')
    require(isinstance(seeds,list) and all(type(s) is int for s in seeds)
            and set(frozen['seeds']).issubset(seeds) and seed in frozen['seeds']
            and type(spec.get('seed')) is int and spec['seed']==seed
            and digest(policy)==spec['policy_sha256'], 'COMPILED_SLOT_NATIVE_POLICY_DRIFT')
    try:
        verify_input_package(ResolvedCloudJob(spec,job['package'],tuple(job['input_files']),job['entry']['approval_id']))
    except (CloudDisabled, OSError):
        raise HTTPException(409,'COMPILED_SLOT_INPUT_FILES_DRIFT') from None
    try:
        validate_msa_binding(spec['msa'],frozen['construct_sequence_sha256'])
    except ScientificError:
        raise HTTPException(409,'COMPILED_SLOT_MSA_BINDING_DRIFT') from None
    identity = planned_identity(spec)
    remote_job = PurePosixPath(DEPLOYMENT.job_root)/identity['job_id']/identity['attempt_id']
    hashes = {f['name']:f['sha256'] for f in job['input_files']}
    require(VALIDATION in hashes,'COMPILED_SLOT_EXECUTABLE_MANIFEST_MISSING')
    try:
        with (job['package']/VALIDATION).open(encoding='utf-8-sig', newline='') as stream:
            rows = list(csv.DictReader(stream, strict=True))
    except (ValueError, csv.Error, OSError):
        raise HTTPException(409,'COMPILED_SLOT_EXECUTABLE_MANIFEST_DRIFT') from None
    require(len(rows)==1,'COMPILED_SLOT_ONE_MANIFEST_ROW_REQUIRED')
    row = rows[0]
    expected = {
        'job_id': identity['job_id'], 'seed': str(seed), 'compound':spec['molecule']['molecule_id'],
        'target_accession': frozen['accession'], 'protein_sequence_sha256':frozen['construct_sequence_sha256'],
        'sdf_hash':spec['molecule']['sdf_sha256'], 'input_yaml_hash':hashes.get('input/input.yaml'),
        'raw_msa_sha256':spec['msa']['raw_sha256'], 'processed_msa_reference_sha256':spec['msa']['processed_reference_sha256'],
        'execution_authorized':'YES' if spec['grant']['explicit_authorization'] else 'NO_PENDING_ROOT_APPROVAL',
    }
    try:
        argv=json.loads(row.get('expected_argv_json') or '')
    except (ValueError, RecursionError):
        raise HTTPException(409,'COMPILED_SLOT_EXECUTABLE_MANIFEST_DRIFT') from None
    require(all(row.get(k)==value for k,value in expected.items())
            and spec['output_directory']==str(remote_job/'outputs')
            and argv==wrapper.single_boltz_argv(remote_job,seed),
            'COMPILED_SLOT_EXECUTABLE_MANIFEST_DRIFT')
    require(hashes.get('input/molecule.sdf')==expected['sdf_hash']
            and hashes.get(spec['msa']['raw_relative_path'])==expected['raw_msa_sha256']
            and hashes.get('input/processed_msa.npz')==expected['processed_msa_reference_sha256'],
            'COMPILED_SLOT_SCIENTIFIC_FILE_BINDING_DRIFT')
    try:
        wrapper.trace_environment(job['package'],row,{})
    except (wrapper.WrapperCheckError, OSError):
        raise HTTPException(409,'COMPILED_SLOT_TRACE_CONTRACT_DRIFT') from None


def compile_local(conn,rid,pid,run_id,task_id,request,*,reviewed=None):
    scope,run,task,mol,frozen=_context(conn,rid,pid,run_id,task_id)
    conn.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',('prospective-input-package:'+str(task_id),))
    require(not conn.execute("SELECT 1 FROM external_jobs WHERE task_id=%s",(task_id,)).fetchone(),
            'PROSPECTIVE_EXISTING_JOB_RECONCILE_OR_REUSE')
    require(scope['scope']['limits']['per_job_seconds']==14400 and scope['scope']['limits']['gpu_seconds']>=14400,
            'EXACT_INSTANCE_REQUIRES_14400_SECOND_SLOT')
    review=ProtocolFreeze(reviewed_target_policy_id=frozen['reviewed_policy_id'],
        reviewed_policy_sha256=frozen['reviewed_policy_sha256'],mode=frozen['mode'])
    require(_reviewed_protocol(conn,rid,review)==frozen,'PROSPECTIVE_PREPARATION_REVIEW_DRIFT')
    constructs=_json_candidates(conn,rid,['TARGET_CONSTRUCT','PROSPECTIVE_SCIENTIFIC_INPUT'],frozen['construct_sha256'])
    construct=next((c for a,c in constructs if str(a['id'])==str(request.construct_artifact_id)),None)
    require(construct,'REGISTER_MATCHING_CONSTRUCT_PLAN')
    native_id,native_version,policy=_native_policy(conn,rid,frozen,construct)
    if reviewed:
        require(not native_id.startswith('draft-policy-'),'INDEPENDENT_REGISTERED_NATIVE_TARGET_POLICY_REQUIRED')
    executable=execution_policy(policy,frozen)
    if executable is not policy and not native_id.startswith('draft-policy-'):
        # The reviewer/owner approved the original native policy AND froze this seed protocol.
        # Give their exact composition its own identity; never change either source row.
        native_id='prospective-execution-'+digest(executable)
        native_version='1.0'
        conn.execute("""INSERT INTO target_policies(id,version,target_accession,status,policy)
            VALUES(%s,%s,%s,'APPROVED',%s) ON CONFLICT(id) DO NOTHING""",
            (native_id,native_version,frozen['accession'],json_value(executable)))
        saved=conn.execute('SELECT * FROM target_policies WHERE id=%s',(native_id,)).fetchone()
        require(saved['policy']==executable and saved['status']=='APPROVED' and saved['version']==native_version
                and saved['target_accession']==frozen['accession'],'REGISTERED_EXECUTION_POLICY_DRIFT')
    structure=get_export(conn,request.structure_export_id,rid,mol['id'])
    require(structure['manifest']['molecule_identity']==mol['identity'],'PROSPECTIVE_LIGAND_EXPORT_IDENTITY_DRIFT')
    sdf=export_sdf(conn,structure)
    pins=frozen['source_bindings']
    items={k:artifact(conn,rid,pins[k]) for k in ('mapping','d2_protocol','msa_raw','msa_processed','uniprot')}
    mapping=json.loads(items['mapping'][1])
    protocol=json.loads(items['d2_protocol'][1])
    sequence=json.loads(items['uniprot'][1])['sequence']['value']
    start,end=frozen['segments'][0]
    require(construct.get('target')==policy.get('accession')==frozen['accession']
        and construct.get('isoform')==policy.get('isoform')==frozen['isoform']
        and construct.get('scientific_status')=='ELIGIBLE' and construct.get('approved') is True
        and construct.get('classification') in {'A','B'} and not construct.get('issues')
        and construct.get('segments')==frozen['segments']
        and construct.get('sequence')==sequence[start-1:end]
        and construct.get('sequence_sha256')==frozen['construct_sequence_sha256']
        and construct.get('canonical_sequence_sha256')==policy.get('canonical_sequence_sha256')==sequence_hash(sequence)
        and policy.get('protocol',{}).get('source_hashes')==protocol['source_hashes'],
        'PHYSICAL_COMPUTATIONAL_POLICY_CONSTRUCT_OR_PROTOCOL_DRIFT')
    anchors=policy.get('anchors',[])
    require(anchors and sorted(r['canonical'] for r in anchors)==sorted(frozen['binding_region'])
        and all(r['aa']==sequence[r['canonical']-1] for r in anchors),'REVIEWED_COMPUTATIONAL_ANCHORS_REQUIRED')
    if construct['classification']=='A':
        require(policy.get('formal_construct',{}).get('segments')==frozen['segments']
            and policy['formal_construct'].get('sequence_sha256')==construct['sequence_sha256'],'FORMAL_CONSTRUCT_POLICY_DRIFT')
    source={**mol['identity'],'identity':mol['identity'],'molecule_id':mol['external_id'],'input_sha256':structure['manifest']['file']['sha256']}
    chemistry=inspect_ligand(source,sdf)
    require(chemistry['identity']['canonical_isomeric_smiles']==source['canonical_isomeric_smiles']
            and chemistry['input_comparison']['status']=='MATCH','PROSPECTIVE_INPUT_CHEMISTRY_MISMATCH')
    target={'policy':policy,'policy_sha256':digest(policy),'policy_registration_id':native_id,'policy_version':native_version,
        'construct':construct,'mapping':mapping,'binding_region':{'scope':'REGISTERED_COMPUTATIONAL_ANCHORS',
        'pocket_status':'UNKNOWN','required_residues':anchors},'raw_msa':artifact_path(items['msa_raw'][0]),
        'processed_msa':artifact_path(items['msa_processed'][0]),'raw_msa_sha256':pins['msa_raw']['sha256'],
        'processed_msa_sha256':pins['msa_processed']['sha256']}
    if executable is not policy:
        target['execution_seeds']=executable['seeds']
    base=(PROJECT/DEPLOYMENT.source_assets_manifest).parents[1]
    original={'prospective_input_draft':True,'inputs':{k:base/k for k in
        [*wrapper.V2_HELPER_HASHES,*['02_protocol_d_overlay/'+name for name in wrapper.CORE.values()]]},
        'spec':{'environment':{},'resource_telemetry':{},'execution_profile':{'validated':False,
            'global_concurrency':1,'physical_gpu_concurrency':1},'protocol':protocol,
            'model_weights':protocol['model']['weights'],'d2_sources':policy['protocol']['source_hashes']}}
    selectors={'construct_artifact_id':str(request.construct_artifact_id),'structure_export_id':str(request.structure_export_id)}
    fingerprint=digest({'scope':digest(scope['scope']),'task_id':str(task_id),'inputs':selectors,
            'source_manifest_sha256':run['source_manifest_sha256'],'compiler':file_hash(__file__),
            'package_compiler':file_hash(compile_package.__code__.co_filename),'runtime_review':reviewed['pin'] if reviewed else None})
    folder=PLATFORM_ROOT/'prospective_packages'/fingerprint
    pending={'status':'PENDING','decision':{},'scope':{}}
    if reviewed:
        original['prospective_input_draft']=False
        original['prospective_reviewed_input']=True
    job=compile_package(folder=folder,root={'id':scope['id'],'contract_sha256':reviewed['permit_sha256'] if reviewed else digest(scope['scope'])},
        approval=reviewed['permit'] if reviewed else pending,run=run,task=task,source=source,sdf=sdf,
        target=target,original=original,chemistry=chemistry,runtime=reviewed['runtime'] if reviewed else None)
    seed=task['parameters']['seed']
    validate_child_job(job['spec'],mol['identity'],frozen,mapping,frozen['seeds'],seed)
    verify_compiled_slot(job,frozen,seed)
    if reviewed:
        return job
    require(job['spec']['grant']['explicit_authorization'] is False,'LOCAL_ONLY_PACKAGE_REQUIRED')
    receipt={'schema_version':'ProspectiveLocalInputPackage.v1','status':'LOCAL_PACKAGE_PREPARED','research_id':str(rid),
        'policy_id':pid,'run_id':str(run_id),'task_id':str(task_id),'seed':seed,'input_count':len(job['input_files']),
        'job_spec_sha256':digest(job['spec']),'input_manifest_sha256':digest(job['input_files']),
        'inputs':selectors,'source_bindings':pins,'construct_sha256':digest(construct),
        'native_policy_sha256':digest(policy),'execution_policy_sha256':digest(executable),
        'execution_authorized':False,'remote_staged':False,
        'gpu_jobs_created':0,'new_prediction_performed':False,'resource_observation':None,
        'next_required':'REVIEWED_EXACT_RUNTIME_RESOURCE_GRANT_AND_STAGING'}
    for name,value,kind in [('DRAFT_JOB_SPEC.json',job['spec'],'PROSPECTIVE_DRAFT_JOB_SPEC'),
                            ('INPUT_MANIFEST.json',job['input_files'],'PROSPECTIVE_LOCAL_INPUT_MANIFEST'),
                            ('PACKAGE_RECEIPT.json',receipt,'PROSPECTIVE_LOCAL_INPUT_PACKAGE')]:
        path=folder/name
        put_json(path,value)
        row=register(conn,run_id,task['execution_id'],path,kind)
    return {**receipt,'artifact_id':str(row['id'])}
