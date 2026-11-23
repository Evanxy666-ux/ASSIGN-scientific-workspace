"""Evaluate a frozen, prospective three-seed cohort from registered original outputs."""
import json
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import Field

from .candidate_selection import require
from .candidate_target_pairs import primary_binding, validated_side
from .comparison_registry import ComparisonSide, artifact_store
from .db import json_value, new_id
from .external_handoffs import Strict, identity_blockers, registered_molecule
from .independent_target_registry import artifact
from .prospective_protocols import ProspectiveScreeningRules, load_frozen
from .screening_validation import _registered_properties
from ..scientific.construct_comparability import assess_comparability
from ..scientific.assay_evidence import qualifies_for_binding_reference
from ..scientific.literature import verified_reference_target
from ..scientific.contracts import digest
from ..scientific.reference_evaluation import summarize_contacts


class Outcome(Strict):
    registry_molecule_id: UUID
    seeds: ComparisonSide
    property_artifact_id: UUID
    identity_artifact_id: UUID | None = None


class ScreeningOutcomes(Strict):
    reference: Outcome
    candidates: list[Outcome] = Field(max_length=100)
    run_id: UUID | None = None
    reference_run_id: UUID | None = None


def scientific_rules(frozen):
    require(frozen.get('mode') == 'RESEARCH' and frozen.get('seeds') == [17,29,43],
            'PROSPECTIVE_SCREENING_THREE_QUALIFIED_SEEDS_REQUIRED')
    require(isinstance(frozen.get('candidate_selection_rules'),dict)
            and frozen.get('jaccard_policy') == 'COMMON_COVERAGE_2_OF_3_DISTINCT_SEEDS',
            'FROZEN_EXECUTABLE_COHORT_AND_JACCARD_RULES_REQUIRED')
    rules = ProspectiveScreeningRules.model_validate(frozen['candidate_selection_rules'])
    require(len(set(rules.candidate_ids)) == len(rules.candidate_ids)
            and rules.reference_molecule_id not in rules.candidate_ids, 'DISTINCT_FROZEN_COHORT_REQUIRED')
    return rules


def matched_reference(metadata, accession, key, activity_id):
    require(metadata.get('target_accession') == accession
            and (metadata.get('public_target_identity') or {}).get('accession') == accession
            and metadata.get('chembl_target_resolution') == 'EXACT_SINGLE_PROTEIN',
            'REGISTERED_EXACT_TARGET_LITERATURE_REQUIRED')
    records = [r for r in metadata.get('reference_candidates',[])
               if r.get('standard_inchikey') == key and activity_id in {str(a) for a in r.get('activity_ids',[])}]
    require(len(records) == 1,'LITERATURE_REFERENCE_IDENTITY_ACTIVITY_MISMATCH')
    assays = [r for r in metadata.get('assays',[]) if str(r.get('activity_id')) == activity_id
              and r.get('molecule_chembl_id') == records[0]['molecule_chembl_id']]
    require(len(assays) == 1,'UNIQUE_REGISTERED_REFERENCE_ASSAY_REQUIRED')
    assay = assays[0]
    require(qualifies_for_binding_reference(assay),'REGISTERED_REFERENCE_BINDING_ASSAY_REVIEW_REQUIRED')
    return assay


def frozen_cohort(conn,rid,frozen,rules):
    ref=registered_molecule(conn,rid,rules.reference_molecule_id)
    require(not identity_blockers(conn,ref) and frozen['reference_ligand'] in
            {str(ref['id']),ref['identity']['full_inchikey'],ref['external_id']},'FROZEN_REFERENCE_IDENTITY_REQUIRED')
    keys={ref['identity']['full_inchikey']}
    names={ref['external_id']}
    members=[]
    for mid in sorted(rules.candidate_ids,key=str):
        mol=registered_molecule(conn,rid,mid)
        require(not identity_blockers(conn,mol),'REGISTERED_COHORT_IDENTITY_REQUIRED')
        require(mol['role']=='CANDIDATE' and mol['identity']['full_inchikey'] not in keys and mol['external_id'] not in names,
                'FROZEN_COHORT_IDENTITY_OR_ALIAS_CONFLICT')
        keys.add(mol['identity']['full_inchikey'])
        names.add(mol['external_id'])
        members.append(mol)
    return ref,members


