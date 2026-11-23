"""Verify a registered parent against its research target and a source-qualified returned target."""
from statistics import median
import json
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field

from .candidate_selection import require
from .comparison_registry import ComparisonSide, artifact_store
from .db import json_value,new_id,serializable
from .external_handoffs import Strict, assert_research, registered_molecule, identity_blockers, get_handoff, current_query_proof, trusted_target_proof
from .protein_target_registry import load_resolution_panel
from .prospective_protocols import load_frozen
from ..scientific.affinity_outputs import ic50_like_nm
from ..scientific.construct_comparability import assess_comparability
from ..scientific.cloud_job_contract import seed_reuse_sha256
from ..scientific.contracts import digest
from ..scientific.independent_provenance import require_formal_seed
from ..scientific.reference_evaluation import load_registered_seed


class CandidatePair(Strict):
    molecule_id: UUID
    on_target_policy_id: str = Field(min_length=1,max_length=160)
    handoff_id: UUID
    target_panel_id: str = Field(min_length=1,max_length=200)
    on_target: ComparisonSide
    off_target: ComparisonSide


def prospective_contact_method(spec, inputs, scope):
    """Cross-ligand method identity for the prospective compiler's exact identity remap only."""
    if not str(spec.get('grant',{}).get('grant_id','')).startswith('SCOPE-'):
        return None
    method={'user_pocket_contact':'NONE','automatic_chemistry':'D2_IDENTITY_REMAP',
            'd2_sources':spec['d2_sources'],'mapping_sha256':spec['mapping_sha256'],
            'runtime_consumption':'NOT_YET_GENERATED','new_prediction_performed':False}
    sha=digest({**method,'molecule_sdf_sha256':spec['molecule']['sdf_sha256']})
    files=[f['sha256'] for f in inputs if f['name']=='input/constraint-binding.json']
    if files!=[sha] or spec['constraints']!={'user_pocket_contact':'NONE','status':'BOUND','manifest_sha256':sha}:
        return None
    return digest({'schema':'ProspectiveReferenceContactMethod.v1',**scope,'constraints':method})


def validated_side(store,side,molecule,*,accession,policy_sha256,construct,required_mapping_sha=None,frozen=None,mapping=None,details=None,
                   reference_method=False):
    require(not store.synthetic and side.target_accession==accession,'PAIR_TARGET_OR_PRODUCTION_SOURCE_REQUIRED')
    seeds,bindings,seed_contracts=[],[],[]
    for entry in sorted(side.seeds,key=lambda s:s.seed):
        require(entry.evidence_type=='NEW_D2','PAIR_RAW_REGISTERED_NEW_D2_REQUIRED')
        selectors=entry.model_dump(mode='json')
        seed=load_registered_seed(selectors,side.molecule_id,accession,store)
        require_formal_seed(seed)
        snap=store.json(str(entry.snapshot_artifact_id),kind='CLOUD_SCIENTIFIC_PROVENANCE')[1]
        spec=snap['record']['spec']
        require(seed['ligand_identity']['inchikey']==molecule['identity']['full_inchikey']
                and seed['ligand_identity']['isomeric_smiles']==molecule['identity']['canonical_isomeric_smiles']
                and spec['target']['accession']==accession and spec['policy_sha256']==policy_sha256
                and spec['construct']['segments']==construct['segments'] and spec['construct']['sequence_sha256']==construct['sequence_sha256']
                and spec['target']['sequence_sha256']==construct['canonical_sequence_sha256'],'PAIR_IDENTITY_POLICY_CONSTRUCT_DRIFT')
        if frozen:
            from .optimization_portfolio import validate_child_job
            validate_child_job(spec,molecule['identity'],frozen,mapping,frozen['seeds'],entry.seed)
        if required_mapping_sha:
            require(spec['mapping_sha256']==required_mapping_sha and digest(spec['construct'])==digest(construct),
                    'PAIR_OFFTARGET_EXACT_MAPPING_AND_CONSTRUCT_REQUIRED')
        comparison={k:spec[k] for k in ('policy_sha256','target','construct','protocol','model_weights','binding_region',
                                         'mapping_sha256','templates','constraints','d2_sources')}
        comparison['environment_fingerprint']=spec['environment']['scientific_fingerprint_sha256']
        comparison['msa']={k:spec['msa'][k] for k in ('query_sequence_sha256','raw_sha256','processed_reference_sha256','parser_version')}
        if reference_method:
            seed['reference_method_sha256']=prospective_contact_method(spec,snap['input_files'],comparison)
        bindings.append(digest(comparison))
        seed_contracts.append(seed_reuse_sha256(spec))
        seeds.append(seed)
    require(len(set(bindings))==len(set(seed_contracts))==1 and all(assess_comparability(seeds[0]['identity'],s['identity'],comparison='REPLICATE').status=='COMPARABLE'
            for s in seeds[1:]),'PAIR_INCOMPARABLE_PROTOCOL_OR_COVERAGE')
    values=[ic50_like_nm(s['affinity_pred_value']) for s in seeds]
    receipts=[]
    for s,v in zip(seeds,values):
        pins={}
        for role,identifier in s['artifacts'].items():
            kind='CLOUD_SCIENTIFIC_PROVENANCE' if role=='snapshot_artifact_id' else 'SCIENTIFIC_NODE_RESULT'
            registered,_=store.read(identifier,kind=kind)
            pins[role]={'id':str(registered['id']),'sha256':registered['sha256'],'kind':kind}
        receipts.append({'seed':s['seed'],'predicted_nm':v,'binding':s['binding'],'artifacts':pins})
    if details is not None:
        details.extend(seeds)
    return {'target_accession':accession,'scientific_scope_sha256':bindings[0],
            'physical_policy_sha256':policy_sha256,'protocol_sha256':digest(spec['protocol']),
            'construct_segments':spec['construct']['segments'],'construct_sequence_sha256':spec['construct']['sequence_sha256'],
            'predicted_median_nm':median(values),
            'seeds':receipts}


