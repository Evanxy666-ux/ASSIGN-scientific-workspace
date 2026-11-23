"""Pure exact-batch v2 contract shared with the standalone wrapper.

Standard library only: the same reviewed bytes may be staged beside a new
per-job wrapper. No network, filesystem access, model, approval, or sampling.
"""
from copy import deepcopy
from decimal import Decimal, InvalidOperation
import hashlib
import json
import re
from uuid import UUID

VERSION = 'assign.cloud_exact_batch.v2'
COST_MODE = 'EXACT_BATCH_COST_CAPPED_V2'
INSTANCE_TIME_MODE = 'EXACT_BATCH_INSTANCE_TIME_ACCEPTED'
SEEDS = (17, 29, 43)
RAW_MSA_V2 = '04_inputs/frozen_msa/target_raw.csv'


class BatchContractError(ValueError):
    pass


def need(condition, code):
    if not condition:
        raise BatchContractError(code)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'),
        ensure_ascii=False, allow_nan=False).encode('utf8')).hexdigest()


def sha(value):
    return isinstance(value, str) and re.fullmatch('[a-f0-9]{64}', value) is not None


def uuid(value):
    try:
        return isinstance(value, str) and str(UUID(value)) == value
    except (ValueError, TypeError, AttributeError):
        return False


def amount(value):
    try:
        need(type(value) in (int, float, str), 'BATCH_FINITE_POSITIVE_AMOUNT_REQUIRED')
        number = Decimal(str(value))
        need(number.is_finite() and number > 0, 'BATCH_FINITE_POSITIVE_AMOUNT_REQUIRED')
        return number
    except (InvalidOperation, ValueError):
        raise BatchContractError('BATCH_FINITE_POSITIVE_AMOUNT_REQUIRED') from None


def unsigned_spec(spec):
    # Bind science, target, inputs, environment identity, and budget immutably.
    # Resource observations are refreshed per activation stage; they remain
    # bound by the complete JobSpec hash in that job's new exact database
    # approval and remote registration, plus the 300-second preflight gate.
    result = deepcopy(spec)
    result.get('grant', {}).pop('batch_manifest_sha256', None)
    result.pop('resource_telemetry',None)
    return result


def seed_reuse_sha256(spec):
    """Exact scientific comparison across seeds; labels/paths/grants confer no reuse."""
    fields = ('policy_sha256','binding_region','protocol','templates','constraints','model_weights','d2_sources')
    value = {key:spec[key] for key in fields}
    for key, names in {
        'molecule':('isomeric_smiles','inchikey','sdf_sha256','stereo'),
        'target':('accession','isoform','sequence_sha256'),
        'construct':('target','isoform','canonical_sequence_sha256','segments','sequence_sha256'),
        'mapping_manifest':('target','isoform','canonical_sequence_sha256','construct_sequence_sha256','stage','rows','method','unsupported'),
        'msa':('query_sequence_sha256','raw_sha256','parser_cap','parser_version','parsed_sequences_sha256',
               'parsed_deletions_sha256','loaded_sequences_sha256','loaded_deletions_sha256','remote_generation_allowed'),
        'environment':('scientific_fingerprint_sha256',),
    }.items():
        value[key] = {name:spec[key].get(name) for name in names}
    return digest(value)


def instance_time_issues(grant, budget=None):
    expected = {'cost_mode':INSTANCE_TIME_MODE,'max_cost':None,'currency':None,
        'instance_time_accepted':True,'existing_instance_only':True,'existing_instance_host':'assign-gpu',
        'new_instance_authorized':False,'instance_shutdown_authorized':False,'max_jobs':1,
        'max_seconds':14400,'max_scientific_retries':0,'includes_model_loading':True,
        'cancellation_authorized':True,'explicit_authorization':True}
    issues=[]
    if any(k not in grant or type(grant[k]) is not type(v) or grant[k]!=v for k,v in expected.items()):
        issues.append('NEW_EXACT_BATCH_INSTANCE_TIME_AUTHORIZATION_REQUIRED')
    if not sha(grant.get('authorization_artifact_sha256')) or not sha(grant.get('batch_manifest_sha256')):
        issues.append('EXACT_BATCH_INSTANCE_TIME_EVIDENCE_REQUIRED')
    if budget is not None:
        wanted={'cost_mode':INSTANCE_TIME_MODE,'estimated_cost':None,'estimated_seconds':14400,'currency':None}
        if any(k not in budget or type(budget[k]) is not type(v) or budget[k]!=v for k,v in wanted.items()):
            issues.append('UNKNOWN_INSTANCE_COST_MUST_REMAIN_NULL_AND_FULL_TIME_RESERVED')
    return issues