def reference_assay(conn,rid,frozen,rules,ref):
    pin=rules.literature_result.model_dump(mode='json')
    meta,raw=artifact(conn,rid,pin,'PUBLIC_METADATA')
    stored=conn.execute('SELECT payload,sha256 FROM literature_results WHERE run_id=%s',(meta['run_id'],)).fetchone()
    require(stored and stored['sha256']==pin['sha256'] and json.loads(raw)==stored['payload'],
            'REFERENCE_LITERATURE_RESULT_RECEIPT_REQUIRED')
    assay=matched_reference(stored['payload'], frozen['accession'], ref['identity']['full_inchikey'], rules.reference_activity_id)
    if rules.schema_version=='ProspectiveScreeningRules.v2':
        require(verified_reference_target(stored['payload'],frozen['accession'])==assay['target_chembl_id'],
                'COMPLETE_REGISTERED_TARGET_QUERY_REQUIRED')
    return assay


def reference_options(conn,rid,accession):
    """Only offer source records with intact bytes and an exact registered chemical identity."""
    molecules=conn.execute("""SELECT m.* FROM molecules m JOIN input_batches b ON b.id=m.batch_id
        WHERE b.research_id=%s AND m.smiles IS NOT NULL AND m.identity_status='REGISTERED_AS_REPRESENTED'
        ORDER BY m.id""",(rid,)).fetchall()
    identities={}
    for molecule in molecules:
        if not identity_blockers(conn,molecule):
            identities.setdefault(molecule['identity']['full_inchikey'],[]).append(str(molecule['id']))
    records=conn.execute("""SELECT a.id,a.sha256,l.payload FROM literature_results l JOIN runs r ON r.id=l.run_id
        JOIN artifacts a ON a.run_id=l.run_id AND a.sha256=l.sha256 AND a.kind='PUBLIC_METADATA'
        WHERE r.research_id=%s AND r.recipe='LITERATURE_SEARCH' AND r.target_policy_id=%s
          AND r.parameters->>'public_target'=%s ORDER BY a.id""",(rid,f'public-literature-{accession}-v2',accession)).fetchall()
    options=[]
    protein_sources=[]
    for item in records:
        pin={'artifact_id':str(item['id']),'sha256':item['sha256']}
        _,raw=artifact(conn,rid,pin,'PUBLIC_METADATA')
        require(json.loads(raw)==item['payload'],'REFERENCE_LITERATURE_RESULT_RECEIPT_REQUIRED')
        from .prospective_inputs import captured_uniprot
        if captured_uniprot(item['payload'],accession):
            identity=item['payload']['public_target_identity']
            protein_sources.append({**pin,'accession':accession,'entry_version':identity['entry_version'],
                                    'sequence_version':identity['sequence_version']})
        verified_target=verified_reference_target(item['payload'],accession)
        if not verified_target:
            continue
        for ref in item['payload'].get('reference_candidates',[]):
            key=ref.get('standard_inchikey')
            for activity in sorted(set(map(str,ref.get('activity_ids',[])))):
                try:
                    evidence=matched_reference(item['payload'],accession,key,activity)
                except HTTPException:
                    continue
                if evidence['target_chembl_id']!=verified_target:
                    continue
                options.append({'literature_result':pin,'reference_activity_id':activity,'full_inchikey':key,
                    'molecule_ids':identities.get(key,[]),'molecule_chembl_id':evidence['molecule_chembl_id'],
                    'endpoint':evidence['standard_type'],'value':evidence['standard_value'],'unit':evidence['standard_units'],
                    'document':evidence['document_chembl_id']})
    return {'research_id':str(rid),'registered_result_count':len(records),'items':options,
            'protein_sources':protein_sources,'new_computations':0}


