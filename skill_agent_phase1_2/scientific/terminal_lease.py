"""Fixed terminal control-file archive; no submit, cancellation or process signal."""
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
import hashlib
import json
import os
import re
import subprocess
import time


def need(ok, code):
    if not ok:
        raise RuntimeError(code)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def digest(value):
    return sha(json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode('utf8'))


def receipt_value(value):
    """The ledger serializes timezone-aware timestamps; no other fields differ."""
    result = dict(value)
    for name in ('started_at', 'ended_at'):
        if result.get(name) is not None:
            parsed = datetime.fromisoformat(result[name])
            need(parsed.tzinfo is not None, 'LEASE_RECEIPT_TIMEZONE_REQUIRED')
            result[name] = parsed.astimezone(timezone.utc).isoformat()
    return result


def safe_file(root, name):
    parts = PurePosixPath(name)
    need(isinstance(name,str) and name and '\\' not in name and ':' not in name
         and not parts.is_absolute() and '..' not in parts.parts, 'LEASE_PATH_ESCAPE')
    path = root.joinpath(*parts.parts)
    need(path.resolve().is_relative_to(root.resolve())
         and not any(p.is_symlink() for p in (path,*path.parents)), 'LEASE_PATH_SYMLINK_OR_ESCAPE')
    need(path.is_file(), 'LEASE_REQUIRED_FILE_MISSING')
    return path


@contextmanager
def control_lock(path, timeout=8):
    import fcntl
    need(path.is_file() and not path.is_symlink(), 'LEASE_CONTROL_LOCK_REQUIRED')
    with path.open('r+b') as handle:
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                need(time.monotonic() < deadline, 'LEASE_CONTROL_LOCK_BUSY')
                time.sleep(min(0.05, max(0, deadline - time.monotonic())))
        opened, current = os.fstat(handle.fileno()), path.stat()
        need(not path.is_symlink() and (opened.st_dev,opened.st_ino)==(current.st_dev,current.st_ino), 'LEASE_CONTROL_LOCK_REPLACED')
        yield


def host_observation(expected):
    boot = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    need(boot==expected['host_boot_id'], 'LEASE_BOOT_CHANGED')
    need(not Path('/proc',str(expected['pid'])).exists(), 'LEASE_OLD_PID_PRESENT')
    group,writers=[],[]
    for p in Path('/proc').iterdir():
        if not p.name.isdigit():
            continue
        try:
            fields=(p/'stat').read_text().rsplit(')',1)[1].split()
            if int(fields[2])==expected['process_group']:
                group.append(int(p.name))
            comm=(p/'comm').read_text().strip().lower()
            if int(p.name)!=os.getpid() and (any(x in comm for x in ('python','boltz','openclaw')) or comm in ('node','nodejs')):
                writers.append(int(p.name))
        except FileNotFoundError:
            continue
    need(not group and not writers, 'LEASE_PROCESS_GROUP_OR_WRITER_PRESENT')
    gpu=subprocess.run(['nvidia-smi','--query-compute-apps=gpu_uuid,pid,process_name,used_memory','--format=csv,noheader'],
        capture_output=True,text=True,timeout=20)
    need(gpu.returncode==0 and not gpu.stdout.strip(), 'LEASE_GPU_NOT_EMPTY_OR_QUERY_FAILED')
    return {'host_boot_id':boot,'old_pid_absent':True,'old_group_absent':True,
        'gpu_compute_processes':0,'other_potential_writers':[]}


def tree_hashes(job):
    result={}
    for path in sorted(job.rglob('*')):
        need(not path.is_symlink(), 'LEASE_JOB_SYMLINK')
        if path.is_file():
            result[path.relative_to(job).as_posix()]=sha(path.read_bytes())
    return result


