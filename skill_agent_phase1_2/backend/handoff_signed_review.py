"""Admit a dual-signed review of original website captures for one prospective handoff."""
import base64
import hashlib
from uuid import UUID, uuid5

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field

from . import external_handoffs as handoffs
from .artifacts import register
from .config import PLATFORM_ROOT
from .db import json_value
from .prospective_inputs import scientific_json, source_run, store_bytes
from .prospective_review_import import SignedReview, verify_signatures
from ..scientific.contracts import canonical_json
from ..run_paths import guarded


CAPTURES={'submission':'EXTERNAL_WEBSITE_CAPTURE','job_record':'EXTERNAL_WEBSITE_CAPTURE',
          'query_structure':'DRUGCLIP_SUBMITTED_QUERY','result_download':'DRUGCLIP_DOWNLOADED_RESULT'}
KIND='DRUGCLIP_WEBSITE_EXECUTION_PROOF'


class SignedWebsiteReview(SignedReview):
    captures:dict[str,str]=Field(min_length=4,max_length=4)


def receive(conn,hid,body):
    row=handoffs.get_handoff(conn,hid,lock=True)
    handoffs.require_current_review_handoff(conn,row)
    result=conn.execute('SELECT * FROM external_handoff_results WHERE handoff_id=%s',(hid,)).fetchone()
    if (row['manifest'].get('contract_version')!='2.0' or row['manifest'].get('query_origin','PROSPECTIVE')!='PROSPECTIVE'
            or not result):
        raise HTTPException(409,'PROSPECTIVE_REGISTERED_RETURN_REQUIRED')
    raw=body.original_json.encode()
    expected={'schema':'SignedDrugclipWebsiteReview.v1','research_id':str(row['research_id']),'handoff_id':str(hid),
              'decision':'APPROVE','request_manifest_sha256':row['manifest_sha256'],'result_binding_sha256':result['binding_sha256']}
    try:
        review=scientific_json(raw)
        if (any(review.get(k)!=v for k,v in expected.items()) or set(body.captures)!=set(CAPTURES)
                or review['preparer_id']==review['reviewer_id'] or not review['original_receipts']
                or len(review['original_receipts'])>20):
            raise ValueError()
        captures={}
        for name,content in body.captures.items():
            if len(content)>2_800_000:
                raise ValueError()
            captures[name]=base64.b64decode(content,validate=True)
            if not 1<=len(captures[name])<=2_000_000:
                raise ValueError()
        hashes={name:hashlib.sha256(data).hexdigest() for name,data in captures.items()}
        if hashes!=review['capture_sha256']:
            raise ValueError()
        submission=scientific_json(captures['submission'])
        job=scientific_json(captures['job_record'])
        if (not submission['provider_job_id'] or submission['provider_job_id']!=job['provider_job_id']
                or job['status']!='COMPLETED' or not submission['submitted_at'] or not job['completed_at']
                or submission['query_sdf_sha256']!=hashes['query_structure'] or job['result_sha256']!=hashes['result_download']):
            raise ValueError()
    except (KeyError,TypeError,ValueError,AttributeError):
        raise HTTPException(409,'SIGNED_WEBSITE_CAPTURE_BINDING_INVALID') from None
    signers=verify_signatures(raw,review,body,namespace='assign-drugclip-website-review-v1')
    sha=hashlib.sha256(raw).hexdigest()
    previous=handoffs._reviewed_proofs(conn,row,KIND)
    if previous:
        if len(previous)==1 and previous[0][0]['decision'].get('signed_original_sha256')==sha:
            return {'status':'REVIEW_REGISTERED','proof_sha256':previous[0][1]['sha256']}
        raise HTTPException(409,'DIFFERENT_WEBSITE_REVIEW_ALREADY_REGISTERED')
    rid=row['research_id']
    run,execution,_=source_run(conn,rid,'drugclip_website_review',sha,str(hid),'SIGNED_REVIEW_RECEIVED')
    folder=guarded(PLATFORM_ROOT/'handoff_reviews'/str(hid)/sha)
    folder.mkdir(parents=True,exist_ok=True)
    def save(name,data,kind):
        path=guarded(folder/name)
        store_bytes(path,data)
        artifact=register(conn,run,execution,path,kind)
        return {'artifact_id':str(artifact['id']),'sha256':artifact['sha256']}
    evidence={name:save(name+'.bin',data,CAPTURES[name]) for name,data in captures.items()}
    proof={'schema_version':'DrugclipWebsiteExecutionProof-1.0','provider':'DrugCLIP','handoff_id':str(hid),
           'request_manifest_sha256':row['manifest_sha256'],'provider_job_id':submission['provider_job_id'],
           'provider_version':submission.get('provider_version',job.get('provider_version')),'submitted_at':submission['submitted_at'],
           'completed_at':job['completed_at'],'observation_method':'REVIEWED_PROVIDER_EXPORT',
           'evidence':evidence,'original_receipts':review['original_receipts'],'query_molecule_id':str(row['molecule_id']),
           'query_sdf_sha256':hashes['query_structure'],'result_sha256':hashes['result_download'],
           'query_smiles_sha256':row['manifest']['query_smiles_sha256']}
    binding=save('proof.json',canonical_json(proof).encode(),KIND)
    scope={'research_id':str(rid),'handoff_id':str(hid),'request_manifest_sha256':row['manifest_sha256'],
           'proof_artifact_id':binding['artifact_id'],'proof_sha256':binding['sha256']}
    decision={'decision':'APPROVE','signed_original_sha256':sha,'original':save('signed.json',raw,'DRUGCLIP_SIGNED_REVIEW'),
              'enrollment':save('enrollment.json',canonical_json(signers).encode(),'DRUGCLIP_REVIEW_ENROLLMENT')}
    for role in ('reviewer','preparer'):
        decision[role]=save(role+'.sig',getattr(body,role+'_signature').encode('ascii'),'DRUGCLIP_REVIEW_SIGNATURE')
    conn.execute("""INSERT INTO approvals(id,run_id,kind,status,scope,decision)
        VALUES(%s,%s,%s,'APPROVED',%s,%s)""",(uuid5(UUID(str(hid)),sha),run,KIND+'_REVIEW',json_value(scope),json_value(decision)))
    _,reasons=handoffs.current_query_proof(conn,row,result)
    if reasons:
        raise HTTPException(409,reasons[0])
    return {'status':'REVIEW_REGISTERED','proof_sha256':binding['sha256']}


