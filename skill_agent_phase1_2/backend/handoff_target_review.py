"""Import a specialist's signed source or construct dossier for the exact website return."""
import base64
import hashlib
from uuid import UUID,uuid5

from fastapi import APIRouter,HTTPException,Request
from pydantic import Field
from typing import Literal

from . import external_handoffs as h, protein_target_registry as registry
from .artifacts import register
from .config import PLATFORM_ROOT
from .db import json_value
from .prospective_inputs import source_run,store_bytes,scientific_json
from .prospective_review_import import SignedReview,verify_signatures
from ..run_paths import guarded
from ..scientific.contracts import canonical_json,digest,is_sha256


class Attachment(h.Strict):
    content_base64:str=Field(min_length=4,max_length=3_000_000)

def material_folder(hid):
    return guarded(PLATFORM_ROOT/'handoff_target_review'/str(UUID(str(hid))))


def require_verified_return(conn,hid,*,lock=False):
    handoff=h.get_handoff(conn,hid,lock=lock)
    h.require_current_review_handoff(conn,handoff)
    result=conn.execute('SELECT * FROM external_handoff_results WHERE handoff_id=%s',(hid,)).fetchone()
    if (not result or handoff['manifest'].get('contract_version')!='2.0'
            or handoff['manifest'].get('query_origin','PROSPECTIVE')!='PROSPECTIVE'):
        raise HTTPException(409,'PROSPECTIVE_REGISTERED_RETURN_REQUIRED')
    proof,errors=h.current_query_proof(conn,handoff,result)
    if not proof or errors:
        raise HTTPException(409,'VERIFIED_WEBSITE_QUERY_REQUIRED')
    return handoff,result

