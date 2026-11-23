"""Freeze prospective inputs and enumerate registered evaluation slots.

The persisted target policy is a scientific input freeze. Job submission needs
the original execution approval, verified environment and current resource ledger.
"""
import json
import csv
from math import isfinite
import struct
from pathlib import PurePosixPath
from zipfile import BadZipFile
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field

from .artifacts import artifact_path
from .db import json_value
from .external_handoffs import Strict, assert_research, registered_molecule, identity_blockers
from .independent_target_registry import artifact
from ..scientific.contracts import digest, is_sha256, sequence_hash, ResidueMappingManifest
from ..scientific.d2_binding import validate_protocol
from ..scientific.msa_reference import produce_msa_binding
from ..scientific.public_target import canonical_accession, public_target_identity
from ..scientific.residue_mapping import validate_mapping


class ProtocolFreeze(Strict):
    reviewed_target_policy_id: str = Field(min_length=1, max_length=160)
    reviewed_policy_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    mode: Literal['VALIDATION', 'RESEARCH']


class SlotPreview(Strict):
    molecule_ids: list[UUID] = Field(min_length=1, max_length=100)
    maximum_job_seconds: int = Field(gt=0, strict=True)


class EvidencePin(Strict):
    artifact_id: UUID
    sha256: str = Field(pattern=r'^[0-9a-f]{64}$')


class ReviewSources(Strict):
    uniprot: EvidencePin
    mapping: EvidencePin
    msa_raw: EvidencePin
    msa_processed: EvidencePin
    d2_protocol: EvidencePin
    structure: EvidencePin


class ProspectiveScreeningRules(Strict):
    # v2 uses the prospective ligand-specific input comparison method. v1 retains
    # the exact historical scope hash on both sides of each comparison.
    schema_version: Literal['ProspectiveScreeningRules.v1','ProspectiveScreeningRules.v2']
    candidate_ids: list[UUID] = Field(min_length=1, max_length=100)
    reference_molecule_id: UUID
    literature_result: EvidencePin
    reference_activity_id: str = Field(min_length=1, max_length=50)
    maximum_median_nm: float = Field(gt=0, allow_inf_nan=False, strict=True)
    minimum_consensus_jaccard: float = Field(ge=0, le=1, allow_inf_nan=False, strict=True)
    minimum_anchor_fraction: float = Field(ge=0, le=1, allow_inf_nan=False, strict=True)


class ReviewDraft(Strict):
    returned_target_handoff_id: UUID | None = None
    source_bindings: ReviewSources
    binding_region: list[int] = Field(min_length=1,max_length=2048)
    construct_rationale: str = Field(min_length=1,max_length=2000)
    reference_ligand: str = Field(min_length=1,max_length=2000)
    candidate_selection_rules: Annotated[str, Field(min_length=1,max_length=2000)] | ProspectiveScreeningRules
    jaccard_policy: str = Field(min_length=1,max_length=2000)
    comparison_scope: str = Field(min_length=1,max_length=2000)
    stop_conditions: str = Field(min_length=1,max_length=2000)


class ReviewProof(Strict):
    proof_artifact_id: UUID
    proof_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')


REVIEW_KIND='PROSPECTIVE_PROTOCOL_SOURCE_REVIEW'
REVIEW_APPROVAL_KIND='PROSPECTIVE_SCIENTIFIC_INPUT_REVIEW'
REVIEW_TOPICS=('target_and_source','structure_domain_and_binding_region','construct_and_mapping',
               'msa_and_protocol','references_and_comparison','stopping_rules')


def _draft(conn,rid,did):
    row=conn.execute("SELECT * FROM target_policies WHERE id=%s AND status='PENDING_SCIENTIFIC_REVIEW' "
                     "AND policy->>'research_id'=%s",(did,str(rid))).fetchone()
    if not row:
        raise HTTPException(404,'PROSPECTIVE_DRAFT_NOT_IN_RESEARCH')
    if did!='prospective-draft-'+digest(row['policy']):
        raise HTTPException(409,'PROSPECTIVE_DRAFT_INTEGRITY_FAILURE')
    return row['policy']


