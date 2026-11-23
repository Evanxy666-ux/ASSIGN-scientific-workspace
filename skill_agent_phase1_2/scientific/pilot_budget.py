"""Offline budget modes for the explicitly approved, single historical-study pilot.

Terminating a process is never treated as terminating instance billing.
Cost-capped grants require a job-scoped meter or capped allocation. Versioned
instance-time acceptance preserves unknown charges as None, with no cost ceiling.
"""
from decimal import Decimal, InvalidOperation, ROUND_FLOOR, ROUND_CEILING
from .contracts import is_sha256

MAX_CNY = Decimal("100")
MAX_SECONDS = 14400
COST_CAPPED = 'COST_CAPPED'
INSTANCE_TIME_ACCEPTED_V1 = 'INSTANCE_TIME_ACCEPTED_V1'


def instance_time_issues(grant, budget=None):
    """Versioned authorization, not a price estimate or instance shutdown grant."""
    issues = []
    expected = {'cost_mode': INSTANCE_TIME_ACCEPTED_V1, 'max_cost': None, 'currency': None,
        'instance_time_accepted': True, 'existing_instance_only': True, 'existing_instance_host': 'assign-gpu',
        'new_instance_authorized': False, 'instance_shutdown_authorized': False,
        'max_jobs': 1, 'max_seconds': MAX_SECONDS, 'max_scientific_retries': 0,
        'includes_model_loading': True, 'cancellation_authorized': True, 'explicit_authorization': True}
    if any(key not in grant or type(grant[key]) is not type(value) or grant[key] != value for key, value in expected.items()):
        issues.append('EXACT_EXISTING_INSTANCE_TIME_AUTHORIZATION_REQUIRED')
    if not is_sha256(grant.get('authorization_artifact_sha256')):
        issues.append('INSTANCE_TIME_AUTHORIZATION_EVIDENCE_REQUIRED')
    if budget is not None:
        expected_budget = {'cost_mode': INSTANCE_TIME_ACCEPTED_V1, 'estimated_cost': None,
                           'estimated_seconds': MAX_SECONDS, 'currency': None}
        if any(key not in budget or type(budget[key]) is not type(value) or budget[key] != value for key, value in expected_budget.items()):
            issues.append('UNKNOWN_INSTANCE_COST_MUST_REMAIN_NULL_AND_FULL_TIME_RESERVED')
    return issues


def assess_pilot_budget(grant, tariff):
    mode = grant.get('cost_mode', COST_CAPPED)
    if mode == INSTANCE_TIME_ACCEPTED_V1:
        issues = instance_time_issues(grant)
        return {'status': 'BLOCKED' if issues else 'PASS', 'issues': issues, 'cost_mode': mode,
            'currency': None, 'max_wall_seconds': 0 if issues else MAX_SECONDS, 'reserved_cost_cny': None,
            'cost_estimate_status': 'UNKNOWN_NOT_ESTIMATED', 'includes_model_load': True,
            'termination_grace_seconds': 10, 'max_scientific_retries': 0,
            'instance_shutdown_authorized': False, 'process_kill_is_billing_stop': False,
            'existing_instance_time_billing_accepted': True,
            'authorization_artifact_sha256': grant.get('authorization_artifact_sha256')}
    issues = []
    def reject(reason):
        issues.append(reason)
    tariff = tariff or {}
    if mode != COST_CAPPED:
        reject('UNREGISTERED_COST_MODE')
    if tariff.get("status") != "VERIFIED" or tariff.get("currency") != "CNY":
        reject("ACTUAL_CNY_TARIFF_NOT_VERIFIED")
    if not is_sha256(tariff.get("evidence_sha256")):
        reject("TARIFF_EVIDENCE_MISSING")
    if tariff.get("billing_scope") not in {"JOB_METERED", "PREPAID_CAPPED_ALLOCATION"} or not is_sha256(tariff.get("billing_boundary_evidence_sha256")):
        reject("PROCESS_TERMINATION_DOES_NOT_BOUND_INSTANCE_BILLING")
    if tariff.get("rate_includes_all_resources") is not True:
        reject("ALL_RESOURCE_CHARGES_NOT_BOUND")
    if type(grant.get("max_jobs")) is not int or grant.get("max_jobs") != 1 or type(grant.get("max_scientific_retries")) is not int or grant.get("max_scientific_retries") != 0 or grant.get("currency") != "CNY":
        reject("PILOT_REQUIRES_ONE_JOB_CNY_AND_ZERO_RETRIES")
    try:
        rate = Decimal(str(tariff["cny_per_hour"]))
        fees = Decimal(str(tariff["fixed_fees_cny"]))
        amount = Decimal(str(grant["max_cost"]))
        seconds = Decimal(str(grant["max_seconds"]))
        quantum = tariff["rounding_seconds"]
        if any(not v.is_finite() for v in (rate, fees, amount, seconds)) or rate <= 0 or fees < 0 or not 0 < amount <= MAX_CNY or not 0 < seconds <= MAX_SECONDS or type(quantum) is not int or quantum <= 0:
            raise ValueError
        available_quanta = ((amount - fees) * 3600 / (rate * quantum)).to_integral_value(rounding=ROUND_FLOOR)
        wall = min(int(seconds), MAX_SECONDS, int(available_quanta) * quantum)
        if wall <= 10:
            raise ValueError
        charge = fees + (Decimal(wall) / quantum).to_integral_value(rounding=ROUND_CEILING) * quantum * rate / 3600
        if charge > amount:
            raise ValueError
    except (KeyError, ValueError, TypeError, InvalidOperation, OverflowError):
        reject("INVALID_OR_INSUFFICIENT_BUDGET")
        wall, charge = 0, Decimal(0)
    return {"status": "BLOCKED" if issues else "PASS", "issues": issues, "currency": "CNY", 'cost_mode': mode,
            "max_wall_seconds": wall if not issues else 0, "reserved_cost_cny": str(charge) if not issues else None,
            "includes_model_load": True, "termination_grace_seconds": 10, "max_scientific_retries": 0,
            "instance_shutdown_authorized": False, "process_kill_is_billing_stop": False}
