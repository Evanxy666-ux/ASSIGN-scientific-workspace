"""Eight-method cloud boundary with an explicitly registered transport.

An injected TEST_DOUBLE is accepted only with allow_test_double=True and a
TEST_DOUBLE registration. Production needs an independently registered and
qualified transport, host attestation, scoped explicit grant and budget.
"""
import hashlib
import re
from copy import deepcopy
from pathlib import Path
from typing import Protocol
from .cloud_preflight import preflight_job
from .complex_qc import qualify_result
from .contracts import ScientificError, digest
from .remote_boltz_wrapper import collection_source_name, WrapperCheckError
from .launch_observation import ExistingIntentContinuation, RegisteredLaunchObservation
from .remote_job_ledger import (BOUNDED_RECONCILIATION_V1, BOUNDED_LEGACY_RECONCILIATION_V1,
                                RECONCILIATION_POLICIES, RECONCILIATION_FIELDS)
from .cloud_ssh import safe_transport_diagnostic
from .incident_knowledge import cloud_failure


def _incident_detail(reason, error, action):
    diagnostic = safe_transport_diagnostic(error, action)
    return {'reason': reason, 'diagnostic': diagnostic, 'fingerprint': cloud_failure(diagnostic)}


def _continuation_diagnostic(error, phase):
    """Retain fixed guard codes, never arbitrary exception/transport text."""
    from fastapi import HTTPException
    detail = error.detail if isinstance(error, HTTPException) else None
    if type(error) is ValueError and len(error.args) == 1:
        detail = error.args[0]
    code = 'SCIENTIFIC_ERROR' if isinstance(error, ScientificError) else 'CONTINUATION_PRE_SEND_REJECTED'
    if isinstance(detail, str) and re.fullmatch(r'[A-Z][A-Z0-9_]{0,159}', detail):
        code = detail
    return {'phase': phase, 'error_code': code}


class BoltzTransport(Protocol):
    kind: str
    def submit(self, spec: dict, intent: dict) -> dict: ...
    def status(self, record: dict) -> dict: ...
    def collect(self, record: dict) -> dict: ...
    def reconcile(self, record: dict) -> dict: ...
    def cancel(self, record: dict) -> dict: ...