def draft_review(conn,rid,body):
    research=assert_research(conn,rid)
    fields=body.model_dump(mode='json')
    handoff_id=fields.pop('returned_target_handoff_id',None)
    target=research['target_accession']
    returned=None
    pins=fields['source_bindings']
    if len({v['artifact_id'] for v in pins.values()})!=len(pins):
        raise HTTPException(409,'DISTINCT_SCIENTIFIC_ARTIFACT_ROLES_REQUIRED')
    try:
        if handoff_id:
            from .prospective_returned_target import binding
            returned=binding(conn,rid,target,handoff_id)
            target=returned['accession']
        inputs={k:artifact(conn,rid,v) for k,v in pins.items()}
        mapping=ResidueMappingManifest(**json.loads(inputs['mapping'][1]))
        validate_mapping(mapping)
        if returned:
            require(mapping.target==target and mapping.sha256==returned['mapping_sha256']
                    and mapping.construct_sha256==returned['construct_sha256']
                    and pins['structure']['sha256']==returned['structure_sha256']
                    and set(returned['pocket_positions'])<=set(body.binding_region),'RETURNED_TARGET_INPUTS_DIFFER_FROM_REVIEWED_PANEL')
        positions=[r['canonical_position'] for r in sorted(mapping.rows,key=lambda r:r['construct_position'])]
        from ..scientific.protein_target_resolution import _coordinates
        pdb=inputs['structure'][1]
        coords=_coordinates(pdb)
        expected={r['canonical_position']:r['aa'] for r in mapping.rows}
        ca=set()
        for line in pdb.decode('ascii').splitlines():
            if line.startswith('ATOM  ') and line[12:16].strip()=='CA' and line[16:17] in {' ','A'} and not line[26:27].strip():
                if all(isfinite(float(line[i:i+8])) for i in (30,38,46)):
                    ca.add((line[21:22],int(line[22:26])))
        matches=[]
        for chain in sorted({r['chain'] for r in coords.values()}):
            if any(r['chain']==chain and r['insertion_code'] and int(r['auth_seq_id']) in expected for r in coords.values()):
                continue
            observed={int(r['auth_seq_id']):r['aa'] for r in coords.values() if r['chain']==chain and not r['insertion_code']
                      and int(r['auth_seq_id']) in expected}
            if (set(body.binding_region)<=set(observed) and all((chain,i) in ca for i in body.binding_region)
                    and all(expected[n]==aa for n,aa in observed.items())):
                matches.append(chain)
        require(len(matches)==1,'UNIQUE_CANONICAL_STRUCTURE_CHAIN_AND_REGION_REQUIRED')
        if returned:
            require(matches[0]==returned['structure_chain'],'RETURNED_TARGET_STRUCTURE_CHAIN_MISMATCH')
        d2=json.loads(inputs['d2_protocol'][1])
        requires_text=[v for v in fields.values() if isinstance(v,str)]
        require(all(v.strip() for v in requires_text),'PROSPECTIVE_SCIENTIFIC_RULES_INCOMPLETE')
        policy={'schema_version':'ProspectiveReviewDraft.v1','research_id':str(rid),'accession':target,
                'isoform':'canonical','species_taxid':9606,'sequence_sha256':mapping.canonical_sequence_sha256,
                'construct_sha256':mapping.construct_sha256,'segments':[[positions[0],positions[-1]]],
                'model_weights_sha256':digest(d2['model']['weights']),
                'structure_binding':{'chain':matches[0],'scope':'CANONICAL_NUMBERED_SINGLE_MODEL_PDB'},
                **({'returned_target':returned} if returned else {}),**fields}
        if isinstance(body.candidate_selection_rules,ProspectiveScreeningRules):
            from .prospective_screening import frozen_cohort, reference_assay, scientific_rules
            rules=scientific_rules({**policy,'mode':'RESEARCH','seeds':[17,29,43]})
            ref,_=frozen_cohort(conn,rid,policy,rules)
            reference_assay(conn,rid,policy,rules,ref)
        validate_scientific_inputs(target,policy,inputs,'RESEARCH')
    except (ValueError,OSError,KeyError,TypeError,IndexError) as error:
        raise input_error(error) from None
    sha=digest(policy)
    did='prospective-draft-'+sha
    conn.execute("""INSERT INTO target_policies(id,version,target_accession,status,policy)
                    VALUES(%s,'1.0',%s,'PENDING_SCIENTIFIC_REVIEW',%s) ON CONFLICT(id) DO NOTHING""",
                 (did,target,json_value(policy)))
    _draft(conn,rid,did)
    return {'draft_id':did,'draft_sha256':sha,'status':'PENDING_SCIENTIFIC_REVIEW','execution_authorized':False}