def ingest(conn,hid,purpose,body):
    from .handoff_continuation import lock_research_roots_for_handoff
    lock_research_roots_for_handoff(conn,hid)
    handoff,result=require_verified_return(conn,hid,lock=True)
    rid=handoff['research_id']
    raw=body.original_json.encode()
    sha=hashlib.sha256(raw).hexdigest()
    try:
        signed=scientific_json(raw)
        expected={'schema':'SignedOfftargetReview.v1','purpose':purpose,'decision':'APPROVE',
                  'research_id':str(rid),'handoff_id':str(hid),'request_manifest_sha256':handoff['manifest_sha256'],
                  'result_binding_sha256':result['binding_sha256']}
        if any(signed[k]!=v for k,v in expected.items()) or signed['preparer_id']==signed['reviewer_id']:
            raise ValueError()
    except (KeyError,ValueError,TypeError):
        raise HTTPException(409,'SIGNED_TARGET_REVIEW_BINDING_INVALID') from None
    enrollment=verify_signatures(raw,signed,body,namespace='assign-offtarget-review-v1')
    kind=registry.PROOF_KIND if purpose=='sources' else 'DRUGCLIP_TARGET_QUALIFICATION_PROOF'
    old=h._reviewed_proofs(conn,handoff,kind)
    if old:
        if len(old)==1 and old[0][0]['decision'].get('signed_original_sha256')==sha:
            return {'status':'REVIEW_REGISTERED','proof_sha256':old[0][1]['sha256']}
        raise HTTPException(409,'DIFFERENT_TARGET_REVIEW_ALREADY_REGISTERED')
    run,execution,_=source_run(conn,rid,'offtarget_'+purpose,sha,str(hid),'SIGNED_REVIEW_RECEIVED')
    folder=material_folder(hid)/'bound'
    folder.mkdir(parents=True,exist_ok=True)
    def save(data,kind):
        pin=hashlib.sha256(data).hexdigest()
        path=guarded(folder/digest({'kind':kind,'sha256':pin}))
        store_bytes(path,data)
        saved=register(conn,run,execution,path,kind)
        return {'artifact_id':str(saved['id']),'sha256':pin}
    def attached(ref):
        row,content=h._bound_artifact(conn,rid,ref['artifact_id'],ref['sha256'],'OFFTARGET_REVIEW_ATTACHMENT')
        if not row['relative_path'].replace('\\','/').startswith('handoff_target_review/'+str(hid)+'/pending/'):
            raise ValueError()
        return content
    output={'handoff_id':str(hid),'request_manifest_sha256':handoff['manifest_sha256'],'result_binding_sha256':result['binding_sha256']}
    try:
        if purpose=='sources':
            output.update(schema_version='ProteinTargetSourceProof-1.0',records=[])
            requests=[]
            required_policies={}
            for record in signed['records']:
                evidence={};refs={}
                for role,source in record['sources'].items():
                    raw_ref=save(attached(source['file']),registry.RAW_KIND)
                    capture=save(canonical_json({**source['capture'],'schema_version':'ProteinSourceCapture-1.0',
                        'raw_artifact_id':raw_ref['artifact_id'],'raw_sha256':raw_ref['sha256']}).encode(),registry.CAPTURE_KIND)
                    evidence[role]={**raw_ref,'capture_artifact_id':capture['artifact_id'],'capture_sha256':capture['sha256']}
                    refs[role]=raw_ref['artifact_id']
                registered={'discovery_record_id':record['discovery_record_id'],'evidence':evidence}
                pid=None
                if record.get('native_policy'):
                    policy=scientific_json(attached(record['native_policy']))
                    if policy['research_id']!=str(rid) or not isinstance(policy['accession'],str):
                        raise ValueError()
                    pid='handoff-native-'+digest(policy)
                    required_policies[record['discovery_record_id']]=policy['accession']
                    conn.execute("""INSERT INTO target_policies(id,version,target_accession,status,policy) VALUES
                        (%s,'1.0',%s,'APPROVED',%s) ON CONFLICT DO NOTHING""",(pid,policy['accession'],json_value(policy)))
                    registered.update(target_policy_id=pid,target_policy_sha256=digest({'id':pid,'version':'1.0',
                        'status':'APPROVED','target_accession':policy['accession'],'policy':policy}))
                output['records'].append(registered)
                requests.append(registry.RecordReferences(discovery_record_id=record['discovery_record_id'],target_policy_id=pid,evidence_artifact_ids=refs))
            complete=registry.ResolveTargets(records=requests)
        else:
            panel=registry.load_resolution_panel(conn,hid,signed['panel_id'])
            if signed['panel_sha256']!=digest(panel['payload']) or panel['payload']['status']!='SOURCE_TARGET_SELECTED':
                raise ValueError()
            selected=panel['payload']['selection']['selected']
            targets=[]
            for target in signed['targets']:
                if (target['discovery_record_id']!=selected['source_record_id']
                        or target['chain']!=selected['resolution']['structure']['chain']):
                    raise HTTPException(409,'RETURNED_ROW_OR_CHAIN_MISMATCH')
                evidence={}
                for key,ref in target['evidence'].items():
                    content=attached(ref)
                    if key in ('msa','constraints','coverage') and not is_sha256(scientific_json(content).get('source_manifest_sha256')):
                        raise HTTPException(409,'QUALIFICATION_SOURCE_MANIFEST_HASH_REQUIRED')
                    evidence[key]=save(content,'TARGET_QUALIFICATION_EVIDENCE')
                targets.append({**target,'evidence':evidence})
            output.update(schema_version='DrugclipTargetQualificationProof-1.0',panel_sha256=signed['panel_sha256'],targets=targets)
        pin=save(canonical_json(output).encode(),kind)
        scope={'research_id':str(rid),'handoff_id':str(hid),'request_manifest_sha256':handoff['manifest_sha256'],
               'proof_artifact_id':pin['artifact_id'],'proof_sha256':pin['sha256']}
        decision={'decision':'APPROVE','signed_original_sha256':sha,'enrollment':save(canonical_json(enrollment).encode(),'OFFTARGET_REVIEW_ENROLLMENT'),
                  'original':save(raw,'SIGNED_OFFTARGET_REVIEW')}
        for role in ('preparer','reviewer'):
            decision[role]=save(getattr(body,role+'_signature').encode('ascii'),'OFFTARGET_REVIEW_SIGNATURE')
        conn.execute('INSERT INTO approvals(id,run_id,kind,status,scope,decision) VALUES(%s,%s,%s,%s,%s,%s)',
                     (uuid5(UUID(str(hid)),purpose+sha),run,kind+'_REVIEW','APPROVED',json_value(scope),json_value(decision)))
        if purpose=='sources':
            registry.reviewed_source_registry(conn,handoff,result,registry._references(complete))
            resolution=registry.resolve_targets(conn,hid,complete)
            resolved=resolution['panel']['payload'].get('resolution_panel') or {}
            qualified={r['source_record_id']:r['target']['accession'] for r in resolved.get('records',[])
                       if r.get('status')=='ELIGIBLE' and r.get('target')}
            if any(qualified.get(key)!=accession for key,accession in required_policies.items()):
                raise HTTPException(409,'NATIVE_POLICY_MUST_QUALIFY_ITS_OWN_RETURNED_TARGET')
        else:
            proof,errors=h.trusted_target_proof(conn,handoff,result,panel)
            if not proof or errors:raise HTTPException(409,errors[0] if errors else 'TARGET_QUALIFICATION_REQUIRED')
            resolution=h.qualify_result(conn,hid,h.Qualify(target_panel_id=panel['id']))
        return {'status':'REVIEW_REGISTERED','proof_sha256':pin['sha256'],'resolution':resolution}
    except (StopIteration,ValueError,KeyError,TypeError,AttributeError,RecursionError):
        raise HTTPException(409,'OFFTARGET_DOSSIER_OR_SOURCE_BINDING_INVALID') from None

