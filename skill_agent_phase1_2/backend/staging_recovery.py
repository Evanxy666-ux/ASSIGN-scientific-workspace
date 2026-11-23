"""Bounded recovery of the original strict-policy transfer."""
from subprocess import TimeoutExpired
from . import queue
from .db import event
from .candidate_selection import require
from ..scientific.cloud_identity import execution_identity
from ..scientific.incident_knowledge import staging_failure

TRANSIENT = 'STAGE_SSH_PREAUTH_TRANSIENT'
UNCONFIRMED = 'STAGE_TRANSFER_UNCONFIRMED'
DELAYS = (15, 45, 120)


class StageObservationError(ValueError):
    def __init__(self,code,cause):
        super().__init__(code)
        self.diagnostic={'code':code,'cause':cause,'phase':'STAGING_READ_ONLY_OBSERVATION'}


def read_observation(read,binding,registration):
    """Accept only a complete successful read before dereferencing its telemetry."""
    from .cloud_preparation import _staging_telemetry
    try:
        raw=read()
    except (TimeoutExpired,TimeoutError):
        raise StageObservationError('STAGE_READONLY_OBSERVATION_UNAVAILABLE','READ_TIMEOUT') from None
    except OSError:
        raise StageObservationError('STAGE_READONLY_OBSERVATION_CLIENT_FAILED','READ_CLIENT_ERROR') from None
    if isinstance(raw,dict) and raw.get('status')=='BLOCKED' and raw.get('reason')=='READ_ONLY_SSH_PROBE_FAILED':
        cause=raw.get('connection_class')
        if cause in ('STAGE_SSH_HOST_KEY_REJECTED','STAGE_SSH_AUTHENTICATION_REJECTED'):
            raise StageObservationError(cause,'READ_ACCESS_REJECTED')
        if raw.get('exit_code')==255:
            raise StageObservationError('STAGE_READONLY_OBSERVATION_UNAVAILABLE','READ_CONNECTION_UNCONFIRMED')
    if not isinstance(raw,dict) or raw.get('status')!='READ_ONLY_OBSERVED':
        raise StageObservationError('STAGE_READONLY_OBSERVATION_INVALID','NO_VALID_OBSERVATION')
    try:
        telemetry=_staging_telemetry(raw,binding,registration)
    except (KeyError,AttributeError,TypeError,OverflowError,IndexError,OSError):
        raise StageObservationError('STAGE_READONLY_OBSERVATION_INVALID','OBSERVATION_FIELDS_INVALID') from None
    except ValueError:
        raise StageObservationError('STAGE_REMOTE_ENVIRONMENT_OR_DEVICE_DRIFT','TELEMETRY_NOT_QUALIFIED') from None
    return raw,telemetry


def check_inventory(observation, binding, files):
    identity = execution_identity(binding.spec)
    inv = observation.get('staging_inventory', {})
    target = observation.get('unsubmitted_job', {})
    require(inv.get('identity') == target.get('identity') == identity
            and inv.get('expected_files') == len(files) and files
            and target.get('control_files_absent') is True and target.get('no_outputs') is True,
            'STAGE_REMOTE_EXECUTION_BOUNDARY_UNCONFIRMED')
    require(inv.get('state') in ('EMPTY', 'PARTIAL', 'COMPLETE'), 'STAGE_INVENTORY_CONFLICT_OR_UNVERIFIED')
    actual = inv.get('matching_files')
    n = len(files)
    require(type(actual) is int and ((inv['state'], actual) in (('EMPTY', 0), ('COMPLETE', n))
            or inv['state'] == 'PARTIAL' and 0 < actual < n),
            'STAGE_INVENTORY_COUNT_INVALID')
    published = target.get('registration_sha256')
    require((published is None and actual < n) or
            (actual == n and published == next(f['sha256'] for f in files if f['name'].endswith('/registration.json'))),
            'STAGE_REGISTRATION_PARTIAL_OR_CHANGED')
    return inv['state']


def defer_or_stop(conn, task, diagnosis):
    current = queue.fenced(conn, task)
    previous = current['result'] or {}
    count = previous.get('transport_retry_count', 0)
    code = diagnosis['code']
    fingerprint = staging_failure(code)
    result = {'transport_retry_count': count, 'stage_diagnosis': diagnosis, 'fingerprint': fingerprint}
    event(conn, task['run_id'], 'STAGING_TRANSPORT_DIAGNOSIS',
          {'task_id': str(task['id']), 'execution_id': str(task['execution_id']),
           'node_key': task['node_key'], 'fence': task['fence'], **result})
    if fingerprint['playbook_id'] == 'staging-reobserve' and count < len(DELAYS):
        result['transport_retry_count'] = count + 1
        queue.wait_external(conn, task, delay_seconds=DELAYS[count], result=result)
    else:
        queue.finish(conn, task, 'NEEDS_REVIEW', code, result=result)