REUSE_FIELDS = {'registered_molecule_id','candidate_id','identity_sha256','target_accession','seed',
    'original_run_id','original_binding','artifacts','scientific_contract_sha256'}
ARTIFACT_FIELDS = ('snapshot_artifact_id','qc_artifact_id','plip_artifact_id')


def reused_first_seed(batch,row):
    return next((item for item in batch.get('reused_first_seeds',[]) if
        (item['registered_molecule_id'],item['target_accession'])==(row['registered_molecule_id'],row['target_accession'])),None)


ENTRY_FIELDS = {'task_id', 'execution_id', 'node_key', 'stage', 'registered_molecule_id',
    'candidate_id', 'identity_sha256', 'target_accession', 'seed', 'scientific_key', 'job_id',
    'unsigned_spec_sha256', 'input_manifest_sha256', 'approval_id', 'policy_registration_id',
    'policy_version', 'target_policy_sha256', 'max_cost_cny', 'max_seconds', 'grant_id'}


def make_entry(spec, *, run_id, task_id, execution_id, node_key, stage, registered_molecule_id,
               chemical_identity, scientific_key, input_manifest_sha256, approval_id,
               policy_registration_id, policy_version):
    """Prepare inert metadata. The independently approved grant remains required."""
    return {'task_id':str(task_id), 'execution_id':str(execution_id), 'node_key':node_key, 'stage':stage,
        'registered_molecule_id':registered_molecule_id, 'candidate_id':spec['molecule']['molecule_id'],
        'identity_sha256':digest(chemical_identity), 'target_accession':spec['target']['accession'],
        'seed':spec['seed'], 'scientific_key':scientific_key,
        'job_id':'d2-'+scientific_key+'-iv-'+UUID(str(run_id)).hex,
        'unsigned_spec_sha256':digest(unsigned_spec(spec)), 'input_manifest_sha256':input_manifest_sha256,
        'approval_id':str(approval_id), 'policy_registration_id':policy_registration_id,
        'policy_version':policy_version, 'target_policy_sha256':spec['policy_sha256'],
        'max_cost_cny':None if spec['grant'].get('cost_mode')==INSTANCE_TIME_MODE else str(amount(spec['grant']['max_cost'])),
        'max_seconds':spec['grant']['max_seconds'],
        'grant_id':spec['grant']['grant_id']}


