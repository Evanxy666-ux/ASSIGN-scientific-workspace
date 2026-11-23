"""Separate current launch observations from immutable scientific JobSpecs.

Only the backend's registered-artifact resolver supplies this value. It never
changes a JobSpec or a staged registration, and never grants resources.
"""
from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Callable
from threading import Lock

from .contracts import digest, is_sha256, ScientificError


def registration_digest(registration):
    return digest({k:v for k,v in registration.items()
                   if k not in {'local_collection_root','local_input_packages'}})


@dataclass(frozen=True)
class RegisteredLaunchObservation:
    ticket_id: str
    binding_sha256: str
    job_spec_sha256: str
    registration_sha256: str
    attestation_sha256: str
    scientific_fingerprint_sha256: str
    host_boot_id: str
    telemetry_json: str
    observed_at: str
    submit_check: Callable | None = None

    def telemetry(self, spec, registration, *, now=None):
        import json
        now=now or datetime.now(timezone.utc)
        observed=datetime.fromisoformat(self.observed_at.replace('Z','+00:00'))
        if (observed.tzinfo is None or not 0 <= (now-observed).total_seconds() <= 300
                or self.job_spec_sha256 != digest(spec)
                or self.registration_sha256 != registration_digest(registration)
                or self.scientific_fingerprint_sha256 != spec['environment']['scientific_fingerprint_sha256']
                or self.scientific_fingerprint_sha256 != registration.get('environment_scientific_fingerprint_sha256')
                or self.host_boot_id != registration.get('host_boot_id')):
            raise ValueError('REGISTERED_LAUNCH_OBSERVATION_STALE_OR_BINDING_DRIFT')
        value=json.loads(self.telemetry_json)
        if (value.get('observed_at') != self.observed_at
                or value.get('gpu_uuid') != spec['execution_profile']['gpu_uuid']
                or value.get('model_process_count') != 0 or value.get('global_model_process_count') != 0
                or value.get('external_processes') != []):
            raise ValueError('REGISTERED_LAUNCH_RESOURCE_BINDING_DRIFT')
        return deepcopy(value)

    def authorize_submit(self):
        if self.submit_check is None:
            raise ValueError('FENCED_LAUNCH_CONSUMPTION_REQUIRED')
        self.submit_check()


def current_telemetry(spec, registration, launch, *, now=None):
    if not isinstance(launch,RegisteredLaunchObservation):
        raise ValueError('REGISTERED_LAUNCH_OBSERVATION_REQUIRED')
    return launch.telemetry(spec,registration,now=now)


_CONTINUATION_ISSUER = object()


@dataclass(frozen=True, slots=True, init=False)
class ExistingIntentContinuation:
    """In-process capability issued by the trusted backend after registered review.

    No HTTP flag or serialized caller object can become this capability. The
    backend issuer must resolve actual approval/evidence and supply live fenced
    callbacks. ``consume`` must atomically commit its exact-job one-use marker
    before returning, and reject an already consumed marker across processes.
    Python private members are an internal trust boundary, not a code sandbox.
    """
    _ledger: object
    _identity: tuple
    _spec_sha256: str
    _authorize: Callable
    _consume: Callable
    _lock: object
    _entered: bool
    _spent: bool
    _delivery_authorized: bool
    _issuer: object

    def __init__(self, *args, **kwargs):
        raise TypeError('EXISTING_INTENT_BACKEND_ISSUANCE_REQUIRED')

    @classmethod
    def _from_backend(cls, *, ledger, identity, job_spec_sha256, authorize, consume):
        from .cloud_identity import validated_identity
        if (cls is not ExistingIntentContinuation or not callable(authorize) or not callable(consume)
                or not callable(getattr(ledger, 'get', None)) or not is_sha256(job_spec_sha256)):
            raise TypeError('EXISTING_INTENT_BACKEND_CAPABILITY_BINDING_REQUIRED')
        bound = validated_identity(identity)
        value = object.__new__(cls)
        fields = {'_ledger': ledger, '_identity': tuple(sorted(bound.items())),
            '_spec_sha256': job_spec_sha256, '_authorize': authorize, '_consume': consume,
            '_lock': Lock(), '_entered': False, '_spent': False,
            '_delivery_authorized': False, '_issuer': _CONTINUATION_ISSUER}
        for name, item in fields.items():
            object.__setattr__(value, name, item)
        return value

    def _record(self, ledger, spec):
        from .cloud_identity import execution_identity
        if (type(self) is not ExistingIntentContinuation or self._issuer is not _CONTINUATION_ISSUER
                or ledger is not self._ledger or self._spent
                or digest(spec) != self._spec_sha256
                or tuple(sorted(execution_identity(spec).items())) != self._identity):
            raise ScientificError('INPUT_SCHEMA_ERROR', 'EXISTING_INTENT_CAPABILITY_INVALID_OR_CONSUMED')
        identity = dict(self._identity)
        record = ledger.get(identity['job_id'], identity['attempt_id'])
        if (any(record.get(k) != v for k, v in identity.items())
                or record.get('state') != 'EXTERNAL_JOB_UNKNOWN'
                or record.get('receipt') not in (None, {})
                or digest(record.get('spec')) != self._spec_sha256):
            raise ScientificError('INPUT_SCHEMA_ERROR', 'EXISTING_INTENT_REQUIRES_EXACT_UNKNOWN_WITHOUT_RECEIPT')
        return record

    def authorize(self, ledger, spec):
        with self._lock:
            if self._entered:
                raise ScientificError('INPUT_SCHEMA_ERROR', 'EXISTING_INTENT_CAPABILITY_ALREADY_ENTERED')
            record = self._record(ledger, spec)
            object.__setattr__(self, '_entered', True)
            if self._authorize(deepcopy(record)) is not None:
                raise ScientificError('INPUT_SCHEMA_ERROR', 'EXISTING_INTENT_CHECK_MUST_RETURN_NONE')
            return record

    @property
    def delivery_authorized(self):
        return self._delivery_authorized

    def transport_launch(self, launch, ledger, spec):
        if type(launch) is not RegisteredLaunchObservation or launch.submit_check is None or not self._entered:
            raise ScientificError('INPUT_SCHEMA_ERROR', 'EXISTING_INTENT_REGISTERED_FENCED_LAUNCH_REQUIRED')

        def final_check():
            # Adapter's earlier checks use the original launch. This wrapper is
            # passed only to transport.submit, whose last check precedes SSH.
            launch.authorize_submit()
            with self._lock:
                record = self._record(ledger, spec)
                if self._authorize(deepcopy(record)) is not None:
                    raise ScientificError('INPUT_SCHEMA_ERROR', 'EXISTING_INTENT_CHECK_MUST_RETURN_NONE')
                object.__setattr__(self, '_spent', True)
                if self._consume(deepcopy(record)) is not None:
                    raise ScientificError('INPUT_SCHEMA_ERROR', 'EXISTING_INTENT_CONSUME_MUST_RETURN_NONE')
                object.__setattr__(self, '_delivery_authorized', True)
                # A crash/exception after durable consume never reopens it.

        return replace(launch, submit_check=final_check)
