"""Instance-scoped OS locks and local process metadata; no scientific authority.

Lock files are never deleted to recover ownership. Kernel handles, not file
contents, own the locks. The POSIX branch supports isolated CI only.
"""
from contextlib import contextmanager
from functools import lru_cache
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import subprocess
import time
import uuid

PROJECT = Path(__file__).resolve().parent.parent
def instance_data_root(project):
    """An operator-specified root keeps a review instance's artifacts and activation files isolated."""
    configured = os.environ.get('ASSIGN_INSTANCE_DATA_ROOT')
    if not configured:
        return project / 'assign_runs/platform'
    path = Path(configured)
    anchor = project / 'assign_runs'
    if os.environ.get('ASSIGN_INSTANCE_MODE') == 'local-review':
        marker = path / '.assign-cpu-instance'
        if (not path.is_absolute() or not path.is_dir() or path.resolve() != path
                or path == Path(path.anchor) or path in project.parents or path == project
                or path == anchor or path == anchor / 'platform'
                or marker.is_symlink() or not marker.is_file()
                or marker.read_bytes().strip() != b'ASSIGN_LOCAL_CPU_V1'):
            raise ValueError('ISOLATED_CPU_INSTANCE_DIRECTORY_REQUIRED')
        return path
    if (not path.is_absolute() or not path.is_dir() or path.resolve() != path or
            not path.is_relative_to(anchor) or path == anchor):
        raise ValueError('ABSOLUTE_EXISTING_INSTANCE_DATA_ROOT_REQUIRED')
    return path.resolve()


RUNTIME = instance_data_root(PROJECT)
ROLE_LIMITS = {'api': 8, 'worker': 6, 'agent': 4, 'supervisor': 1, 'maintenance': 2}


class LockBusy(TimeoutError):
    pass


@lru_cache(maxsize=1)
def logon_id():
    """Authentication session, stable across apps and renewed by real logon."""
    if os.name!='nt':raise RuntimeError('WINDOWS_LOGON_ID_REQUIRED')
    class Luid(ctypes.Structure):
        _fields_=[('low',wintypes.DWORD),('high',wintypes.LONG)]
    class Statistics(ctypes.Structure):
        _fields_=[('token',Luid),('authentication',Luid),('expiry',ctypes.c_int64),
                  ('type',ctypes.c_int),('impersonation',ctypes.c_int),
                  ('charged',wintypes.DWORD),('available',wintypes.DWORD),
                  ('groups',wintypes.DWORD),('privileges',wintypes.DWORD),('modified',Luid)]
    kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    security=ctypes.WinDLL('advapi32',use_last_error=True)
    kernel.GetCurrentProcess.restype=wintypes.HANDLE
    kernel.CloseHandle.argtypes=[wintypes.HANDLE]
    security.OpenProcessToken.argtypes=[wintypes.HANDLE,wintypes.DWORD,ctypes.POINTER(wintypes.HANDLE)]
    security.GetTokenInformation.argtypes=[wintypes.HANDLE,ctypes.c_int,ctypes.c_void_p,wintypes.DWORD,ctypes.POINTER(wintypes.DWORD)]
    handle=wintypes.HANDLE()
    if not security.OpenProcessToken(kernel.GetCurrentProcess(),8,ctypes.byref(handle)):raise ctypes.WinError(ctypes.get_last_error())
    try:
        stats=Statistics();size=wintypes.DWORD()
        if not security.GetTokenInformation(handle,10,ctypes.byref(stats),ctypes.sizeof(stats),ctypes.byref(size)):raise ctypes.WinError(ctypes.get_last_error())
        return f'{stats.authentication.high & 0xffffffff:08x}{stats.authentication.low:08x}'
    finally:kernel.CloseHandle(handle)


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.pending-' + uuid.uuid4().hex)
    try:
        with temporary.open('x', encoding='utf-8') as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()  # Only this call's unused temporary, never a lock.