def validate_batch(batch):
    fields={'schema_version','batch_id','run_id','research_id','source_manifest_sha256','jobs','max_jobs',
            'max_cost_cny','max_seconds','first_seed_guard'}
    need(isinstance(batch,dict) and fields<=set(batch)<=fields|{'cost_mode','reused_first_seeds'}, 'EXACT_BATCH_SCHEMA_REQUIRED')
    need(batch['schema_version'] == VERSION and uuid(batch['batch_id']) and uuid(batch['run_id'])
         and uuid(batch['research_id']) and sha(batch['source_manifest_sha256']), 'EXACT_BATCH_IDENTITY_REQUIRED')
    jobs = batch['jobs']
    mode=batch.get('cost_mode',COST_MODE)
    need(mode in {COST_MODE,INSTANCE_TIME_MODE},'EXACT_BATCH_COST_MODE_REQUIRED')
    reused=batch.get('reused_first_seeds',[])
    need(isinstance(reused,list) and len(reused)<=1000,'EXACT_BATCH_REUSE_LIST_INVALID')
    for item in reused:
        need(isinstance(item,dict) and set(item) in (REUSE_FIELDS,REUSE_FIELDS|{'source_bundle'}) and type(item['seed']) is int and item['seed']==17
             and uuid(item['original_run_id']) and item['original_run_id']!=batch['run_id']
             and all(sha(item[k]) for k in ('identity_sha256','scientific_contract_sha256'))
             and all(isinstance(item[k],str) and 1<=len(item[k])<=256 for k in ('registered_molecule_id','candidate_id','target_accession')),
             'REGISTERED_ORIGINAL_SEED_REUSE_SCHEMA_REQUIRED')
        if 'source_bundle' in item:
            authority=item['source_bundle']
            need(isinstance(authority,dict) and set(authority)=={'bundle_artifact_id','bundle_sha256','approval_record_id'}
                 and uuid(authority['bundle_artifact_id']) and uuid(authority['approval_record_id'])
                 and sha(authority['bundle_sha256']),'REGISTERED_REUSE_READ_AUTHORITY_REQUIRED')
        identity=item['original_binding']
        need(isinstance(identity,dict) and set(identity)=={'job_id','attempt_id','scientific_key'}
             and sha(identity['scientific_key']) and identity['attempt_id']=='attempt_0001'
             and identity['job_id'] in {'d2-'+identity['scientific_key'],
                 'd2-'+identity['scientific_key']+'-iv-'+UUID(item['original_run_id']).hex},'ORIGINAL_SEED_JOB_BINDING_REQUIRED')
        need(isinstance(item['artifacts'],dict) and set(item['artifacts'])==set(ARTIFACT_FIELDS), 'ORIGINAL_SEED_ARTIFACTS_REQUIRED')
        for artifact in item['artifacts'].values():
            need(isinstance(artifact,dict) and set(artifact)=={'artifact_id','sha256','original_run_id','original_execution_id'}
                 and uuid(artifact['artifact_id']) and sha(artifact['sha256']) and uuid(artifact['original_execution_id'])
                 and artifact['original_run_id']==item['original_run_id'], 'ORIGINAL_SEED_ARTIFACT_PIN_REQUIRED')
    need(len({(r['registered_molecule_id'],r['target_accession']) for r in reused})==len(reused), 'DUPLICATE_REUSED_FIRST_SEED')
    need(isinstance(jobs,list) and 1 <= len(jobs) <= 1000
         and type(batch['max_jobs']) is int and batch['max_jobs'] == len(jobs)
         and batch['first_seed_guard'] == 'QUALIFIED_SEED_17_BEFORE_29_43', 'EXACT_BATCH_BOUNDS_REQUIRED')
    for row in jobs:
        need(isinstance(row,dict) and set(row) == ENTRY_FIELDS, 'EXACT_BATCH_ENTRY_SCHEMA_REQUIRED')
        need(all(uuid(row[k]) for k in ('task_id','execution_id','approval_id'))
             and all(sha(row[k]) for k in ('identity_sha256','scientific_key','unsigned_spec_sha256',
                'input_manifest_sha256','target_policy_sha256')), 'EXACT_BATCH_ENTRY_IDENTITY_REQUIRED')
        need(type(row['seed']) is int and row['seed'] in SEEDS and row['stage'] in {'PARENT','DERIVATIVE','TARGET_PANEL'}
             and row['job_id'] == 'd2-'+row['scientific_key']+'-iv-'+UUID(batch['run_id']).hex,
             'EXACT_BATCH_SEED_STAGE_NAMESPACE_REQUIRED')
        need(all(isinstance(row[k],str) and 1 <= len(row[k]) <= 256 for k in (
            'node_key','registered_molecule_id','candidate_id','target_accession','policy_registration_id','policy_version','grant_id')),
            'EXACT_BATCH_REGISTERED_IDENTIFIERS_REQUIRED')
        need(type(row['max_seconds']) is int and 10 < row['max_seconds'] <= 14400
             and ((mode==COST_MODE and amount(row['max_cost_cny'])<=100)
                  or (mode==INSTANCE_TIME_MODE and row['max_cost_cny'] is None and row['max_seconds']==14400)),
             'EXACT_BATCH_PER_JOB_BUDGET_REQUIRED')
    for field in ('task_id','execution_id','node_key','job_id','scientific_key','approval_id','grant_id'):
        need(len({row[field] for row in jobs}) == len(jobs), 'EXACT_BATCH_DUPLICATE_'+field.upper())
    for row in jobs:
        peers = [other for other in jobs if (other['registered_molecule_id'],other['target_accession'])
                 == (row['registered_molecule_id'],row['target_accession'])]
        reuse=reused_first_seed(batch,row)
        need(len({p['seed'] for p in peers}) == len(peers)
             and (any(p['seed']==17 for p in peers) != bool(reuse)), 'EXACT_BATCH_SEED_17_OR_VERIFIED_REUSE_REQUIRED')
        if reuse:
            need(all(row[k]==reuse[k] for k in ('registered_molecule_id','candidate_id','identity_sha256','target_accession')),
                 'EXACT_BATCH_REUSED_SEED_IDENTITY_DRIFT')
        need(len({(p['identity_sha256'],p['candidate_id'],p['target_policy_sha256'],p['policy_version']) for p in peers}) == 1,
             'EXACT_BATCH_CROSS_SEED_IDENTITY_OR_POLICY_DRIFT')
    need(all(any((row['registered_molecule_id'],row['target_accession'])==(item['registered_molecule_id'],item['target_accession'])
                 for row in jobs) for item in reused),'UNUSED_REUSED_FIRST_SEED')
    need(((mode==COST_MODE and sum((amount(row['max_cost_cny']) for row in jobs), Decimal(0)) <= amount(batch['max_cost_cny']))
          or (mode==INSTANCE_TIME_MODE and batch['max_cost_cny'] is None))
         and type(batch['max_seconds']) is int and batch['max_seconds'] > 0
         and sum(row['max_seconds'] for row in jobs) <= batch['max_seconds'], 'EXACT_BATCH_AGGREGATE_BUDGET_EXCEEDED')
    return deepcopy(batch)


