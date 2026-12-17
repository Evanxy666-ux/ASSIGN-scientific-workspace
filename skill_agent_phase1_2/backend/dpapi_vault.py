"""Windows CurrentUser DPAPI storage for local ASSIGN credentials."""
import ctypes
from ctypes import wintypes
from datetime import datetime, timezone
import json
import os
import re
from pathlib import Path
import stat
import tempfile


CRYPTPROTECT_UI_FORBIDDEN = 0x1
ENTROPY = b"ASSIGN.LOCAL.SECRET.V1"


class VaultError(Exception):
    """Errors safe to turn into the public local vault status."""


class DataBlob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]


def _blob(data):
    buffer = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    return DataBlob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte))), buffer


def _dpapi(data, *, encrypt):
    if os.name != "nt":
        raise VaultError("WINDOWS_DPAPI_REQUIRED")
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    local_free = ctypes.WinDLL("kernel32", use_last_error=True).LocalFree
    local_free.argtypes = [wintypes.HLOCAL]
    local_free.restype = wintypes.HLOCAL
    operation = crypt32.CryptProtectData if encrypt else crypt32.CryptUnprotectData
    operation.argtypes = [
        ctypes.POINTER(DataBlob), wintypes.LPCWSTR if encrypt else ctypes.c_void_p,
        ctypes.POINTER(DataBlob), ctypes.c_void_p, ctypes.c_void_p,
        wintypes.DWORD, ctypes.POINTER(DataBlob),
    ]
    operation.restype = wintypes.BOOL
    source, source_buffer = _blob(data)
    entropy, entropy_buffer = _blob(ENTROPY)
    result = DataBlob()
    try:
        if not operation(
            ctypes.byref(source), None, ctypes.byref(entropy),
            None, None, CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(result),
        ):
            raise VaultError("WINDOWS_DPAPI_OPERATION_FAILED")
        return ctypes.string_at(result.data, result.size)
    finally:
        ctypes.memset(source_buffer, 0, len(source_buffer))
        ctypes.memset(entropy_buffer, 0, len(entropy_buffer))
        if result.data:
            ctypes.memset(result.data, 0, result.size)
            local_free(ctypes.cast(result.data, wintypes.HLOCAL))


def _direct_path(path):
    for part in (*reversed(path.parents), path):
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or (
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise VaultError("INDIRECT_SECRET_PATH")


class DPAPIVault:
    def __init__(self, root, *, filename="deepseek-api-key.dpapi"):
        if filename != "deepseek-api-key.dpapi" and not re.fullmatch(
            r"cloud-profile-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.dpapi",
            filename,
        ):
            raise VaultError("INVALID_SECRET_FILENAME")
        self.root = Path(root)
        if (
            not self.root.is_absolute()
            or self.root == Path(self.root.anchor)
            or self.root.drive.startswith("\\\\")
            or ".." in self.root.parts
        ):
            raise VaultError("LOCAL_ABSOLUTE_SECRET_ROOT_REQUIRED")
        self.path = self.root / filename

    def read(self):
        try:
            _direct_path(self.path)
            with self.path.open("rb") as encrypted:
                data = encrypted.read(8193)
            if not 0 < len(data) <= 8192:
                raise VaultError("INVALID_LOCAL_SECRET")
            record = json.loads(_dpapi(data, encrypt=False))
            if (
                set(record) != {"key", "saved_at"}
                or not isinstance(record["key"], str)
                or not isinstance(record["saved_at"], str)
            ):
                raise VaultError("INVALID_LOCAL_SECRET")
            return record
        except FileNotFoundError:
            return None
        except (OSError, ValueError, TypeError):
            raise VaultError("LOCAL_SECRET_READ_FAILED") from None

    def save(self, key):
        record = {"key": key, "saved_at": datetime.now(timezone.utc).isoformat()}
        ciphertext = _dpapi(json.dumps(record).encode("utf-8"), encrypt=True)
        temporary = None
        try:
            _direct_path(self.path)
            self.root.mkdir(parents=True, exist_ok=True)
            _direct_path(self.path)
            with tempfile.NamedTemporaryFile(
                mode="wb", dir=self.root, prefix=".credential-", suffix=".dpapi", delete=False,
            ) as pending:
                temporary = Path(pending.name)
                pending.write(ciphertext)
                pending.flush()
                os.fsync(pending.fileno())
            os.replace(temporary, self.path)
            temporary = None
        except OSError:
            raise VaultError("LOCAL_SECRET_WRITE_FAILED") from None
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def clear(self):
        try:
            _direct_path(self.path)
            self.path.unlink(missing_ok=True)
        except OSError:
            raise VaultError("LOCAL_SECRET_CLEAR_FAILED") from None
