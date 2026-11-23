"""Pure content work inside the existing validation scope, never authority cache.

Callers still reread registered artifact bytes and database rows. No path, file
content, database query, permission, observation, budget or fence is cached here.
Scientific producer implementations and their hashes are unchanged.
"""
from copy import deepcopy
from functools import wraps
from pathlib import Path
import hashlib
import json

from . import independent_msa_validation as scopes
from ..scientific import contracts
_SCALARS = (str, int, float, bool, type(None))


def _cache():
    current = scopes._scope.get()
    return current[1] if current is not None and current[0] == scopes._owner() else None


def _plain(value):
    # Exact types preserve Enum, dataclass and subclass handling in the original.
    kind = type(value)
    if kind in _SCALARS:
        return value
    if kind is dict:
        return {str(key): _plain(item) for key, item in value.items()}
    if kind in (list, tuple):
        return [_plain(item) for item in value]
    return contracts.plain(value)


def digest(value):
    """Exactly the original canonical bytes; just skip scalar reflection work."""
    if _cache() is None:
        return contracts.digest(value)
    raw = json.dumps(_plain(value), sort_keys=True, separators=(',', ':'),
                     ensure_ascii=False, allow_nan=False).encode('utf-8')
    return hashlib.sha256(raw).hexdigest()


def _static_key(function, contract, contents, current_manifest):
    from . import conditional_execution, independent_source_revision
    implementations = (function.__code__.co_filename, __file__,
        conditional_execution.__file__, independent_source_revision.__file__, contracts.__file__, scopes.__file__)
    return ('static_revision_documents', function.__module__, function.__qualname__,
        tuple((str(path), hashlib.sha256(Path(path).read_bytes()).hexdigest()) for path in implementations),
        digest(contract), digest(current_manifest),
        tuple(sorted((name, hashlib.sha256(raw).hexdigest()) for name, raw in contents.items())))


def scoped_static_evidence(function):
    """Only for pure revision-document validators with no DB/time authority.

    The caller has already loaded every current registered artifact. Every call
    hashes each supplied byte string again and keys all contract/manifest fields.
    This does not memoize the outer approval, task graph, or execution decision.
    """
    @wraps(function)
    def wrapped(contract, contents, *, current_manifest=None):
        cache = _cache()
        if cache is None:
            return function(contract, contents, current_manifest=current_manifest)
        key = _static_key(function, contract, contents, current_manifest)
        if key in cache:
            return deepcopy(cache[key])
        result = function(contract, contents, current_manifest=current_manifest)
        if key != _static_key(function, contract, contents, current_manifest):
            raise ValueError('STATIC_VALIDATION_INPUT_CHANGED_DURING_REPLAY')
        # A failed validator never populates the cache. Mutable return values are isolated.
        cache[key] = deepcopy(result)
        return deepcopy(result)
    return wrapped