def make_batch(*, run_id, research_id, source_manifest_sha256, batch_id, jobs, max_cost_cny, max_seconds,
               cost_mode=COST_MODE,reused_first_seeds=()):
    return validate_batch({'schema_version':VERSION, 'batch_id':str(batch_id), 'run_id':str(run_id),
        'research_id':str(research_id), 'source_manifest_sha256':source_manifest_sha256,
        'jobs':sorted(deepcopy(jobs),key=lambda r:(r['node_key'],r['task_id'])), 'max_jobs':len(jobs),
        'max_cost_cny':None if max_cost_cny is None else str(max_cost_cny), 'max_seconds':max_seconds,
        'first_seed_guard':'QUALIFIED_SEED_17_BEFORE_29_43',
        **({'cost_mode':cost_mode} if cost_mode!=COST_MODE else {}),
        **({'reused_first_seeds':deepcopy(list(reused_first_seeds))} if reused_first_seeds else {})})


def validate_job(batch, spec, *, task_id, policy, input_manifest_sha256, scientific_key):
    validate_batch(batch)
    rows = [row for row in batch['jobs'] if row['task_id'] == str(task_id)]
    need(len(rows)==1, 'JOB_NOT_IN_EXACT_BATCH')
    row, grant = rows[0], spec.get('grant',{})
    need(spec.get('job_contract_version') == VERSION and digest(unsigned_spec(spec)) == row['unsigned_spec_sha256']
         and scientific_key == row['scientific_key'] and input_manifest_sha256 == row['input_manifest_sha256']
         and grant.get('batch_manifest_sha256') == digest(batch), 'EXACT_BATCH_JOB_HASH_MISMATCH')
    need(isinstance(policy,dict) and digest(policy) == row['target_policy_sha256'] == spec.get('policy_sha256')
         and policy.get('accession') == row['target_accession'] == spec.get('target',{}).get('accession')
         and spec.get('seed') == row['seed'] and type(spec.get('seed')) is int
         and spec['seed'] in policy.get('seeds',[]), 'EXACT_BATCH_REGISTERED_TARGET_POLICY_REQUIRED')
    need(spec.get('molecule',{}).get('molecule_id') == row['candidate_id'], 'EXACT_BATCH_CANDIDATE_IDENTITY_DRIFT')
    need(spec.get('execution_namespace') == {'purpose':'INDEPENDENT_VALIDATION','id':batch['run_id']}
         and grant.get('execution_namespace') == spec['execution_namespace']
         and grant.get('run_id') == batch['run_id'], 'EXACT_BATCH_NAMESPACE_REQUIRED')
    mode=batch.get('cost_mode',COST_MODE)
    expected = {'cost_mode':mode,'max_jobs':1,'max_scientific_retries':0,
        'new_instance_authorized':False,'instance_shutdown_authorized':False,
        'includes_model_loading':True,'cancellation_authorized':True,'explicit_authorization':True,
        'currency':None if mode==INSTANCE_TIME_MODE else 'CNY'}
    need(all(k in grant and type(grant[k]) is type(v) and grant[k] == v for k,v in expected.items())
         and grant.get('scientific_keys') == [scientific_key]
         and sha(grant.get('authorization_artifact_sha256'))
         and grant.get('grant_id') == row['grant_id']
         and ((mode==COST_MODE and amount(grant.get('max_cost')) == amount(row['max_cost_cny']))
              or (mode==INSTANCE_TIME_MODE and not instance_time_issues(grant,spec.get('budget',{}))))
         and grant.get('max_seconds') == row['max_seconds'], 'NEW_EXACT_BATCH_COST_AUTHORIZATION_REQUIRED')
    reuse=reused_first_seed(batch,row)
    if reuse:
        need(seed_reuse_sha256(spec)==reuse['scientific_contract_sha256'],'REUSED_SEED_SCIENTIFIC_CONTRACT_MISMATCH')
    msa = spec.get('msa',{})
    need(msa.get('raw_relative_path') == RAW_MSA_V2 and msa.get('remote_generation_allowed') is False
         and type(msa.get('parser_cap')) is int and msa['parser_cap']==8192
         and msa.get('query_sequence_sha256') == spec.get('construct',{}).get('sequence_sha256')
         and all(sha(msa.get(k)) for k in ('raw_sha256','processed_reference_sha256',
             'parsed_sequences_sha256','parsed_deletions_sha256','loaded_sequences_sha256','loaded_deletions_sha256'))
         and msa['parsed_sequences_sha256']==msa['loaded_sequences_sha256']
         and msa['parsed_deletions_sha256']==msa['loaded_deletions_sha256'], 'EXACT_BATCH_TARGET_MSA_REQUIRED')
    return deepcopy(row)


