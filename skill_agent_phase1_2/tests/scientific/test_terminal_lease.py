"""Synthetic files and observations only; no SSH, production DB or GPU."""
from contextlib import contextmanager
from copy import deepcopy
import json
from pathlib import Path
import pytest
from skill_agent_phase1_2.scientific import terminal_lease as core


@contextmanager
def lock(path):
    assert path.name == '.assign-control.lock' and path.is_file()
    yield


def empty(receipt):
    return {'host_boot_id': receipt['host_boot_id'], 'old_pid_absent': True,
        'old_group_absent': True, 'gpu_compute_processes': 0, 'other_potential_writers': []}


@pytest.fixture
def case(tmp_path_factory):
    root = tmp_path_factory.mktemp('l')
    (root / '.assign-control.lock').write_bytes(b'')
    binding = {'job_id': 'd2-' + 'a'*64 + '-iv-' + 'b'*32, 'attempt_id': 'attempt_0001', 'scientific_key': 'a'*64}
    receipt = {**binding, 'state': 'COMPLETED', 'submission_key': core.digest(binding),
        'pid': 12, 'process_group': 12, 'host_boot_id': 'TEST', 'gpu_uuid': 'TEST_GPU'}
    job = root / binding['job_id'] / binding['attempt_id']; job.mkdir(parents=True)
    def put(name, data):
        path = job / name; path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(data)
        return {'name': name, 'size_bytes': len(data), 'sha256': core.sha(data)}
    inputs = [put('input/molecule.sdf', b'SYNTHETIC_SDF')]
    outputs = [put('outputs/affinity.json', b'{"synthetic":true}')]
    spec = {'independent_execution': {'root_id': 'SYNTHETIC'}}
    pins = {'binding': binding, 'spec_sha256': core.digest(spec), 'independent_execution': spec['independent_execution'],
        'collection_manifest': {'files': outputs, 'sha256': core.digest(outputs)},
        'input_files': inputs, 'remote_collection_files': outputs}
    put('receipt.json', json.dumps(receipt).encode())
    put('request.json', json.dumps({'identity': binding, 'submission_key': receipt['submission_key'], 'spec': spec, 'spec_sha256': core.digest(spec)}).encode())
    put('artifact_manifest.json', json.dumps({'submission_key': receipt['submission_key'], 'files': outputs}).encode())
    (root / '.assign-gpu-lease.json').write_text(json.dumps({'gpu_uuid': 'TEST_GPU', 'submission_key': receipt['submission_key']}))
    return root, job, receipt, pins


def call(case, **kw):
    root, _, expected, pins = case
    return core.terminal_operation(str(root), expected, pins, observe=kw.pop('observe', empty),
        lock_factory=kw.pop('lock_factory', lock), **kw)


def test_observe_archive_then_lost_receipt_reconcile_is_readonly(case):
    root, job, receipt, _ = case; before = core.tree_hashes(job)
    prior = call(case)
    assert prior['status'] == 'TERMINAL_LEASE_SAFE_TO_ARCHIVE'
    archived = call(case, archive_enabled=True, prior=prior)
    assert archived['status'] == 'CONFIRMED_TERMINAL_LEASE_ARCHIVED'
    archive = Path(archived['archive']); raw = archive.read_bytes()
    assert not (root / '.assign-gpu-lease.json').exists()
    checked = call(case, reconcile_only=True, prior=prior)
    assert checked['status'] == 'CONFIRMED_TERMINAL_LEASE_ARCHIVED'
    assert checked['reconciled_read_only'] is True
    assert archive.read_bytes() == raw and core.tree_hashes(job) == before
    assert core.probe_lease(root, lock_factory=lock)['status'] == 'ABSENT'


