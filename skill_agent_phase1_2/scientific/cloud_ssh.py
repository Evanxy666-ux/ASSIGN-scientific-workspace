"""Fixed-host transport. Construction/preflight perform no network operations.

The remote wrapper and its registration must already exist, with independently
verified hashes. This module neither stages files nor creates the remote root.
"""
import base64
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
from pathlib import Path, PurePosixPath
import shlex
import subprocess
from .contracts import ScientificError, canonical_json, digest, is_sha256, file_hash
from .pilot_budget import assess_pilot_budget, INSTANCE_TIME_ACCEPTED_V1, instance_time_issues
from .msa_reference import PARSER_SHA256, CONSTANT_SHA256
from .operator_ssh import ssh_client_args
from .cloud_deployment import DEPLOYMENT, REMOTE_MANIFEST_NAME
from .cloud_identity import validated_identity
from .remote_boltz_wrapper import collection_source_name, WrapperCheckError

HOST = DEPLOYMENT.host_alias
PYTHON = DEPLOYMENT.python
JOB_ROOT = DEPLOYMENT.job_root
WRAPPER = DEPLOYMENT.wrapper
MAX_RESPONSE_BYTES = 48 * 1024 * 1024
MAX_ARTIFACT_BYTES = 32 * 1024 * 1024
MAX_ARTIFACTS = 128
ACTIONS = frozenset({"submit", "status", "reconcile", "collect", "cancel"})
_DIAGNOSTIC_CODES = frozenset({'SSH_TIMEOUT', 'SSH_EXECUTION_FAILED', 'SSH_EXIT_NONZERO',
    'SSH_RESPONSE_INVALID', 'SSH_RESPONSE_TOO_LARGE', 'SSH_JSON_INVALID', 'SSH_IDENTITY_MISMATCH',
    'TRANSPORT_TIMEOUT', 'TRANSPORT_UNCONFIRMED'})


def safe_transport_diagnostic(error, action):
    """Only fixed codes and a bounded numeric exit status can leave a transport."""
    details = error.details if isinstance(error, ScientificError) else {}
    code = details.get('code')
    if not isinstance(code, str) or code not in _DIAGNOSTIC_CODES:
        code = 'TRANSPORT_TIMEOUT' if isinstance(error, (TimeoutError, subprocess.TimeoutExpired)) else 'TRANSPORT_UNCONFIRMED'
    result = {'code': code, 'stage': action.upper() if action in ACTIONS else 'QUERY'}
    exit_code = details.get('exit_code')
    if type(exit_code) is int and -(2 ** 31) <= exit_code < 2 ** 32:
        result['exit_code'] = exit_code
    return result


def submission_key(record):
    try:
        identity = validated_identity(record)
    except ValueError:
        raise ScientificError("INPUT_SCHEMA_ERROR", "Invalid fixed pilot job identity")
    return digest(identity)


def _safe_name(name):
    if not isinstance(name, str):
        return False
    p = PurePosixPath(name)
    return isinstance(name, str) and bool(name) and not p.is_absolute() and "\\" not in name and ":" not in name and all(x not in {"", ".", ".."} for x in name.split("/"))


