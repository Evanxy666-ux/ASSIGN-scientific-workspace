"""Resource recovery never changes scientific parameters or construct."""
from datetime import datetime, timezone
from .contracts import FailureClass, plain, digest

BOUNDED_FIRST_SEED = 'ROOT_BOUNDED_FIRST_SEED_V1'


class VerifiedBoundedFirstSeed(dict):
    """In-memory capability rebuilt by the registered-artifact backend only.

    JSON round trips intentionally lose this type. A serialized PASS or policy
    name cannot enable admission. The root submit guard independently rechecks
    the registered certificate and immutable root authority.
    """
    def matches(self, spec):
        from .cloud_preflight import scientific_key
        return (self.get('scientific_key') == scientific_key(spec)
            and self.get('profile_sha256') == digest(spec['execution_profile'])
            and self.get('grant_sha256') == digest({k:v for k,v in spec['grant'].items() if k!='batch_manifest_sha256'})
            and self.get('certificate') == spec.get('bounded_first_seed_certificate'))


def bounded_profile(gpu_uuid):
    return {'policy_version':BOUNDED_FIRST_SEED,'admission_mode':'BOUNDED_FIRST_SEED',
        'validated':False,'estimate_status':'ESTIMATE_UNCALIBRATED','required_free_mib':24000,
        'gpu_uuid':gpu_uuid,'physical_gpu_concurrency':1,'global_concurrency':1}


def retry_policy(failure_class, *, subtype="", transient_proven=False, conditions_improved=False, resource_change_approved=False):
    failure = FailureClass(failure_class)
    result = {"failure_class": failure.value, "max_extra_model_attempts": 0, "max_extra_fetches": 0, "max_queries": 0,
              "construct_change_allowed": False, "requires_new_input_version": False, "scientific_status": "HOLD"}
    if failure == FailureClass.COMPUTE_RESOURCE_FAILURE:
        result["scientific_status"] = "NOT_EVALUATED"
        if subtype == "PROVEN_TEMPORARY_RESOURCE" and transient_proven and conditions_improved and resource_change_approved:
            result["max_extra_model_attempts"] = 1
        result["automatic_retry"] = False
    elif failure == FailureClass.INPUT_SCHEMA_ERROR:
        result.update(scientific_status="BLOCKED", requires_new_input_version=True)
    elif failure == FailureClass.MSA_FAILURE:
        if subtype in {"TRANSIENT_READ", "TRANSIENT_TRANSFER"} and transient_proven:
            result["max_extra_fetches"] = 2
    elif failure == FailureClass.POCKET_NOT_COVERED:
        result["scientific_status"] = "INELIGIBLE"
    elif failure == FailureClass.D2_CONSTRAINT_FAILURE:
        result["scientific_status"] = "INELIGIBLE"
    elif failure == FailureClass.STRUCTURE_QC_FAILURE:
        result["scientific_status"] = "EXECUTED_BUT_INELIGIBLE"
    elif failure == FailureClass.STEREO_MISMATCH:
        result["scientific_status"] = "INELIGIBLE"
    elif failure == FailureClass.AFFINITY_OUTPUT_INVALID:
        result["scientific_status"] = "UNAVAILABLE"
        if subtype == "TRANSFER_MISSING":
            result["max_extra_fetches"] = 2
    elif failure == FailureClass.PROTOCOL_MISMATCH:
        result["scientific_status"] = "NOT_COMPARABLE"
    elif failure == FailureClass.EXTERNAL_JOB_UNKNOWN:
        result.update(max_queries=3, scientific_status="UNKNOWN/HOLD")
    return result