def source_of(mol):
    return {'molecule_id':mol['external_id'], 'source_id':str(mol['source_record_id']),
            'registry_molecule_id':str(mol['id']), 'input_sha256':mol['input_sha256'],
            'source_input_batch_sha256':mol['input_sha256'],
            **{k:mol['identity'][k] for k in ('identity_hash','full_inchikey','canonical_isomeric_smiles')}}


def outcome(conn,rid,pid,entry,mol,source,store,binding,*,reference_method=False):
    require(entry.seeds.molecule_id == mol['external_id'], 'OUTCOME_EXTERNAL_MOLECULE_ID_MISMATCH')
    raw=[]
    result=validated_side(store,entry.seeds,mol,**binding,details=raw,reference_method=reference_method)
    phases={s['seed']:store.read(s['artifacts']['snapshot_artifact_id'],kind='CLOUD_SCIENTIFIC_PROVENANCE')[0]['run_id']
            for s in raw}
    for seed in raw:
        identifier=seed['artifacts']['snapshot_artifact_id']
        row = conn.execute("""SELECT t.id FROM artifacts a JOIN runs r ON r.id=a.run_id JOIN tasks t ON t.run_id=r.id
            JOIN external_jobs e ON e.task_id=t.id AND e.provider='CLOUD_BOLTZ'
            WHERE a.id=%s AND r.research_id=%s AND r.target_policy_id=%s AND t.kind='d2' AND t.status='COMPLETED'
            AND r.parameters->>'prospective_scope_sha256' IS NOT NULL AND t.parameters->>'registry_molecule_id'=%s
            AND t.parameters->>'seed'=%s AND e.remote_id=%s""",
            (identifier,rid,pid,str(mol['id']),str(seed['seed']),seed['binding']['job_id'])).fetchall()
        if not row and seed['seed']==17:
            from .prospective_seed_reuse import completed_gates
            refs=completed_gates(conn,rid,pid,mol['id'],list({phases[29],phases[43]}))
            require(len(refs)==1 and refs[0]['original_run_id']==str(phases[17])
                    and refs[0]['original_binding']==seed['binding']
                    and all(refs[0]['artifacts'][k]['artifact_id']==str(v) for k,v in seed['artifacts'].items()),
                    'ORIGINAL_VALIDATION_REUSE_GATE_REQUIRED')
        else:
            require(len(row) == 1,'ORIGINAL_COMPLETED_PROSPECTIVE_JOB_REQUIRED')
    prop_source=dict(source)
    if entry.identity_artifact_id:
        prop_source['identity_artifact_id']=str(entry.identity_artifact_id)
    props=_registered_properties(str(entry.property_artifact_id),prop_source,store)
    heavy=props['descriptors'].get('HeavyAtomCount')
    require(type(heavy) is int and 1 <= heavy <= 56, 'PROSPECTIVE_PREDICTION_DOMAIN_NOT_ESTABLISHED')
    return result,raw,props


def reference_contacts(subject_scope,seeds,reference_scope,refseeds,region):
    require(subject_scope and subject_scope==reference_scope and
            all(assess_comparability(a['identity'],b['identity'],comparison='REFERENCE').status=='COMPARABLE'
                for a,b in zip(seeds,refseeds,strict=True)), 'REFERENCE_PREDICTIONS_NOT_SCIENTIFICALLY_COMPARABLE')
    anchors=seeds[0]['contact_anchors']
    require({a['canonical'] for a in anchors} == set(region) and len(anchors)==len(region)
            and all(s['contact_anchors']==anchors for s in seeds+refseeds),'FROZEN_CONTACT_ANCHORS_DRIFT')
    contacts=summarize_contacts(seeds,refseeds,anchors=anchors)
    observed=contacts['seven_anchor_contacts']
    require(all(a['common_coverage'] and type(a['subject']['consensus_2_of_3']) is bool for a in observed)
            and contacts['consensus_j_res'] is not None,'REFERENCE_CONTACTS_NOT_COMPARABLE')
    return contacts