def admit_review(conn,rid,did,body):
    draft=_draft(conn,rid,did)
    sha=digest(draft)
    # Match the existing source-review convention: a separately registered research-owned
    # proof and an exact approved scope. Browser sessions have no independent reviewer identity.
    scope={'research_id':str(rid),'draft_id':did,'draft_sha256':sha,
           'proof_artifact_id':str(body.proof_artifact_id),'proof_sha256':body.proof_sha256}
    approvals=conn.execute("""SELECT a.* FROM approvals a JOIN runs r ON r.id=a.run_id WHERE r.research_id=%s
         AND a.kind=%s AND a.status='APPROVED' AND a.scope=%s ORDER BY a.id""",
         (rid,REVIEW_APPROVAL_KIND,json_value(scope))).fetchall()
    if len(approvals)!=1 or (approvals[0]['decision'] or {}).get('decision')!='APPROVE':
        raise HTTPException(409,'INDEPENDENT_RESEARCH_OWNED_SOURCE_REVIEW_REQUIRED')
    try:
        row,content=artifact(conn,rid,{'artifact_id':str(body.proof_artifact_id),'sha256':body.proof_sha256},REVIEW_KIND)
        proof=json.loads(content)
        require(isinstance(proof,dict) and proof.get('schema')=='ProspectiveScientificReview.v1'
                and all(proof.get(k)==v for k,v in scope.items() if k not in {'proof_artifact_id','proof_sha256'})
                and proof.get('source_bindings')==draft['source_bindings'] and str(row['run_id'])==str(approvals[0]['run_id']),
                'SCIENTIFIC_REVIEW_NOT_BOUND_TO_DRAFT_INPUTS')
        author,reviewer=proof.get('preparer_id'),proof.get('reviewer_id')
        require(all(isinstance(x,str) and 0<len(x.strip())<=160 for x in (author,reviewer))
                and author.strip().casefold()!=reviewer.strip().casefold(),'INDEPENDENT_SCIENTIFIC_REVIEWER_REQUIRED')
        decision=approvals[0]['decision']
        require(decision.get('reviewer_id')==reviewer and decision.get('draft_sha256')==sha
                and decision.get('proof_sha256')==body.proof_sha256,'SCIENTIFIC_REVIEW_APPROVAL_NOT_BOUND_TO_REVIEWER_AND_PROOF')
        reasons=proof.get('review_rationale')
        require(isinstance(reasons,dict) and set(reasons)==set(REVIEW_TOPICS) and all(isinstance(v,str) and v.strip() for v in reasons.values()),
                'SCIENTIFIC_REVIEW_RATIONALE_INCOMPLETE')
        native=proof.get('cloud_policy_binding')
        if draft.get('returned_target'):
            from .prospective_returned_target import current
            current(conn,rid,assert_research(conn,rid)['target_accession'],draft['returned_target'])
            require(native and native.get('sha256')==draft['returned_target']['native_policy_sha256'],
                    'INDEPENDENT_SIGNED_RETURNED_TARGET_NATIVE_POLICY_REQUIRED')
        if native is not None:
            require(isinstance(native,dict) and set(native)=={'id','sha256'} and is_sha256(native['sha256']),
                    'INVALID_INDEPENDENT_NATIVE_POLICY_BINDING')
            live=conn.execute('SELECT * FROM target_policies WHERE id=%s',(native['id'],)).fetchone()
            require(live and live['status']=='APPROVED' and live['target_accession']==draft['accession']
                    and live['policy'].get('research_id')==str(rid) and digest(live['policy'])==native['sha256'],
                    'NATIVE_POLICY_MUST_BE_APPROVED_IN_SAME_RESEARCH')
        inputs={k:artifact(conn,rid,v) for k,v in draft['source_bindings'].items()}
        validate_scientific_inputs(draft['accession'],draft,inputs,'RESEARCH')
    except (ValueError,OSError,KeyError,TypeError,IndexError) as error:
        raise input_error(error) from None
    policy={**draft,'schema_version':'ProspectiveReviewedPolicy.v1','independent_review':{
        **scope,'approval_id':str(approvals[0]['id']),'review_scope':'SCIENTIFIC_INPUT_ONLY'}}
    if native is not None:
        policy['cloud_policy_binding']=native
    pid='prospective-reviewed-'+digest(policy)
    binding={'id':pid,'version':'1.0','target_accession':draft['accession'],'status':'APPROVED','policy':policy}
    conn.execute("""INSERT INTO target_policies(id,version,target_accession,status,policy)
                    VALUES(%s,'1.0',%s,'APPROVED',%s) ON CONFLICT(id) DO NOTHING""",(pid,draft['accession'],json_value(policy)))
    return {'reviewed_target_policy_id':pid,'reviewed_policy_sha256':digest(binding),'draft_id':did,'execution_authorized':False}


