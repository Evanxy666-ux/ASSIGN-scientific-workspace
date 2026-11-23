"""Bind an independently reviewed prospective target to its original website query."""
import json
from fastapi import HTTPException

from .candidate_selection import require
from .db import serializable
from .external_handoffs import get_handoff, current_query_proof, trusted_target_proof, require_current_review_handoff
from .protein_target_registry import load_resolution_panel
from .independent_target_registry import artifact
from ..scientific.contracts import digest


def binding(conn,rid,primary,handoff_id):
    row=get_handoff(conn,handoff_id)
    require(str(row['research_id'])==str(rid) and row['state'] in {'TARGET_QUALIFICATION','READY'}
            and row['manifest'].get('contract_version')=='2.0'
            and row['manifest'].get('query_origin','PROSPECTIVE')=='PROSPECTIVE','QUALIFIED_PROSPECTIVE_RETURN_REQUIRED')
    require_current_review_handoff(conn,row)
    result=conn.execute('SELECT * FROM external_handoff_results WHERE handoff_id=%s',(handoff_id,)).fetchone()
    require(result,'QUALIFIED_PROSPECTIVE_RETURN_REQUIRED')
    query,errors=current_query_proof(conn,row,result)
    require(query and not errors,'VERIFIED_WEBSITE_QUERY_REQUIRED')
    qualification=row['qualification'] or {}
    require(qualification.get('status')=='QUALIFIED' and qualification.get('target_panel_id')
            and qualification.get('result_binding_sha256')==result['binding_sha256'],'CURRENT_RETURNED_TARGET_PANEL_REQUIRED')
    panel=load_resolution_panel(conn,handoff_id,qualification['target_panel_id'])
    payload=panel['payload']
    target_proof,errors=trusted_target_proof(conn,row,result,panel)
    selection=payload.get('selection') or {}
    require(qualification.get('panel_sha256')==digest(payload) and target_proof and not errors
            and selection.get('status')=='SELECTED_FOR_PREDICTION' and selection.get('selection_before_prediction') is True,
            'CURRENT_INDEPENDENT_RETURNED_TARGET_REVIEW_REQUIRED')
    selected=selection['selected']
    target=selected['target']
    q=selected['qualification']
    _,review=artifact(conn,rid,{'artifact_id':target_proof['proof_artifact_id'],'sha256':target_proof['proof_sha256']})
    audited=[t for t in json.loads(review)['targets'] if t['target_id']==target['target_id']]
    require(target['accession']!=primary and target['isoform']=='canonical' and target['species_taxid']==9606
            and q['construct']['scientific_status']=='ELIGIBLE' and q['construct']['approved'] is True
            and q.get('pocket_mapping') and q['construct_sha256']==digest(q['construct'])
            and q['mapping_sha256']==digest(q['mapping']) and len(audited)==1,'RETURNED_TARGET_CONSTRUCT_OR_POCKET_NOT_QUALIFIED')
    return {'schema':'ProspectiveReturnedTarget.v1','handoff_id':str(row['id']),'molecule_id':str(row['molecule_id']),
            'primary_accession':primary,'accession':target['accession'],'sequence_sha256':target['sequence_sha256'],
            'target_panel_id':panel['id'],'panel_sha256':qualification['panel_sha256'],
            'return_sha256':result['binding_sha256'],'query_proof_sha256':digest(serializable(query)),
            'structure_proof_sha256':digest(serializable(target_proof)),'construct_sha256':q['construct_sha256'],
            'mapping_sha256':q['mapping_sha256'],'native_policy_sha256':q['policy_sha256'],
            'structure_sha256':audited[0]['evidence']['structure']['sha256'],'structure_chain':audited[0]['chain'],
            'pocket_positions':sorted({p['canonical_position'] for p in q['pocket_mapping']})}


def current(conn,rid,primary,pin):
    try:
        live=binding(conn,rid,primary,pin['handoff_id'])
    except (KeyError,ValueError,TypeError,OSError):
        raise HTTPException(409,'CURRENT_INDEPENDENT_RETURNED_TARGET_REVIEW_REQUIRED') from None
    require(live==pin,'RETURNED_TARGET_SOURCE_BINDING_DRIFT')
    return live
