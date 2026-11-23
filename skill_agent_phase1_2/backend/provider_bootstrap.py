"""Read-only startup from a fixed, hash-bound, data-only Provider activation.

No installation via HTTP, environment variables, arbitrary Python, endpoints or
credential paths. Startup never opens a credential, reserves a budget, calls a
model, creates an approval or changes an existing checkpoint.
"""
from dataclasses import dataclass
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import PurePosixPath
import re
import threading
from uuid import UUID

import psycopg

from .config import BASE, PLATFORM_ROOT
from . import planner_runtime, syncraft_runtime
from .provider_budget import REQUIRED_CONDITIONS, LIMITS, SharedBudgetLedger, SharedBudgetProvider, pool_summary
from ..providers.base import ProviderConfig, ProviderDisabled, check_authorization, sanitized_request
from ..providers.deepseek_official import (CREDENTIAL_REFERENCE, MODEL_ID, COST_BASIS,
                                          OfficialDeepSeekProvider, validate_official_config, STRICT_ENDPOINT)
from ..scientific.contracts import digest, file_hash, is_sha256

ACTIVATION_NAME = 'PROVIDER_RUNTIME_ACTIVATION.json'
CRITICAL_FILES = (
    'backend/provider_bootstrap.py', 'backend/provider_budget.py', 'backend/planner_runtime.py',
    'backend/syncraft_runtime.py', 'providers/base.py', 'providers/openai_compatible.py',
    'providers/deepseek_official.py', 'scientific/edit_validation.py',
    'scientific/edit_proposal_schema.py', 'scientific/syncraft.py', 'scientific/syncraft_reconstruct.py',
    'backend/syncraft_batch.py', 'backend/syncraft_batch_local.py', 'backend/syncraft_batch_contract.py', 'backend/derivatives.py',
    'backend/conditional_execution.py', 'backend/conditional_batch.py', 'backend/provider_liability_review.py',
    'backend/research_execution.py', 'backend/syncraft_minimal.py',
    'scientific/edit_catalog.py', 'scientific/controlled_editing.py', 'scientific/catalog_chemistry.py')
_lock = threading.Lock()
_installed = None
BATCH_ONLY = 'CONDITIONAL_BATCH_ONLY'
BATCH_SCOPE_FIELDS = {'root_id', 'root_contract_sha256', 'research_id', 'batch_id',
    'batch_contract_sha256', 'amendment_id', 'amendment_contract_sha256', 'amendment_artifact_id',
    'amendment_artifact_sha256', 'amendment_scope_sha256', 'amendment_decision_sha256',
    'config_sha256', 'execution_source_manifest_sha256', 'execution_source_revision'}


def _need(condition, reason):
    if not condition:
        raise ProviderDisabled(reason)


def _uuid(value):
    _need(isinstance(value, str) and str(UUID(value)) == value, 'PROVIDER_BOOTSTRAP_UUID_INVALID')


def _path(relative):
    _need(isinstance(relative, str) and bool(relative) and '\\' not in relative
          and ':' not in relative and '\x00' not in relative
          and not PurePosixPath(relative).is_absolute()
          and all(part not in {'', '.', '..'} and not part.endswith((' ', '.')) for part in relative.split('/')),
          'PROVIDER_BOOTSTRAP_PATH_INVALID')
    root = PLATFORM_ROOT.absolute()
    _need(root.resolve(strict=True) == root, 'PROVIDER_BOOTSTRAP_ROOT_REDIRECTED')
    path = root
    for part in relative.split('/'):
        path /= part
        _need(not path.is_symlink() and not getattr(path, 'is_junction', lambda: False)(),
              'PROVIDER_BOOTSTRAP_LINK_REJECTED')
    resolved = path.resolve(strict=True)
    _need(resolved == path and resolved.is_relative_to(root) and resolved.is_file(),
          'PROVIDER_BOOTSTRAP_FILE_OUTSIDE_ROOT')
    return resolved


def _unique(pairs):
    result = {}
    for key, value in pairs:
        _need(key not in result, 'PROVIDER_BOOTSTRAP_DUPLICATE_JSON_KEY')
        result[key] = value
    return result


