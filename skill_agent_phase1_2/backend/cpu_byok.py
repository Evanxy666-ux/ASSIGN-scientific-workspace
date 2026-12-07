"""Credential custody for local ASSIGN sessions and the Windows account vault."""
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
import re
import threading
import time

from fastapi import APIRouter, HTTPException, Request

from .dpapi_vault import DPAPIVault, VaultError
from .security import COOKIE
from ..providers.deepseek_byok import DEFAULT_MODEL, MODELS

KEY_RE = re.compile(r"sk-[A-Za-z0-9_-]{12,252}\Z")
IDLE_SECONDS = 30 * 60


@dataclass(repr=False)
class Credential:
    value: str
    expiry: float


class SessionVault:
    def __init__(self, sessions, persistent=None):
        self.sessions = sessions
        self.persistent = persistent
        self.lock = threading.Lock()
        self.entries = {}

    def _purge(self, now):
        for sid, entry in list(self.entries.items()):
            if entry.expiry <= now or not self.sessions.get(sid):
                del self.entries[sid]

    def _saved(self, sid):
        if self.persistent is None or not self.sessions.get(sid):
            return None
        try:
            record = self.persistent.read()
            if record and not KEY_RE.fullmatch(record["key"]):
                raise VaultError("INVALID_LOCAL_SECRET")
            return record
        except VaultError:
            raise HTTPException(503, "BYOK_LOCAL_VAULT_UNAVAILABLE") from None

    def replace(self, sid, key, *, persist=True):
        now = time.monotonic()
        with self.lock:
            self._purge(now)
            if not self.sessions.get(sid):
                raise HTTPException(401, "LOCAL_SESSION_REQUIRED")
            if persist and self.persistent is not None:
                try:
                    self.persistent.save(key)
                except VaultError:
                    raise HTTPException(503, "BYOK_LOCAL_VAULT_UNAVAILABLE") from None
                self.entries.clear()
                return
            self.entries[sid] = Credential(key, min(self.sessions.entries[sid][1], now + IDLE_SECONDS))

    def status(self, sid):
        now = time.monotonic()
        with self.lock:
            self._purge(now)
            entry = self.entries.get(sid)
            record = None if entry else self._saved(sid)
            expiry = datetime.fromtimestamp(
                time.time() + entry.expiry - now, timezone.utc,
            ).isoformat() if entry else None
            return {
                "configured": entry is not None or record is not None,
                "expires_at": expiry,
                "models": list(MODELS),
                "default_model": DEFAULT_MODEL,
                "storage_mode": (
                    "SESSION_MEMORY" if entry or self.persistent is None else "LOCAL_DPAPI_PERSISTENT"
                ),
                "key_mask": "sk-••••" + record["key"][-4:] if record else None,
                "saved_at": record["saved_at"] if record else None,
            }

    def acquire(self, sid):
        now = time.monotonic()
        with self.lock:
            self._purge(now)
            entry = self.entries.get(sid)
            if entry:
                entry.expiry = min(self.sessions.entries[sid][1], now + IDLE_SECONDS)
                return entry.value
            record = self._saved(sid)
            if record:
                return record["key"]
            raise HTTPException(409, "BYOK_KEY_REQUIRED")

    def cleanup(self):
        with self.lock:
            self._purge(time.monotonic())

    def shutdown(self):
        with self.lock:
            self.entries.clear()

    def clear(self, sid):
        with self.lock:
            if not self.sessions.get(sid):
                raise HTTPException(401, "LOCAL_SESSION_REQUIRED")
            if self.persistent is not None:
                try:
                    self.persistent.clear()
                except VaultError:
                    raise HTTPException(503, "BYOK_LOCAL_VAULT_UNAVAILABLE") from None
                self.entries.clear()
            else:
                self.entries.pop(sid, None)


def router(vault, db=None):
    api = APIRouter(prefix="/api/v1/providers/deepseek")

    def session_status(sid):
        result = vault.status(sid)
        if db is not None and os.getenv("ASSIGN_AGENT_AUTH_MODE") == "local-byok":
            from .cny_ledger import summary
            with db.transaction() as conn:
                result["cny_budget"] = summary(conn)
        return result

    @api.get("/status")
    def status(request: Request):
        return session_status(request.cookies.get(COOKIE))

    @api.post("/configure")
    async def configure(request: Request):
        # Manual validation keeps secret inputs out of FastAPI validation output.
        raw = await request.body()
        if len(raw) > 1024 or request.headers.get("content-type", "").split(";")[0] != "application/json":
            raise HTTPException(422, "BYOK_KEY_FORMAT")
        try:
            body = json.loads(raw)
        except (ValueError, UnicodeError):
            raise HTTPException(422, "BYOK_KEY_FORMAT") from None
        if (
            not isinstance(body, dict) or not set(body) <= {"key", "persist"}
            or not isinstance(body.get("key"), str)
            or not isinstance(body.get("persist", True), bool)
            or not KEY_RE.fullmatch(body["key"])
        ):
            raise HTTPException(422, "BYOK_KEY_FORMAT")
        sid = request.cookies.get(COOKIE)
        vault.replace(sid, body["key"], persist=body.get("persist", True))
        return session_status(sid)

    @api.post("/clear")
    def clear(request: Request):
        sid = request.cookies.get(COOKIE)
        vault.clear(sid)
        return session_status(sid)

    return api
