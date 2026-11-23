"""Import an independently attested source review. It confers no resource grant."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from uuid import UUID, uuid5

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field

from .artifacts import register, verified_bytes
from .config import PLATFORM_ROOT
from .db import json_value, event
from .external_handoffs import Strict
from .prospective_inputs import source_run, store_bytes, scientific_json
from .prospective_protocols import _draft, admit_review, ReviewProof, REVIEW_KIND, REVIEW_APPROVAL_KIND, REVIEW_TOPICS
from ..run_paths import guarded
from ..scientific.contracts import digest


class SignedReview(Strict):
    original_json: str = Field(min_length=2,max_length=64000)
    preparer_signature: str = Field(min_length=1,max_length=8192)
    reviewer_signature: str = Field(min_length=1,max_length=8192)


def _enrollment():
    """Read the administrator-pinned public-key manifest."""
    path=os.environ.get('ASSIGN_SCIENTIFIC_SIGNERS_FILE','')
    pin=os.environ.get('ASSIGN_SCIENTIFIC_SIGNERS_SHA256','')
    try:
        manifest=Path(path)
        if (not manifest.is_absolute() or manifest.resolve().is_relative_to(PLATFORM_ROOT.resolve())
                or manifest.stat().st_size>64000):
            raise ValueError()
        data=manifest.read_bytes()
        if hashlib.sha256(data).hexdigest()!=pin:
            raise ValueError()
        signers=scientific_json(data)['signers']
        if not isinstance(signers,dict):
            raise ValueError()
        return signers,pin
    except (OSError,ValueError,TypeError,KeyError):
        raise HTTPException(409,'INDEPENDENT_REVIEW_SIGNERS_NOT_CONFIGURED') from None


def _review_key(signers, principal, role):
    account=signers[principal]
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.@-]{0,99}',principal):
        raise ValueError()
    if not isinstance(account['roles'],list) or role not in account['roles']:
        raise ValueError()
    key=account['public_key']
    if not re.fullmatch(r'ssh-ed25519 [A-Za-z0-9+/=]+',key):
        raise ValueError()
    blob=base64.b64decode(key.split()[1],validate=True)
    if len(blob)!=51:
        raise ValueError()
    return key,blob


def selectable_signers(signers):
    items=[]
    for principal in sorted(signers):
        roles=[]
        for role in ('preparer','reviewer'):
            try:
                _review_key(signers,principal,role)
                roles.append(role)
            except (TypeError,ValueError,KeyError):
                continue
        if roles:
            items.append({'id':principal,'roles':roles})
    return items


def review_pair(preparer,reviewer):
    if preparer is None and reviewer is None:
        return {'preparer_id':'','reviewer_id':''}
    signers,_=_enrollment()
    try:
        p=_review_key(signers,preparer,'preparer')[1]
        r=_review_key(signers,reviewer,'reviewer')[1]
        if p==r or preparer==reviewer:
            raise ValueError()
    except (TypeError,KeyError,ValueError):
        raise HTTPException(409,'INDEPENDENT_REVIEW_PAIR_INVALID') from None
    return {'preparer_id':preparer,'reviewer_id':reviewer}


def verify_signatures(raw, proof, request, *, roles=('preparer','reviewer'), namespace='assign-scientific-review-v1'):
    signers,pin=_enrollment()
    executable=(str(Path(os.environ.get('SystemRoot',''))/'System32/OpenSSH/ssh-keygen.exe')
                if os.name=='nt' else shutil.which('ssh-keygen'))
    if not executable or not Path(executable).is_absolute() or not Path(executable).is_file():
        raise HTTPException(409,'INDEPENDENT_REVIEW_SIGNERS_NOT_CONFIGURED')
    try:
        used=set()
        enrolled={}
        with tempfile.TemporaryDirectory() as temp:
            for role in roles:
                principal=proof[role+'_id']
                key,blob=_review_key(signers,principal,role)
                if blob in used:
                    raise ValueError()
                used.add(blob)
                enrolled[role]={'principal':principal,'public_key':key}
                allowed=Path(temp)/'allowed'
                allowed.write_text(principal+' '+key+'\n',encoding='ascii')
                signature=Path(temp)/'signature'
                signature.write_text(getattr(request,role+'_signature'),encoding='ascii')
                result=subprocess.run([executable,'-Y','verify','-f',str(allowed),'-I',principal,
                    '-n',namespace,'-s',str(signature)],input=raw,capture_output=True,
                    timeout=10,check=False,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                if result.returncode:
                    raise ValueError()
    except (ValueError,KeyError,TypeError,OSError,subprocess.TimeoutExpired):
        raise HTTPException(409,'INDEPENDENT_REVIEW_SIGNATURE_INVALID') from None
    return {'schema':'ScientificReviewSigners.v1','signer_manifest_sha256':pin,'signers':enrolled}


def native_review_target(conn, rid, draft, identifier):
    row=conn.execute("""SELECT a.* FROM artifacts a JOIN runs r ON r.id=a.run_id
        WHERE a.id=%s AND r.research_id=%s AND a.kind='PROSPECTIVE_SCIENTIFIC_INPUT'
        AND r.recipe='PROSPECTIVE_INPUT' AND r.parameters->>'role'='native_policy'""",
        (identifier,rid)).fetchone()
    if not row:
        raise HTTPException(409,'SIGNED_NATIVE_POLICY_BINDING_INVALID')
    try:
        native=scientific_json(verified_bytes(row))
        if native.get('accession')!=draft['accession'] or native.get('research_id')!=str(rid):
            raise ValueError()
    except (ValueError,OSError,AttributeError,RecursionError):
        raise HTTPException(409,'SIGNED_NATIVE_POLICY_BINDING_INVALID') from None
    fingerprint=digest(native)
    return native,{'native_policy_artifact':{'artifact_id':str(row['id']),'sha256':row['sha256']},
                   'cloud_policy_binding':{'id':'prospective-native-'+fingerprint,'sha256':fingerprint}}


def receive(conn,rid,did,request):
    draft=_draft(conn,rid,did)
    raw=request.original_json.encode('utf8')
    try:
        proof=scientific_json(raw)
        if not (isinstance(proof,dict) and proof.get('schema')=='ProspectiveScientificReview.v1'
                and proof.get('decision')=='APPROVE' and proof.get('research_id')==str(rid)
                and proof.get('draft_id')==did and proof.get('draft_sha256')==digest(draft)
                and proof.get('source_bindings')==draft['source_bindings']
                and set(proof.get('review_rationale',{}))==set(REVIEW_TOPICS)):
            raise ValueError()
    except (ValueError,TypeError,RecursionError):
        raise HTTPException(409,'SIGNED_REVIEW_DRAFT_BINDING_INVALID') from None
    signer_manifest=verify_signatures(raw,proof,request)
    conn.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',('review-import:'+did,))
    from .preflight_structure import promotion_binding
    promotion, qualified = promotion_binding(conn,rid,draft)
    if promotion and (proof.get('construct_acceptance') != promotion or
                      proof.get('native_policy_artifact') != promotion['native_policy']):
        raise HTTPException(409,'SIGNATURE_MUST_BIND_CONSTRUCT_PROPOSAL')
    native_source=proof.get('native_policy_artifact')
    if native_source is not None:
        try:
            native,pins=native_review_target(conn,rid,draft,UUID(native_source['artifact_id']))
            binding=pins['cloud_policy_binding']
            if any(proof.get(key)!=value for key,value in pins.items()):
                raise ValueError()
        except (KeyError,TypeError,ValueError,AttributeError):
            raise HTTPException(409,'SIGNED_NATIVE_POLICY_BINDING_INVALID') from None
        conn.execute("""INSERT INTO target_policies(id,version,target_accession,status,policy)
            VALUES(%s,'1.0',%s,'APPROVED',%s) ON CONFLICT(id) DO NOTHING""",
            (binding['id'],draft['accession'],json_value(native)))
    sha=hashlib.sha256(raw).hexdigest()
    run_id,execution,_=source_run(conn,rid,'scientific_review',sha,did,'SIGNED_REVIEW_RECEIVED')
    folder=guarded(PLATFORM_ROOT/'prospective_reviews'/str(rid)/sha)
    folder.mkdir(parents=True,exist_ok=True)
    path=guarded(folder/'review.json')
    store_bytes(path,raw)
    saved=register(conn,run_id,execution,path,REVIEW_KIND)
    ref=ReviewProof(proof_artifact_id=saved['id'],proof_sha256=sha)
    scope={k:proof[k] for k in ('research_id','draft_id','draft_sha256')}
    scope.update(ref.model_dump(mode='json'))
    signer_path=guarded(folder/'signers.json')
    store_bytes(signer_path,json.dumps(signer_manifest,sort_keys=True,separators=(',',':')).encode())
    enrollment=register(conn,run_id,execution,signer_path,'PROSPECTIVE_REVIEW_ENROLLMENT')
    decision={'decision':'APPROVE','reviewer_id':proof['reviewer_id'],'draft_sha256':digest(draft),
              'proof_sha256':sha,'signer_manifest_sha256':signer_manifest['signer_manifest_sha256'],
              'enrollment':{'artifact_id':str(enrollment['id']),'sha256':enrollment['sha256']}}
    for role in ('preparer','reviewer'):
        path=guarded(folder/(role+'.sig'))
        signature=getattr(request,role+'_signature').strip().replace('\r\n','\n')+'\n'
        store_bytes(path,signature.encode('ascii'))
        signed=register(conn,run_id,execution,path,'PROSPECTIVE_REVIEW_SIGNATURE')
        decision[role+'_signature']={'artifact_id':str(signed['id']),'sha256':signed['sha256']}
    identifier=uuid5(UUID(str(rid)),did+':'+sha)
    new=conn.execute("""INSERT INTO approvals(id,run_id,kind,status,scope,decision)
        VALUES(%s,%s,%s,'APPROVED',%s,%s) ON CONFLICT(id) DO NOTHING RETURNING id""",
        (identifier,run_id,REVIEW_APPROVAL_KIND,json_value(scope),json_value(decision))).fetchone()
    admitted=admit_review(conn,rid,did,ref)
    if promotion:
        from .preflight_materials import _store
        from ..scientific.contracts import canonical_json
        _store(conn,rid,'construct',canonical_json(qualified).encode(),'Independent scientific review '+sha)
    if new:
        event(conn,run_id,'INDEPENDENTLY_SIGNED_SCIENTIFIC_REVIEW_ADMITTED',{'approval_id':str(identifier),'proof_sha256':sha})
    return admitted


def create_signed_review_router(db,mutate):
    from .scientific_preflight import record_evidence_change
    router=APIRouter(prefix='/api/v1/researches/{research_id}/prospective-protocols/reviews/{draft_id}')

    @router.get('/review-signers')
    def roster(research_id:UUID,draft_id:str):
        with db.transaction() as conn:
            _draft(conn,research_id,draft_id)
        return {'items':selectable_signers(_enrollment()[0])}

    @router.get('/review-template')
    def template(research_id:UUID,draft_id:str,native_policy_artifact_id:UUID|None=None,
                 preparer_id:str|None=None,reviewer_id:str|None=None):
        with db.transaction() as conn:
            draft=_draft(conn,research_id,draft_id)
            from .preflight_structure import promotion_binding
            promotion,_=promotion_binding(conn,research_id,draft)
            if promotion:
                if native_policy_artifact_id and str(native_policy_artifact_id) != promotion['native_policy']['artifact_id']:
                    raise HTTPException(409,'NATIVE_POLICY_DIFFERS_FROM_CONSTRUCT_PROPOSAL')
                native_policy_artifact_id=UUID(promotion['native_policy']['artifact_id'])
            pins=native_review_target(conn,research_id,draft,native_policy_artifact_id)[1] if native_policy_artifact_id else {}
            return {'schema':'ProspectiveScientificReview.v1','decision':'PENDING','research_id':str(research_id),
                    'draft_id':draft_id,'draft_sha256':digest(draft),'source_bindings':draft['source_bindings'],
                    **review_pair(preparer_id,reviewer_id),'review_rationale':{topic:'' for topic in REVIEW_TOPICS},**pins,
                    **({'construct_acceptance':promotion} if promotion else {})}

    @router.post('/signed-review')
    async def submit(research_id:UUID,draft_id:str,body:SignedReview,request:Request):
        return await mutate(request,lambda conn:record_evidence_change(conn,research_id,
            lambda:receive(conn,research_id,draft_id,body)),offload=True)

    return router