class CloudBoltzAdapter:
    def __init__(self, ledger, transport=None, registration=None, *, allow_test_double=False, target_policy=None,
                 reconciliation_policy=None):
        if reconciliation_policy not in (None, BOUNDED_RECONCILIATION_V1):
            raise ScientificError('INPUT_SCHEMA_ERROR', 'Reconciliation policy is not registered for this adapter')
        self.reconciliation_policy = reconciliation_policy
        self.ledger = ledger
        self.transport = transport
        self.registration = registration or {}
        if target_policy is not None and not isinstance(target_policy, dict):
            raise ScientificError("INPUT_SCHEMA_ERROR", "Target policy must be a server-registered object")
        self.target_policy = deepcopy(target_policy)
        self.test_double = bool(transport and getattr(transport, "kind", None) == "TEST_DOUBLE")
        if self.test_double and not allow_test_double:
            raise ScientificError("INPUT_SCHEMA_ERROR", "TEST_DOUBLE transport is restricted to explicit test use")
        if transport is not None and getattr(transport, "kind", None) not in {"TEST_DOUBLE", "REGISTERED_PRODUCTION"}:
            raise ScientificError("INPUT_SCHEMA_ERROR", "Transport mode is not declared")
        if transport is not None and not self.test_double and getattr(ledger, "kind", None) != "POSTGRESQL":
            raise ScientificError("INPUT_SCHEMA_ERROR", "Production cloud execution requires the main PostgreSQL ledger")

    def capabilities(self):
        registered = bool(self.transport and not self.test_double and getattr(self.ledger, "kind", None) == "POSTGRESQL" and self.registration.get("production_enabled") is True
                          and self.registration.get("registered_host") and self.registration.get("capability_approval_id")
                          and self.registration.get("read_only_verification_status") == "VERIFIED" and self.registration.get("transport_qualified") is True)
        return {"backend_id": self.registration.get("backend_id"), "mode": "TEST_DOUBLE" if self.test_double else ("REGISTERED_PRODUCTION" if registered else "PRODUCTION_DISABLED"),
                "production_enabled": registered, "methods": ["capabilities", "preflight", "submit", "status", "collect", "validate", "reconcile", "cancel"],
                "environment_status": self.registration.get("read_only_verification_status", "NOT_PERFORMED"), "live_connection_performed": False,
                "scientific_prediction_verified": bool(registered and self.registration.get("prediction_acceptance") == "VERIFIED"),
                "limitations": ["REQUIRES_REGISTERED_WRAPPER_AND_QUALIFIED_CONSUMER", "REQUIRES_EXACT_GRANT_AND_BUDGET", "UNKNOWN_JOBS_NEVER_RESUBMITTED", "CONSTRUCT_CHANGE_REQUIRES_NEW_PLAN"]}

    def preflight(self, spec, *, launch=None):
        report = preflight_job(spec, self.registration, test_double=self.test_double, target_policy=self.target_policy,launch=launch)
        if self.target_policy is not None and self.registration.get("target_policy_sha256") != digest(self.target_policy):
            report["status"], report["scientific_status"] = "BLOCKED", "HOLD"
            report.setdefault("issues", []).append({"failure_class": "PROTOCOL_MISMATCH", "message": "Explicit target policy is not bound to backend registration"})
        if not self._transport_enabled():
            report["status"], report["scientific_status"] = "BLOCKED", "HOLD"
            report.setdefault("issues", []).append({"failure_class": "PROTOCOL_MISMATCH", "message": "Registered transport and main PostgreSQL ledger required for production"})
        if self.transport is not None and hasattr(self.transport, "preflight"):
            try:
                transport_report = self.transport.preflight(spec,launch=launch) if launch is not None else self.transport.preflight(spec)
            except (ScientificError, ValueError, TypeError, KeyError, AttributeError):
                transport_report = {"status": "BLOCKED", "issues": [{"failure_class": "INPUT_SCHEMA_ERROR", "message": "Invalid transport preflight binding"}]}
            report["transport_preflight"] = transport_report
            if transport_report["status"] != "PASS":
                report["status"], report["scientific_status"] = "BLOCKED", "HOLD"
                report.setdefault("issues", []).extend(transport_report["issues"])
        return report

    def _transport_enabled(self):
        return self.transport is not None and (self.test_double or self.capabilities()["production_enabled"])

    def _bound_response(self, record, response, *, require_process=False):
        identity = ("job_id", "attempt_id", "scientific_key")
        if any(response.get(k) != record.get(k) for k in identity):
            raise ScientificError("EXTERNAL_JOB_UNKNOWN", "Remote receipt does not identify this exact job/attempt")
        if require_process and any(not response.get(k) for k in ("pid", "process_start_time", "host_boot_id", "process_group", "host_id")):
            raise ScientificError("EXTERNAL_JOB_UNKNOWN", "Remote process ownership evidence incomplete")
        if not self.test_double:
            from .cloud_ssh import submission_key
            if response.get("submission_key") != submission_key(record) or not response.get("gpu_uuid"):
                raise ScientificError("EXTERNAL_JOB_UNKNOWN", "Production receipt lacks stable submission key or GPU ownership")
        old = record.get("receipt") or {}
        for name in ("pid", "process_start_time", "host_boot_id", "process_group", "host_id", "gpu_uuid", "submission_key"):
            if old.get(name) is not None and name in response and response[name] != old[name]:
                raise ScientificError("EXTERNAL_JOB_UNKNOWN", "Remote process identity changed", field=name)
        return response

    @staticmethod
    def _public(record):
        # Return bounded receipt, not the full grant/spec or environment payload.
        fields = ("job_id", "attempt_id", "scientific_key", "state", "mode", "receipt", "queries", "resubmission_allowed", "requires_human_reconciliation")
        if record.get('reconciliation_policy_version') in RECONCILIATION_POLICIES:
            fields += RECONCILIATION_FIELDS + ('reconciliation_status', 'next_reconcile_at')
        return {k: record[k] for k in fields}

    def submit(self, spec, *, launch=None, continuation: ExistingIntentContinuation | None = None):
        if continuation is not None and (type(continuation) is not ExistingIntentContinuation
                or type(launch) is not RegisteredLaunchObservation or launch.submit_check is None):
            raise ScientificError('INPUT_SCHEMA_ERROR', 'REGISTERED_EXISTING_INTENT_CAPABILITY_REQUIRED')
        # Idempotency check remains read-only even when a grant has since expired.
        existing = self.ledger.find_execution(spec)
        if existing and continuation is None:
            return {**self._public(existing), "duplicate": True, "new_submission": False}

        def rejected(error, phase):
            # Diagnostics are returned to the fenced Worker, never written over
            # this intent's original state, receipt, queries or reservation.
            latest = self.ledger.get(existing['job_id'], existing['attempt_id'])
            return {**self._public(latest), 'duplicate': False, 'new_submission': False,
                    'continuation_diagnostic': _continuation_diagnostic(error, phase)}

        if continuation is not None:
            if existing is None:
                raise ScientificError('INPUT_SCHEMA_ERROR', 'CONTINUATION_CANNOT_CREATE_NEW_INTENT')
            try:
                record = continuation.authorize(self.ledger, spec)
            except ScientificError:
                raise
            except Exception as error:
                return rejected(error, 'AUTHORIZE')
        try:
            report = self.preflight(spec,launch=launch)
        except Exception as error:
            if continuation is not None:
                return rejected(error, 'PREFLIGHT')
            raise
        if report["status"] != "PASS":
            return {"state": "PREFLIGHT_BLOCKED", "new_submission": False, "preflight": report,
                    **({'continuation_diagnostic': {'phase': 'PREFLIGHT', 'error_code': 'PREFLIGHT_BLOCKED'}}
                       if continuation is not None else {})}
        if launch is not None:
            try:
                launch.authorize_submit()
            except Exception as error:
                if continuation is not None:
                    return rejected(error, 'LAUNCH_CHECK')
                raise
        if continuation is None:
            record, created = self.ledger.create_intent(spec, report)
            if not created:
                return {**self._public(record), "duplicate": True, "new_submission": False}
            if self.reconciliation_policy is not None:
                record = self.ledger.enable_reconciliation(record['job_id'], record['attempt_id'],
                                                          policy_version=self.reconciliation_policy)
        # Intent and budget reservation are durable before a possibly ambiguous call.
        phase = 'LAUNCH_CHECK'
        try:
            if launch is not None:
                launch.authorize_submit()
                transport_launch = continuation.transport_launch(launch, self.ledger, spec) if continuation is not None else launch
                phase = 'TRANSPORT_PRE_SEND'
                response=self.transport.submit(spec,self._public(record),launch=transport_launch)
            else:response=self.transport.submit(spec,self._public(record))
            receipt = self._bound_response(record,response,require_process=True)
            if receipt.get("state") not in {"SUBMITTED", "RUNNING", "COMPLETED"}:
                raise ScientificError("EXTERNAL_JOB_UNKNOWN", "Unexpected submission receipt state")
            record = self.ledger.record(record["job_id"], record["attempt_id"], "SUBMITTED", receipt=receipt)
            if receipt["state"] != "SUBMITTED":
                record = self.ledger.record(record["job_id"], record["attempt_id"], receipt["state"], receipt=receipt)
        except Exception as error:
            # Never include exception text: transports may contain sensitive context.
            if continuation is not None and not continuation.delivery_authorized:
                # This capability never reached an authorized send. In particular,
                # a rejected concurrent capability must not overwrite a receipt.
                return rejected(error, phase)
            else:
                record = self.ledger.record(record["job_id"], record["attempt_id"], "EXTERNAL_JOB_UNKNOWN",
                                            detail=_incident_detail('SUBMISSION_UNCONFIRMED', error, 'submit'))
        return {**self._public(record), "duplicate": False,
                "new_submission": True if continuation is None else continuation.delivery_authorized}

    def _query(self, job_id, attempt_id, method):
        record = self.ledger.get(job_id, attempt_id)
        if record["state"] in {"COMPLETED", "FAILED", "CANCELLED"}:
            return self._public(record)
        if (self.reconciliation_policy is not None and record['state'] in {'SUBMIT_INTENT', 'EXTERNAL_JOB_UNKNOWN'}
                and record.get('reconciliation_policy_version') is None):
            record = self.ledger.enable_reconciliation(job_id, attempt_id, policy_version=BOUNDED_LEGACY_RECONCILIATION_V1)
        if not self._transport_enabled() or not self.ledger.reserve_query(job_id, attempt_id):
            return self._public(self.ledger.get(job_id, attempt_id))
        try:
            response = self._bound_response(record, getattr(self.transport, method)(record), require_process=True)
            state = response.get("state")
            if state not in {"SUBMITTED", "RUNNING", "COMPLETED", "FAILED", "EXTERNAL_JOB_UNKNOWN", "CANCEL_REQUESTED", "CANCELLED"}:
                raise ScientificError("EXTERNAL_JOB_UNKNOWN", "Remote state is unknown")
            if record["state"] == "SUBMIT_INTENT":
                record = self.ledger.record(job_id, attempt_id, "EXTERNAL_JOB_UNKNOWN", detail={"reason": "RECOVERED_INTENT_REQUIRES_RECONCILIATION"})
            if state == "CANCELLED" and record["state"] != "CANCEL_REQUESTED" and response.get("termination_confirmed") is True and response.get("cancellation_reason") == "ENFORCED_DEADLINE" and record["spec"]["grant"].get("cancellation_authorized") is True:
                record = self.ledger.record(job_id, attempt_id, "CANCEL_REQUESTED", detail={"scope": "THIS_JOB_PROCESS_GROUP_ONLY", "reason": "REMOTE_WATCHDOG_DEADLINE"})
            if state == "CANCELLED" and (record["state"] != "CANCEL_REQUESTED" or response.get("termination_confirmed") is not True):
                raise ScientificError("EXTERNAL_JOB_UNKNOWN", "Cancellation is not confirmed")
            if record["state"] == "CANCEL_REQUESTED" and state in {"SUBMITTED", "RUNNING", "EXTERNAL_JOB_UNKNOWN"}:
                state = "CANCEL_REQUESTED"
            record = self.ledger.record(job_id, attempt_id, state, receipt=response,
                                        reconciliation_failed=state == 'EXTERNAL_JOB_UNKNOWN')
        except Exception as error:
            state = "CANCEL_REQUESTED" if record["state"] == "CANCEL_REQUESTED" else "EXTERNAL_JOB_UNKNOWN"
            record = self.ledger.record(job_id, attempt_id, state, detail=_incident_detail('QUERY_UNCONFIRMED', error, method),
                                        reconciliation_failed=True)
        return self._public(record)

    def status(self, job_id, attempt_id="attempt_0001"):
        return self._query(job_id, attempt_id, "status")

    def reconcile(self, job_id, attempt_id="attempt_0001"):
        return self._query(job_id, attempt_id, "reconcile")

    def collect(self, job_id, attempt_id="attempt_0001", *, output_root):
        record = self.ledger.get(job_id, attempt_id)
        if not self._transport_enabled() or record["state"] not in {"COMPLETED", "FAILED", "CANCELLED"}:
            raise ScientificError("AFFINITY_OUTPUT_INVALID", "Only known terminal jobs may be collected")
        response = self._bound_response(record, self.transport.collect(record))
        root = Path(output_root).resolve() / job_id / attempt_id
        files = response.get("files", [])
        if not files:
            raise ScientificError("AFFINITY_OUTPUT_INVALID", "No output artifacts received")
        checked, paths = [], set()
        for item in files:
            try:
                collection_source_name(item, job_id, attempt_id)
            except WrapperCheckError:
                raise ScientificError("AFFINITY_OUTPUT_INVALID", "Trace collection source does not belong to this job/attempt") from None
            path = (root / item["name"]).resolve()
            if not path.is_relative_to(root) or path in paths or not isinstance(item.get("content"), bytes):
                raise ScientificError("AFFINITY_OUTPUT_INVALID", "Invalid artifact path or bytes")
            sha = hashlib.sha256(item["content"]).hexdigest()
            if sha != item.get("sha256"):
                raise ScientificError("AFFINITY_OUTPUT_INVALID", "Collected artifact hash mismatch", artifact=item["name"])
            paths.add(path)
            checked.append((path, item, sha))
        # All bytes validate before any local artifact is written; immutable output.
        bound_files = [{"name": path.relative_to(root).as_posix(), "sha256": sha, "size_bytes": len(item["content"]),
            **({'source_relative_path': item['source_relative_path']} if 'source_relative_path' in item else {})}
            for path, item, sha in checked]
        collection = {"files": bound_files, "sha256": digest(bound_files)}
        prior = (record.get("receipt") or {}).get("collection_manifest")
        if prior is not None and prior != collection:
            raise ScientificError("AFFINITY_OUTPUT_INVALID", "Collected terminal artifacts differ from persisted collection")
        manifest = []
        for path, item, sha in checked:
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists():
                if hashlib.sha256(path.read_bytes()).hexdigest() != sha:
                    raise ScientificError("AFFINITY_OUTPUT_INVALID", "Existing artifact differs; refuse overwrite")
            else:
                with path.open("xb") as stream:
                    stream.write(item["content"])
            manifest.append({"path": str(path), "sha256": sha, "size_bytes": len(item["content"])})
        # New-output consumers read hashes from the durable receipt, never a
        # caller-provided PASS flag or an arbitrary local manifest.
        self.ledger.record(job_id, attempt_id, record["state"], receipt={**(record.get("receipt") or {}), "collection_manifest": collection}, detail={"reason": "COLLECTED_ARTIFACT_HASHES_BOUND", "manifest_sha256": collection["sha256"]})
        return {"job_id": job_id, "attempt_id": attempt_id, "mode": record["mode"], "status": "COLLECTED_HASH_VERIFIED", "files": manifest, "scientific_status": "NOT_EVALUATED"}

    def validate(self, job_id, evidence, attempt_id="attempt_0001"):
        record = self.ledger.get(job_id, attempt_id)
        expected = {"job_id": job_id, "attempt_id": attempt_id, "scientific_key": record["scientific_key"]}
        if evidence.get("binding") != expected:
            raise ScientificError("PROTOCOL_MISMATCH", "Collected QC evidence belongs to another job/attempt")
        if not self.test_double:
            from .new_output_evidence import qualify_collected_output
            output_root = self.registration.get("local_collection_root")
            input_package = self.registration.get("local_input_packages", {}).get(job_id)
            if not output_root or not input_package:
                raise ScientificError("AFFINITY_OUTPUT_INVALID", "Registered local artifact/input package roots required")
            # Production ignores caller checks and PASS flags. All checks are
            # recomputed from ledger-bound artifacts in registered local roots.
            return qualify_collected_output(self.ledger, job_id, artifact_root=output_root, input_package=input_package, attempt_id=attempt_id)
        result = qualify_result(evidence.get("checks", {}), execution_status=record["state"])
        if record["mode"] == "TEST_DOUBLE":
            result["scientific_status"] = "TEST_DOUBLE_NOT_SCIENTIFIC_EVIDENCE"
        return {**result, "mode": record["mode"], "job_id": job_id, "attempt_id": attempt_id, "new_prediction_claim": False}

    def cancel(self, job_id, attempt_id="attempt_0001"):
        record = self.ledger.get(job_id, attempt_id)
        if record["state"] in {"COMPLETED", "FAILED", "CANCELLED"}:
            return self._public(record)
        if not self._transport_enabled() or not record["spec"]["grant"].get("cancellation_authorized"):
            raise ScientificError("INPUT_SCHEMA_ERROR", "Cancellation permission/transport absent")
        self._bound_response(record, record.get("receipt") or {}, require_process=True)
        record = self.ledger.record(job_id, attempt_id, "CANCEL_REQUESTED", detail={"scope": "THIS_JOB_PROCESS_GROUP_ONLY"})
        try:
            response = self._bound_response(record, self.transport.cancel(record), require_process=True)
            if response.get("termination_confirmed") is True and response.get("state") == "CANCELLED":
                record = self.ledger.record(job_id, attempt_id, "CANCELLED", receipt=response)
        except Exception as error:
            record = self.ledger.record(job_id, attempt_id, "CANCEL_REQUESTED",
                                        detail={"reason": "TERMINATION_NOT_CONFIRMED", "diagnostic": safe_transport_diagnostic(error, 'cancel')})
        return self._public(record)


