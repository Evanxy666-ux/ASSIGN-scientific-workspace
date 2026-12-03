"""Immutable, content-addressed CPU artifacts under the configured instance root."""
import hashlib
import os
from pathlib import Path
import re
import stat
import tempfile

from fastapi import HTTPException
from .config import PLATFORM_ROOT


def sha(data):
    return hashlib.sha256(data).hexdigest()


def blob_path(digest):
    if not re.fullmatch("[a-f0-9]{64}", digest):
        raise ValueError("INVALID_ARTIFACT_DIGEST")
    root = PLATFORM_ROOT
    target = root / "cpu-artifacts" / digest[:2] / digest
    for p in (root, target.parent.parent, target.parent, target):
        if p.is_symlink() or (p.exists() and getattr(p.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise HTTPException(409, "ARTIFACT_INDIRECT_PATH")
    return target


def get_blob(digest):
    try:
        raw = blob_path(digest).read_bytes()
    except FileNotFoundError:
        raise HTTPException(409, "ARTIFACT_MISSING") from None
    if sha(raw) != digest:
        raise HTTPException(409, "ARTIFACT_HASH_MISMATCH")
    return raw


def put_blob(raw):
    digest = sha(raw)
    target = blob_path(digest)
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=target.parent)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(raw)
                f.flush()
                os.fsync(f.fileno())
            try:
                os.link(tmp, target)
            except FileExistsError:
                pass
        finally:
            Path(tmp).unlink(missing_ok=True)
    get_blob(digest)
    return digest