def primary_binding(conn,rid,frozen):
    from .independent_target_registry import artifact
    reviewed=conn.execute('SELECT * FROM target_policies WHERE id=%s',(frozen['reviewed_policy_id'],)).fetchone()
    require(reviewed and reviewed['status']=='APPROVED' and digest({k:reviewed[k] for k in
        ('id','version','target_accession','status','policy')})==frozen['reviewed_policy_sha256'],'PAIR_REVIEWED_POLICY_DRIFT')
    pin=reviewed['policy'].get('cloud_policy_binding') or {'id':reviewed['id'],'sha256':digest(reviewed['policy'])}
    actual=conn.execute('SELECT status,policy FROM target_policies WHERE id=%s',(pin['id'],)).fetchone()
    require(actual and actual['status']=='APPROVED' and digest(actual['policy'])==pin['sha256'],'PAIR_PHYSICAL_POLICY_DRIFT')
    return dict(accession=frozen['accession'],policy_sha256=pin['sha256'],frozen=frozen,
                mapping=json.loads(artifact(conn,rid,frozen['source_bindings']['mapping'])[1]),
                construct={'segments':frozen['segments'],'sequence_sha256':frozen['construct_sequence_sha256'],
                           'canonical_sequence_sha256':frozen['sequence_sha256']})


def register_pair(conn,rid,body):
    study=assert_research(conn,rid)
    mol=registered_molecule(conn,rid,body.molecule_id)
    require(not identity_blockers(conn,mol),'PAIR_PARENT_IDENTITY_NOT_QUALIFIED')
    handoff=get_handoff(conn,body.handoff_id)
    require(str(handoff['research_id'])==str(rid) and str(handoff['molecule_id'])==str(mol['id'])
            and handoff['manifest'].get('contract_version')=='2.0','PAIR_VERIFIED_PARENT_HANDOFF_REQUIRED')
    result=conn.execute('SELECT * FROM external_handoff_results WHERE handoff_id=%s',(handoff['id'],)).fetchone()
    proof,errors=current_query_proof(conn,handoff,result)
    require(proof and not errors,'PAIR_VERIFIED_QUERY_REQUIRED')
    panel=load_resolution_panel(conn,handoff['id'],body.target_panel_id)
    payload=panel['payload']
    target_proof,errors=trusted_target_proof(conn,handoff,result,panel)
    qualified=handoff.get('qualification') or {}
    selection=payload.get('selection') or {}
    require(qualified.get('status')=='QUALIFIED' and qualified.get('target_panel_id')==body.target_panel_id
            and qualified.get('panel_sha256')==digest(payload) and qualified.get('result_binding_sha256')==result['binding_sha256']
            and target_proof and not errors and selection.get('status')=='SELECTED_FOR_PREDICTION'
            and selection.get('selection_before_prediction') is True,'PAIR_VERIFIED_PREOUTCOME_TARGET_REQUIRED')
    off=selection['selected']
    q=off['qualification']
    frozen=load_frozen(conn,rid,body.on_target_policy_id)
    require(frozen['seeds']==[17,29,43] and study['target_accession']==frozen['accession'] and
            off['target']['accession']!=frozen['accession'],'PAIR_DISTINCT_ON_OFF_TARGETS_REQUIRED')
    store=artifact_store(conn,rid)
    primary=validated_side(store,body.on_target,mol,**primary_binding(conn,rid,frozen))
    secondary=validated_side(store,body.off_target,mol,accession=off['target']['accession'],policy_sha256=q['policy_sha256'],
                             construct=q['construct'],required_mapping_sha=q['mapping_sha256'])
    value={'schema_version':'CandidateTargetPair.v1','research_id':str(rid),'molecule_id':str(mol['id']),
           'identity_hash':mol['identity']['identity_hash'],'full_inchikey':mol['identity']['full_inchikey'],
           'on_target_policy_id':body.on_target_policy_id,'handoff_id':str(handoff['id']),
           'query_proof_sha256':digest(serializable(proof)),'panel_sha256':digest(payload),'panel_id':body.target_panel_id,
           'structure_proof_sha256':digest(serializable(target_proof)),'on_target':primary,'off_target':secondary,
           'selection_scope_sha256':digest([primary['scientific_scope_sha256'],secondary['scientific_scope_sha256']]),
           'new_computations':0,'cross_target_selectivity_established':False}
    sha=digest(value)
    row=conn.execute("""INSERT INTO candidate_target_pairs(id,research_id,molecule_id,sha256,payload)
        VALUES(%s,%s,%s,%s,%s) ON CONFLICT(research_id,molecule_id,sha256) DO NOTHING RETURNING id""",
        (new_id(),rid,mol['id'],sha,json_value(value))).fetchone()
    if row is None:
        row=conn.execute("SELECT id FROM candidate_target_pairs WHERE research_id=%s AND molecule_id=%s AND sha256=%s",
                         (rid,mol['id'],sha)).fetchone()
    return {'id':str(row['id']),'sha256':sha,'payload':value}


def create_pair_router(db,mutate):
    router=APIRouter(prefix='/api/v1/researches/{research_id}/candidate-target-pairs')
    @router.post('')
    async def bind(research_id:UUID,body:CandidatePair,request:Request):
        def operation(conn):
            try:
                return register_pair(conn,research_id,body)
            except (ValueError,OSError,TypeError,KeyError) as e:
                raise HTTPException(409,'PAIR_REGISTERED_EVIDENCE_NOT_QUALIFIED') from None
        return await mutate(request,operation)
    return router
