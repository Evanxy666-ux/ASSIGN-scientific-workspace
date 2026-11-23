"""Trusted local run storage. Task/tool payloads never select filesystem roots.

This is an application path boundary, not an OS sandbox against a hostile user.
Old scientific schemas remain unchanged; run metadata is a separate sidecar.
"""
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import time
import uuid

BASE = Path(__file__).resolve().parent
OUTPUT_ANCHOR = BASE.parent / 'assign_runs'
AREAS = {'integration_runs', 'runs', 'agent_sessions', 'qa', 'fixtures', 'tmp', 'phase4_inputs', 'archives'}


class StorageError(ValueError):
    pass


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,99}', value):
        raise StorageError('INVALID_STORAGE_ID')
    if value.upper() in {'CON', 'PRN', 'AUX', 'NUL', *('COM'+str(n) for n in range(10)), *('LPT'+str(n) for n in range(10))}:
        raise StorageError('RESERVED_STORAGE_ID')
    return value


def guarded(path):
    """Reject traversal, remote paths, and Windows reparse points before writes."""
    p=Path(path)
    if not p.is_absolute() or '..' in p.parts or str(p).startswith(('\\\\','//')):
        raise StorageError('OUTPUT_PATH_OUTSIDE_TRUSTED_ROOT')
    if any(':' in part or part.endswith((' ','.')) for part in p.parts[1:]):
        raise StorageError('OUTPUT_PATH_ALIAS_DENIED')
    if not p.is_relative_to(OUTPUT_ANCHOR) or not p.resolve().is_relative_to(OUTPUT_ANCHOR.resolve()):
        raise StorageError('OUTPUT_PATH_OUTSIDE_TRUSTED_ROOT')
    for part in [p, *p.parents]:
        if part.exists() or part.is_symlink():
            attrs=part.lstat()
            if part.is_symlink() or getattr(attrs,'st_file_attributes',0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise StorageError('OUTPUT_REPARSE_POINT_DENIED')
    return p


def sha256(path):
    with Path(path).open('rb') as f:
        return hashlib.file_digest(f,'sha256').hexdigest()


def exclusive_json(path, value):
    guarded(path)
    with Path(path).open('x',encoding='utf8') as f:
        json.dump(value,f,ensure_ascii=False,indent=2,allow_nan=False)


def atomic_json(path, value):
    path=guarded(path)
    pending=path.with_name(path.name+'.pending-'+uuid.uuid4().hex)
    exclusive_json(pending,value)
    guarded(path)
    os.replace(pending,path)


@contextmanager
def storage_lock(root, name, error_type=StorageError, busy='RUN_BUSY_NO_SECOND_WRITER'):
    """Only empty directories and an owned lock may be created before acquisition."""
    root=guarded(root)
    root.mkdir(parents=True,exist_ok=True)
    lock=guarded(root/name)
    token=f'{os.getpid()}:{uuid.uuid4().hex}'
    try:
        fd=os.open(lock,os.O_CREAT|os.O_EXCL|os.O_WRONLY)
    except FileExistsError as e:
        raise error_type(busy) from e
    with os.fdopen(fd,'w',encoding='ascii') as f:
        f.write(token)
    try:
        yield
    finally:
        # Never clear another writer's lock, including a historical/stale lock.
        if lock.is_file() and lock.read_text(encoding='ascii')==token:
            guarded(lock).unlink()


def implementation_sources():
    files=list(BASE.glob('*.py'))+list((BASE/'schemas').glob('*.json'))+[BASE/'source_bindings.json']
    return [dict(path=str(p),sha256=sha256(p)) for p in sorted(files)]


@dataclass(frozen=True)
class RunContext:
    run_id: str = 'local'
    attempt_id: str = 'attempt-0001'
    output_root: Path = OUTPUT_ANCHOR

    def __post_init__(self):
        identifier(self.run_id);identifier(self.attempt_id)
        object.__setattr__(self,'output_root',guarded(Path(self.output_root)))

    @property
    def root(self):
        return guarded(self.output_root/self.run_id/self.attempt_id)

    def area(self,name):
        if name not in AREAS:raise StorageError('UNKNOWN_OUTPUT_AREA')
        return guarded(self.root/name)

    def path(self,area,key):
        return guarded(self.area(area)/identifier(key))

    def description(self):
        return dict(storage_schema_version='1.0',run_id=self.run_id,attempt_id=self.attempt_id,output_root=str(self.output_root))

    def bind(self):
        """Exact reuse only; new source identity requires a new run or attempt."""
        manifest=dict(**self.description(),implementation_sources=implementation_sources())
        p=self.root/'RUN_SOURCE_MANIFEST.json'
        def check_existing():
            if p.exists():
                if json.loads(p.read_text(encoding='utf8'))!=manifest:
                    raise StorageError('RUN_SOURCE_MANIFEST_CONFLICT_NEW_RUN_REQUIRED')
                return True
            return False
        if not check_existing():
            # Bounded coordination of metadata initialization only, never a scientific retry.
            for attempt in range(21):
                try:
                    with storage_lock(self.root,'.context.lock'):
                        if not check_existing():
                            if any(x.name!='.context.lock' for x in self.root.iterdir()):
                                raise StorageError('RUN_DIRECTORY_CONFLICT_NO_OVERWRITE')
                            pending=self.root/('manifest.pending-'+uuid.uuid4().hex)
                            exclusive_json(pending,manifest)
                            os.rename(pending,p)
                    break
                except StorageError as e:
                    if str(e)!='RUN_BUSY_NO_SECOND_WRITER' or attempt==20:raise
                    time.sleep(0.05)
                    if check_existing():break
        return dict(**self.description(),source_manifest_path=str(p),source_manifest_sha256=sha256(p))

    def verify_binding(self,binding):
        p=self.root/'RUN_SOURCE_MANIFEST.json'
        if binding!={**self.description(),'source_manifest_path':str(p),'source_manifest_sha256':sha256(p)}:
            raise StorageError('RUN_BINDING_DRIFT')
        if json.loads(p.read_text(encoding='utf8'))['implementation_sources']!=implementation_sources():
            raise StorageError('RUN_SOURCE_DRIFT')


def configured_context():
    # Deployment/launcher configuration, never fields in a task or tool request.
    return RunContext(os.environ.get('ASSIGN_RUN_ID','local'),os.environ.get('ASSIGN_ATTEMPT_ID','attempt-0001'),
                      Path(os.environ.get('ASSIGN_OUTPUT_ROOT',str(OUTPUT_ANCHOR))))


DEFAULT_CONTEXT = configured_context()


def add_context_arguments(parser, *, standalone=False):
    parser.add_argument('--storage-run-id' if standalone else '--run-id',dest='storage_run_id')
    parser.add_argument('--attempt-id')
    parser.add_argument('--output-root',help='Trusted launcher setting; must be inside project/assign_runs')


def context_from_arguments(args):
    d=DEFAULT_CONTEXT
    return RunContext(args.storage_run_id or d.run_id,args.attempt_id or d.attempt_id,Path(args.output_root) if args.output_root else d.output_root)


def qa_directory(label, context=None):
    from datetime import datetime, timezone
    context=context or DEFAULT_CONTEXT
    context.bind()
    p=context.path('qa',identifier(label)+'-'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ'))
    p.mkdir(parents=True,exist_ok=False)
    return p


def test_temp_directory(context=None):
    context=context or DEFAULT_CONTEXT
    context.bind()
    p=context.area('tmp');p.mkdir(parents=True,exist_ok=True)
    return p