def current_scientific_review(conn,rid,policy):
    if policy.get('schema_version')!='ProspectiveReviewedPolicy.v1':
        return
    pin=policy['independent_review']
    scope={k:pin[k] for k in ('research_id','draft_id','draft_sha256','proof_artifact_id','proof_sha256')}
    row=conn.execute("""SELECT a.decision,a.run_id FROM approvals a JOIN runs r ON r.id=a.run_id
            WHERE a.id=%s AND r.research_id=%s AND a.kind=%s AND a.status='APPROVED' AND a.scope=%s""",
            (pin['approval_id'],rid,REVIEW_APPROVAL_KIND,json_value(scope))).fetchone()
    if (not row or (row['decision'] or {}).get('decision')!='APPROVE' or row['decision'].get('proof_sha256')!=pin['proof_sha256']
            or row['decision'].get('draft_sha256')!=pin['draft_sha256']):
        raise HTTPException(409,'PROSPECTIVE_SCIENTIFIC_REVIEW_NO_LONGER_CURRENT')
    try:
        reviewed,raw=artifact(conn,rid,{'artifact_id':pin['proof_artifact_id'],'sha256':pin['proof_sha256']},REVIEW_KIND)
        receipt=json.loads(raw)
        require(str(row['run_id'])==str(reviewed['run_id']) and receipt['reviewer_id']==row['decision'].get('reviewer_id')
                and receipt['source_bindings']==policy['source_bindings'],'SCIENTIFIC_REVIEW_SOURCE_BINDINGS_CHANGED')
        decision=row['decision']
        if 'signer_manifest_sha256' in decision:
            enrollment,keys=artifact(conn,rid,decision['enrollment'],'PROSPECTIVE_REVIEW_ENROLLMENT')
            enrolled=json.loads(keys)
            require(enrollment['run_id']==reviewed['run_id'] and enrolled['signer_manifest_sha256']==decision['signer_manifest_sha256'],
                    'SCIENTIFIC_REVIEW_ENROLLMENT_CHANGED')
            for role in ('preparer','reviewer'):
                signature,_=artifact(conn,rid,decision[role+'_signature'],'PROSPECTIVE_REVIEW_SIGNATURE')
                require(signature['run_id']==reviewed['run_id'] and enrolled['signers'][role]['principal']==receipt[role+'_id'],
                        'SCIENTIFIC_REVIEW_SIGNATURE_BINDING_CHANGED')
        artifact(conn,rid,policy['source_bindings']['structure'])
    except (ValueError,OSError,KeyError,TypeError) as error:
        raise input_error(error) from None


