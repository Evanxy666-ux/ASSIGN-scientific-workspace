"""Local registration of a separately signed prospective GPU resource decision."""
from datetime import datetime, timezone
from hashlib import sha256
import json
from uuid import UUID, uuid5

from fastapi import Request
from pydantic import AwareDatetime, Field

from .candidate_selection import require
from .db import event, json_value
from .external_handoffs import Strict
from .prospective_inputs import scientific_json
from .prospective_protocols import input_error
from .prospective_review_import import verify_signatures
from .research_compiler import _artifact
from ..execution_context import source_manifest_hash
from ..scientific.cloud_deployment import DEPLOYMENT
from ..scientific.contracts import digest, is_sha256

KIND = 'PROSPECTIVE_GPU_RESOURCE_AUTHORIZATION'
NAMESPACE = 'assign-prospective-gpu-resource-v1'
ROLES = ('preparer', 'resource_authorizer')


class ResourceRequest(Strict):
    runtime_readiness_artifact_id: UUID
    expires_at: AwareDatetime
    preparer_id: str = Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_.@-]{0,99}$')
    resource_authorizer_id: str = Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_.@-]{0,99}$')


class SignedResourceDecision(Strict):
    original_json: str = Field(min_length=2, max_length=64000)
    preparer_signature: str = Field(min_length=1, max_length=8192)
    resource_authorizer_signature: str = Field(min_length=1, max_length=8192)


def template(conn, rid, pid, run_id, params, *, lock=False):
    from .prospective_execution import _scope
    root = _scope(conn, rid, pid, run_id, lock=lock)
    scope = root['scope']
    require(root['status'] == 'APPROVED' and root['decision'].get('scope_sha256') == digest(scope)
            and root['source_manifest_sha256'] == source_manifest_hash() and not scope.get('lineage'),
            'CURRENT_INDEPENDENT_RESEARCH_SCOPE_REQUIRED')
    require(params.preparer_id.casefold() != params.resource_authorizer_id.casefold(),
            'INDEPENDENT_RESOURCE_AUTHORIZER_REQUIRED')
    require(params.expires_at > datetime.now(timezone.utc), 'RESOURCE_AUTHORIZATION_EXPIRED')
    row, raw = _artifact(conn, rid, params.runtime_readiness_artifact_id, 'CLOUD_RUNTIME_READINESS_PROOF')
    proof = json.loads(raw)
    registration, data = _artifact(conn, rid, proof['registration_artifact_id'], 'CLOUD_BACKEND_REGISTRATION')
    reg = json.loads(data)
    profile = proof['execution_profile']
    reviews = conn.execute("""SELECT id,decision,scope FROM approvals WHERE run_id=%s AND kind='ROOT_RUNTIME_READINESS_REVIEW'
        AND status='APPROVED' AND scope->>'root_id'=%s AND scope->>'artifact_id'=%s FOR SHARE""",
        (run_id, str(root['id']), str(row['id']))).fetchall()
    require(len(reviews) == 1 and reviews[0]['decision'].get('decision') == 'APPROVE'
            and reviews[0]['scope'].get('artifact_sha256') == row['sha256']
            and str(row['run_id']) == str(run_id) and proof.get('root_id') == str(root['id'])
            and proof.get('schema_version') == 'assign.root_runtime_readiness.v1'
            and str(run_id) in proof.get('allowed_run_ids', [])
            and proof.get('source_manifest_sha256') == root['source_manifest_sha256'],
            'PROSPECTIVE_RESOURCE_STUDY_RUNTIME_REVIEW_REQUIRED')
    gpu = profile.get('gpu_uuid')
    require(isinstance(gpu, str) and gpu and gpu == reg.get('gpu_uuid') == proof['resource_telemetry'].get('gpu_uuid')
            and registration['sha256'] == proof.get('registration_sha256')
            and is_sha256(reg.get('environment_scientific_fingerprint_sha256'))
            and profile.get('validated') is True and profile.get('global_concurrency') == 1
            and profile.get('physical_gpu_concurrency') == 1,
            'PROSPECTIVE_REVIEWED_GPU_RESOURCE_PROFILE_REQUIRED')
    grant = {'research_id': str(rid), 'scope_approval_id': str(root['id']), 'scope_sha256': digest(scope),
             'target_policy_id': pid, 'limits': scope['limits'], 'deployment_sha256': DEPLOYMENT.sha256,
             'source_manifest_sha256': root['source_manifest_sha256'], 'gpu_uuid': gpu,
             'environment_fingerprint_sha256': reg['environment_scientific_fingerprint_sha256'],
             'approved_resource_profile_sha256': digest(profile), 'expires_at': params.expires_at.astimezone(timezone.utc).isoformat()}
    return {'schema':'ProspectiveResourceDecision.v1','decision':'PENDING','run_id':str(run_id),
            'preparer_id':params.preparer_id,'resource_authorizer_id':params.resource_authorizer_id,
            'runtime_evidence':{'artifact_id':str(row['id']),'sha256':row['sha256'],'review_id':str(reviews[0]['id'])},
            'scope':grant}


