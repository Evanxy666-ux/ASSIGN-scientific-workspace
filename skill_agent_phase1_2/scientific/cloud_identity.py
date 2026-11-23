"""Scientific equivalence and purpose-bound execution identity stay separate."""
import re
from uuid import UUID

from .contracts import digest, is_sha256


def validate_execution_namespace(spec):
    """Return an explicitly granted namespace, or None for unchanged legacy jobs."""
    if not isinstance(spec, dict):
        raise ValueError('EXECUTION_SPEC_OBJECT_REQUIRED')
    grant = spec.get('grant', {})
    if 'execution_namespace' not in spec:
        if isinstance(grant, dict) and 'execution_namespace' in grant:
            raise ValueError('EXECUTION_NAMESPACE_MISSING_FROM_SPEC')
        return None
    namespace = spec['execution_namespace']
    if (not isinstance(namespace, dict) or set(namespace) != {'purpose', 'id'}
            or namespace.get('purpose') != 'INDEPENDENT_VALIDATION'
            or not isinstance(namespace.get('id'), str)):
        raise ValueError('EXECUTION_NAMESPACE_INVALID')
    try:
        identifier = UUID(namespace['id'])
    except (ValueError, AttributeError):
        raise ValueError('EXECUTION_NAMESPACE_UUID_INVALID') from None
    if str(identifier) != namespace['id']:
        raise ValueError('EXECUTION_NAMESPACE_UUID_NOT_CANONICAL')
    if (not isinstance(grant, dict) or grant.get('execution_namespace') != namespace
            or grant.get('run_id') != namespace['id']
            or grant.get('explicit_authorization') is not True
            or not is_sha256(grant.get('authorization_artifact_sha256'))
            or type(grant.get('max_jobs')) is not int or grant['max_jobs'] != 1
            or type(grant.get('max_scientific_retries')) is not int or grant['max_scientific_retries'] != 0):
        raise ValueError('EXECUTION_NAMESPACE_GRANT_MISMATCH')
    return dict(namespace)


def execution_identity(spec):
    """Legacy identity is byte-for-byte stable; a namespace selects one new Job."""
    from .cloud_preflight import scientific_key
    namespace = validate_execution_namespace(spec)
    key = scientific_key(spec)
    job_id = 'd2-' + key
    if namespace is not None:
        job_id += '-iv-' + UUID(namespace['id']).hex
    return {'job_id': job_id, 'attempt_id': 'attempt_0001', 'scientific_key': key}


def execution_key(spec):
    """Platform association key; never a replacement for scientific equivalence."""
    identity = execution_identity(spec)
    return identity['scientific_key'] if 'execution_namespace' not in spec else digest(identity)


def validated_identity(record):
    """Validate either wire identity without needing a mutable current grant."""
    if not isinstance(record, dict):
        raise ValueError('EXECUTION_IDENTITY_OBJECT_REQUIRED')
    key, job_id = record.get('scientific_key'), record.get('job_id')
    if (not isinstance(key, str) or re.fullmatch('[a-f0-9]{64}', key) is None
            or not isinstance(job_id, str) or record.get('attempt_id') != 'attempt_0001'):
        raise ValueError('EXECUTION_IDENTITY_INVALID')
    legacy = 'd2-' + key
    if job_id != legacy:
        suffix = job_id.removeprefix(legacy + '-iv-')
        if (not job_id.startswith(legacy + '-iv-')
                or re.fullmatch('[a-f0-9]{32}', suffix) is None
                or UUID(hex=suffix).hex != suffix):
            raise ValueError('EXECUTION_IDENTITY_INVALID')
    return {'job_id': job_id, 'attempt_id': 'attempt_0001', 'scientific_key': key}
