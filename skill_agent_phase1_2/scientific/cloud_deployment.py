"""Fixed local deployment manifest; no HTTP fields, environment paths or network.

The exact file bytes are copied beside the standalone remote wrapper in a
separately authorized deployment. Registration and every remote bootstrap bind
their SHA256. Loading this document never qualifies or enables a backend.
"""
from dataclasses import dataclass
import os
import hashlib
import json
import re
from pathlib import Path, PurePosixPath

MANIFEST_PATH = Path(__file__).resolve().parents[1] / "policies/cloud_deployment_v1.json"
REMOTE_MANIFEST_NAME = "cloud_deployment_v1.json"


def _absolute_path(value):
    if not isinstance(value, str) or not re.fullmatch(r'/[A-Za-z0-9_./-]+', value):
        raise ValueError('INVALID_FIXED_DEPLOYMENT_PATH')
    if not isinstance(value, str) or not value.startswith("/") or "\\" in value or any(p in {"", ".", ".."} for p in value[1:].split("/")):
        raise ValueError("INVALID_FIXED_DEPLOYMENT_PATH")
    return value


@dataclass(frozen=True)
class CloudDeployment:
    sha256: str
    raw_bytes: bytes
    host_alias: str
    python: str
    site_packages: str
    cache: str
    job_root: str
    historical_root: str
    source_assets_manifest: str
    source_assets_manifest_sha256: str

    @property
    def wrapper(self):
        return str(PurePosixPath(self.job_root) / "_control/remote_boltz_wrapper.py")

    def control_directory(self, identity):
        """Create-only control revision; all revisions share the root GPU lock."""
        key, job = identity.get('scientific_key', ''), identity.get('job_id', '')
        if not re.fullmatch('[a-f0-9]{64}', key) or identity.get('attempt_id') != 'attempt_0001':
            raise ValueError('INVALID_CONTROL_IDENTITY')
        if job == 'd2-' + key:
            return '_control'
        if re.fullmatch(re.escape('d2-' + key) + '-iv-[a-f0-9]{32}', job):
            return '_control/jobs/' + job
        raise ValueError('INVALID_CONTROL_IDENTITY')

    def wrapper_for(self, identity):
        return str(PurePosixPath(self.job_root) / self.control_directory(identity) / 'remote_boltz_wrapper.py')


def load_deployment():
    """Read only the fixed repository manifest, never a caller-selected path."""
    configured = os.environ.get("ASSIGN_CLOUD_DEPLOYMENT_FILE")
    if configured:
        path = Path(configured)
        expected = os.environ.get("ASSIGN_CLOUD_DEPLOYMENT_SHA256", "")
        if (not path.is_absolute() or path.is_symlink() or path.resolve() != path or
                not path.is_file() or path.stat().st_size > 16384 or not re.fullmatch("[0-9a-f]{64}", expected)):
            raise ValueError("OPERATOR_DEPLOYMENT_FILE_AND_DIGEST_REQUIRED")
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != expected:
            raise ValueError("OPERATOR_DEPLOYMENT_DIGEST_MISMATCH")
    else:
        raw = MANIFEST_PATH.read_bytes()
    if len(raw) > 16384:
        raise ValueError("DEPLOYMENT_MANIFEST_TOO_LARGE")
    data = json.loads(raw)
    if data.get("schema_version") != 1 or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,62}", data.get("host_alias") or ""):
        raise ValueError("UNREGISTERED_DEPLOYMENT_SCHEMA_OR_HOST")
    env, storage, source = data["environment"], data["storage"], data["source"]
    paths = {key: _absolute_path(value) for key, value in {
        "python": env["python"], "site_packages": env["site_packages"],
        "cache": env["chemistry_and_weights_cache"], "job_root": storage["job_root"],
        "historical_root": storage["historical_root"],
    }.items()}
    job, history = PurePosixPath(paths["job_root"]), PurePosixPath(paths["historical_root"])
    if job.name != "assign_platform_runs" or job.parent != history.parent or len(job.parts) < 4:
        raise ValueError("JOB_ROOT_OUTSIDE_REGISTERED_PROJECT_BOUNDARY")
    asset_path = source["assets_manifest"]
    if not isinstance(asset_path, str) or PurePosixPath(asset_path).is_absolute() or "\\" in asset_path or any(p in {"", ".", ".."} for p in asset_path.split("/")):
        raise ValueError("INVALID_LOCAL_ASSET_MANIFEST_PATH")
    asset_hash = source["assets_manifest_sha256"]
    if not isinstance(asset_hash, str) or len(asset_hash) != 64 or any(c not in "0123456789abcdef" for c in asset_hash):
        raise ValueError("INVALID_ASSET_MANIFEST_HASH")
    return CloudDeployment(hashlib.sha256(raw).hexdigest(), raw, data["host_alias"],
                           source_assets_manifest=asset_path,
                           source_assets_manifest_sha256=asset_hash, **paths)


DEPLOYMENT = load_deployment()