def compare(rules, subject, reference, region):
    outcome_record, seeds, _ = subject
    reference_record, refseeds, _ = reference
    subject_scope=outcome_record['scientific_scope_sha256']
    reference_scope=reference_record['scientific_scope_sha256']
    if rules.schema_version=='ProspectiveScreeningRules.v2':
        from .prospective_results import matched_contact_method
        subject_scope=reference_scope=matched_contact_method(seeds,refseeds)
    contacts=reference_contacts(subject_scope,seeds,reference_scope,refseeds,region)
    if rules.schema_version=='ProspectiveScreeningRules.v2':
        contacts={**contacts,'comparison_method':'ProspectiveReferenceContactMethod.v1','reference_method_sha256':subject_scope}
    observed=contacts['seven_anchor_contacts']
    fraction=sum(a['subject']['consensus_2_of_3'] for a in observed)/len(observed)
    failures=[]
    if outcome_record['predicted_median_nm'] > rules.maximum_median_nm:
        failures.append('ABOVE_FROZEN_PREDICTED_MEDIAN_LIMIT')
    if contacts['consensus_j_res'] < rules.minimum_consensus_jaccard:
        failures.append('BELOW_FROZEN_REFERENCE_JACCARD')
    if fraction < rules.minimum_anchor_fraction:
        failures.append('BELOW_FROZEN_ANCHOR_FRACTION')
    return contacts,failures


