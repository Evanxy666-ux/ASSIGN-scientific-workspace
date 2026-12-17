"""A fixed, read-only slice of historical evidence, enabled by the local operator."""
import hashlib
import json
import os
from pathlib import Path
from uuid import UUID

from fastapi import HTTPException


# The digest binds the source digests, identity, mapping and selected contact events.
EVIDENCE_SHA256 = "4f1af59cea4c64d1f755f344ffc6e2637de20e3094ba6710acf7bf4ab7f30a01"
FILES = {"structure": ("structure.pdb", "text/plain"), "xml": ("report.xml", "application/xml"),
         "mapping": ("mapping.csv", "text/csv")}


def _read(root, name, expected):
    path = root / name
    try:
        if path.resolve(strict=True) != path or not path.is_file():
            raise ValueError()
        with path.open("rb") as stream:
            content = stream.read(1_000_001)
    except FileNotFoundError:
        raise HTTPException(404, "HISTORICAL_REPLAY_UNAVAILABLE") from None
    except (OSError, ValueError, RuntimeError):
        raise HTTPException(409, "HISTORICAL_REPLAY_BINDING_FAILED") from None
    if len(content) > 1_000_000 or hashlib.sha256(content).hexdigest() != expected:
        raise HTTPException(409, "HISTORICAL_REPLAY_BINDING_FAILED")
    return content


def configured_for(study):
    if not os.environ.get("ASSIGN_HISTORICAL_REPLAY_ROOT"):
        return False
    try:
        allowed = UUID(os.environ.get("ASSIGN_HISTORICAL_REPLAY_STUDY", ""))
    except ValueError:
        return False
    return study == allowed


def verified_bundle():
    configured = os.environ.get("ASSIGN_HISTORICAL_REPLAY_ROOT")
    if not configured:
        raise HTTPException(404, "HISTORICAL_REPLAY_UNAVAILABLE")
    root = Path(configured)
    if not root.is_absolute() or root == Path(root.anchor):
        raise HTTPException(409, "HISTORICAL_REPLAY_BINDING_FAILED")
    evidence = json.loads(_read(root, "evidence.json", EVIDENCE_SHA256))
    assets = {name: _read(root, name, evidence["files"][name]) for name, _ in FILES.values()}
    return evidence, assets