def _json(relative, expected=None):
    path = _path(relative)
    with path.open('rb') as stream:
        raw = stream.read(65537)
    _need(len(raw) <= 65536, 'PROVIDER_BOOTSTRAP_JSON_TOO_LARGE')
    sha = hashlib.sha256(raw).hexdigest()
    _need(expected is None or (is_sha256(expected) and sha == expected), 'PROVIDER_BOOTSTRAP_FILE_HASH_DRIFT')
    value = json.loads(raw, object_pairs_hook=_unique,
        parse_constant=lambda _: (_ for _ in ()).throw(ProviderDisabled('PROVIDER_BOOTSTRAP_NONFINITE_JSON')))
    return value, sha


def _reference(reference):
    _need(isinstance(reference, dict) and set(reference) == {'path', 'sha256'}
          and is_sha256(reference['sha256']) and isinstance(reference['path'], str)
          and reference['path'].startswith('provider_runtime/'), 'PROVIDER_BOOTSTRAP_REFERENCE_INVALID')
    return _json(reference['path'], reference['sha256'])[0]


@dataclass(frozen=True)
class ProviderBundle:
    activation_sha256: str
    bundle_sha256: str
    document: dict
    configs: tuple


def load_provider_bundle(expected_activation=None):
    """Validate the fixed pointer without credential, database or network I/O."""
    activation, sha = _json(ACTIVATION_NAME)
    _need(expected_activation is None or sha == expected_activation,
          'PROVIDER_BOOTSTRAP_ACTIVATION_CHANGED_RESTART_REQUIRED')
    _need(isinstance(activation, dict) and set(activation) == {'schema_version', 'bundle'}
          and type(activation['schema_version']) is int and activation['schema_version'] in {1, 2},
          'PROVIDER_BOOTSTRAP_ACTIVATION_SCHEMA_INVALID')
    doc = _reference(activation['bundle'])
    batch_only = activation['schema_version'] == 2
    expected_keys = {'schema_version', 'pool_id', 'authority_sha256', 'credential_reference', 'configs', 'code_sha256'}
    expected_keys |= {'activation_mode', 'batch_scope'} if batch_only else {'scopes'}
    _need(isinstance(doc, dict) and set(doc) == expected_keys
          and type(doc['schema_version']) is int and doc['schema_version'] == activation['schema_version'],
          'PROVIDER_BOOTSTRAP_BUNDLE_SCHEMA_INVALID')
    _uuid(doc['pool_id'])
    _need(is_sha256(doc['authority_sha256']) and doc['credential_reference'] == CREDENTIAL_REFERENCE,
          'PROVIDER_BOOTSTRAP_AUTHORITY_OR_CREDENTIAL_INVALID')
    _need(isinstance(doc['code_sha256'], dict) and set(doc['code_sha256']) == set(CRITICAL_FILES),
          'PROVIDER_BOOTSTRAP_CRITICAL_CODE_SET_INVALID')
    for name in CRITICAL_FILES:
        path = BASE / name
        _need(not path.is_symlink() and path.resolve() == path.absolute()
              and is_sha256(doc['code_sha256'][name]) and file_hash(path) == doc['code_sha256'][name],
              'PROVIDER_BOOTSTRAP_CRITICAL_CODE_DRIFT')
    _need(isinstance(doc['configs'], list) and len(doc['configs']) == (1 if batch_only else 2),
          'PROVIDER_BOOTSTRAP_BATCH_ONLY_SINGLE_CONFIG_REQUIRED' if batch_only else 'PROVIDER_BOOTSTRAP_EXACT_TWO_PURPOSE_CONFIGS_REQUIRED')
    configs = []
    for reference in doc['configs']:
        raw = _reference(reference)
        _need(isinstance(raw, dict) and set(raw) == set(ProviderConfig.__dataclass_fields__),
              'PROVIDER_BOOTSTRAP_CONFIG_SCHEMA_INVALID')
        config = ProviderConfig(**raw)
        validate_official_config(config)
        configs.append(config)
    by_purpose = {config.purpose: config for config in configs}
    if batch_only:
        _need(doc['activation_mode'] == BATCH_ONLY and set(by_purpose) == {'SYNCRAFT_GENERATION'}
              and configs[0].endpoint == STRICT_ENDPOINT, 'PROVIDER_BOOTSTRAP_BATCH_ONLY_STRICT_GENERATION_REQUIRED')
        scope = doc['batch_scope']
        _need(isinstance(scope, dict) and set(scope) == BATCH_SCOPE_FIELDS,
              'PROVIDER_BOOTSTRAP_BATCH_SCOPE_SCHEMA_INVALID')
        for name in ('root_id', 'research_id', 'batch_id', 'amendment_id', 'amendment_artifact_id'):
            _uuid(scope[name])
        _need(all(is_sha256(scope[name]) for name in BATCH_SCOPE_FIELDS if name.endswith('_sha256'))
              and scope['config_sha256'] == configs[0].sha256, 'PROVIDER_BOOTSTRAP_BATCH_SCOPE_HASH_INVALID')
        revision = scope['execution_source_revision']
        if revision is not None:
            _need(isinstance(revision, dict) and set(revision) == {'id', 'artifact_id', 'artifact_sha256', 'contract_sha256'}
                  and is_sha256(revision['artifact_sha256']) and is_sha256(revision['contract_sha256']),
                  'PROVIDER_BOOTSTRAP_SOURCE_REVISION_PIN_INVALID')
            _uuid(revision['id']); _uuid(revision['artifact_id'])
        return ProviderBundle(sha, activation['bundle']['sha256'], doc, tuple(configs))
    _need(set(by_purpose) == set(LIMITS), 'PROVIDER_BOOTSTRAP_EXACT_TWO_PURPOSE_CONFIGS_REQUIRED')
    _need(isinstance(doc['scopes'], list) and len(doc['scopes']) == 2,
          'PROVIDER_BOOTSTRAP_EXACT_TWO_SCOPES_REQUIRED')
    for scope in doc['scopes']:
        _need(isinstance(scope, dict) and set(scope) == {'approval_id', 'research_id', 'purpose',
              'config_sha256', 'authorization_sha256', 'approval_scope_sha256', 'approval_decision_sha256'},
              'PROVIDER_BOOTSTRAP_SCOPE_SCHEMA_INVALID')
        _uuid(scope['approval_id']); _uuid(scope['research_id'])
        _need(scope['purpose'] in by_purpose and scope['config_sha256'] == by_purpose[scope['purpose']].sha256
              and all(is_sha256(scope[key]) for key in ('authorization_sha256', 'approval_scope_sha256', 'approval_decision_sha256')),
              'PROVIDER_BOOTSTRAP_SCOPE_CONFIG_MISMATCH')
    _need({s['purpose'] for s in doc['scopes']} == set(LIMITS)
          and len({s['approval_id'] for s in doc['scopes']}) == 2,
          'PROVIDER_BOOTSTRAP_EXACT_TWO_SCOPES_REQUIRED')
    return ProviderBundle(sha, activation['bundle']['sha256'], doc, tuple(configs))