class ExactBatchCloudAdapter(CloudBoltzAdapter):
    """Route exact registered jobs to the same single-job implementation.

    This adds no sampler, retries, scheduler, or fallback target policy.
    Captured per-job registrations remain available for reconciliation.
    """
    def __init__(self,ledger,adapters,*,management_adapters=None):
        self.ledger,self.test_double = ledger,False
        self.adapters = dict(adapters)
        self.management_adapters=dict(management_adapters or {})
        all_adapters=[*self.adapters.values(),*self.management_adapters.values()]
        if not all_adapters or set(self.adapters)&set(self.management_adapters) or any(adapter.ledger is not ledger or adapter.test_double for adapter in all_adapters):
            raise ScientificError('INPUT_SCHEMA_ERROR','Exact batch requires shared main ledger and production adapters')

    def capabilities(self):
        registered = all(a.capabilities()['mode']=='REGISTERED_PRODUCTION' for a in [*self.adapters.values(),*self.management_adapters.values()])
        return {'mode':'REGISTERED_PRODUCTION' if registered else 'PRODUCTION_DISABLED',
                'production_enabled':registered,'batch_jobs':len(self.adapters),'management_jobs':len(self.management_adapters),'live_connection_performed':False,
                'scientific_prediction_verified':False,'methods':['capabilities','preflight','submit','status','collect','validate','reconcile','cancel']}

    def _job(self,job_id):
        if job_id in self.management_adapters:
            return self.management_adapters[job_id]
        if job_id not in self.adapters:
            raise ScientificError('INPUT_SCHEMA_ERROR','Job is outside the captured exact batch registration')
        return self.adapters[job_id]

    def _spec(self,spec):
        from .cloud_identity import execution_identity
        job_id=execution_identity(spec)['job_id']
        if job_id not in self.adapters:
            raise ScientificError('INPUT_SCHEMA_ERROR','Management-only legacy registration cannot submit or preflight')
        adapter = self.adapters[job_id]
        if adapter.registration.get('approved_spec_sha256') != digest(spec):
            raise ScientificError('INPUT_SCHEMA_ERROR','Exact batch specification drift')
        return adapter

    def preflight(self,spec,*,launch=None): return self._spec(spec).preflight(spec,launch=launch)
    def submit(self,spec,*,launch=None,continuation: ExistingIntentContinuation | None = None):
        if type(continuation) is ExistingIntentContinuation:
            # Startup retains durable intents as management-only. The exact
            # backend capability still passes every single-job guard below;
            # routing neither authorizes nor consumes it ahead of submit.
            from .cloud_identity import execution_identity
            adapter = self._job(execution_identity(spec)['job_id'])
            if adapter.registration.get('approved_spec_sha256') != digest(spec):
                raise ScientificError('INPUT_SCHEMA_ERROR','Exact batch specification drift')
        else:
            adapter = self._spec(spec)
        return adapter.submit(spec,launch=launch,continuation=continuation)
    def status(self,job_id,attempt_id='attempt_0001'): return self._job(job_id).status(job_id,attempt_id)
    def reconcile(self,job_id,attempt_id='attempt_0001'): return self._job(job_id).reconcile(job_id,attempt_id)
    def cancel(self,job_id,attempt_id='attempt_0001'): return self._job(job_id).cancel(job_id,attempt_id)
    def collect(self,job_id,attempt_id='attempt_0001',*,output_root):
        return self._job(job_id).collect(job_id,attempt_id,output_root=output_root)
    def validate(self,job_id,evidence=None,attempt_id='attempt_0001'):
        return self._job(job_id).validate(job_id,evidence,attempt_id=attempt_id)