def input_error(error):
    code=str(error)
    detail=code if code.isascii() and code.replace('_','').isalnum() and code.isupper() else getattr(
        getattr(error,'failure_class',None),'value','INPUT_BINDING_INVALID')
    return HTTPException(409,{'code':'PROSPECTIVE_INPUT_NOT_QUALIFIED','detail':detail})


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def validate_scientific_inputs(research_target, reviewed, inputs, mode):
    """All inputs are research-owned bytes resolved from the reviewed policy pins."""
    require(canonical_accession(research_target) and reviewed.get('accession') == research_target
            and reviewed.get('isoform') == 'canonical' and reviewed.get('species_taxid') == 9606,
            'PROSPECTIVE_REGISTERED_CANONICAL_HUMAN_TARGET_REQUIRED')
    entry = json.loads(inputs['uniprot'][1])
    identity = public_target_identity(entry, research_target)
    sequence = entry['sequence']['value']
    require(len(sequence) == entry['sequence']['length'] and sequence and set(sequence) <= set('ACDEFGHIKLMNPQRSTVWY')
            and sequence_hash(sequence) == reviewed.get('sequence_sha256'), 'PROSPECTIVE_SEQUENCE_MISMATCH')
    start, end = reviewed['segments'][0]
    require(len(reviewed['segments']) == 1 and type(start) is int and type(end) is int and
            1 <= start <= end <= len(sequence), 'REVIEWED_CONTIGUOUS_CONSTRUCT_REQUIRED')
    region = reviewed['binding_region']
    require(isinstance(region, list) and region and len(region)==len(set(region)) and
            all(type(i) is int and start<=i<=end for i in region), 'BINDING_REGION_OUTSIDE_CONSTRUCT')
    require(reviewed.get('construct_rationale') and reviewed.get('reference_ligand') and
            reviewed.get('candidate_selection_rules') and reviewed.get('jaccard_policy') and
            reviewed.get('comparison_scope') and reviewed.get('stop_conditions'),
            'PROSPECTIVE_SCIENTIFIC_RULES_INCOMPLETE')
    construct = sequence[start-1:end]
    mapping = ResidueMappingManifest(**json.loads(inputs['mapping'][1]))
    validate_mapping(mapping)
    require(mapping.target == research_target and mapping.isoform == 'canonical' and mapping.stage=='PRE_SUBMISSION'
            and mapping.canonical_sequence_sha256==sequence_hash(sequence) and not mapping.unsupported
            and mapping.method=='EXACT_CANONICAL_SEGMENTS' and mapping.evidence_sha256==inputs['uniprot'][0]['sha256']
            and len({row['boltz']['chain'] for row in mapping.rows})==1
            and all(row.get('status')=='EXACT' and row.get('submitted_position')==row['canonical_position']
                    for row in mapping.rows)
            and mapping.construct_sequence_sha256==sequence_hash(construct)
            and mapping.construct_sha256==reviewed.get('construct_sha256') and is_sha256(mapping.construct_sha256)
            and [r['canonical_position'] for r in sorted(mapping.rows,key=lambda r:r['construct_position'])]==list(range(start,end+1)),
            'PROSPECTIVE_MAPPING_CONSTRUCT_MISMATCH')
    raw, processed = inputs['msa_raw'][0], inputs['msa_processed'][0]
    try:
        msa = produce_msa_binding(artifact_path(raw), artifact_path(processed), query_sequence=construct,
                expected_raw_sha256=raw['sha256'], expected_reference_sha256=processed['sha256'])
    except (BadZipFile, csv.Error, struct.error, SyntaxError, EOFError) as error:
        raise ValueError('PROSPECTIVE_MSA_FORMAT_INVALID') from error
    protocol = json.loads(inputs['d2_protocol'][1])
    validation = validate_protocol(protocol)
    weights = protocol['model'].get('weights')
    require(is_sha256(reviewed.get('model_weights_sha256')) and isinstance(weights,dict)
            and set(weights)=={'boltz2_conf.ckpt','boltz2_aff.ckpt'} and all(is_sha256(v) for v in weights.values())
            and digest(weights)==reviewed['model_weights_sha256'], 'PROSPECTIVE_MODEL_WEIGHTS_BINDING_REQUIRED')
    require(mode in {'VALIDATION','RESEARCH'}, 'UNSUPPORTED_SEED_PROTOCOL')
    seeds=[17] if mode=='VALIDATION' else [17,29,43]
    require(tuple(protocol.get('seed_policy', ())) == (17,29,43), 'D2_SEED_POLICY_MISMATCH')
    return {'schema_version':'ProspectiveProtocol.v1', 'accession':research_target, 'isoform':'canonical',
            'species_taxid':9606,'sequence_version':identity['sequence_version'], 'entry_version':identity['entry_version'],
            'sequence_sha256':sequence_hash(sequence), 'segments':[[start,end]], 'construct_sha256':mapping.construct_sha256,
            'construct_sequence_sha256':sequence_hash(construct), 'msa_sha256':digest(msa),
            'mapping_sha256':inputs['mapping'][0]['sha256'], 'protocol_sha256':validation['protocol_sha256'],
            'binding_region':region, 'reference_ligand':reviewed['reference_ligand'],
            'candidate_selection_rules':reviewed['candidate_selection_rules'], 'jaccard_policy':reviewed['jaccard_policy'],
            'comparison_scope':reviewed['comparison_scope'], 'stop_conditions':reviewed['stop_conditions'],
            'mode':mode,'seeds':seeds,'source_bindings':reviewed['source_bindings']}


def load_frozen(conn, research_id, policy_id):
    row=conn.execute('SELECT * FROM target_policies WHERE id=%s',(policy_id,)).fetchone()
    if not row or row['policy'].get('research_id')!=str(research_id):
        raise HTTPException(404,'PROSPECTIVE_POLICY_NOT_IN_RESEARCH')
    payload=row['policy']
    if (row['status']!='PROTOCOL_FROZEN' or row['version']!='1.0' or
            payload.get('schema_version')!='ProspectiveProtocol.v1' or policy_id!='prospective-'+digest(payload)
            or row['target_accession']!=payload.get('accession')):
        raise HTTPException(409,'PROSPECTIVE_POLICY_INTEGRITY_FAILURE')
    if payload.get('independent_review'):
        current_scientific_review(conn,research_id,{'schema_version':'ProspectiveReviewedPolicy.v1',
                            'independent_review':payload['independent_review'],'source_bindings':payload['source_bindings']})
    if payload.get('returned_target'):
        from .prospective_returned_target import current
        current(conn,research_id,assert_research(conn,research_id)['target_accession'],payload['returned_target'])
    return payload


