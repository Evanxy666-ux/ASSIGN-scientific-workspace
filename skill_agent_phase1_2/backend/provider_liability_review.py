"""Read-only evidence for one terminal HTTP 400 with billing still UNKNOWN.

This module grants no execution permission and has no registration or API route.
Only a separately validated, immutable, human-approved conditional amendment
may supply its review pin to the root guards. Every other INTENT/UNKNOWN blocks.
The existing ledger retains the old status and full reservation permanently
until a distinct, evidence-supported billing reconciliation is implemented.
"""
import json
from decimal import Decimal

from .artifacts import verified_bytes
from ..providers.base import ProviderDisabled, ProviderUnknown
from ..scientific.contracts import digest, is_sha256

KIND = 'PROVIDER_TERMINAL_LIABILITY_REVIEW'
SCHEMA = 'assign.provider_terminal_liability_review.v1'
RESPONSE_KIND = 'PROVIDER_TERMINAL_HTTP_RESPONSE'
AUDIT_KIND = 'PROVIDER_TERMINAL_AUDIT'
PROOF_KIND = 'PROVIDER_LIABILITY_INDEPENDENT_REVIEW'
ROOT_ID = ''
POOL_ID = ''
REQUEST_ID = ''
REQUEST_SHA = ''
CONFIG_SHA = ''
RESPONSE_SHA = ''
AUDIT_SHA = ''
WIRE_SHA = ''
BODY_SHA = ''
RESERVED_USD = ''
BASELINE_ACCOUNTED_USD = ''
RECORDED_UTC = None
WIRE_BYTES = None
MODE = 'RULE_ENUMERATED_MODEL_SELECTED'
RECEIPT_NAME = ''


def need(ok, reason):
    if not ok:
        raise ProviderDisabled(reason)


def _money(value):
    try:
        result = Decimal(str(value))
        need(result.is_finite() and result >= 0, 'LIABILITY_FINITE_NONNEGATIVE_AMOUNT_REQUIRED')
        return result
    except (ValueError, ArithmeticError):
        raise ProviderDisabled('LIABILITY_FINITE_NONNEGATIVE_AMOUNT_REQUIRED') from None


def _pin(value):
    need(isinstance(value, dict) and set(value) == {'artifact_id', 'sha256'}
         and isinstance(value['artifact_id'], str) and value['artifact_id']
         and is_sha256(value['sha256']), 'LIABILITY_REGISTERED_ARTIFACT_PIN_REQUIRED')
    return value


def build_review_payload(root, response_pin, audit_pin, reviewer_pin):
    """Pure inert proposal. Its hash is not authority and it does not register."""
    need(ROOT_ID, 'PRIVATE_HISTORICAL_BINDING_UNAVAILABLE')
    need(str(root['id']) == ROOT_ID and str(root['pool_id']) == POOL_ID
         and digest(root['contract']) == root['contract_sha256'],
         'LIABILITY_ORIGINAL_ROOT_AND_POOL_REQUIRED')
    value = {'schema_version': SCHEMA, 'root_id': ROOT_ID, 'pool_id': POOL_ID,
        'research_id': str(root['research_id']), 'root_contract_sha256': root['contract_sha256'],
        'request_id': REQUEST_ID, 'request_sha256': REQUEST_SHA, 'config_sha256': CONFIG_SHA,
        'response': _pin(response_pin), 'original_terminal_audit': _pin(audit_pin),
        'reviewer_proof': _pin(reviewer_pin), 'observed_terminal_http_status': 400,
        'billing_status': 'UNKNOWN', 'retained_reserved_usd': RESERVED_USD,
        'transport_observation': 'TERMINAL_HTTP_400_RESPONSE_RECEIVED',
        'generation_internal_state_proven': False, 'usage_proven': False, 'zero_fee_proven': False,
        'billing_reconciled': False, 'old_request_resend_permitted': False,
        'old_ledger_mutation_permitted': False, 'execution_authorized_by_review': False,
        'requires_approved_conditional_amendment': True,
        'permitted_prospective_scope': {'mode': MODE, 'max_new_calls': 6, 'max_incremental_usd': '5',
            'original_pool_limit_usd': '10', 'planner_calls': 0, 'stop_first_accepted': True,
            'other_unresolved_requests_permitted': False}}
    return {**value, 'review_id': digest(value)}