def _try_lock(stream, offset):
    if os.name != 'nt':
        import fcntl
        try:
            fcntl.lockf(stream, fcntl.LOCK_EX | fcntl.LOCK_NB, 1, offset)
            return ('posix', offset)
        except BlockingIOError:
            return None
    import msvcrt
    class Overlapped(ctypes.Structure):
        _fields_ = [('Internal', ctypes.c_size_t), ('InternalHigh', ctypes.c_size_t),
                    ('Offset', wintypes.DWORD), ('OffsetHigh', wintypes.DWORD),
                    ('hEvent', wintypes.HANDLE)]
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.LockFileEx.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD,
                                  wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(Overlapped)]
    kernel.UnlockFileEx.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD,
                                    wintypes.DWORD, ctypes.POINTER(Overlapped)]
    handle = wintypes.HANDLE(msvcrt.get_osfhandle(stream.fileno()))
    overlapped = Overlapped(Offset=offset)
    if kernel.LockFileEx(handle, 0x3, 0, 1, 0, ctypes.byref(overlapped)):
        return (kernel, handle, overlapped)
    code = ctypes.get_last_error()
    if code in (32, 33, 158):
        return None
    raise ctypes.WinError(code)


def _unlock(stream, token):
    if token[0] == 'posix':
        import fcntl
        fcntl.lockf(stream, fcntl.LOCK_UN, 1, token[1])
    else:
        kernel, handle, overlapped = token
        if not kernel.UnlockFileEx(handle, 0, 1, 0, ctypes.byref(overlapped)):
            raise ctypes.WinError(ctypes.get_last_error())


@contextmanager
def file_lease(path, *, slots=1, timeout=0):
    """Acquire one byte-range lease. Separate handles prevent thread sharing."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout
    with path.open('a+b', buffering=0) as stream:
        token = None
        while token is None:
            for offset in range(slots):
                token = _try_lock(stream, offset)
                if token is not None:
                    break
            if token is None:
                if time.monotonic() >= deadline:
                    raise LockBusy('INSTANCE_CAPACITY_BUSY')
                time.sleep(min(.025, max(0, deadline - time.monotonic())))
        try:
            yield
        finally:
            _unlock(stream, token)


@contextmanager
def connection_permit(*, role=None, timeout=5, root=None):
    role = role or os.environ.get('ASSIGN_PROCESS_ROLE', 'maintenance')
    if role not in ROLE_LIMITS:
        raise ValueError('UNKNOWN_DATABASE_PROCESS_ROLE')
    with file_lease((Path(root) if root else RUNTIME) / 'locks' / ('database-' + role + '.lock'),
                   slots=ROLE_LIMITS[role], timeout=timeout):
        yield


def process_identity(pid):
    if os.name != 'nt':
        raise RuntimeError('WINDOWS_PROCESS_IDENTITY_REQUIRED')
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.GetProcessTimes.argtypes = [wintypes.HANDLE, *([ctypes.POINTER(wintypes.FILETIME)] * 4)]
    kernel.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenProcess(0x1000, False, int(pid))
    if not handle:
        if ctypes.get_last_error() == 5:
            raise PermissionError('PROCESS_IDENTITY_ACCESS_DENIED')
        return None
    try:
        created, exited, kernel_time, user_time = (wintypes.FILETIME() for _ in range(4))
        if not kernel.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited), ctypes.byref(kernel_time), ctypes.byref(user_time)):
            return None
        if exited.dwLowDateTime or exited.dwHighDateTime:
            return None
        buffer = ctypes.create_unicode_buffer(32768)
        length = wintypes.DWORD(len(buffer))
        if not kernel.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(length)):
            return None
        return {'pid': int(pid), 'created': (created.dwHighDateTime << 32) + created.dwLowDateTime,
                'executable': buffer.value}
    finally:
        kernel.CloseHandle(handle)


def identity_matches(row):
    current = process_identity(row['pid']) if row and row.get('pid') else None
    return bool(current and all(current[k] == row.get(k) for k in ('pid', 'created', 'executable')))


@lru_cache(maxsize=1)
def boot_id():
    if os.name != 'nt':
        return Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    result = subprocess.run(['C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe',
        '-NoLogo', '-NoProfile', '-NonInteractive', '-Command',
        "(Get-CimInstance Win32_OperatingSystem).LastBootUpTime.ToUniversalTime().ToString('o')"],
        capture_output=True, text=True, timeout=15,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    value = result.stdout.strip()
    if result.returncode or not value or 'T' not in value:
        raise RuntimeError('WINDOWS_BOOT_IDENTITY_UNAVAILABLE')
    return value