def _reviewed_protocol(conn,research_id,body):
    research=assert_research(conn,research_id)
    row=conn.execute('SELECT * FROM target_policies WHERE id=%s FOR SHARE',(body.reviewed_target_policy_id,)).fetchone()
    if not row or row['policy'].get('research_id')!=str(research_id):
        raise HTTPException(404,'REVIEWED_TARGET_POLICY_NOT_IN_RESEARCH')
    binding={k:row[k] for k in ('id','version','target_accession','status','policy')}
    reviewed=row['policy']
    target=research['target_accession']
    returned=reviewed.get('returned_target')
    if returned:
        from .prospective_returned_target import current
        target=current(conn,research_id,target,returned)['accession']
        if not reviewed.get('independent_review') or (reviewed.get('cloud_policy_binding') or {}).get('sha256')!=returned['native_policy_sha256']:
            raise HTTPException(409,'INDEPENDENT_SIGNED_RETURNED_TARGET_NATIVE_POLICY_REQUIRED')
    if row['status']!='APPROVED' or row['target_accession']!=target or digest(binding)!=body.reviewed_policy_sha256:
        raise HTTPException(409,'REVIEWED_TARGET_BINDING_MISMATCH')
    try:
        current_scientific_review(conn,research_id,reviewed)
        inputs={k:artifact(conn,research_id,reviewed['source_bindings'][k])
                for k in ('uniprot','mapping','msa_raw','msa_processed','d2_protocol')}
        payload=validate_scientific_inputs(target,reviewed,inputs,body.mode)
        if returned:
            require(payload['construct_sha256']==returned['construct_sha256']
                    and payload['sequence_sha256']==returned['sequence_sha256']
                    and digest(json.loads(inputs['mapping'][1]))==returned['mapping_sha256']
                    and reviewed['source_bindings']['structure']['sha256']==returned['structure_sha256'],
                    'RETURNED_TARGET_SOURCE_BINDING_DRIFT')
            payload['returned_target']=returned
    except (ValueError, OSError, KeyError, TypeError, IndexError) as error:
        raise input_error(error) from None
    payload.update(research_id=str(research_id),reviewed_policy_id=row['id'],reviewed_policy_sha256=body.reviewed_policy_sha256)
    if reviewed.get('schema_version')=='ProspectiveReviewedPolicy.v1':
        payload['independent_review']=reviewed['independent_review']
    return payload


def freeze(conn,research_id,body):
    payload=_reviewed_protocol(conn,research_id,body)
    identifier='prospective-'+digest(payload)
    conn.execute("""INSERT INTO target_policies(id,version,target_accession,status,policy)
                    VALUES(%s,'1.0',%s,'PROTOCOL_FROZEN',%s) ON CONFLICT(id) DO NOTHING""",
                    (identifier,payload['accession'],json_value(payload)))
    return {'policy_id':identifier,'protocol':load_frozen(conn,research_id,identifier),'execution_authorized':False}


def construct_preflight(conn,run,task):
    """Recheck this study's raw sequence, mapping and MSA on CPU before GPU activation."""
    rid,pid=run['research_id'],run['target_policy_id']
    frozen=load_frozen(conn,rid,pid)
    if (str(task['run_id'])!=str(run['id']) or task['kind']!='construct_preflight'
            or task['parameters'].get('target_accession')!=frozen['accession']
            or task['parameters'].get('prospective_scope_sha256')!=run['parameters'].get('prospective_scope_sha256')):
        raise HTTPException(409,'PROSPECTIVE_CONSTRUCT_TASK_MISMATCH')
    review=ProtocolFreeze(reviewed_target_policy_id=frozen['reviewed_policy_id'],
        reviewed_policy_sha256=frozen['reviewed_policy_sha256'],mode=frozen['mode'])
    if _reviewed_protocol(conn,rid,review)!=frozen:
        raise HTTPException(409,'PROSPECTIVE_CONSTRUCT_REVIEW_DRIFT')
    return {'scientific_status':'CONSTRUCT_QUALIFIED','policy_id':pid,'accession':frozen['accession'],
            'isoform':frozen['isoform'],'segments':frozen['segments'],'construct_sha256':frozen['construct_sha256'],
            'mapping_sha256':frozen['mapping_sha256'],'msa_sha256':frozen['msa_sha256'],
            'source_bindings':frozen['source_bindings'],'new_prediction_performed':False,'execution_authorized':False}


