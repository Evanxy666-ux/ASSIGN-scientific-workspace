"""Trusted planner injection for the existing independent polling process.

Registration is local Python bootstrap only. No HTTP, environment or credential
discovery can install a provider. Every decision rechecks a persisted approval;
the AgentService still owns its checkpoint, intent and budget transaction.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable
from uuid import UUID

import psycopg
from .db import bounded_connection

from .db import Database
from ..agent.checkpoints import CheckpointError, PostgresCheckpointStore
from ..providers.base import ProviderDisabled
from ..scientific.contracts import digest, is_sha256


REVIEW_REASONS = frozenset({
    'TRUSTED_PLANNER_PROVIDER_NOT_CONFIGURED', 'PLANNER_CHECKPOINT_CONFIG_NOT_REGISTERED',
    'EXACT_PERSISTED_PLANNER_APPROVAL_REQUIRED', 'PLANNER_APPROVAL_DECISION_BINDING_INVALID',
    'PLANNER_APPROVAL_EXPIRED', 'TRUSTED_PLANNER_PROVIDER_BINDING_INVALID',
    'PLANNER_PROVIDER_APPROVAL_MISMATCH',
    'PROVIDER_MODEL_DESTINATION_RETENTION_CREDENTIAL_REFERENCE_REQUIRED',
    'EXACT_HTTPS_DESTINATION_REQUIRED', 'EXACT_MODEL_ID_REQUIRED', 'PURPOSE_NOT_ALLOWED',
    'BOUNDED_TOKEN_AND_DATA_CONFIGURATION_REQUIRED', 'EXPLICIT_COST_AND_TIMEOUT_CONFIGURATION_REQUIRED',
    'SCIENTIFIC_PREFLIGHT_SCOPE_CHANGED',
})


def pause_for_review(settings, research_id, error, *, expected_revision, expected_state):
    """Pause only the polled revision; never persist arbitrary provider error text."""
    reason = str(error)
    if reason not in REVIEW_REASONS:
        reason = 'PLANNER_PROVIDER_UNAVAILABLE_REVIEW_REQUIRED'
    store = PostgresCheckpointStore(lambda: bounded_connection(settings.dsn))

    def pause(snapshot):
        if (snapshot['status'] != expected_state or expected_state not in {'READY', 'MODEL_COMPLETED'}
                or any(call.get('status') in {'INTENT', 'UNKNOWN'} for call in snapshot.get('calls', []))):
            raise CheckpointError('PLANNER_CHECKPOINT_NO_LONGER_PAUSABLE')
        snapshot.update(status='PAUSED_REVIEW', pause_reason=reason)
        return snapshot

    try:
        snapshot = store.mutate(research_id, expected_revision, 'PLANNER_AUTHORIZATION_REVIEW_REQUIRED', pause)
        persisted = True
    except CheckpointError as conflict:
        if str(conflict) not in {'STALE_CHECKPOINT_REVISION', 'PLANNER_CHECKPOINT_NO_LONGER_PAUSABLE'}:
            raise
        # Another worker may have reserved/completed a call since the poll. Its
        # state owns the next action; an earlier rejection cannot overwrite it.
        snapshot, persisted = store.load(research_id), False
    return {'status': snapshot['status'], 'pause_persisted': persisted}


def approval_scope(snapshot):
    return {
        'purpose': 'PLANNER_DECISION',
        'research_id': snapshot['research_id'],
        'provider_config_sha256': snapshot['provider_config_sha256'],
        'provider_authorization_sha256': digest(snapshot['provider_authorization']),
        'tool_authorization_sha256': digest(snapshot['tool_authorization']),
        'checkpoint_creation_sha256': snapshot['creation_sha256'],
    }


def validate_approval(row, snapshot, *, now=None):
    authorization = snapshot['provider_authorization']
    expected = approval_scope(snapshot)
    if (not row or str(row['research_id']) != snapshot['research_id']
            or str(row['id']) != authorization['approval_id']
            or row['kind'] != 'PLANNER_EXECUTION' or row['status'] != 'APPROVED'
            or row['scope'] != expected or authorization.get('approved') is not True
            or authorization.get('purpose') != 'PLANNER_DECISION'
            or authorization.get('research_id') != snapshot['research_id']):
        raise ProviderDisabled('EXACT_PERSISTED_PLANNER_APPROVAL_REQUIRED')
    decision = row.get('decision') or {}
    if (decision.get('decision') != 'APPROVE'
            or decision.get('explicit_authorization') is not True
            or decision.get('scope_sha256') != digest(expected)):
        raise ProviderDisabled('PLANNER_APPROVAL_DECISION_BINDING_INVALID')
    try:
        expires = datetime.fromisoformat(authorization['expires_at'].replace('Z', '+00:00'))
        valid = expires.tzinfo is not None and expires > (now or datetime.now(timezone.utc))
    except (KeyError, TypeError, ValueError):
        valid = False
    if not valid:
        raise ProviderDisabled('PLANNER_APPROVAL_EXPIRED')


@dataclass(frozen=True)
class PlannerRuntime:
    factory: Callable | None = None
    config_hashes: tuple = ()

    @property
    def enabled(self):
        return self.factory is not None and bool(self.config_hashes)

    def provider(self, settings, research_id):
        if not self.enabled:
            raise ProviderDisabled('TRUSTED_PLANNER_PROVIDER_NOT_CONFIGURED')
        research_id = str(UUID(str(research_id)))
        store = PostgresCheckpointStore(lambda: bounded_connection(settings.dsn))
        snapshot = store.load(research_id)
        config_hash = snapshot['provider_config_sha256']
        if config_hash not in self.config_hashes:
            raise ProviderDisabled('PLANNER_CHECKPOINT_CONFIG_NOT_REGISTERED')
        try:
            approval_id = UUID(snapshot['provider_authorization']['approval_id'])
        except (KeyError, TypeError, ValueError):
            raise ProviderDisabled('EXACT_PERSISTED_PLANNER_APPROVAL_REQUIRED') from None
        with Database(settings).transaction() as conn:
            row = conn.execute('SELECT a.*,r.research_id FROM approvals a JOIN runs r ON r.id=a.run_id WHERE a.id=%s', (approval_id,)).fetchone()
            validate_approval(row, snapshot)
            from .agent_preflight import TOOLS
            tool_scope=snapshot['tool_authorization']
            if TOOLS.intersection(tool_scope.get('allowed_tools', ())):
                from .scientific_preflight import latest
                preparation=latest(conn,research_id)
                if (not preparation or not preparation['parameters']['molecule_ids'] or
                        preparation['parameters']['revision'] not in tool_scope.get('allowed_ids', ())):
                    raise ProviderDisabled('SCIENTIFIC_PREFLIGHT_SCOPE_CHANGED')
        provider = self.factory(config_hash, 'PLANNER_DECISION')
        if (provider.mode != 'REGISTERED_PRODUCTION'
                or provider.config.sha256 != config_hash
                or provider.config.purpose != 'PLANNER_DECISION'
                or provider.config.transport_qualified is not True):
            raise ProviderDisabled('TRUSTED_PLANNER_PROVIDER_BINDING_INVALID')
        provider.config.validate()
        for key in ('provider_id', 'model_id', 'endpoint', 'purpose'):
            if getattr(provider.config, key) != snapshot['provider_authorization'][key]:
                raise ProviderDisabled('PLANNER_PROVIDER_APPROVAL_MISMATCH')
        return provider


_runtime = PlannerRuntime()


def install_planner_runtime(factory, config_hashes):
    global _runtime
    hashes = tuple(sorted(set(config_hashes)))
    if not callable(factory) or not hashes or any(not is_sha256(value) for value in hashes):
        raise ProviderDisabled('EXPLICIT_PLANNER_FACTORY_AND_CONFIG_HASHES_REQUIRED')
    if _runtime.enabled:
        raise ProviderDisabled('PLANNER_RUNTIME_ALREADY_INSTALLED_RESTART_REQUIRED')
    _runtime = PlannerRuntime(factory, hashes)
    return _runtime


def get_planner_runtime():
    return _runtime
