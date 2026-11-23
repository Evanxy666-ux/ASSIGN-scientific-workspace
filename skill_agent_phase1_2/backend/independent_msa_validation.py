"""Reuse only pure independent MSA replay inside one server validation call.

Every reference reads and hashes the real inputs and implementation files. No
database result, permission, freshness observation, or launch decision is cached.
The scientific producer and its frozen output remain unchanged.
"""
import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from functools import wraps
from pathlib import Path
from threading import get_ident

from ..scientific import contracts, msa_binding, msa_reference

_scope = ContextVar('independent_msa_validation', default=None)


def _owner():
    try:
        task = asyncio.current_task()
    except RuntimeError:
        task = None
    return get_ident(), task


@contextmanager
def validation_scope():
    owner = _owner()
    current = _scope.get()
    if current is not None and current[0] == owner:
        yield
        return
    token = _scope.set((owner, {}))
    try:
        yield
    finally:
        _scope.reset(token)


def scoped_validation(function):
    @wraps(function)
    def wrapped(*args, **kwargs):
        with validation_scope():
            return function(*args, **kwargs)
    return wrapped


def _files(raw_path, reference_path, expected_raw, expected_reference):
    paths = (raw_path, reference_path, msa_reference.PARSER_SOURCE,
             msa_reference.CONSTANT_SOURCE, msa_reference.__file__,
             msa_binding.__file__, contracts.__file__)
    pins = tuple((str(Path(p).resolve()), contracts.file_hash(p)) for p in paths)
    msa_reference._need(pins[2][1] == msa_reference.PARSER_SHA256
        and pins[3][1] == msa_reference.CONSTANT_SHA256, 'Registered parser evidence source drift')
    msa_reference._need(pins[0][1] == expected_raw and pins[1][1] == expected_reference,
                        'MSA raw/reference artifact hash drift')
    return pins


def produce_verified_msa(raw_path, reference_path, *, query_sequence,
                         expected_raw_sha256, expected_reference_sha256,
                         construct, mapping, policy, parser_cap=8192):
    msa_reference._need(parser_cap == 8192, 'Only the frozen 8192 parser cap is supported')
    files = _files(raw_path, reference_path, expected_raw_sha256, expected_reference_sha256)
    key = contracts.digest({'files': files, 'query_sequence': query_sequence,
        'parser_cap': parser_cap, 'construct': construct, 'mapping': mapping, 'policy': policy})
    current = _scope.get()
    cache = current[1] if current is not None and current[0] == _owner() else None
    if cache is not None and key in cache:
        return deepcopy(cache[key])
    result = msa_reference.produce_msa_binding(raw_path, reference_path,
        query_sequence=query_sequence, expected_raw_sha256=expected_raw_sha256,
        expected_reference_sha256=expected_reference_sha256, parser_cap=parser_cap)
    msa_reference._need(files == _files(raw_path, reference_path, expected_raw_sha256,
                                       expected_reference_sha256), 'MSA replay inputs changed during validation')
    if cache is not None:
        cache[key] = deepcopy(result)
    return result