def compile_slots(conn,research_id,policy_id,body):
    from .prospective_seed_reuse import discover
    protocol=load_frozen(conn,research_id,policy_id)
    pin=protocol.get('returned_target')
    if pin and {str(mid) for mid in body.molecule_ids}!={pin['molecule_id']}:
        raise HTTPException(409,'RETURNED_TARGET_REQUIRES_EXACT_QUERY_MOLECULE')
    seen=set()
    slots=[]
    reused=[]
    for mid in sorted(set(body.molecule_ids),key=str):
        molecule=registered_molecule(conn,research_id,mid)
        if identity_blockers(conn,molecule):
            raise HTTPException(409,'PROSPECTIVE_MOLECULE_IDENTITY_NOT_QUALIFIED')
        identity=molecule['identity']
        key=(identity['full_inchikey'],identity['canonical_isomeric_smiles'])
        if key in seen:
            continue
        seen.add(key)
        prior=discover(conn,research_id,protocol,molecule)
        if prior:
            reused.append(prior)
        for seed in protocol['seeds']:
            if prior and seed==17:
                continue
            fields={'research_id':str(research_id),'molecule_id':str(mid),'identity_hash':identity['identity_hash'],
                    'full_inchikey':key[0],'policy_id':policy_id,'accession':protocol['accession'],
                    'construct_sha256':protocol['construct_sha256'],'msa_sha256':protocol['msa_sha256'],
                    'mapping_sha256':protocol['mapping_sha256'],'protocol_sha256':protocol['protocol_sha256'],'seed':seed}
            slots.append({**fields,'slot_sha256':digest(fields)})
    gross=len(slots)+len(reused)
    return {'policy_id':policy_id,'items':slots,'reused_first_seeds':reused,'maximum_records_before_verified_reuse':gross,
            'maximum_seconds_before_verified_reuse':gross*body.maximum_job_seconds,
            'remaining_jobs':len(slots),'remaining_maximum_seconds':len(slots)*body.maximum_job_seconds,'reservations_created':0,
            'execution_authorized':False,'next_required':'BOUND_RESOURCE_APPROVAL_AND_ADAPTER_PREFLIGHT'}


