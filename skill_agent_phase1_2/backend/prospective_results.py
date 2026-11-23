"""Immutable, run-scoped prediction results, independent of the availability of a reference."""
import hashlib
import json
from collections import Counter
from pathlib import PurePosixPath
from fastapi import HTTPException

from .artifacts import verified_bytes
from .candidate_selection import require
from .candidate_target_pairs import primary_binding, validated_side
from .comparison_registry import ComparisonSide, artifact_store
from .external_handoffs import registered_molecule, identity_blockers
from .prospective_protocols import load_frozen
from .prospective_screening import seed_pins, reference_contacts, frozen_cohort, reference_assay, scientific_rules
from .prospective_seed_reuse import completed_gates
from ..scientific.contracts import digest


def consensus(details):
    require(sorted(s['seed'] for s in details)==[17,29,43],'COMPLETE_UNIQUE_CONTACT_SEEDS_REQUIRED')
    common=set.intersection(*(set(s['coverage']) for s in details))
    counts=Counter()
    for seed in details:
        counts.update({c['canonical_position'] for c in seed['contacts']} & common)
    return sorted(common), sorted(pos for pos,count in counts.items() if count>=2)


def matched_contact_method(subject,reference):
    subjects={s['reference_method_sha256'] for s in subject}
    references={s['reference_method_sha256'] for s in reference}
    require(len(subjects)==1 and all(subjects) and subjects==references and len({s['plip_version'] for s in subject+reference})==1,
            'REFERENCE_PREDICTIONS_NOT_SCIENTIFICALLY_COMPARABLE')
    return subjects.pop()


def compare_contacts(subject,reference,region):
    try:
        key=matched_contact_method(subject,reference)
        result=reference_contacts(key,subject,key,reference,region)
    except HTTPException:
        return None
    return {'reference_status':'COMPARABLE','jaccard':result['consensus_j_res'],
            'comparison_method':'ProspectiveReferenceContactMethod.v1','reference_method_sha256':key,
            'comparison_common_coverage':result['common_coverage']}


def collect(conn,run,scope):
    rid,pid,run_id=run['research_id'],run['target_policy_id'],run['id']
    frozen=load_frozen(conn,rid,pid)
    require(frozen['mode']=='RESEARCH' and frozen['seeds']==[17,29,43],'RESEARCH_SCOPE_REQUIRED')
    binding=primary_binding(conn,rid,frozen)
    store=artifact_store(conn,rid)
    rows_by_molecule={}
    has_reference=isinstance(frozen.get('candidate_selection_rules'),dict) and frozen.get('jaccard_policy')=='COMMON_COVERAGE_2_OF_3_DISTINCT_SEEDS'
    for mid in sorted({slot['molecule_id'] for slot in scope['slots']}):
        mol=registered_molecule(conn,rid,mid)
        require(not identity_blockers(conn,mol),'REGISTERED_COHORT_IDENTITY_REQUIRED')
        pins=seed_pins(conn,rid,pid,frozen,mol,run_id=run_id)
        if sorted(int(r['seed']) for r in pins)==[29,43]:
            refs=completed_gates(conn,rid,pid,mid,[run_id])
            frozen_refs=[r for r in scope.get('reused_first_seeds',[]) if r['registered_molecule_id']==mol['external_id']]
            require(len(refs)==1 and refs==frozen_refs,'ORIGINAL_VALIDATION_REUSE_GATE_REQUIRED')
            items=refs[0]['artifacts']
            pins=[{'seed':17,**{k:items[k+'_artifact_id']['artifact_id'] for k in ('snapshot','qc','plip')}},*pins]
        side=ComparisonSide(molecule_id=mol['external_id'],target_accession=frozen['accession'],
            seeds=[{'seed':int(p['seed']),'snapshot_artifact_id':p['snapshot'],'qc_artifact_id':p['qc'],
                    'plip_artifact_id':p['plip']} for p in pins])
        details=[]
        result=validated_side(store,side,mol,**binding,details=details,**({'reference_method':True} if has_reference else {}))
        common,conserved=consensus(details)
        for point,seed in zip(result['seeds'],details,strict=True):
            require(point['seed']==seed['seed'],'PREDICTION_SEED_BINDING_DRIFT')
            affinity=seed['affinity_evidence']
            point.update(predicted_binder_probability=affinity['raw_fields']['affinity_probability_binary'],
                         affinity_evidence=affinity)
            anchor,_=store.read(seed['artifacts']['plip_artifact_id'],kind='SCIENTIFIC_NODE_RESULT')
            path=store.root/PurePosixPath(anchor['relative_path']).parent/'selected_complex.pdb'
            selected,_=store.related(anchor,path,kind='CLOUD_SCIENTIFIC_PROVENANCE',same_execution=True)
            point.update(contact_events=len(seed['contacts']),canonical_residues=len({c['canonical_position'] for c in seed['contacts']}),
                         selected_structure_artifact_id=str(selected['id']),selected_structure_sha256=selected['sha256'])
        vals=[s['predicted_nm'] for s in result['seeds']]
        result.update(molecule_id=mol['external_id'],registry_molecule_id=mid,identity_sha256=mol['identity']['identity_hash'],
            predicted_range_nm=[min(vals),max(vals)],consensus_residues=conserved,common_coverage=common,
            reference_status='NOT_AVAILABLE',jaccard=None)
        rows_by_molecule[mid]=(result,details)
    if has_reference:
        rules=scientific_rules(frozen)
        ref_id=str(rules.reference_molecule_id)
        if ref_id in rows_by_molecule:
            try:
                refmol,_=frozen_cohort(conn,rid,frozen,rules)
                reference_assay(conn,rid,frozen,rules,refmol)
                qualified=bool(frozen.get('independent_review'))
            except HTTPException:
                qualified=False
            _,other=rows_by_molecule[ref_id]
            candidates={str(i) for i in rules.candidate_ids}
            for mid,(row,samples) in rows_by_molecule.items():
                if mid==ref_id or mid not in candidates: continue
                row['reference_status']='NOT_COMPARABLE'
                if not qualified: continue
                comparison=compare_contacts(samples,other,frozen['binding_region'])
                if comparison:
                    row.update(reference_molecule_id=ref_id,**comparison)
    return {'schema_version':'ProspectiveThreeSeedSummary.v2','evidence_package_schema':'ProspectiveThreeSeedEvidence.v2','research_id':str(rid),'run_id':str(run_id),
            'target_policy_id':pid,'scientific_scope_sha256':digest(frozen),'scope_sha256':digest(scope),
            'metric':'predicted IC50-like','unit':'nM','experimental_measurements':False,
            'molecules':[s[0] for s in rows_by_molecule.values()]}


