"""Verify synthetic credentials with Windows DPAPI and the existing session vault."""
import importlib
import json
import os

import pytest

from skill_agent_phase1_2.backend.cpu_byok import SessionVault
from skill_agent_phase1_2.backend.security import Sessions


KEY = "sk-" + "synthetic-only-PhaseA-17"
SECOND_KEY = "sk-" + "synthetic-only-PhaseA-29"
pytestmark = pytest.mark.skipif(os.name != "nt", reason="Requires Windows CurrentUser DPAPI")


@pytest.fixture
def storage(tmp_path):
    name = "skill_agent_phase1_2.backend.dpapi_vault"
    assert importlib.util.find_spec(name), "Windows DPAPI vault is missing"
    module = importlib.import_module(name)
    return module.DPAPIVault(tmp_path / "secrets")


def test_persisted_key_is_encrypted_and_survives_a_new_frontend_session(storage):
    sessions = Sessions()
    sid, _ = sessions.issue()
    vault = SessionVault(sessions, persistent=storage)
    vault.replace(sid, KEY)
    ciphertext = (storage.root / "deepseek-api-key.dpapi").read_bytes()
    assert KEY.encode("ascii") not in ciphertext

    vault.shutdown()
    restarted_sessions = Sessions()
    restarted_sid, _ = restarted_sessions.issue()
    restarted = SessionVault(restarted_sessions, persistent=type(storage)(storage.root))
    status = restarted.status(restarted_sid)
    assert status["storage_mode"] == "LOCAL_DPAPI_PERSISTENT"
    assert status["key_mask"] == "sk-••••A-17"
    assert status["saved_at"]
    assert status["expires_at"] is None
    assert KEY not in json.dumps(status)
    assert restarted.acquire(restarted_sid) == KEY
    assert not restarted.status(None)["configured"]

    restarted.replace(restarted_sid, SECOND_KEY)
    assert restarted.acquire(restarted_sid) == SECOND_KEY
    restarted.clear(restarted_sid)
    assert not list(storage.root.iterdir())
    assert not SessionVault(restarted_sessions, persistent=storage).status(restarted_sid)["configured"]


def test_memory_only_override_does_not_replace_the_encrypted_key(storage):
    sessions = Sessions()
    sid, _ = sessions.issue()
    other, _ = sessions.issue()
    vault = SessionVault(sessions, persistent=storage)
    vault.replace(sid, KEY)
    vault.replace(sid, SECOND_KEY, persist=False)
    assert vault.acquire(sid) == SECOND_KEY
    assert vault.acquire(other) == KEY
    vault.clear(sid)
    assert not vault.status(other)["configured"]