def router(db,mutate):
    api=APIRouter()

    @api.get('/drugclip-handoffs/{hid}/target-review-template/{purpose}')
    def template(hid:UUID,purpose:Literal['sources','construct'],panel_id:str|None=None):
        from .prospective_review_import import _enrollment,selectable_signers
        with db.transaction() as conn:
            row,result=require_verified_return(conn,hid)
            doc={'schema':'SignedOfftargetReview.v1','purpose':purpose,'decision':'PENDING','preparer_id':'','reviewer_id':'',
                 'research_id':str(row['research_id']),'handoff_id':str(hid),'request_manifest_sha256':row['manifest_sha256'],
                 'result_binding_sha256':result['binding_sha256']}
            records=result['payload']['discovery']['records']
            if purpose=='sources':
                doc['records']=[{'discovery_record_id':r['discovery_record_id'],'sources':{},'native_policy':None} for r in records]
            else:
                try:
                    panel=registry.load_resolution_panel(conn,hid,panel_id)
                    if panel['payload']['status']!='SOURCE_TARGET_SELECTED':raise ValueError()
                except (ValueError,TypeError):
                    raise HTTPException(409,'SELECT_CURRENT_REVIEWED_RETURN_PANEL') from None
                selected=panel['payload']['selection']['selected']
                record=next(r for r in records if r['discovery_record_id']==selected['source_record_id'])
                doc.update(panel_id=panel['id'],panel_sha256=digest(panel['payload']),targets=[])
                for target in panel['payload']['targets']:
                    doc['targets'].append({**{k:target[k] for k in ('target_id','accession','isoform','species_taxid','sequence_sha256')},
                        'discovery_record_id':record['discovery_record_id'],'discovery_record_sha256':digest(record),
                        'model_pocket_identifier':record['model_pocket_identifier'],'chain':selected['resolution']['structure']['chain'],
                        'evidence':{key:None for key in ('independent_structure_mapping','structure','sequence','msa','constraints','coverage','construct_mapping')}})
            return {'document':doc,'signers':selectable_signers(_enrollment()[0])}
    @api.post('/drugclip-handoffs/{hid}/target-review-attachments')
    async def upload(hid:UUID,body:Attachment,request:Request):
        def operation(conn):
            handoff,_=require_verified_return(conn,hid,lock=True)
            try:data=base64.b64decode(body.content_base64,validate=True)
            except ValueError:raise HTTPException(422,'INVALID_CAPTURE_BYTES') from None
            sha=hashlib.sha256(data).hexdigest()
            run,execution,_=source_run(conn,handoff['research_id'],'offtarget_review_input',sha,str(hid),'PENDING_REVIEW')
            folder=material_folder(hid)/'pending';folder.mkdir(parents=True,exist_ok=True)
            file=folder/sha;store_bytes(file,data)
            saved=register(conn,run,execution,file,'OFFTARGET_REVIEW_ATTACHMENT')
            return {'artifact_id':str(saved['id']),'sha256':sha,'scientific_approval':False}
        return await mutate(request,operation,offload=True)
    @api.get('/drugclip-handoffs/{hid}/target-review-attachments')
    def materials(hid:UUID):
        with db.transaction() as conn:
            handoff,_=require_verified_return(conn,hid)
            return {'items':conn.execute("""SELECT a.id AS artifact_id,a.sha256 FROM artifacts a JOIN runs r
                ON r.id=a.run_id WHERE r.research_id=%s AND a.kind='OFFTARGET_REVIEW_ATTACHMENT'
                AND starts_with(a.relative_path,%s) ORDER BY a.created_at,a.id""",
                (handoff['research_id'],'handoff_target_review/'+str(hid)+'/pending/')).fetchall()}
    @api.post('/drugclip-handoffs/{hid}/target-reviews/{purpose}')
    async def submit(hid:UUID,purpose:Literal['sources','construct'],body:SignedReview,request:Request):
        return await mutate(request,lambda conn:ingest(conn,hid,purpose,body),offload=True)
    return api
