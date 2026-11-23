"""Trusted process-local provider injection; no environment or credential lookup.

A reviewed local launcher must call install_syncraft_runtime separately in both
API and worker processes before serve/create_app. The factory resolves a fixed
config hash and purpose to a provider; only its transport may resolve credentials.
HTTP bodies, model arguments and database records cannot install this factory.
"""
from dataclasses import dataclass
from typing import Callable

from ..providers.base import ProviderDisabled
from ..scientific.contracts import is_sha256

PURPOSE = 'SYNCRAFT_GENERATION'


def capability(config_hash):
    if not is_sha256(config_hash):
        raise ProviderDisabled('EXACT_SYNCRAFT_CONFIG_HASH_REQUIRED')
    return PURPOSE + ':' + config_hash


@dataclass(frozen=True)
class SynCraftRuntime:
    factory: Callable | None = None
    config_hashes: tuple = ()

    def provider(self, config_hash, purpose=PURPOSE):
        if purpose != PURPOSE or self.factory is None or config_hash not in self.config_hashes:
            raise ProviderDisabled('TRUSTED_SYNCRAFT_PROVIDER_FACTORY_NOT_CONFIGURED_FOR_HASH')
        provider = self.factory(config_hash, purpose)
        if (provider.config.sha256 != config_hash or provider.config.purpose != PURPOSE
                or provider.mode != 'REGISTERED_PRODUCTION'):
            raise ProviderDisabled('TRUSTED_SYNCRAFT_FACTORY_CONFIG_BINDING_INVALID')
        return provider

    @property
    def capabilities(self):
        return [capability(value) for value in self.config_hashes] if self.factory else []


_runtime = SynCraftRuntime()


def install_syncraft_runtime(factory, config_hashes):
    """Local bootstrap only. Does not grant approval, reserve budget or call a model."""
    global _runtime
    hashes = tuple(sorted(set(config_hashes)))
    if not callable(factory) or not hashes or any(not is_sha256(value) for value in hashes):
        raise ProviderDisabled('EXPLICIT_TRUSTED_FACTORY_AND_CONFIG_HASHES_REQUIRED')
    if _runtime.factory is not None:
        raise ProviderDisabled('SYNCRAFT_RUNTIME_ALREADY_INSTALLED_RESTART_REQUIRED')
    _runtime = SynCraftRuntime(factory, hashes)
    return _runtime


def get_syncraft_runtime():
    return _runtime