def verify_pinned_files(job, items):
    need(items and len({x['name'] for x in items})==len(items), 'LEASE_FILE_PINS_REQUIRED')
    for item in items:
        raw=safe_file(job,item['name']).read_bytes()
        need(len(raw)==item['size_bytes'] and sha(raw)==item['sha256'], 'LEASE_PINNED_JOB_FILE_CHANGED')


def terminal_operation(root_value, expected, pins, *, archive_enabled=False, prior=None,
                       observe=None, lock_factory=None, linker=None, reconcile_only=False):
    """Dependencies are injectable for offline tests; production uses fixed defaults."""
    need(not (archive_enabled and reconcile_only), 'LEASE_ACTION_CONFLICT')
    need(expected.get('state')=='COMPLETED' and expected.get('attempt_id')=='attempt_0001', 'LEASE_COMPLETED_FIRST_ATTEMPT_REQUIRED')
    need(re.fullmatch(r'd2-[a-f0-9]{64}-iv-[a-f0-9]{32}',expected.get('job_id','')) is not None
         and re.fullmatch(r'[a-f0-9]{64}',expected.get('submission_key','')) is not None, 'LEASE_EXACT_JOB_ID_REQUIRED')
    need(type(expected.get('pid')) is int and expected['pid']>0
         and type(expected.get('process_group')) is int and expected['process_group']>0, 'LEASE_PROCESS_IDENTITY_REQUIRED')
    need(pins['binding']['job_id']==expected['job_id'] and pins['binding']['attempt_id']=='attempt_0001'
         and digest(pins['binding'])==expected['submission_key'], 'LEASE_BINDING_OWNER_DRIFT')
    root=Path(root_value);job=root/expected['job_id']/expected['attempt_id'];lease=root/'.assign-gpu-lease.json'
    need(root.is_dir() and job.is_dir() and job.resolve().is_relative_to(root.resolve())
         and not any(p.is_symlink() for p in (root,job,*job.parents)), 'LEASE_JOB_ROOT_INVALID')
    binding_sha=digest(pins)
    if archive_enabled or reconcile_only:
        need(prior is not None and prior.get('status')=='TERMINAL_LEASE_SAFE_TO_ARCHIVE'
             and prior.get('binding_sha256')==binding_sha and prior.get('job_id')==expected['job_id']
             and prior.get('root')==str(root), 'LEASE_EXACT_PRIOR_READONLY_REQUIRED')
    with (lock_factory or control_lock)(root/'.assign-control.lock'):
        # The terminal raw receipt and ownership are always reread under the same
        # lock used by the frozen wrapper, including on the archive invocation.
        receipt_path=safe_file(job,'receipt.json');before_receipt=receipt_path.read_bytes()
        need(receipt_value(json.loads(before_receipt))==receipt_value(expected), 'LEASE_RAW_RECEIPT_DRIFT')
        observation=(observe or host_observation)(expected)
        need(observation.get('host_boot_id')==expected['host_boot_id'] and observation.get('old_pid_absent') is True
             and observation.get('old_group_absent') is True and observation.get('gpu_compute_processes')==0
             and observation.get('other_potential_writers')==[], 'LEASE_LIVE_OBSERVATION_HOLD')
        request=json.loads(safe_file(job,'request.json').read_bytes())
        need(request.get('identity')==pins['binding'] and request.get('submission_key')==expected['submission_key']
             and request.get('spec_sha256')==pins['spec_sha256'] and digest(request.get('spec'))==pins['spec_sha256'], 'LEASE_RAW_REQUEST_SPEC_DRIFT')
        need(request['spec'].get('independent_execution')==pins['independent_execution'], 'LEASE_RAW_AUTHORITY_DRIFT')
        manifest=json.loads(safe_file(job,'artifact_manifest.json').read_bytes())
        need(manifest=={'submission_key':expected['submission_key'],'files':pins['collection_manifest']['files']}
             and digest(manifest['files'])==pins['collection_manifest']['sha256'], 'LEASE_RAW_COLLECTION_MANIFEST_DRIFT')
        verify_pinned_files(job,pins['input_files'])
        verify_pinned_files(job,pins['remote_collection_files'])
        before=tree_hashes(job)
        archive=root/'lease_audit'/(expected['submission_key']+'.terminal_completed.json')
        need(not archive.is_symlink() and not archive.parent.is_symlink()
             and archive.resolve().is_relative_to(root.resolve()), 'LEASE_ARCHIVE_PATH_INVALID')
        if reconcile_only:
            need(not lease.exists() and not lease.is_symlink() and archive.is_file(), 'LEASE_ARCHIVE_OUTCOME_UNKNOWN')
            raw=safe_file(root, 'lease_audit/'+archive.name).read_bytes()
        else:
            raw=safe_file(root,'.assign-gpu-lease.json').read_bytes()
            need(not archive.exists(), 'LEASE_ARCHIVE_EXISTS_RECONCILE_NO_RETRY')
        need(json.loads(raw)=={'gpu_uuid':expected['gpu_uuid'],'submission_key':expected['submission_key']}, 'LEASE_NOT_EXACTLY_OWNED')
        if archive_enabled or reconcile_only:
            need(prior['job_file_hashes']==before and prior['lease_sha256']==sha(raw), 'LEASE_CHANGED_SINCE_READONLY')
        if archive_enabled:
            archive.parent.mkdir(exist_ok=True)
            (linker or os.link)(lease,archive)
            need(archive.read_bytes()==raw==lease.read_bytes(), 'LEASE_LINK_BYTES_DRIFT_NO_UNLINK')
            need(os.path.samefile(archive,lease), 'LEASE_LINK_INODE_DRIFT_NO_UNLINK')
            lease.unlink()
        after=tree_hashes(job)
        need(before==after and receipt_path.read_bytes()==before_receipt, 'LEASE_JOB_CHANGED_DURING_OPERATION')
        return {'schema_version':'assign.worker_terminal_lease.v1',
            'status':'CONFIRMED_TERMINAL_LEASE_ARCHIVED' if archive_enabled or reconcile_only else 'TERMINAL_LEASE_SAFE_TO_ARCHIVE',
            'root':str(root),'job_id':expected['job_id'],'binding_sha256':binding_sha,
            'lease_sha256':sha(raw),'raw_receipt_sha256':sha(before_receipt),
            'archive':str(archive) if archive_enabled or reconcile_only else None,'reconciled_read_only':reconcile_only,'job_file_hashes':before,
            'protected_files_verified':len(before),'old_receipt_unchanged':True,
            'raw_spec_sha256':pins['spec_sha256'],'collection_manifest_sha256':pins['collection_manifest']['sha256'],
            **observation,'gpu_submissions':0,'process_signals':0,'database_writes':0}


def probe_lease(root_value, *, lock_factory=None):
    """Read only the fixed control file; it grants no ownership or cleanup right."""
    root=Path(root_value)
    need(root.is_dir() and not any(p.is_symlink() for p in (root,*root.parents)), 'LEASE_JOB_ROOT_INVALID')
    with (lock_factory or control_lock)(root/'.assign-control.lock'):
        lease=root/'.assign-gpu-lease.json'
        need(not lease.is_symlink(), 'LEASE_PATH_SYMLINK_OR_ESCAPE')
        if not lease.exists(): return {'status':'ABSENT'}
        path=safe_file(root,'.assign-gpu-lease.json')
        need(path.stat().st_size<=16384,'LEASE_CONTROL_FILE_TOO_LARGE')
        raw=path.read_bytes();value=json.loads(raw)
        need(isinstance(value,dict) and set(value)=={'gpu_uuid','submission_key'}
             and isinstance(value['gpu_uuid'],str) and re.fullmatch(r'[a-f0-9]{64}',value.get('submission_key','')),
             'LEASE_UNCLASSIFIED_OWNER')
        return {'status':'PRESENT','owner':value,'lease_sha256':sha(raw)}