def evaluate_result(conn,rid,pid,body):
    frozen=load_frozen(conn,rid,pid)
    rules=scientific_rules(frozen)
    require(frozen.get('independent_review'), 'INDEPENDENT_PROSPECTIVE_SCREENING_RULE_REVIEW_REQUIRED')
    ref,members=frozen_cohort(conn,rid,frozen,rules)
    if body.run_id is not None:
        from .prospective_execution import _scope
        _scope(conn,rid,pid,body.run_id)
        ref_run=body.reference_run_id or body.run_id
        if ref_run!=body.run_id:
            _scope(conn,rid,pid,ref_run)
        for entry,selected_run in [(body.reference,ref_run),*((c,body.run_id) for c in body.candidates)]:
            molecule=registered_molecule(conn,rid,entry.registry_molecule_id)
            selectors,reason=existing_selectors(conn,rid,pid,frozen,molecule,run_id=selected_run)
            require(not reason and selectors and Outcome.model_validate(selectors)==entry,'SELECTED_EXECUTION_OUTCOME_BINDING_MISMATCH')
    else:
        require(body.reference_run_id is None,'SELECTED_EXECUTION_SCOPE_REQUIRED')
    require(body.run_id is not None or rules.schema_version=='ProspectiveScreeningRules.v1','SELECTED_EXECUTION_SCOPE_REQUIRED')
    require(body.reference.registry_molecule_id==rules.reference_molecule_id,
            'FROZEN_REFERENCE_IDENTITY_REQUIRED')
    pin=rules.literature_result.model_dump(mode='json')
    assay=reference_assay(conn,rid,frozen,rules,ref)
    entries={e.registry_molecule_id:e for e in body.candidates}
    require(len(entries)==len(body.candidates) and set(entries)<=set(rules.candidate_ids),'OUTCOME_OUTSIDE_FROZEN_COHORT')
    store=artifact_store(conn,rid)
    binding=primary_binding(conn,rid,frozen)
    method={'reference_method':True} if rules.schema_version=='ProspectiveScreeningRules.v2' else {}
    reference=outcome(conn,rid,pid,body.reference,ref,source_of(ref),store,binding,**method)
    sources,dimensions,candidates,comparisons=[],[],[],[]
    for mol in members:
        mid=mol['id']
        source=source_of(mol)
        sources.append(source)
        missing=[]
        if mid not in entries:
            missing=missing+['REGISTERED_CANDIDATE_OUTCOME_REQUIRED']
        failures=[]
        props=None
        if not missing:
            try:
                observed=outcome(conn,rid,pid,entries[mid],mol,source,store,binding,**method)
                result,seeds,props=observed
                contacts,failures=compare(rules,observed,reference,frozen['binding_region'])
            except HTTPException as error:
                if error.detail not in {'PROSPECTIVE_PREDICTION_DOMAIN_NOT_ESTABLISHED','REFERENCE_CONTACTS_NOT_COMPARABLE',
                                        'REFERENCE_PREDICTIONS_NOT_SCIENTIFICALLY_COMPARABLE'}:
                    raise
                missing.append(error.detail)
        if not missing:
            comparisons.append({'reference_id':ref['external_id'],'subject':{'molecule_id':mol['external_id']},
                'subject_affinity':{'seeds':[s['seed'] for s in seeds],'raw_values':[s['affinity_pred_value'] for s in seeds]},
                'formal_ranking_eligible':not failures if rules.schema_version=='ProspectiveScreeningRules.v2' else True,
                'contacts':contacts,'original_outcome':result})
            if not failures:
                candidates.append({**source,'predicted_median_ic50_like_nm':result['predicted_median_nm'],'gate0':'PASS'})
        decisions='HOLD' if missing else 'THRESHOLDS_NOT_MET' if failures else 'MEETS_EXISTING_RULES'
        dimensions.append({'molecule_id':mol['external_id'],'decision':decisions,'formal_ranking_eligible':not missing and not failures,
                           'missing_reasons':missing,'evaluated_artifact_selectors':entries[mid].model_dump(mode='json') if mid in entries else None,
                           'rules':{'threshold_failures':failures,'admet_annotations':props}})
    protocol={'policy_id':pid,'frozen_policy_sha256':digest(frozen),'policy_sha256':binding['policy_sha256'],
        'construct':binding['construct'],'protocol_sha256':reference[0]['protocol_sha256'],'seeds':frozen['seeds'],
        'sources':sources,'references':[ref['external_id']],'rules':rules.model_dump(mode='json')}
    if body.run_id is not None:
        protocol['run_id']=str(body.run_id)
        if body.reference_run_id and body.reference_run_id!=body.run_id:
            protocol['reference_run_id']=str(body.reference_run_id)
    protocol['plan_sha256']=digest(protocol)
    report={'schema_version':'ProspectiveScreeningResult.v1','research_id':str(rid),'plan_sha256':protocol['plan_sha256'],
        'candidate_count':len(candidates),'candidate_set':candidates,'qualification_dimensions':dimensions,
        'registered_comparisons':comparisons,'reference_outcome':reference[0],'reference_properties':reference[2],
        'reference_assay':assay,'reference_literature':pin,'new_computations':0,
        'status':'PARTIAL' if any(d['missing_reasons'] for d in dimensions) else 'COMPLETE',
        'limitations':['COMPUTATIONAL_SCREENING_ONLY','REFERENCE_ASSAY_NOT_PREDICTION_CALIBRATION']}
    report['result_sha256']=digest(report)
    return {'protocol':protocol,'result':report}


def register_result(conn,rid,pid,body):
    value=evaluate_result(conn,rid,pid,body)
    sha=digest(value)
    row=conn.execute("""INSERT INTO candidate_prospective_screenings(id,research_id,policy_id,payload,sha256)
        VALUES(%s,%s,%s,%s,%s) ON CONFLICT(research_id,sha256) DO NOTHING RETURNING id""",
        (new_id(),rid,pid,json_value(value),sha)).fetchone()
    if row is None:
        row=conn.execute('SELECT id FROM candidate_prospective_screenings WHERE research_id=%s AND sha256=%s',(rid,sha)).fetchone()
    return {'id':str(row['id']),'sha256':sha,'result':value['result']}