@pytest.mark.parametrize('fault', ['FAILED', 'UNKNOWN', 'RUNNING', 'foreign_owner', 'pid', 'gpu', 'boot', 'writer', 'input', 'receipt', 'symlink'])
def test_uncertain_or_foreign_evidence_never_changes_lease(case, monkeypatch, fault):
    root, job, receipt, _ = case
    observe = empty
    if fault in {'FAILED', 'UNKNOWN', 'RUNNING'}: receipt['state'] = fault
    if fault == 'foreign_owner': (root / '.assign-gpu-lease.json').write_text('{"gpu_uuid":"other","submission_key":"other"}')
    fields = {'pid': ('old_pid_absent', False), 'gpu': ('gpu_compute_processes', 1), 'boot': ('host_boot_id', 'OTHER'), 'writer': ('other_potential_writers', [99])}
    if fault in fields:
        field, value = fields[fault]; observe = lambda expected: {**empty(expected), field: value}
    if fault == 'input': (job / 'input/molecule.sdf').write_bytes(b'CHANGED')
    if fault == 'receipt': (job / 'receipt.json').write_text('{}')
    if fault == 'symlink':
        original = Path.is_symlink
        monkeypatch.setattr(Path, 'is_symlink', lambda p: p.name == '.assign-gpu-lease.json' or original(p))
    raw = (root / '.assign-gpu-lease.json').read_bytes()
    with pytest.raises((RuntimeError, KeyError)): call(case, observe=observe)
    assert (root / '.assign-gpu-lease.json').read_bytes() == raw and not (root / 'lease_audit').exists()


def test_unknown_archive_keeps_active_lease_and_does_not_repeat_unlink(case):
    root, _, _, _ = case; prior = call(case)
    with pytest.raises(RuntimeError, match='OUTCOME_UNKNOWN'):
        call(case, reconcile_only=True, prior=prior)
    assert (root / '.assign-gpu-lease.json').exists()


def test_interruption_after_link_keeps_both_names_and_reconciliation_holds(case):
    root, _, _, _ = case; prior = call(case)
    def interrupted(source, target):
        core.os.link(source, target)
        raise OSError('SYNTHETIC_LOST_RESPONSE')
    with pytest.raises(OSError): call(case, archive_enabled=True, prior=prior, linker=interrupted)
    assert (root / '.assign-gpu-lease.json').exists()
    assert len(list((root / 'lease_audit').iterdir())) == 1
    with pytest.raises(RuntimeError, match='OUTCOME_UNKNOWN'):
        call(case, reconcile_only=True, prior=prior)


@pytest.mark.parametrize('fault', ['archive', 'job', 'prior'])
def test_archived_reconciliation_requires_original_bytes(case, fault):
    prior = call(case); result = call(case, archive_enabled=True, prior=prior)
    if fault == 'archive': Path(result['archive']).write_bytes(b'CHANGED')
    if fault == 'job': (case[1] / 'input/molecule.sdf').write_bytes(b'CHANGED')
    if fault == 'prior': prior['lease_sha256'] = 'f'*64
    with pytest.raises((RuntimeError, ValueError)): call(case, reconcile_only=True, prior=prior)


def test_lock_deadline_is_bounded(tmp_path, monkeypatch):
    import sys
    from types import SimpleNamespace
    lock_path = tmp_path / '.assign-control.lock'; lock_path.write_bytes(b'')
    def busy(*args): raise BlockingIOError()
    monkeypatch.setitem(sys.modules, 'fcntl', SimpleNamespace(flock=busy, LOCK_EX=2, LOCK_NB=4))
    with pytest.raises(RuntimeError, match='LOCK_BUSY'):
        with core.control_lock(lock_path, timeout=0): pass


def test_receipt_only_normalizes_equivalent_timestamp_serialization(case):
    root, job, receipt, _ = case
    receipt.update(started_at='2026-11-13T15:12:08.002636+00:00', ended_at='2026-11-13T15:15:06.416085+00:00')
    raw={**receipt, 'started_at':'2026-11-13T23:12:08.002636+08:00', 'ended_at':'2026-11-13T23:15:06.416085+08:00'}
    (job / 'receipt.json').write_text(json.dumps(raw))
    assert call(case)['status'] == 'TERMINAL_LEASE_SAFE_TO_ARCHIVE'
    for changed in [{**raw, 'state':'FAILED'}, {**raw, 'extra':True}, {**raw, 'ended_at':'2026-11-13T23:15:07.416085+08:00'}]:
        (job / 'receipt.json').write_text(json.dumps(changed))
        with pytest.raises(RuntimeError, match='RECEIPT_DRIFT'): call(case)