def router(db,mutate):
    routes=APIRouter()
    @routes.get('/drugclip-handoffs/{hid}/review-template')
    def template(hid:UUID):
        from .prospective_review_import import _enrollment,selectable_signers
        with db.transaction() as conn:
            row=handoffs.get_handoff(conn,hid)
            handoffs.require_current_review_handoff(conn,row)
            result=conn.execute('SELECT binding_sha256 FROM external_handoff_results WHERE handoff_id=%s',(hid,)).fetchone()
            if not result or row['manifest'].get('contract_version')!='2.0' or row['manifest'].get('query_origin','PROSPECTIVE')!='PROSPECTIVE':
                raise HTTPException(409,'PROSPECTIVE_REGISTERED_RETURN_REQUIRED')
            return {'schema':'SignedDrugclipWebsiteReview.v1','research_id':row['research_id'],'handoff_id':hid,
                    'request_manifest_sha256':row['manifest_sha256'],'result_binding_sha256':result['binding_sha256'],
                    'signers':selectable_signers(_enrollment()[0])}
    @routes.post('/drugclip-handoffs/{hid}/signed-website-review')
    async def submit(hid:UUID,body:SignedWebsiteReview,request:Request):
        return await mutate(request,lambda conn:receive(conn,hid,body),offload=True)
    return routes