def read_summary(conn,rid,pid,run_id):
    from .prospective_execution import _scope
    scope=_scope(conn,rid,pid,run_id)
    row=conn.execute("""SELECT a.*,t.result AS publication,z.id AS zip_id,z.sha256 AS zip_sha256 FROM tasks t JOIN artifacts a ON a.run_id=t.run_id
        AND a.execution_id=t.execution_id AND a.id::text=t.result->>'evidence_package_artifact_id'
        LEFT JOIN artifacts z ON z.run_id=t.run_id AND z.execution_id=t.execution_id
        AND z.id::text=t.result->>'three_seed_zip_artifact_id' AND z.sha256=t.result->>'three_seed_zip_sha256'
        AND z.kind='PROSPECTIVE_EVIDENCE_PACKAGE'
        WHERE t.run_id=%s AND t.kind='evidence_assembly' AND t.status='COMPLETED' AND a.kind='EVIDENCE'""",(run_id,)).fetchone()
    if not row:
        return {'status':'WAITING','molecules':[]}
    require(row['publication']['sha256']==row['sha256'],'SUMMARY_ARTIFACT_HASH_DRIFT')
    summary=json.loads(verified_bytes(row)).get('prospective_three_seed')
    if summary is None:
        return {'status':'WAITING','molecules':[]}
    if summary.get('evidence_package_schema') or 'three_seed_zip_artifact_id' in row['publication'] or 'three_seed_zip_sha256' in row['publication']:
        require(row['zip_id'] and row['zip_sha256'],'SUMMARY_ZIP_BINDING_DRIFT')
    require(summary['scope_sha256']==digest(scope['scope']) and summary['research_id']==str(rid)
            and summary['target_policy_id']==pid and summary['run_id']==str(run_id),'SUMMARY_SCOPE_DRIFT')
    from .prospective_evidence_zip import _json_bytes
    return {**summary,'status':'AVAILABLE','artifact_id':str(row['id']),'sha256':row['sha256'],
            'summary_sha256':hashlib.sha256(_json_bytes(summary)).hexdigest(),
            'package_artifact_id':str(row['zip_id']) if row['zip_id'] else None,'package_sha256':row['zip_sha256']}
