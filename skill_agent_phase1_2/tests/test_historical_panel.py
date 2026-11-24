"""The replay never releases a partial or unverified evidence bundle."""
import hashlib
import json
from uuid import uuid4

import pytest
from fastapi import HTTPException

from skill_agent_phase1_2.backend import historical_panel as replay


def checksum(data):
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def bundle(tmp_path, monkeypatch):
    assets = {name: name.encode() for name, _ in replay.FILES.values()}
    metadata = json.dumps({"files": {name: checksum(blob) for name, blob in assets.items()}}).encode()
    for name, blob in {**assets, "evidence.json": metadata}.items():
        (tmp_path / name).write_bytes(blob)
    monkeypatch.setenv("ASSIGN_HISTORICAL_REPLAY_ROOT", str(tmp_path))
    monkeypatch.setattr(replay, "EVIDENCE_SHA256", checksum(metadata))
    return tmp_path, assets


def test_explicit_local_bundle_required(monkeypatch):
    monkeypatch.delenv("ASSIGN_HISTORICAL_REPLAY_ROOT", raising=False)
    with pytest.raises(HTTPException) as exc:
        replay.verified_bundle()
    assert exc.value.status_code == 404


def test_operator_must_opt_in_to_one_existing_study(bundle, monkeypatch):
    intended, other = uuid4(), uuid4()
    monkeypatch.delenv("ASSIGN_HISTORICAL_REPLAY_STUDY", raising=False)
    assert not replay.configured_for(intended)
    monkeypatch.setenv("ASSIGN_HISTORICAL_REPLAY_STUDY", "invalid")
    assert not replay.configured_for(intended)
    monkeypatch.setenv("ASSIGN_HISTORICAL_REPLAY_STUDY", str(intended))
    assert replay.configured_for(intended)
    assert not replay.configured_for(other)
    monkeypatch.delenv("ASSIGN_HISTORICAL_REPLAY_ROOT")
    assert not replay.configured_for(intended)


def test_checked_bytes_are_the_returned_bytes(bundle):
    _, expected = bundle
    _, assets = replay.verified_bundle()
    assert assets == expected


@pytest.mark.parametrize("name", ["evidence.json", "structure.pdb", "report.xml", "mapping.csv"])
def test_changed_asset_withholds_entire_bundle(bundle, name):
    root, _ = bundle
    (root / name).write_bytes(b"changed content")
    with pytest.raises(HTTPException) as exc:
        replay.verified_bundle()
    assert exc.value.detail == "HISTORICAL_REPLAY_BINDING_FAILED"


def test_missing_mapping_withholds_entire_bundle(bundle):
    root, _ = bundle
    (root / "mapping.csv").unlink()
    with pytest.raises(HTTPException) as exc:
        replay.verified_bundle()
    assert exc.value.status_code == 404