def create_protocol_router(db, mutate):
    from .scientific_preflight import record_evidence_change
    router=APIRouter(prefix='/api/v1/researches/{research_id}/prospective-protocols')

    @router.get('/cohorts')
    def cohorts(research_id:UUID):
        with db.transaction() as conn:
            assert_research(conn,research_id)
            rows=conn.execute("""SELECT b.id,b.kind,b.created_at,b.metadata->'request'->>'vina_below' AS vina_below,
                count(DISTINCT m.identity->>'identity_hash') AS identity_count
                FROM input_batches b JOIN molecules m ON m.batch_id=b.id
                WHERE b.research_id=%s AND b.kind IN ('DRUGCLIP','MOLECULES')
                AND m.role='CANDIDATE' AND m.identity_status='REGISTERED_AS_REPRESENTED'
                GROUP BY b.id ORDER BY b.created_at DESC,b.id""",(research_id,)).fetchall()
            return {'items':rows}

    @router.get('/reviews')
    def reviews(research_id:UUID):
        with db.transaction() as conn:
            assert_research(conn,research_id)
            items=conn.execute("""SELECT a.id,a.sha256,a.kind,a.relative_path FROM artifacts a JOIN runs r ON r.id=a.run_id
                WHERE r.research_id=%s AND a.kind IN ('PROTEIN_TARGET_SOURCE_RAW_RESPONSE','TARGET_MSA_RAW',
                'TARGET_MSA_PROCESSED_REFERENCE','TARGET_RESIDUE_MAPPING','SCIENTIFIC_PROTOCOL','TARGET_STRUCTURE',
                'PUBLIC_METADATA','PROSPECTIVE_PROTOCOL_SOURCE_REVIEW','PROSPECTIVE_SCIENTIFIC_INPUT')
                ORDER BY a.kind,a.id""",(research_id,)).fetchall()
            rows=conn.execute("""SELECT * FROM target_policies WHERE policy->>'research_id'=%s AND
                (status='PENDING_SCIENTIFIC_REVIEW' OR (status='APPROVED' AND policy->>'schema_version'='ProspectiveReviewedPolicy.v1'))
                ORDER BY id""",(str(research_id),)).fetchall()
            entries={}
            for row in rows:
                if row['status']=='PENDING_SCIENTIFIC_REVIEW':
                    entries[row['id']]={'draft_id':row['id'],'draft_sha256':digest(row['policy']),'status':row['status']}
            for row in rows:
                if row['status']=='APPROVED':
                    entry=entries.get(row['policy']['independent_review']['draft_id'])
                    if entry:
                        try:
                            current_scientific_review(conn,research_id,row['policy'])
                        except HTTPException:
                            if entry['status']!='APPROVED':
                                entry['status']='REVIEW_RECHECK_REQUIRED'
                            continue
                        entry.update(status='APPROVED',reviewed_policy_id=row['id'],reviewed_policy_sha256=digest(
                            {k:row[k] for k in ('id','version','target_accession','status','policy')}))
            return {'artifacts':[{'artifact_id':str(a['id']),'sha256':a['sha256'],'kind':a['kind'],
                'name':PurePosixPath(a['relative_path']).name} for a in items],'reviews':list(entries.values()),'execution_authorized':False}

    @router.get('/reference-options')
    def reference_options(research_id:UUID):
        from .prospective_screening import reference_options as options
        with db.transaction() as conn:
            research=assert_research(conn,research_id)
            try:
                return options(conn,research_id,research['target_accession'])
            except (ValueError,OSError,TypeError,KeyError):
                raise HTTPException(409,'REFERENCE_LITERATURE_RESULT_RECEIPT_REQUIRED') from None

    @router.get('/returned-target-options')
    def returned_targets(research_id:UUID):
        from .prospective_returned_target import binding
        with db.transaction() as conn:
            primary=assert_research(conn,research_id)['target_accession']
            options=[]
            held=0
            for row in conn.execute("""SELECT h.id,m.external_id FROM external_handoffs h JOIN molecules m ON m.id=h.molecule_id
                WHERE h.research_id=%s AND h.state IN ('TARGET_QUALIFICATION','READY') ORDER BY h.created_at,h.id""",(research_id,)).fetchall():
                try:
                    proved=binding(conn,research_id,primary,row['id'])
                except (HTTPException,ValueError,KeyError,TypeError,OSError):
                    held+=1
                    continue
                options.append({'id':str(row['id']),'accession':proved['accession'],'query_molecule':row['external_id']})
            return {'research_id':str(research_id),'items':options,'held':held,'execution_authorized':False}

    @router.post('/reviews')
    async def prepare_review(research_id:UUID,body:ReviewDraft,request:Request):
        return await mutate(request,lambda conn:draft_review(conn,research_id,body))

    @router.get('/reviews/{draft_id}')
    def review_content(research_id:UUID,draft_id:str):
        with db.transaction() as conn:
            payload=_draft(conn,research_id,draft_id)
            return {'draft_id':draft_id,'draft_sha256':digest(payload),'scientific_inputs':payload,
                    'required_review_topics':REVIEW_TOPICS,'proof_kind':REVIEW_KIND,
                    'independent_approval_kind':REVIEW_APPROVAL_KIND,'execution_authorized':False}

    @router.post('/reviews/{draft_id}/admit')
    async def review(research_id:UUID,draft_id:str,body:ReviewProof,request:Request):
        return await mutate(request,lambda conn:record_evidence_change(conn,research_id,
            lambda:admit_review(conn,research_id,draft_id,body)))

    @router.post('')
    async def register(research_id:UUID,body:ProtocolFreeze,request:Request):
        return await mutate(request,lambda conn:freeze(conn,research_id,body))

    @router.get('/{policy_id}')
    def read(research_id:UUID,policy_id:str):
        with db.transaction() as conn:
            return load_frozen(conn,research_id,policy_id)

    @router.post('/{policy_id}/preview')
    def preview(research_id:UUID,policy_id:str,body:SlotPreview):
        from .execution_accounting import cohort_occupancy
        with db.transaction() as conn:
            result=compile_slots(conn,research_id,policy_id,body)
            existing=cohort_occupancy(conn,research_id,policy_id,result['items'])
            occupied={r['slot_sha256'] for r in existing}
            new_count=sum(s['slot_sha256'] not in occupied for s in result['items'])
            return {**result,'existing_slots':existing,'new_job_ceiling':new_count,
                    'new_seconds_ceiling':new_count*body.maximum_job_seconds}

    return router