def read_result(conn,rid,identifier,sha):
    row=conn.execute('SELECT * FROM candidate_prospective_screenings WHERE id=%s AND research_id=%s',(identifier,rid)).fetchone()
    require(row and row['sha256']==sha==digest(row['payload']),'PROSPECTIVE_SCREENING_RECEIPT_DRIFT')
    protocol,report=row['payload']['protocol'],row['payload']['result']
    require(protocol['policy_id']==row['policy_id'] and digest(load_frozen(conn,rid,row['policy_id']))==protocol['frozen_policy_sha256']
            and report['research_id']==str(rid) and report['schema_version']=='ProspectiveScreeningResult.v1'
            and report['result_sha256']==digest({k:v for k,v in report.items() if k!='result_sha256'})
            and report['plan_sha256']==protocol['plan_sha256']==digest({k:v for k,v in protocol.items() if k!='plan_sha256'})
            and report['candidate_count']==len(report['candidate_set']),'PROSPECTIVE_SCREENING_RULES_OR_RESULT_DRIFT')
    return report,protocol


def seed_pins(conn,rid,pid,frozen,mol,*,run_id=None):
    return conn.execute("""SELECT d.run_id,d.parameters->>'seed' AS seed,s.id AS snapshot,q.id AS qc,p.id AS plip
        FROM runs r JOIN tasks d ON d.run_id=r.id AND d.kind='d2' AND d.status='COMPLETED'
        JOIN external_jobs x ON x.task_id=d.id AND x.provider='CLOUD_BOLTZ' AND x.remote_id IS NOT NULL
        JOIN artifacts s ON s.run_id=r.id AND s.execution_id=d.execution_id AND s.kind='CLOUD_SCIENTIFIC_PROVENANCE'
            AND right(s.relative_path,length('/CLOUD_SNAPSHOT.json'))='/CLOUD_SNAPSHOT.json'
        JOIN task_dependencies e ON e.run_id=r.id AND e.depends_on=d.node_key
        JOIN tasks qt ON qt.run_id=r.id AND qt.node_key=e.node_key AND qt.kind='qc' AND qt.status='COMPLETED'
        JOIN artifacts q ON q.run_id=r.id AND q.execution_id=qt.execution_id AND q.id::text=qt.result->>'artifact_id'
        JOIN task_dependencies f ON f.run_id=r.id AND f.depends_on=qt.node_key
        JOIN tasks pt ON pt.run_id=r.id AND pt.node_key=f.node_key AND pt.kind='plip' AND pt.status='COMPLETED'
        JOIN artifacts p ON p.run_id=r.id AND p.execution_id=pt.execution_id AND p.id::text=pt.result->>'artifact_id'
        WHERE r.research_id=%s AND r.target_policy_id=%s AND r.parameters->>'prospective_scope_sha256' IS NOT NULL
          AND d.parameters->>'registry_molecule_id'=%s AND d.parameters->>'target_accession'=%s
          AND q.kind='SCIENTIFIC_NODE_RESULT' AND p.kind='SCIENTIFIC_NODE_RESULT'
          AND (%s::uuid IS NULL OR d.run_id=%s::uuid) ORDER BY seed""",
        (rid,pid,str(mol['id']),frozen['accession'],run_id,run_id)).fetchall()


