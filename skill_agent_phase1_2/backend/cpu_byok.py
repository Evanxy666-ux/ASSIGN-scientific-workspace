"""Local session-scoped credential custody. Secrets never enter the workflow database."""
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
import re
import threading
import time

from fastapi import APIRouter, HTTPException, Request

from .security import COOKIE
from ..providers.deepseek_byok import DEFAULT_MODEL, MODELS

KEY_RE = re.compile(r"sk-[A-Za-z0-9_-]{12,252}\Z")
IDLE_SECONDS = 30 * 60


@dataclass(repr=False)
class Credential:
    value: str
    expiry: float


class SessionVault:
    def __init__(self, sessions):
        self.sessions = sessions
        self.lock = threading.Lock()
        self.entries = {}

    def _purge(self, now):
        for sid, entry in list(self.entries.items()):
            if entry.expiry <= now or not self.sessions.get(sid):
                del self.entries[sid]

    def replace(self, sid, key):
        now = time.monotonic()
        with self.lock:
            self._purge(now)
            if not self.sessions.get(sid):
                raise HTTPException(401, "LOCAL_SESSION_REQUIRED")
            self.entries[sid] = Credential(key, min(self.sessions.entries[sid][1], now + IDLE_SECONDS))

    def status(self, sid):
        now = time.monotonic()
        with self.lock:
            self._purge(now)
            entry = self.entries.get(sid)
            expiry = datetime.fromtimestamp(time.time() + entry.expiry - now, timezone.utc).isoformat() if entry else None
        return {"configured": entry is not None, "expires_at": expiry, "models": list(MODELS),
                "default_model": DEFAULT_MODEL}

    def acquire(self, sid):
        now = time.monotonic()
        with self.lock:
            self._purge(now)
            entry = self.entries.get(sid)
            if not entry:
                raise HTTPException(409, "BYOK_KEY_REQUIRED")
            entry.expiry = min(self.sessions.entries[sid][1], now + IDLE_SECONDS)
            return entry.value

    def cleanup(self):
        with self.lock:
            self._purge(time.monotonic())

    def shutdown(self):
        with self.lock:
            self.entries.clear()

    def clear(self, sid):
        with self.lock:
            self.entries.pop(sid, None)


def router(vault,db=None):
    api = APIRouter(prefix="/api/v1/providers/deepseek")

    def session_status(sid):
        result=vault.status(sid)
        if db is not None and os.getenv("ASSIGN_AGENT_AUTH_MODE")=="local-byok":
            from .cny_ledger import summary
            with db.transaction() as conn:
                result["cny_budget"]=summary(conn)
        return result

    @api.get("/status")
    def status(request: Request):
        return session_status(request.cookies.get(COOKIE))

    @api.post("/configure")
    async def configure(request: Request):
        # Manual validation keeps secret inputs out of FastAPI/Pydantic's 422 response.
        raw = await request.body()
        if len(raw) > 1024 or request.headers.get("content-type","").split(";")[0] != "application/json":
            raise HTTPException(422, "BYOK_KEY_FORMAT")
        try:
            body = json.loads(raw)
        except (ValueError, UnicodeError):
            raise HTTPException(422, "BYOK_KEY_FORMAT") from None
        if not isinstance(body, dict) or set(body) != {"key"} or not isinstance(body["key"], str) or not KEY_RE.fullmatch(body["key"]):
            raise HTTPException(422, "BYOK_KEY_FORMAT")
        sid = request.cookies.get(COOKIE)
        vault.replace(sid, body["key"])
        return session_status(sid)

    @api.post("/clear")
    def clear(request: Request):
        sid = request.cookies.get(COOKIE)
        vault.clear(sid)
        return session_status(sid)

    return api