def first_seed_gate(batch, row, receipt):
    if row['seed']==17:
        return {'status':'PASS','scope':'FIRST_SEED_ONLY'}
    reuse=reused_first_seed(batch,row)
    if reuse:
        expected={'batch_manifest_sha256':digest(batch),'run_id':batch['run_id'],
            **reuse['original_binding'],'original_run_id':reuse['original_run_id'],
            'scientific_contract_sha256':reuse['scientific_contract_sha256'],'artifacts':reuse['artifacts'],
            'scope':'REGISTERED_CROSS_RUN_SEED_REUSE','scientific_status':'ELIGIBLE','mode':'REGISTERED_PRODUCTION','status':'PASS'}
        need(isinstance(receipt,dict) and receipt==expected,'VERIFIED_ORIGINAL_FIRST_SEED_RECEIPT_REQUIRED')
        return deepcopy(receipt)
    first = next(other for other in batch['jobs'] if other['seed']==17
        and (other['registered_molecule_id'],other['target_accession']) == (row['registered_molecule_id'],row['target_accession']))
    expected = {'batch_manifest_sha256':digest(batch),'run_id':batch['run_id'],
        'job_id':first['job_id'],'scientific_key':first['scientific_key'],'scientific_status':'ELIGIBLE',
        'mode':'REGISTERED_PRODUCTION','status':'PASS'}
    need(isinstance(receipt,dict) and all(receipt.get(k)==v for k,v in expected.items())
         and sha(receipt.get('qc_artifact_sha256')), 'QUALIFIED_FIRST_SEED_RECEIPT_REQUIRED')
    return deepcopy(receipt)