def existing_selectors(conn,rid,pid,frozen,mol,*,run_id=None):
    rows=seed_pins(conn,rid,pid,frozen,mol,run_id=run_id)
    containing_runs=list({r['run_id'] for r in rows})
    if sorted(int(r['seed']) for r in rows)==[29,43]:
        from .prospective_seed_reuse import completed_gates
        refs=completed_gates(conn,rid,pid,str(mol['id']),containing_runs)
        if run_id is not None:
            from .prospective_execution import _scope
            scope=_scope(conn,rid,pid,run_id)['scope']
            expected=[r for r in scope.get('reused_first_seeds',[]) if r['registered_molecule_id']==mol['external_id']]
            require(len(refs)==1 and refs==expected,'ORIGINAL_VALIDATION_REUSE_GATE_REQUIRED')
        if len(refs)==1:
            p=refs[0]['artifacts']
            rows=[{'seed':17,'snapshot':p['snapshot_artifact_id']['artifact_id'],'qc':p['qc_artifact_id']['artifact_id'],
                   'plip':p['plip_artifact_id']['artifact_id'],'run_id':refs[0]['original_run_id']},*rows]
    if sorted(int(r['seed']) for r in rows)!=[17,29,43]:
        return None,'INCOMPLETE_OR_AMBIGUOUS_REGISTERED_SEED_CHAIN'
    props=conn.execute("""SELECT a.id AS property_id,i.id AS identity_id FROM tasks t
        JOIN artifacts a ON a.run_id=t.run_id AND a.execution_id=t.execution_id AND a.id::text=t.result->>'artifact_id'
        JOIN task_dependencies d ON d.run_id=t.run_id AND d.node_key=t.node_key
        JOIN tasks ti ON ti.run_id=t.run_id AND ti.node_key=d.depends_on AND ti.kind='identity_qc' AND ti.status='COMPLETED'
        JOIN artifacts i ON i.run_id=ti.run_id AND i.execution_id=ti.execution_id AND i.id::text=ti.result->>'artifact_id'
        WHERE t.run_id=ANY(%s::uuid[]) AND t.kind='properties' AND t.status='COMPLETED'
         AND t.parameters->>'registry_molecule_id'=%s AND a.kind='SCIENTIFIC_NODE_RESULT' AND i.kind='SCIENTIFIC_NODE_RESULT'""",
        (containing_runs,str(mol['id']))).fetchall()
    if len(props)!=1:
        return None,'INCOMPLETE_OR_AMBIGUOUS_REGISTERED_PROPERTY_CHAIN'
    selectors={'registry_molecule_id':str(mol['id']),'property_artifact_id':str(props[0]['property_id']),
        'identity_artifact_id':str(props[0]['identity_id']),'seeds':{'molecule_id':mol['external_id'],
        'target_accession':frozen['accession'],'seeds':[{'seed':int(r['seed']),'snapshot_artifact_id':str(r['snapshot']),
        'qc_artifact_id':str(r['qc']),'plip_artifact_id':str(r['plip'])} for r in rows]}}
    return selectors,None


