"""Read-only showcase bundles. Trust starts with a pinned catalog outside the bundles."""
import hashlib
import os
import re
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError

ID = r"^[a-z0-9][a-z0-9-]{0,63}$"
HASH = r"^[0-9a-f]{64}$"
TYPES = {"pdb": "text/plain", "csv": "text/csv", "xml": "application/xml",
         "zip": "application/zip", "png": "image/png", "json": "application/json"}
BUILTIN = Path(__file__).resolve().parents[2] / "examples" / "case-library"
BUILTIN_SHA = "8d46facb9bfa7cdbadebb965afe25c5346dbd573aea03369d40502f75f6de80c"


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Translation(Contract):
    en: str = Field(min_length=1, max_length=400)
    zh: str = Field(min_length=1, max_length=400)


class Summary(Contract):
    id: str = Field(pattern=ID)
    name: Translation
    target: str
    source: Translation
    scope: Translation
    status: str
    kind: Literal["SYNTHETIC_DEMONSTRATION", "HISTORICAL_REPLAY"]
    access: Literal["SYNTHETIC_EXAMPLE", "LOCAL_SHOWCASE_ONLY"]


class IndexEntry(Contract):
    summary: Summary
    sha256: str = Field(pattern=HASH)


class Catalog(Contract):
    version: Literal[1]
    entries: list[IndexEntry] = Field(max_length=32)


class Section(Contract):
    title: Translation
    columns: list[Translation] = Field(min_length=1, max_length=12)
    rows: list[list[str]] = Field(max_length=500)


class Asset(Contract):
    key: str = Field(pattern=ID)
    name: Translation
    extension: Literal["pdb","xml","csv","zip","png","json"]
    sha256: str = Field(pattern=HASH)
    size: int = Field(ge=1, le=16_777_216)
    permission: Literal["VIEW", "DOWNLOAD"]
    distribution: Literal["LOCAL_ONLY", "SYNTHETIC_EXAMPLE"]


class Record(Contract):
    summary: Summary
    source_ref: str
    method: Translation
    sections: list[Section] = Field(min_length=1, max_length=30)
    assets: list[Asset] = Field(max_length=24)


def reject():
    return HTTPException(409, "CASE_PACKAGE_VERIFICATION_FAILED")


def read_bound(root, path, checksum, limit, size=None):
    try:
        if not root.is_absolute() or root == Path(root.anchor) or path.resolve(strict=True) != path:
            raise ValueError()
        if not path.is_relative_to(root) or not path.is_file():
            raise ValueError()
        with path.open("rb") as stream:
            data = stream.read(limit + 1)
        if len(data) > limit or (size is not None and len(data) != size):
            raise ValueError()
        if hashlib.sha256(data).hexdigest() != checksum:
            raise ValueError()
        return data
    except (ValueError, OSError, RuntimeError):
        raise reject() from None


def decode(cls, data):
    try:
        return cls.model_validate_json(data)
    except (ValueError, ValidationError):
        raise reject() from None


def catalog():
    configured = os.environ.get("ASSIGN_CASE_LIBRARY_ROOT")
    checksum = os.environ.get("ASSIGN_CASE_LIBRARY_SHA256")
    if bool(configured) != bool(checksum):
        raise reject()
    root = Path(configured) if configured else BUILTIN
    checksum = checksum or BUILTIN_SHA
    if not re.fullmatch(HASH, checksum):
        raise reject()
    parsed = decode(Catalog, read_bound(root, root/"catalog.json", checksum, 256_000))
    seen = set()
    for entry in parsed.entries:
        if entry.summary.id in seen or (not configured and entry.summary.access != "SYNTHETIC_EXAMPLE"):
            raise reject()
        seen.add(entry.summary.id)
    return root, parsed.entries


def record(case_id):
    root, entries = catalog()
    entry = next((e for e in entries if e.summary.id == case_id), None)
    if entry is None:
        raise HTTPException(404, "CASE_NOT_AVAILABLE")
    case_root = root / entry.summary.id
    result = decode(Record, read_bound(root, case_root/"case.json", entry.sha256, 1_000_000))
    if result.summary != entry.summary or len({a.key for a in result.assets}) != len(result.assets):
        raise reject()
    if any(a.distribution != "LOCAL_ONLY" or a.permission != "VIEW" for a in result.assets if result.summary.access == "LOCAL_SHOWCASE_ONLY"):
        raise reject()
    for section in result.sections:
        if any(len(row) != len(section.columns) for row in section.rows):
            raise reject()
    return case_root, result


def router():
    api = APIRouter(prefix="/api/v1/cases")

    @api.get("")
    def listing():
        return {"cases": [e.summary for e in catalog()[1]]}

    @api.get("/{case_id}")
    def detail(case_id: str):
        return record(case_id)[1]

    def deliver(case_id: str, key: str, permission: str):
        root, item = record(case_id)
        asset = next((a for a in item.assets if a.key == key), None)
        if asset is None or asset.permission != permission:
            raise HTTPException(404, "CASE_ARTIFACT_NOT_AVAILABLE")
        name = asset.key + "." + asset.extension
        data = read_bound(root, root/name, asset.sha256, asset.size, asset.size)
        return Response(data, media_type=TYPES[asset.extension], headers={
            "Content-Disposition": ("attachment" if permission == "DOWNLOAD" else "inline") + '; filename="' + name + '"',
            "X-Content-SHA256": asset.sha256, "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})

    @api.get("/{case_id}/artifacts/{key}")
    def download(case_id: str, key: str):
        return deliver(case_id, key, "DOWNLOAD")

    @api.get("/{case_id}/view/{key}")
    def view_asset(case_id: str, key: str):
        return deliver(case_id, key, "VIEW")

    return api