def batch_scope_pin(batch, root, effective):
    """Pure pin for an already verified conditional grant; never an approval."""
    from .conditional_execution import execution_source_sha256
    revision = effective.get('execution_source_revision')
    return {'root_id': str(root['id']), 'root_contract_sha256': root['contract_sha256'],
        'research_id': str(root['research_id']), 'batch_id': str(batch['id']),
        'batch_contract_sha256': batch['contract_sha256'], 'amendment_id': effective['id'],
        'amendment_contract_sha256': effective['contract_sha256'], 'amendment_artifact_id': effective['artifact_id'],
        'amendment_artifact_sha256': effective['artifact_sha256'], 'amendment_scope_sha256': effective['scope_sha256'],
        'amendment_decision_sha256': digest(effective['approval']['decision']),
        'config_sha256': batch['contract']['provider_config_sha256'],
        'execution_source_manifest_sha256': execution_source_sha256(effective),
        'execution_source_revision': {key: revision[key] for key in ('id', 'artifact_id', 'artifact_sha256', 'contract_sha256')}
            if revision else None}


def _validate_batch_binding(conn, bundle, pool):
    from . import conditional_batch, conditional_execution
    from .syncraft_batch import B, get_batch
    from ..execution_context import source_manifest_hash
    doc = bundle.document
    scope = doc['batch_scope']
    batch = get_batch(conn, scope['batch_id'])
    # Verifies immutable original root, current amendment and reviewed source
    # revision. The expired historical single-call approval grants nothing here.
    root, _, effective = conditional_batch.scope_guard(conn, batch)
    contract = batch['contract']
    _need(digest(scope) == digest(batch_scope_pin(batch, root, effective))
          and str(batch['pool_id']) == str(root['pool_id']) == doc['pool_id']
          and effective['contract']['pool_id'] == doc['pool_id']
          and contract['allowed_modes'] == [B] and contract['max_new_calls'] == 6
          and contract['max_incremental_usd'] == '5' and contract['goal'] == 1
          and contract['concurrency'] == 1 and effective['contract']['limits'] == conditional_execution.limits()
          and scope['execution_source_manifest_sha256'] == source_manifest_hash()
          and len(bundle.configs) == 1 and bundle.configs[0].sha256 == scope['config_sha256']
          and bundle.configs[0].purpose == 'SYNCRAFT_GENERATION'
          and bundle.configs[0].endpoint == STRICT_ENDPOINT,
          'PROVIDER_BOOTSTRAP_CONDITIONAL_BATCH_BINDING_DRIFT')
    calls = conn.execute('''SELECT q.request_id,c.status,c.actual_usd,c.reserved_usd
        FROM research_provider_requests q LEFT JOIN provider_budget_calls c USING(request_id)
        WHERE q.root_id=%s AND q.purpose='SYNCRAFT_GENERATION' ''', (root['id'],)).fetchall()
    from .provider_budget import usd
    accounted = sum((usd(row['actual_usd']) if row['status'] == 'CONFIRMED' else usd(row['reserved_usd'] or 0)
                     for row in calls), usd(0))
    _need(len(calls) <= 6 and accounted <= usd('5'), 'PROVIDER_BOOTSTRAP_BATCH_ROOT_LIMIT_EXCEEDED')
    budget = pool_summary(conn, pool)
    budget['batch_only_runtime'] = {'batch_id': str(batch['id']), 'root_id': str(root['id']),
        'remaining_calls': max(0, 6 - len(calls)), 'remaining_generation_usd': str(usd('5') - accounted),
        'batch_status': batch['status'], 'planner_calls_authorized': 0}
    return budget


