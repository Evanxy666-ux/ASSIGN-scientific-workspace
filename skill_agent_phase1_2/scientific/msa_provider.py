"""Explicit, study-scoped MSA preparation. This module never starts a prediction."""
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import re

from .contracts import file_hash, sequence_hash
from .msa_reference import PARSER_SHA256, produce_msa_binding


def alignment_csv(raw, query):
    """Convert an unpaired Boltz service A3M using the registered key=-1 convention."""
    if not raw or len(raw) > 64 * 1024 * 1024:
        raise ValueError("INVALID_A3M_SIZE")
    rows, fragments = [], []
    started = False
    for line in raw.decode("ascii").splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith(">"):
            if fragments:
                rows.append("".join(fragments))
            elif started:
                raise ValueError("EMPTY_A3M_RECORD")
            started = True
            fragments = []
        elif started and re.fullmatch("[A-Za-z-]+", line):
            fragments.append(line)
        else:
            raise ValueError("INVALID_A3M_RECORD")
    if not fragments:
        raise ValueError("EMPTY_A3M_RECORD")
    rows.append("".join(fragments))
    if rows[0] != query or len({r.replace("-", "").upper() for r in rows}) < 2:
        raise ValueError("MSA_QUERY_OR_ALIGNMENT_MISSING")
    if any(sum(not c.islower() for c in r) != len(query) for r in rows):
        raise ValueError("MSA_ALIGNED_LENGTH_MISMATCH")
    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(("key", "sequence"))
    writer.writerows((-1, r) for r in rows[:16384])
    return output.getvalue().encode("ascii")


def validated_cache(research_id, accession, query, construct_sha256, mapping_sha256):
    """Read only administrator-pinned candidates. File location is never an identity."""
    manifest_path = os.environ.get("ASSIGN_MSA_CATALOG")
    if not manifest_path:
        return None
    manifest = Path(manifest_path)
    if not manifest.is_absolute() or manifest.stat().st_size > 2_000_000:
        raise ValueError("INVALID_MSA_CATALOG")
    raw_manifest = manifest.read_bytes()
    if hashlib.sha256(raw_manifest).hexdigest() != os.environ.get("ASSIGN_MSA_CATALOG_SHA256"):
        raise ValueError("MSA_CATALOG_HASH_MISMATCH")
    catalog = json.loads(raw_manifest)
    if catalog.get("schema") != "ExplicitMsaCatalog.v1":
        raise ValueError("INVALID_MSA_CATALOG")
    scope = {"research_id": str(research_id), "accession": accession, "sequence_sha256": sequence_hash(query),
             "construct_sha256": construct_sha256, "mapping_sha256": mapping_sha256,
             "parser_sha256": PARSER_SHA256, "parser_cap": 8192}
    matches = [e for e in catalog["entries"] if e["scope"] == scope]
    if not matches:
        return None
    if len(matches) != 1:
        raise ValueError("AMBIGUOUS_MSA_CACHE")
    entry = matches[0]
    if not all(isinstance(entry.get(k), str) and entry[k].strip() for k in ("method", "version", "source", "usage_basis")):
        raise ValueError("MSA_CACHE_PROVENANCE_REQUIRED")
    files = {}
    for role in ("a3m", "csv", "npz"):
        item = entry["files"][role]
        path = (manifest.parent / item["path"]).resolve(strict=True)
        if not path.is_relative_to(manifest.parent.resolve()) or not path.is_file() or path.stat().st_size > 64*1024*1024:
            raise ValueError("MSA_CACHE_FILE_OUTSIDE_CATALOG")
        if file_hash(path) != item["sha256"]:
            raise ValueError("MSA_CACHE_HASH_MISMATCH")
        files[role] = path
    normalized = alignment_csv(files["a3m"].read_bytes(), query).decode("ascii").splitlines()
    with files["csv"].open(encoding="utf-8-sig", newline="") as source:
        if list(csv.reader(normalized)) != list(csv.reader(source)):
            raise ValueError("MSA_SERVICE_CONVERSION_MISMATCH")
    binding = produce_msa_binding(files["csv"], files["npz"], query_sequence=query,
                                  expected_raw_sha256=entry["files"]["csv"]["sha256"],
                                  expected_reference_sha256=entry["files"]["npz"]["sha256"])
    return {"entry": entry, "files": files, "binding": binding}
