"""Versioned, JSON-safe scientific contracts, independent of execution state."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, is_dataclass
from enum import Enum
import hashlib
import json
from pathlib import Path
from typing import Any


class FailureClass(str, Enum):
    COMPUTE_RESOURCE_FAILURE = "COMPUTE_RESOURCE_FAILURE"
    INPUT_SCHEMA_ERROR = "INPUT_SCHEMA_ERROR"
    MSA_FAILURE = "MSA_FAILURE"
    CONSTRUCT_UNSUPPORTED = "CONSTRUCT_UNSUPPORTED"
    POCKET_NOT_COVERED = "POCKET_NOT_COVERED"
    RESIDUE_MAPPING_FAILURE = "RESIDUE_MAPPING_FAILURE"
    D2_CONSTRAINT_FAILURE = "D2_CONSTRAINT_FAILURE"
    STRUCTURE_QC_FAILURE = "STRUCTURE_QC_FAILURE"
    STEREO_MISMATCH = "STEREO_MISMATCH"
    AFFINITY_OUTPUT_INVALID = "AFFINITY_OUTPUT_INVALID"
    PROTOCOL_MISMATCH = "PROTOCOL_MISMATCH"
    EXTERNAL_JOB_UNKNOWN = "EXTERNAL_JOB_UNKNOWN"


def plain(value: Any) -> Any:
    if is_dataclass(value):
        return plain(asdict(value))
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, dict):
        return {str(k): plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    if isinstance(value, Path):
        return str(value)
    return value


def canonical_json(value: Any) -> str:
    return json.dumps(plain(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def digest(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def sequence_hash(sequence: str) -> str:
    return hashlib.sha256(sequence.encode("ascii")).hexdigest()


def file_hash(path: str | Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def is_sha256(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


class ScientificError(ValueError):
    def __init__(self, failure_class: FailureClass | str, message: str, **details: Any):
        self.failure_class = FailureClass(failure_class)
        self.details = details
        super().__init__(message)

    def to_dict(self) -> dict:
        return {"failure_class": self.failure_class.value, "message": str(self), "details": plain(self.details)}


class JsonContract:
    def to_dict(self) -> dict:
        return plain(self)

    @property
    def sha256(self) -> str:
        return digest(self)


@dataclass(frozen=True)
class CheckResult(JsonContract):
    check_id: str
    status: str
    scientific_status: str
    issues: tuple[dict, ...] = ()
    evidence: dict = field(default_factory=dict)


@dataclass(frozen=True)
class DomainAnnotationSet(JsonContract):
    accession: str
    isoform: str
    sequence: str
    sequence_sha256: str
    sequence_version: str
    source_version: str
    source_sha256: str
    source_path: str
    domains: tuple[dict, ...]
    topology: tuple[dict, ...]
    conflicts: tuple[dict, ...] = ()
    pocket_status: str = "UNKNOWN"
    schema_version: int = 1


@dataclass(frozen=True)
class ConstructPlan(JsonContract):
    target: str
    isoform: str
    canonical_sequence_sha256: str
    segments: tuple[tuple[int, int], ...]
    sequence: str
    sequence_sha256: str
    classification: str
    purpose: str
    rationale: str
    evidence: tuple[dict, ...]
    approved: bool
    scientific_status: str
    issues: tuple[dict, ...]
    anchor_coverage: dict
    policy_sha256: str
    schema_version: int = 1


@dataclass(frozen=True)
class ResidueMappingManifest(JsonContract):
    target: str
    isoform: str
    canonical_sequence_sha256: str
    construct_sha256: str
    construct_sequence_sha256: str
    stage: str
    rows: tuple[dict, ...]
    method: str
    evidence_sha256: str
    previous_sha256: str | None = None
    unsupported: tuple[str, ...] = ()
    schema_version: int = 1


@dataclass(frozen=True)
class ConstraintBindingManifest(JsonContract):
    mapping_sha256: str
    constraints: tuple[dict, ...]
    status: str
    consumption_status: str = "NOT_YET_GENERATED"
    satisfaction_status: str = "NOT_YET_GENERATED"
    schema_version: int = 1


@dataclass(frozen=True)
class ScientificProtocolSpec(JsonContract):
    protocol_id: str
    model: dict
    source_hashes: dict
    structure: dict
    affinity: dict
    msa: dict
    templates: dict
    constraints: dict
    selection: dict
    seed_policy: tuple[int, ...] = (17, 29, 43)
    schema_version: int = 1


@dataclass(frozen=True)
class ExecutionProfile(JsonContract):
    profile_id: str
    validated: bool
    gpu_uuid: str
    required_free_mib: int | None
    physical_gpu_concurrency: int = 1
    global_concurrency: int = 1
    time_budget_seconds: int = 0
    calibration_only: bool = False


@dataclass(frozen=True)
class ComparabilityAssessment(JsonContract):
    status: str
    differences: tuple[str, ...]
    allowed_scope: str
    prohibited: tuple[str, ...]
    required_action: str | None = None