def assess_resources(profile, telemetry, *, grant=None, bounded_authority=None, now=None):
    profile = plain(profile)
    grant = grant or {}
    required = ("gpu_uuid", "free_mib", "total_mib", "model_process_count", "global_model_process_count", "external_processes", "observed_at")
    if any(k not in telemetry for k in required):
        return {"status": "BLOCKED", "reason": "RESOURCE_TELEMETRY_UNKNOWN", "scientific_status": "NOT_EVALUATED"}
    if any(type(telemetry[k]) is not int or telemetry[k] < 0 for k in ("free_mib", "total_mib", "model_process_count", "global_model_process_count")) or type(profile.get("global_concurrency", 1)) is not int:
        return {"status": "BLOCKED", "reason": "INVALID_RESOURCE_TELEMETRY", "scientific_status": "NOT_EVALUATED"}
    if telemetry["gpu_uuid"] != profile.get("gpu_uuid"):
        return {"status": "BLOCKED", "reason": "GPU_IDENTITY_MISMATCH", "scientific_status": "NOT_EVALUATED"}
    if telemetry["external_processes"] or telemetry["model_process_count"] >= 1 or telemetry["global_model_process_count"] >= profile.get("global_concurrency", 1):
        return {"status": "BLOCKED", "reason": "WAIT_FOR_EXISTING_PROCESSES", "kill_external_processes": False}
    if profile.get("physical_gpu_concurrency", 1) != 1 or profile.get("global_concurrency", 1) < 1:
        return {"status": "BLOCKED", "reason": "UNQUALIFIED_CONCURRENCY"}
    if profile.get('policy_version') == BOUNDED_FIRST_SEED:
        if telemetry['external_processes'] != []:
            return {'status':'BLOCKED','reason':'INVALID_RESOURCE_TELEMETRY'}
        if (not isinstance(bounded_authority,VerifiedBoundedFirstSeed)
                or profile != bounded_profile(profile.get('gpu_uuid'))
                or type(profile.get('physical_gpu_concurrency')) is not int
                or type(profile.get('required_free_mib')) is not int
                or profile.get('validated') is not False
                or bounded_authority.get('profile_sha256') != digest(profile)
                or bounded_authority.get('grant_sha256') != digest({k:v for k,v in grant.items() if k!='batch_manifest_sha256'})):
            return {'status':'BLOCKED','reason':'SERVER_VERIFIED_BOUNDED_FIRST_SEED_REQUIRED'}
        try:
            observed=datetime.fromisoformat(telemetry['observed_at'].replace('Z','+00:00'))
            expiry=datetime.fromisoformat(grant['expires_at'].replace('Z','+00:00'))
            current=now or datetime.now(timezone.utc)
            valid=(observed.tzinfo is not None and expiry.tzinfo is not None
                   and 0 <= (current-observed).total_seconds() <= 300 and current < expiry)
        except (KeyError,ValueError,TypeError):valid=False
        if not valid:return {'status':'BLOCKED','reason':'BOUNDED_FIRST_SEED_OBSERVATION_OR_GRANT_EXPIRED'}
        if not 0 <= telemetry['free_mib'] <= telemetry['total_mib']:
            return {'status':'BLOCKED','reason':'INVALID_RESOURCE_TELEMETRY'}
        if telemetry['free_mib'] < 24000:
            return {'status':'BLOCKED','reason':'INSUFFICIENT_FREE_VRAM','required_free_mib':24000}
        return {'status':'PASS','reason':BOUNDED_FIRST_SEED,'validated':False,
                'estimate_status':'ESTIMATE_UNCALIBRATED','required_free_mib':24000,
                'scientific_status':'NOT_EVALUATED','memory_fit_proven':False}
    if not profile.get("validated"):
        if not (profile.get("calibration_only") and grant.get("calibration_authorized") and profile.get("global_concurrency", 1) == 1):
            return {"status": "BLOCKED", "reason": "ESTIMATE_UNCALIBRATED", "scientific_status": "NOT_EVALUATED"}
        return {"status": "PASS", "reason": "EXPLICIT_SINGLE_TASK_CALIBRATION", "estimate_status": "ESTIMATE_UNCALIBRATED"}
    required_mib = profile.get("required_free_mib")
    if type(required_mib) is not int or required_mib <= 0 or not (0 <= telemetry["free_mib"] <= telemetry["total_mib"]):
        return {"status": "BLOCKED", "reason": "INVALID_RESOURCE_PROFILE"}
    if telemetry["free_mib"] < required_mib:
        return {"status": "BLOCKED", "reason": "INSUFFICIENT_FREE_VRAM", "required_free_mib": required_mib, "observed_free_mib": telemetry["free_mib"]}
    return {"status": "PASS", "reason": "VALIDATED_PROFILE", "gpu_uuid": telemetry["gpu_uuid"], "metric_scope": "DEVICE_TELEMETRY_NOT_TORCH_ALLOCATED_RESERVED"}