def validate_database_binding(db, bundle):
    """SELECT-only checks; original purpose runtimes retain their full guards."""
    doc = bundle.document
    with db.transaction() as conn:
        pool = conn.execute('SELECT * FROM provider_budget_pools WHERE id=%s', (doc['pool_id'],)).fetchone()
        _need(pool and pool['status'] == 'READY' and pool['authority_sha256'] == doc['authority_sha256']
              and pool['provider_id'] == 'DeepSeek Official API' and pool['model_id'] == MODEL_ID
              and pool['currency'] == 'USD' and 0 < pool['limit_usd'] <= 10
              and all(pool['conditions'].get(k) is True and is_sha256(pool['conditions'].get(k + '_sha256'))
                      for k in REQUIRED_CONDITIONS), 'PROVIDER_BOOTSTRAP_POOL_NOT_READY')
        if doc['schema_version'] == 2:
            return _validate_batch_binding(conn, bundle, pool)
        for expected in doc['scopes']:
            scope = conn.execute('SELECT * FROM provider_budget_scopes WHERE approval_id=%s',
                                 (expected['approval_id'],)).fetchone()
            _need(scope and str(scope['pool_id']) == doc['pool_id']
                  and all(str(scope[k]) == expected[k] for k in
                          ('approval_id', 'research_id', 'purpose', 'config_sha256', 'authorization_sha256')),
                  'PROVIDER_BOOTSTRAP_REGISTERED_SCOPE_DRIFT')
            row = conn.execute('SELECT a.*,r.research_id FROM approvals a JOIN runs r ON r.id=a.run_id WHERE a.id=%s',
                               (expected['approval_id'],)).fetchone()
            kind = 'PLANNER_EXECUTION' if expected['purpose'] == 'PLANNER_DECISION' else 'SYNCRAFT_GENERATION'
            _need(row and str(row['research_id']) == expected['research_id'] and row['kind'] == kind
                  and row['status'] == 'APPROVED' and (row.get('decision') or {}).get('decision') == 'APPROVE'
                  and digest(row['scope']) == expected['approval_scope_sha256']
                  and digest(row['decision']) == expected['approval_decision_sha256'],
                  'PROVIDER_BOOTSTRAP_APPROVAL_REVOKED_OR_DRIFTED')
            # SynCraft expiry is in approval scope; planner expiry is guarded
            # by its checkpoint and the request-bound check immediately before POST.
            if kind == 'SYNCRAFT_GENERATION':
                expires = datetime.fromisoformat(row['scope']['expires_at'].replace('Z', '+00:00'))
                _need(expires.tzinfo is not None and expires > datetime.now(timezone.utc)
                      and row['scope']['max_calls'] == 1, 'PROVIDER_BOOTSTRAP_GENERATION_SCOPE_EXPIRED_OR_WIDENED')
        return pool_summary(conn, pool)