def _artifact(conn, root, pin, kind):
    _pin(pin)
    row = conn.execute('''SELECT a.*,r.research_id FROM artifacts a JOIN runs r ON r.id=a.run_id
        WHERE a.id=%s AND r.research_id=%s AND a.kind=%s''',
        (pin['artifact_id'], root['research_id'], kind)).fetchone()
    need(row and str(row['id']) == pin['artifact_id'] and row['sha256'] == pin['sha256']
         and str(row['research_id']) == str(root['research_id']) and row['kind'] == kind,
         'LIABILITY_REGISTERED_EVIDENCE_MISSING_OR_CHANGED')
    try:
        value = json.loads(verified_bytes(row))
    except (ValueError, OSError, TypeError):
        raise ProviderDisabled('LIABILITY_EVIDENCE_BYTES_INVALID') from None
    need(isinstance(value, dict), 'LIABILITY_EVIDENCE_OBJECT_REQUIRED')
    return value


def validate_review(conn, root, review_pin, *, request=None):
    """Verify held liability, never authorize or settle it.

    Caller must first validate the separate conditional amendment's exact
    approval/source/B-only/call-count/USD caps. Call under the existing pool lock
    immediately before binding/reserving a request; a read-only preflight is
    informational only. This helper never changes any ledger or approval row.
    """
    need(isinstance(review_pin, dict) and set(review_pin) == {
        'review_id', 'artifact_id', 'artifact_sha256', 'request_id', 'request_sha256'}
        and review_pin.get('request_id') == REQUEST_ID and review_pin.get('request_sha256') == REQUEST_SHA,
        'LIABILITY_EXACT_REVIEW_PIN_REQUIRED')
    review = _artifact(conn, root, {'artifact_id': review_pin['artifact_id'],
        'sha256': review_pin['artifact_sha256']}, KIND)
    try:
        expected = build_review_payload(root, review['response'], review['original_terminal_audit'], review['reviewer_proof'])
    except KeyError:
        raise ProviderDisabled('LIABILITY_REVIEW_SCHEMA_INVALID') from None
    need(digest(review) == digest(expected) and review_pin['review_id'] == review['review_id'], 'LIABILITY_REVIEW_BINDING_DRIFT')
    need(review['response']['sha256'] == RESPONSE_SHA and review['original_terminal_audit']['sha256'] == AUDIT_SHA,
         'LIABILITY_ONLY_ORIGINAL_OBSERVED_HTTP400_SUPPORTED')
    response = _artifact(conn, root, review['response'], RESPONSE_KIND)
    expected_response = {'schema_version': 'assign.deepseek_call_receipt.v1', 'stage': 'response',
        'request_id': REQUEST_ID, 'request_sha256': REQUEST_SHA, 'provider_config_sha256': CONFIG_SHA,
        'body_sha256': BODY_SHA, 'endpoint': 'https://api.deepseek.com/beta/chat/completions',
        'model_id': 'deepseek-v4-pro', 'provider_id': 'DeepSeek Official API', 'purpose': 'SYNCRAFT_GENERATION',
        'http_status': 400, 'wire_response_sha256': WIRE_SHA, 'wire_size_bytes': WIRE_BYTES,
        'response': {}, 'outer_json_status': 'PARSED', 'automatic_retry': False,
        'recorded_utc': RECORDED_UTC}
    need(all(response.get(k) == v for k, v in expected_response.items()), 'LIABILITY_ORIGINAL_TERMINAL_RESPONSE_DRIFT')
    audit = _artifact(conn, root, review['original_terminal_audit'], AUDIT_KIND)
    historical = audit.get('receipts', {}).get(RECEIPT_NAME, {})
    old_snapshot = audit.get('shared_call', {})
    need(historical.get('sha256') == RESPONSE_SHA and historical.get('payload') == response
         and old_snapshot.get('request_id') == REQUEST_ID and old_snapshot.get('request_sha256') == REQUEST_SHA
         and old_snapshot.get('status') == 'UNKNOWN' and old_snapshot.get('reserved_usd') == RESERVED_USD
         and old_snapshot.get('actual_usd') is None
         and audit.get('classification', {}).get('zero_cost_proven') is False,
         'LIABILITY_PREEXISTING_TERMINAL_AUDIT_DRIFT')
    proof = _artifact(conn, root, review['reviewer_proof'], PROOF_KIND)
    need(proof.get('schema_version') == 'assign.provider_terminal_liability_independent_review.v1'
         and proof.get('root_id') == ROOT_ID and proof.get('pool_id') == POOL_ID
         and proof.get('request_id') == REQUEST_ID and proof.get('request_sha256') == REQUEST_SHA
         and proof.get('response_sha256') == RESPONSE_SHA and proof.get('original_terminal_audit_sha256') == AUDIT_SHA
         and proof.get('verdict') == 'ACCEPT_HELD_LIABILITY_FOR_DISTINCT_B_ONLY'
         and proof.get('billing_reconciled') is False and proof.get('zero_fee_proven') is False
         and proof.get('retained_reserved_usd') == RESERVED_USD,
         'LIABILITY_INDEPENDENT_REVIEW_REQUIRED')
    pool = conn.execute('SELECT * FROM provider_budget_pools WHERE id=%s', (POOL_ID,)).fetchone()
    need(pool and str(pool['id']) == POOL_ID and pool['currency'] == 'USD' and pool['status'] == 'READY'
         and _money(pool['limit_usd']) == Decimal('10')
         and pool['authority_sha256'] == root['contract']['pool_authority_sha256'],
         'LIABILITY_ORIGINAL_SHARED_POOL_REQUIRED')
    calls = conn.execute('SELECT * FROM provider_budget_calls WHERE pool_id=%s', (POOL_ID,)).fetchall()
    unresolved = [row for row in calls if row['status'] != 'CONFIRMED']
    if len(unresolved) != 1 or unresolved[0]['request_id'] != REQUEST_ID:
        raise ProviderUnknown('UNREVIEWED_PROVIDER_UNKNOWN_REQUIRES_RECONCILIATION_NO_RESEND')
    old = unresolved[0]
    need(old['status'] == 'UNKNOWN' and old['request_sha256'] == REQUEST_SHA and old['config_sha256'] == CONFIG_SHA
         and old['purpose'] == 'SYNCRAFT_GENERATION' and _money(old['reserved_usd']) == _money(RESERVED_USD)
         and old['actual_usd'] is None and old['actual_tokens'] is None and old.get('batch_id') is None,
         'LIABILITY_OLD_UNKNOWN_OR_RESERVATION_CHANGED')
    accounted = _money(pool['prior_spend_usd']) + sum((_money(c['actual_usd']) for c in calls if c['status'] == 'CONFIRMED'), Decimal(0))
    held = sum((_money(c['reserved_usd']) for c in unresolved), Decimal(0))
    need(accounted >= _money(BASELINE_ACCOUNTED_USD) and accounted + held <= _money(pool['limit_usd']),
         'LIABILITY_PRIOR_SPEND_OR_POOL_CAP_CHANGED')
    if request is not None:
        data = request.get('data', {})
        need(isinstance(request.get('request_id'), str) and bool(request['request_id'])
             and request['request_id'] != REQUEST_ID and digest(request) != REQUEST_SHA
             and request.get('purpose') == 'SYNCRAFT_GENERATION' and request.get('research_id') == str(root['research_id'])
             and isinstance(data, dict) and data.get('mode') == MODE,
             'LIABILITY_DISTINCT_B_ONLY_REQUEST_REQUIRED')
    return {'schema_version': 'assign.provider_terminal_liability_validation.v1', 'review_id': review['review_id'],
        'request_id': REQUEST_ID, 'old_status': 'UNKNOWN', 'retained_reserved_usd': RESERVED_USD,
        'accounted_spend_usd': str(accounted), 'pool_available_usd': str(_money(pool['limit_usd']) - accounted - held),
        'billing_reconciled': False, 'zero_fee_proven': False, 'old_request_resend_permitted': False,
        'execution_authorized_by_review': False, 'database_mutations': 0}