def screening_preview(conn,rid,pid,run_id=None,reference_run_id=None):
    frozen=load_frozen(conn,rid,pid)
    rules=scientific_rules(frozen)
    ref,parents=frozen_cohort(conn,rid,frozen,rules)
    payload={'candidates':[]}
    missing=[]
    receipts=[]
    reference_runs=[]
    require(run_id is not None or reference_run_id is None,'SELECTED_EXECUTION_SCOPE_REQUIRED')
    if run_id is not None:
        from .prospective_execution import _scope
        _scope(conn,rid,pid,run_id)
        payload['run_id']=str(run_id)
        reference_runs=[{'id':str(row['id']),'created_at':row['created_at']} for row in conn.execute("""
            SELECT r.id,r.created_at FROM runs r WHERE r.research_id=%s AND r.target_policy_id=%s
            AND r.parameters ? 'prospective_scope_sha256' AND EXISTS (SELECT 1 FROM tasks t WHERE
                t.run_id=r.id AND t.kind='d2' AND t.parameters->>'registry_molecule_id'=%s)
            ORDER BY r.created_at,r.id""",(rid,pid,str(ref['id']))).fetchall()]
        if reference_run_id and reference_run_id!=run_id:
            _scope(conn,rid,pid,reference_run_id)
            require(any(r['id']==str(reference_run_id) for r in reference_runs),'REFERENCE_RUN_MUST_CONTAIN_FROZEN_REFERENCE')
            payload['reference_run_id']=str(reference_run_id)
        for row in conn.execute("""SELECT id,sha256 FROM candidate_prospective_screenings WHERE research_id=%s
          AND policy_id=%s AND payload->'protocol'->>'run_id'=%s ORDER BY created_at DESC,id""",(rid,pid,str(run_id))).fetchall():
            result,_=read_result(conn,rid,row['id'],row['sha256'])
            receipts.append({'id':str(row['id']),'sha256':row['sha256'],'candidate_count':result['candidate_count'],'status':result['status']})
    try:
        reference_assay(conn,rid,frozen,rules,ref)
    except HTTPException as error:
        missing.append({'reason':error.detail})
    for mol in [ref,*parents]:
        selected_run=(reference_run_id or run_id) if mol['id']==ref['id'] else run_id
        value,reason=existing_selectors(conn,rid,pid,frozen,mol,run_id=selected_run)
        if reason:
            missing.append({'molecule_id':str(mol['id']),'reason':reason})
        elif mol['id']==ref['id']:
            payload['reference']=value
        else:
            payload['candidates'].append(value)
    qualification=None
    if not missing and run_id is not None:
        try:
            result=evaluate_result(conn,rid,pid,ScreeningOutcomes.model_validate(payload))['result']
            qualification={'status':result['status'],'candidate_count':result['candidate_count'],
                'decisions':[{'molecule_id':d['molecule_id'],'decision':d['decision'],'reasons':d['missing_reasons'],
                              'threshold_failures':d['rules']['threshold_failures']} for d in result['qualification_dimensions']]}
        except HTTPException as error:
            missing.append({'reason':error.detail})
    return {'status':'HOLD' if missing else 'READY_FOR_SCIENTIFIC_REVIEW','missing':missing,
            'selectors':None if missing else payload,'receipts':receipts,'reference_runs':reference_runs,
            'qualification':qualification,'new_computations':0}


def create_screening_router(db,mutate):
    router=APIRouter(prefix='/api/v1/researches/{research_id}/prospective-protocols/{policy_id}')

    @router.get('/executions/{run_id}/results')
    def results(research_id:UUID,policy_id:str,run_id:UUID):
        from .prospective_results import read_summary
        with db.transaction() as conn:
            return read_summary(conn,research_id,policy_id,run_id)

    @router.get('/executions/{run_id}/results/report.{kind}')
    def prediction_report(research_id:UUID,policy_id:str,run_id:UUID,kind:Literal['csv','html','pdf'],
                          locale:Literal['zh','en'],summary_sha256:str):
        from .prediction_report import render_report
        summary=results(research_id,policy_id,run_id)
        require(summary['status']=='AVAILABLE' and summary['summary_sha256']==summary_sha256,
                'VERIFIED_PREDICTION_SNAPSHOT_REQUIRED')
        data=render_report(summary,locale,kind,summary_sha256)
        media={'csv':'text/csv','html':'text/html','pdf':'application/pdf'}[kind]
        return Response(data,media_type=media,headers={
            'Content-Disposition':f'attachment; filename="predictions-{summary_sha256[:16]}-{locale}.{kind}"',
            'X-Summary-SHA256':summary_sha256})

    @router.get('/screening-preview')
    def preview(research_id:UUID,policy_id:str,run_id:UUID|None=None,reference_run_id:UUID|None=None):
        with db.transaction() as conn:
            try:
                return screening_preview(conn,research_id,policy_id,run_id,reference_run_id)
            except (ValueError,KeyError,OSError,TypeError,IndexError):
                raise HTTPException(409,'PROSPECTIVE_SCREENING_REGISTERED_INPUT_NOT_QUALIFIED') from None

    @router.post('/screening-results')
    async def publish(research_id:UUID,policy_id:str,body:ScreeningOutcomes,request:Request):
        def operation(conn):
            try:
                return register_result(conn,research_id,policy_id,body)
            except (ValueError,KeyError,OSError,TypeError,IndexError):
                raise HTTPException(409,'PROSPECTIVE_SCREENING_REGISTERED_INPUT_NOT_QUALIFIED') from None
        return await mutate(request,operation,offload=True)
    return router