def provider_factory(db, bundle):
    """Build an offline factory; every use rechecks activation, code and approval."""
    def current():
        try:
            value = load_provider_bundle(bundle.activation_sha256)
            validate_database_binding(db, value)
            return value
        except Exception as exc:
            raise ProviderDisabled(_reason(exc)) from None

    def factory(config_hash, purpose):
        value = current()
        matches = [config for config in value.configs if config.sha256 == config_hash and config.purpose == purpose]
        _need(len(matches) == 1, 'PROVIDER_BOOTSTRAP_UNREGISTERED_CONFIG_OR_PURPOSE')
        config = matches[0]
        preflight_provider = OfficialDeepSeekProvider(config)
        ledger = SharedBudgetLedger(db, value.document['pool_id'])

        class BoundProvider:
            mode = 'REGISTERED_PRODUCTION'
            shared_budget_enforced = True

            def __init__(self):
                self.config = config

            def _validate(self, authorization, request=None):
                value = current()
                if value.document['schema_version'] == 2:
                    _need(authorization.approval_id.startswith('batch:')
                          and purpose == authorization.purpose == 'SYNCRAFT_GENERATION',
                          'PROVIDER_BOOTSTRAP_BATCH_ONLY_LEGACY_CALL_FORBIDDEN')
                if authorization.approval_id.startswith('batch:'):
                    from .syncraft_batch import validate_derived_authorization, verify_contract, transport_fence
                    with db.transaction() as conn:
                        batch, attempt = validate_derived_authorization(conn, authorization,
                            **({'request': request} if value.document['schema_version'] == 2 else {}))
                        verify_contract(conn, batch)
                        transport_fence(conn,batch,attempt)
                        _need(str(batch['pool_id']) == value.document['pool_id']
                              and attempt['binding']['provider_config_sha256'] == config_hash
                              and purpose == 'SYNCRAFT_GENERATION', 'PROVIDER_BOOTSTRAP_BATCH_SCOPE_MISMATCH')
                        if value.document['schema_version'] == 2:
                            scope = value.document['batch_scope']
                            _need(str(batch['id']) == scope['batch_id']
                                  and batch['contract_sha256'] == scope['batch_contract_sha256']
                                  and batch['contract'].get('research_root_id') == scope['root_id']
                                  and str(batch['research_id']) == authorization.research_id == scope['research_id']
                                  and attempt['mode'] == 'RULE_ENUMERATED_MODEL_SELECTED',
                                  'PROVIDER_BOOTSTRAP_EXACT_CONDITIONAL_BATCH_REQUIRED')
                    return
                _need(any(scope['approval_id'] == authorization.approval_id
                          and scope['research_id'] == authorization.research_id
                          and scope['purpose'] == purpose and scope['config_sha256'] == config_hash
                          and scope['authorization_sha256'] == digest(authorization.to_dict())
                          for scope in value.document['scopes']), 'PROVIDER_BOOTSTRAP_AUTHORIZATION_NOT_REGISTERED')

            def preflight(self, request, authorization, budget):
                self._validate(authorization, request)
                return preflight_provider.preflight(request, authorization, budget)

            def complete(self, request, authorization, budget):
                # Each call owns its callback and snapshots; concurrent calls must
                # never replace another request's last authorization check.
                request, authorization, budget = deepcopy((sanitized_request(request), authorization, budget))
                self._validate(authorization, request)
                def before_send():
                    self._validate(authorization, request)
                    check_authorization(config, request, authorization, budget)
                delegate = SharedBudgetProvider(OfficialDeepSeekProvider(config, before_send=before_send), ledger)
                return delegate.complete(request, authorization, budget)

        return BoundProvider()
    return factory


def _reason(exc):
    if isinstance(exc, ProviderDisabled) and re.fullmatch('[A-Z0-9_]{1,160}', str(exc)):
        return str(exc)
    if isinstance(exc, psycopg.Error):
        return 'PROVIDER_BOOTSTRAP_DATABASE_UNAVAILABLE'
    if isinstance(exc, OSError):
        return 'PROVIDER_BOOTSTRAP_FILE_UNAVAILABLE'
    return 'PROVIDER_BOOTSTRAP_INVALID_BUNDLE'


