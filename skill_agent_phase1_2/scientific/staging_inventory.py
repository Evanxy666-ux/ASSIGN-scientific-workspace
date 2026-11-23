"""Read-only inventory of the two exact directories owned by a prospective upload."""
import hashlib
import inspect
import os
import stat
from pathlib import Path, PurePosixPath


def inspect_staging_files(root, identity, files):
    job_id = identity['job_id']
    directories = (job_id, '_control/jobs/' + job_id)
    expected = {f['name']: f for f in files}
    permitted_dirs = {str(p) for name in expected for p in PurePosixPath(name).parents}
    matches = 0
    def report(state):
        return {'identity': identity, 'state': state, 'matching_files': matches,
                'expected_files': len(expected)}
    if not expected or len(expected) != len(files) or len(files) > 132:
        return report('CONFLICT')
    try:
        device = root.stat().st_dev
        def visit(path):
            nonlocal matches
            rel = path.relative_to(root).as_posix()
            entry = path.lstat()
            if entry.st_dev != device:
                return False
            if stat.S_ISDIR(entry.st_mode) and rel in permitted_dirs:
                return all(visit(child) for child in path.iterdir())
            spec = expected.get(rel)
            if not spec or not stat.S_ISREG(entry.st_mode) or entry.st_size != spec['size_bytes']:
                return False
            if not 0 <= entry.st_size <= 32 * 1024 * 1024 or entry.st_nlink != 1:
                return False
            with path.open('rb') as stream:
                actual = hashlib.sha256(stream.read(entry.st_size + 1)).hexdigest()
            if actual != spec['sha256']:
                return False
            matches += 1
            return True
        for rel in directories:
            path = root / rel
            if any(p.is_symlink() for p in (path, *path.parents)) or root.resolve() != root.absolute():
                return report('CONFLICT')
            try:
                path.lstat()
            except FileNotFoundError:
                continue
            if not visit(path):
                return report('CONFLICT')
        if matches == len(expected):
            return report('COMPLETE')
        return report('PARTIAL' if matches else 'EMPTY')
    except (OSError, ValueError, KeyError):
        return report('UNVERIFIED')


def remote_inventory_code(identity, files):
    # Only manifest metadata from the approved Worker package travels in this probe.
    items = [{field: item[field] for field in ('name', 'sha256', 'size_bytes')} for item in files]
    return ('\nimport stat\nfrom pathlib import PurePosixPath\n' + inspect.getsource(inspect_staging_files)
            + '\nreport["staging_inventory"]=inspect_staging_files(root,' + repr(identity) + ',' + repr(items) + ')\n')