def receive(conn, rid, pid, run_id, request):
    # A run has one physical authorization path. Serialize with batch import
    # before issuing any original single-slot permit.
    from .queue import lock_run
    lock_run(conn,run_id)
    require(not conn.execute("SELECT 1 FROM approvals WHERE run_id=%s AND kind='PROSPECTIVE_SIGNED_RESEARCH_BATCH'",
                             (run_id,)).fetchone(),'RESEARCH_BATCH_ALREADY_OWNS_RUN_AUTHORITY')
    raw = request.original_json.encode('utf8')
    document = scientific_json(raw)
    require(isinstance(document, dict) and document.get('decision') == 'APPROVE', 'SIGNED_RESOURCE_APPROVAL_REQUIRED')
    params = ResourceRequest(runtime_readiness_artifact_id=document['runtime_evidence']['artifact_id'],
                             expires_at=document['scope']['expires_at'], preparer_id=document['preparer_id'],
                             resource_authorizer_id=document['resource_authorizer_id'])
    # Validate the two independent signatures before locking the existing research scope.
    enrollment = verify_signatures(raw, document, request, roles=ROLES, namespace=NAMESPACE)
    expected = template(conn, rid, pid, run_id, params, lock=True)
    require(digest(document) == digest({**expected,'decision':'APPROVE'}), 'SIGNED_RESOURCE_SCOPE_DRIFT')
    grant = expected['scope']
    identifier = uuid5(UUID(str(run_id)), KIND)
    proof_hash = sha256(raw).hexdigest()
    existing = conn.execute('SELECT * FROM approvals WHERE run_id=%s AND kind=%s FOR UPDATE',
                            (run_id,KIND)).fetchall()
    if existing:
        require(len(existing) == 1 and existing[0]['id'] == identifier and existing[0]['status'] == 'APPROVED'
                and existing[0]['scope'] == grant and existing[0]['decision'].get('signed_sha256') == proof_hash,
                'RESOURCE_AUTHORITY_ALREADY_REGISTERED_OR_REVOKED')
    else:
        decision = {'decision':'APPROVE','explicit_resource_authorization':True,'scope_sha256':digest(grant),
                    'signed_sha256':proof_hash,'original_json':request.original_json,'namespace':NAMESPACE,
                    'enrollment':enrollment, **{role+'_signature':getattr(request,role+'_signature') for role in ROLES}}
        conn.execute("""INSERT INTO approvals(id,run_id,kind,status,scope,decision)
                        VALUES(%s,%s,%s,'APPROVED',%s,%s)""",
                     (identifier,run_id,KIND,json_value(grant),json_value(decision)))
        event(conn,run_id,'SIGNED_PROSPECTIVE_RESOURCE_AUTHORITY_REGISTERED',
              {'approval_id':str(identifier),'signed_sha256':proof_hash})
    return {'status':'RESOURCE_AUTHORITY_REGISTERED','resource_approval_id':str(identifier),
            'signed_sha256':proof_hash,'gpu_jobs_created':0,'activation_changed':False}


def attach_routes(router, mutate):
    def guarded(operation):
        try:
            return operation()
        except (ValueError, TypeError, KeyError, RecursionError) as error:
            raise input_error(error) from None

    @router.post('/executions/{run_id}/resource-authority/template')
    async def prepare(research_id:UUID, policy_id:str, run_id:UUID, body:ResourceRequest, request:Request):
        return await mutate(request, lambda conn:guarded(lambda:template(conn,research_id,policy_id,run_id,body)))

    @router.post('/executions/{run_id}/resource-authority/signed-decision')
    async def register(research_id:UUID, policy_id:str, run_id:UUID, body:SignedResourceDecision, request:Request):
        return await mutate(request, lambda conn:guarded(lambda:receive(conn,research_id,policy_id,run_id,body)),offload=True)