def _status(status, reason, *, bundle=None, installed=False, budget=None):
    ready = status == 'REGISTERED_PRODUCTION' and bool(budget) and budget['status'] == 'READY'
    remaining = {purpose: max(0, budget.get('max_calls', LIMITS)[purpose] - budget['calls_used'][purpose])
                 for purpose in LIMITS} if budget else {purpose: 0 for purpose in LIMITS}
    if bundle and bundle.document['schema_version'] == 2:
        scope = (budget or {}).get('batch_only_runtime', {})
        available = bool(scope) and scope.get('batch_status') in {'PREPARED', 'QUEUED', 'RUNNING'}
        from .provider_budget import usd
        available = available and usd(scope['remaining_generation_usd']) > 0 and usd(budget['available_usd']) > 0
        remaining = {'SYNCRAFT_GENERATION': scope.get('remaining_calls', 0) if available else 0, 'PLANNER_DECISION': 0}
    return {'status': status, 'reason': reason, 'configured': bundle is not None,
            'factory_installed': installed, 'ready': ready and any(remaining.values()),
            'paid_execution_enabled': ready and any(remaining.values()),
            'purpose_ready': {purpose: ready and remaining[purpose] > 0 for purpose in LIMITS},
            'remaining_calls': remaining, 'live_connection_performed': False,
            'credential_read_performed': False, 'account_preflight': 'REQUIRED_BEFORE_EACH_CALL',
            'cost_basis': COST_BASIS, 'automatic_retry': False,
            'activation_sha256': bundle.activation_sha256 if bundle else None,
            'bundle_sha256': bundle.bundle_sha256 if bundle else None,
            'pool_id': bundle.document['pool_id'] if bundle else None,
            'config_hashes': {c.purpose: c.sha256 for c in bundle.configs} if bundle else {}}


def bootstrap_provider_runtime(db):
    global _installed
    with _lock:
        if _installed is not None:
            return provider_bootstrap_status(db)
        if not (PLATFORM_ROOT / ACTIVATION_NAME).exists():
            return _status('DISABLED', 'PROVIDER_RUNTIME_ACTIVATION_ABSENT')
        bundle = None
        try:
            bundle = load_provider_bundle()
            budget = validate_database_binding(db, bundle)
            _need(not planner_runtime.get_planner_runtime().enabled
                  and syncraft_runtime.get_syncraft_runtime().factory is None,
                  'PROVIDER_BOOTSTRAP_RUNTIME_ALREADY_INSTALLED_RESTART_REQUIRED')
            factory = provider_factory(db, bundle)
            planner = planner_runtime.get_planner_runtime() if bundle.document['schema_version'] == 2 else (
                planner_runtime.install_planner_runtime(factory,
                    [c.sha256 for c in bundle.configs if c.purpose == 'PLANNER_DECISION']))
            syncraft = syncraft_runtime.install_syncraft_runtime(factory,
                [c.sha256 for c in bundle.configs if c.purpose == 'SYNCRAFT_GENERATION'])
            _installed = (bundle, planner, syncraft)
            return _status('REGISTERED_PRODUCTION', 'EXACT_CONFIGURED_RUNTIME_CALL_REQUIRES_PREFLIGHT',
                           bundle=bundle, installed=True, budget=budget)
        except Exception as exc:
            return _status('BLOCKED', _reason(exc), bundle=bundle)


def provider_bootstrap_status(db):
    if _installed is None:
        return _status('BLOCKED', 'PROVIDER_RUNTIME_ACTIVATION_REQUIRES_VALIDATED_STARTUP') if (
            PLATFORM_ROOT / ACTIVATION_NAME).exists() else _status('DISABLED', 'PROVIDER_RUNTIME_ACTIVATION_ABSENT')
    prior, planner, syncraft = _installed
    try:
        _need(planner_runtime.get_planner_runtime() is planner and syncraft_runtime.get_syncraft_runtime() is syncraft,
              'PROVIDER_BOOTSTRAP_RUNTIME_REPLACED')
        bundle = load_provider_bundle(prior.activation_sha256)
        budget = validate_database_binding(db, bundle)
        return _status('REGISTERED_PRODUCTION', 'EXACT_CONFIGURED_RUNTIME_CALL_REQUIRES_PREFLIGHT',
                       bundle=bundle, installed=True, budget=budget)
    except Exception as exc:
        return _status('BLOCKED', _reason(exc), bundle=prior, installed=True)