class FixedSshBoltzTransport:
    kind = "REGISTERED_PRODUCTION"

    def __init__(self, registration, *, runner=None, allow_test_double=False):
        self.registration = deepcopy(registration)
        if runner is not None and not allow_test_double:
            raise ScientificError("INPUT_SCHEMA_ERROR", "Injected SSH runner requires explicit TEST_DOUBLE mode")
        if runner is not None:
            self.kind = "TEST_DOUBLE"
        self._runner = runner or subprocess.run

    def preflight(self, spec, *, launch=None):
        return self._preflight(spec, launch=launch)

    def staging_contract(self, spec):
        """Deterministic frozen-payload validation, never execution permission."""
        report = self._preflight(spec, contract_only=True)
        return {**report, 'scope': 'IMMUTABLE_STAGING_PAYLOAD', 'execution_authorized': False}

    def staging_preflight(self, spec, observation):
        from .cloud_stage import RegisteredStagingObservation
        if type(observation) is not RegisteredStagingObservation:
            raise ValueError('BACKEND_REGISTERED_STAGING_OBSERVATION_REQUIRED')
        return self._preflight(spec, staging=observation)

    def _preflight(self, spec, *, launch=None, staging=None, contract_only=False):
        reg = self.registration
        issues = []
        def reject(message):
            issues.append({"failure_class": "PROTOCOL_MISMATCH", "message": message})
        if reg.get("registered_host") != HOST or reg.get("registered_python") != PYTHON or reg.get("authentication_reference") != "EXISTING_SSH_ALIAS_OPERATOR":
            reject("FIXED_HOST_PYTHON_AUTH_REFERENCE_REQUIRED")
        if reg.get("deployment_manifest_sha256") != DEPLOYMENT.sha256 or reg.get("remote_deployment_manifest_status") != "HASH_VERIFIED":
            reject("FIXED_DEPLOYMENT_MANIFEST_NOT_REGISTERED_AND_VERIFIED")
        if not is_sha256(reg.get("wrapper_sha256")) or reg.get("remote_wrapper_status") != "HASH_VERIFIED":
            reject("REGISTERED_REMOTE_WRAPPER_NOT_VERIFIED")
        root = reg.get("job_root_attestation", {})
        if root.get("path", "").rstrip("/") != JOB_ROOT or root.get("exists") is not True or root.get("writable") is not True or root.get("symlink_free") is not True:
            reject("DESIGNATED_JOB_ROOT_MISSING_OR_UNVERIFIED_NO_AUTOMATIC_MKDIR")
        if reg.get("read_only_verification_status") != "VERIFIED" or not is_sha256(reg.get("environment_attestation_sha256")) or not reg.get("host_boot_id"):
            reject("HOST_ATTESTATION_REQUIRED")
        if reg.get("single_writer_status") != "VERIFIED" or reg.get("executor") != spec.get("executor"):
            reject("SOLE_WRITER_OWNERSHIP_NOT_RECONCILED")
        try:
            if staging is not None:
                observation = staging.telemetry(spec, reg)
                observed = datetime.fromisoformat(observation['observed_at'])
            elif launch is not None:
                from .launch_observation import current_telemetry
                observation=current_telemetry(spec,reg,launch)
                observed=datetime.fromisoformat(observation['observed_at'])
            else:
                observed = datetime.fromisoformat(reg["observed_at"].replace("Z", "+00:00"))
            if observed.tzinfo is None or (not contract_only
                    and not 0 <= (datetime.now(timezone.utc) - observed).total_seconds() <= 300):
                raise ValueError
        except (KeyError, TypeError, ValueError):
            reject("HOST_ATTESTATION_STALE_OR_INVALID")
        if reg.get("single_job_consumer_status") != "QUALIFIED" or not is_sha256(reg.get("single_job_consumer_evidence_sha256")):
            reject("SINGLE_JOB_D2_MSA_TRACE_CONSUMER_NOT_QUALIFIED")
        if reg.get("chemistry_cache_status") != "HASH_VERIFIED" or not is_sha256(reg.get("chemistry_cache_evidence_sha256")):
            reject("EXISTING_CHEMISTRY_CACHE_NOT_VERIFIED_NO_DOWNLOAD_ALLOWED")
        if reg.get("msa_parser_status") != "HASH_VERIFIED" or reg.get("msa_parser_sha256") != PARSER_SHA256 or reg.get("msa_constants_sha256") != CONSTANT_SHA256:
            reject("LIVE_MSA_PARSER_AND_CONSTANTS_NOT_HASH_VERIFIED")
        if not is_sha256(spec.get("msa", {}).get("processed_reference_sha256")):
            reject("PROCESSED_MSA_REFERENCE_NOT_BOUND_TO_JOBSPEC")
        if reg.get("staged_input_status") != "HASH_VERIFIED" or reg.get("approved_spec_sha256") != digest(spec):
            reject("EXACT_JOB_INPUT_PACKAGE_NOT_REGISTERED_AND_VERIFIED")
        batch_v2 = 'job_contract_version' in spec
        if batch_v2:
            from .cloud_job_contract import validate_job, first_seed_gate, BatchContractError
            from .cloud_preflight import scientific_key
            try:
                row = validate_job(reg.get('batch_manifest'), spec, task_id=reg.get('batch_task_id'),
                    policy=reg.get('target_policy'), input_manifest_sha256=reg.get('input_manifest_sha256'), scientific_key=scientific_key(spec))
                first_seed_gate(reg['batch_manifest'], row, reg.get('first_seed_gate_receipt'))
                if reg.get('batch_contract_module_sha256') != file_hash(Path(__file__).with_name('cloud_job_contract.py')):
                    raise BatchContractError('BATCH_CONTRACT_MODULE_NOT_REGISTERED')
            except (BatchContractError, ValueError, TypeError, KeyError):
                reject('EXACT_BATCH_REGISTRATION_POLICY_INPUT_OR_FIRST_SEED_GATE_INVALID')
        else:
            reject("PRIVATE_LEGACY_POLICY_NOT_DISTRIBUTED")
        profile = spec.get("execution_profile", {})
        from .resource_policy import BOUNDED_FIRST_SEED,VerifiedBoundedFirstSeed,assess_resources
        if profile.get('policy_version')==BOUNDED_FIRST_SEED:
            authority=reg.get('bounded_first_seed_authority')
            telemetry=spec.get('resource_telemetry',{})
            if staging is not None:
                try: telemetry = staging.telemetry(spec, reg)
                except (ValueError, TypeError, KeyError): reject('BOUNDED_CURRENT_OBSERVATION_REQUIRED')
            elif launch is not None:
                from .launch_observation import current_telemetry
                try:telemetry=current_telemetry(spec,reg,launch)
                except (ValueError,TypeError,KeyError):reject('BOUNDED_CURRENT_OBSERVATION_REQUIRED')
            if not isinstance(authority,VerifiedBoundedFirstSeed) or not authority.matches(spec):authority=None
            # Static packaging verifies the original observation's internally
            # consistent contract. It cannot authorize a current operation;
            # staging and submit still evaluate actual current observations.
            recorded_time = None
            if contract_only:
                try:
                    recorded_time = datetime.fromisoformat(telemetry['observed_at'].replace('Z', '+00:00'))
                    if recorded_time.tzinfo is None: raise ValueError
                except (ValueError, KeyError, TypeError):
                    reject('BOUNDED_FROZEN_OBSERVATION_INVALID')
            resource=assess_resources(profile,telemetry,grant=spec.get('grant'),bounded_authority=authority,now=recorded_time)
            if resource['status']!='PASS':reject(resource['reason'])
        if profile.get("global_concurrency") != 1 or profile.get("physical_gpu_concurrency") != 1 or profile.get("gpu_uuid") not in reg.get("existing_gpu_uuids", []):
            reject("ONE_EXISTING_GPU_AND_CONCURRENCY_ONE_REQUIRED")
        budget_grant = deepcopy(spec.get('grant', {}))
        if batch_v2:
            from .cloud_job_contract import COST_MODE,INSTANCE_TIME_MODE,instance_time_issues as batch_time_issues
            if budget_grant.get('cost_mode') not in {COST_MODE,INSTANCE_TIME_MODE}:
                reject('NEW_EXACT_BATCH_COST_AUTHORIZATION_REQUIRED')
            elif budget_grant['cost_mode']==COST_MODE:
                budget_grant['cost_mode'] = 'COST_CAPPED'
            else:
                for issue in batch_time_issues(budget_grant,spec.get('budget',{})):
                    reject(issue)
                # Reuse accounting arithmetic only, never the old Pilot scope.
                budget_grant['cost_mode']=INSTANCE_TIME_ACCEPTED_V1
        budget = assess_pilot_budget(budget_grant, reg.get("tariff", {}))
        if batch_v2:
            budget['authorization_cost_mode'] = spec.get('grant', {}).get('cost_mode')
        if spec.get("grant", {}).get("cancellation_authorized") is not True:
            reject("OWNED_JOB_DEADLINE_TERMINATION_NOT_AUTHORIZED")
        for message in budget["issues"]:
            reject(message)
        requested = spec.get("budget", {})
        time_mode=spec.get('grant',{}).get('cost_mode')
        if time_mode in {INSTANCE_TIME_ACCEPTED_V1,'EXACT_BATCH_INSTANCE_TIME_ACCEPTED'}:
            from .cloud_job_contract import instance_time_issues as batch_time_issues
            checker=batch_time_issues if batch_v2 else instance_time_issues
            for message in checker(spec["grant"], requested):
                reject(message)
            if (reg.get("cost_mode") != time_mode
                or reg.get("authorization_artifact_sha256") != spec["grant"].get("authorization_artifact_sha256")
                or reg.get("existing_instance_host") != HOST):
                reject("INSTANCE_TIME_REGISTRATION_AUTHORIZATION_MISMATCH")
        elif budget["status"] == "PASS":
            try:
                reserved = Decimal(str(requested.get("estimated_cost")))
                if requested.get("estimated_seconds") != budget["max_wall_seconds"] or reserved != Decimal(budget["reserved_cost_cny"]):
                    raise ValueError
            except (ValueError, ArithmeticError):
                reject("LEDGER_MUST_RESERVE_THE_FULL_ENFORCED_BUDGET")
        return {"status": "BLOCKED" if issues else "PASS", "scientific_status": "HOLD" if issues else "NOT_EVALUATED", "issues": issues, "budget": budget, "network_performed": False}

    def _call(self, action, record, **extra):
        if action not in ACTIONS:
            raise ScientificError("INPUT_SCHEMA_ERROR", "Remote action not allowed")
        expected = self.registration.get("wrapper_sha256")
        if not is_sha256(expected):
            raise ScientificError("PROTOCOL_MISMATCH", "Wrapper hash is not registered")
        if self.registration.get("deployment_manifest_sha256") != DEPLOYMENT.sha256 or self.registration.get("remote_deployment_manifest_status") != "HASH_VERIFIED":
            raise ScientificError("PROTOCOL_MISMATCH", "Deployment manifest hash is not registered")
        body = {"schema_version": 2 if self.registration.get('batch_manifest') else 1, "action": action, "identity": {k: record[k] for k in ("job_id", "attempt_id", "scientific_key")},
                "submission_key": submission_key(record), **extra}
        # All shell text is constant except a validated hexadecimal digest. The
        # request travels only on stdin; no caller path, code, or command is used.
        wrapper_path = DEPLOYMENT.wrapper_for(record)
        bootstrap = ("import hashlib,pathlib; p=pathlib.Path(" + repr(wrapper_path) + "); "
                     "c=p.parent/" + repr(REMOTE_MANIFEST_NAME) + "; assert not c.is_symlink(); d=c.read_bytes(); "
                     "assert hashlib.sha256(d).hexdigest()==" + repr(DEPLOYMENT.sha256) + "; "
                     "b=p.read_bytes(); assert hashlib.sha256(b).hexdigest()==" + repr(expected) + "; "
                     "exec(compile(b,str(p),'exec'),{'__name__':'__main__','__file__':str(p),"
                     "'_ASSIGN_DEPLOYMENT_BYTES':d,'_ASSIGN_DEPLOYMENT_SHA256':" + repr(DEPLOYMENT.sha256) + "})")
        command = [*ssh_client_args(), "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", "UpdateHostKeys=no",
                   "-o", "ForwardAgent=no", "-o", "ClearAllForwardings=yes", "-o", "ConnectTimeout=10", "-o", "ConnectionAttempts=1",
                   HOST, PYTHON + " -B -I -c " + shlex.quote(bootstrap)]
        try:
            result = self._runner(command, input=canonical_json(body).encode("utf8"), capture_output=True, timeout=45, check=False)
        except (TimeoutError, subprocess.TimeoutExpired):
            raise ScientificError("EXTERNAL_JOB_UNKNOWN", "SSH action unconfirmed; reconcile the same submission key",
                                  code='SSH_TIMEOUT', stage=action.upper()) from None
        except Exception:
            raise ScientificError("EXTERNAL_JOB_UNKNOWN", "SSH action unconfirmed; reconcile the same submission key",
                                  code='SSH_EXECUTION_FAILED', stage=action.upper()) from None
        if result.returncode:
            detail = {'code': 'SSH_EXIT_NONZERO', 'stage': action.upper()}
            if type(result.returncode) is int and -(2 ** 31) <= result.returncode < 2 ** 32:
                detail['exit_code'] = result.returncode
            raise ScientificError("EXTERNAL_JOB_UNKNOWN", "SSH action exited without confirmation", **detail)
        if not isinstance(result.stdout, bytes):
            raise ScientificError("EXTERNAL_JOB_UNKNOWN", "SSH response absent or outside limits", code='SSH_RESPONSE_INVALID', stage=action.upper())
        if len(result.stdout) > MAX_RESPONSE_BYTES:
            raise ScientificError("EXTERNAL_JOB_UNKNOWN", "SSH response absent or outside limits", code='SSH_RESPONSE_TOO_LARGE', stage=action.upper())
        try:
            response = json.loads(result.stdout)
        except (ValueError, UnicodeDecodeError):
            raise ScientificError("EXTERNAL_JOB_UNKNOWN", "Invalid structured SSH response", code='SSH_JSON_INVALID', stage=action.upper()) from None
        if not isinstance(response, dict) or response.get("submission_key") != body["submission_key"] or any(response.get(k) != v for k, v in body["identity"].items()):
            raise ScientificError("EXTERNAL_JOB_UNKNOWN", "Remote response identity mismatch", code='SSH_IDENTITY_MISMATCH', stage=action.upper())
        return response

    def submit(self, spec, intent, *, launch=None):
        report = self.preflight(spec,launch=launch)
        if report["status"] != "PASS":
            raise ScientificError("PROTOCOL_MISMATCH", "Production prerequisites are blocked", issues=report["issues"])
        if launch is not None:launch.authorize_submit()
        return self._call("submit", intent, spec=spec, spec_sha256=digest(spec), max_wall_seconds=report["budget"]["max_wall_seconds"])

    def status(self, record):
        return self._call("status", record)

    def reconcile(self, record):
        return self._call("reconcile", record)

    def cancel(self, record):
        return self._call("cancel", record, ownership=record.get("receipt") or {})

    def collect(self, record):
        response = self._call("collect", record)
        encoded = response.pop("artifacts", [])
        if not isinstance(encoded, list) or not 0 < len(encoded) <= MAX_ARTIFACTS:
            raise ScientificError("AFFINITY_OUTPUT_INVALID", "Artifact count outside collection limits")
        total, seen, files = 0, set(), []
        for item in encoded:
            if not isinstance(item, dict):
                raise ScientificError("AFFINITY_OUTPUT_INVALID", "Invalid artifact object")
            name = item.get("name", "")
            if not _safe_name(name) or name in seen:
                raise ScientificError("AFFINITY_OUTPUT_INVALID", "Unsafe or duplicate artifact name")
            try:
                collection_source_name(item, record['job_id'], record['attempt_id'])
            except WrapperCheckError:
                raise ScientificError("AFFINITY_OUTPUT_INVALID", "Trace collection source does not belong to this job/attempt") from None
            try:
                content = base64.b64decode(item["base64"], validate=True)
            except (KeyError, TypeError, ValueError):
                raise ScientificError("AFFINITY_OUTPUT_INVALID", "Invalid artifact encoding") from None
            total += len(content)
            if total > MAX_ARTIFACT_BYTES or len(content) != item.get("size_bytes") or hashlib.sha256(content).hexdigest() != item.get("sha256"):
                raise ScientificError("AFFINITY_OUTPUT_INVALID", "Artifact size/hash mismatch or collection bound exceeded")
            seen.add(name)
            files.append({"name": name, "content": content, "sha256": item["sha256"],
                **({'source_relative_path': item['source_relative_path']} if 'source_relative_path' in item else {})})
        return {**response, "files": files}
