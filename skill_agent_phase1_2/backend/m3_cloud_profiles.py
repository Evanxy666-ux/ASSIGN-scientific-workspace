"""Persist cloud connection metadata and keep credentials in the local DPAPI vault."""
import os
from typing import Literal
from uuid import UUID, uuid4

import asyncssh
from fastapi import APIRouter, HTTPException
from fastapi.routing import APIRoute
from pydantic import Field, SecretStr

from .db import json_value, serializable
from .dpapi_vault import DPAPIVault, VaultError
from .m3_ssh_client import RunnerTransport, connect, fingerprint, host_key, parse_target, remote_path
from .models import StrictModel


class CloudRoute(APIRoute):
    def get_route_handler(self):
        route = super().get_route_handler()

        async def safe_route(request):
            try:
                return await route(request)
            except (ValueError, VaultError, OSError, asyncssh.Error) as error:
                code = str(error)
                if code.startswith("M3_") and code.replace("_", "").isalnum() and len(code) <= 100:
                    raise HTTPException(409, code) from None
                raise HTTPException(503, "M3_CLOUD_CONNECTION_OR_INPUT_UNAVAILABLE") from None

        return safe_route


class ProfileInput(StrictModel):
    name: str = Field(min_length=1, max_length=80)
    address: str = Field(min_length=3, max_length=320)
    auth_kind: Literal["PASSWORD", "PRIVATE_KEY"]
    credential: SecretStr = Field(min_length=1, max_length=5300)
    work_dir: str = Field(max_length=220)
    python_path: str = Field(default="/usr/bin/python3", max_length=220)
    d2_overlay_dir: str | None = Field(default=None, max_length=220)


class TrustInput(StrictModel):
    fingerprint: str = Field(pattern=r"^SHA256:[A-Za-z0-9+/]{43}=?$")


class ConfirmBootstrap(StrictModel):
    confirmed: Literal[True]


def key_vault(ref):
    root = os.environ.get("ASSIGN_SECRETS_ROOT")
    if not root:
        raise ValueError("M3_LOCAL_VAULT_REQUIRED")
    return DPAPIVault(root, filename="cloud-profile-" + str(UUID(ref)) + ".dpapi")


def secret_for(profile):
    record = key_vault(profile["secret_ref"]).read()
    if not record:
        raise ValueError("M3_SSH_CREDENTIAL_UNAVAILABLE")
    return record["key"]


def lock_profile(conn, profile_id):
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("M3_PROFILE_" + str(profile_id),))


def retire_profile(conn, profile_id, *, delete):
    lock_profile(conn, profile_id)
    profile = profile_by_id(conn, profile_id)
    histories = conn.execute(
        """SELECT status FROM m3_cloud_boltz_plan WHERE server_profile_id=%s""", (profile_id,)
    ).fetchall()
    if any(row["status"] in {"APPROVED", "MSA_FREEZING", "RUNNING"} for row in histories):
        raise HTTPException(409, "M3_CLOUD_SERVER_BUSY")
    if delete and histories:
        raise HTTPException(409, "M3_PROFILE_HAS_PLAN_HISTORY")
    key_vault(profile["secret_ref"]).clear()
    if delete:
        conn.execute("DELETE FROM m3_cloud_server_profile WHERE id=%s", (profile_id,))
    else:
        conn.execute(
            """UPDATE m3_cloud_server_profile SET last_probe_json=NULL, last_probed_at=NULL,
               profile_revision=profile_revision+1, updated_at=now() WHERE id=%s""", (profile_id,)
        )
    return {"status": "DELETED" if delete else "CREDENTIAL_CLEARED"}


def profile_by_id(conn, profile_id):
    row = conn.execute("SELECT * FROM m3_cloud_server_profile WHERE id=%s", (profile_id,)).fetchone()
    if not row:
        raise HTTPException(404, "M3_PROFILE_NOT_FOUND")
    return row


def view(profile):
    return serializable({key: value for key, value in profile.items() if key != "secret_ref"})


def router(db, *, on_change=lambda: None):
    api = APIRouter(prefix="/api/v1/m3/cloud-profiles", route_class=CloudRoute)

    @api.get("")
    def profiles():
        with db.transaction() as conn:
            return [view(row) for row in conn.execute("SELECT * FROM m3_cloud_server_profile ORDER BY name").fetchall()]

    @api.post("")
    def create(body: ProfileInput):
        address = parse_target(body.address)
        work = remote_path(body.work_dir)
        python = remote_path(body.python_path)
        overlay = remote_path(body.d2_overlay_dir) if body.d2_overlay_dir else None
        profile_id = uuid4()
        vault = key_vault(str(profile_id))
        if body.auth_kind == "PRIVATE_KEY":
            asyncssh.import_private_key(body.credential.get_secret_value())
        try:
            with db.transaction() as conn:
                row = conn.execute(
                    """INSERT INTO m3_cloud_server_profile
                       (id,name,host,port,username,auth_kind,secret_ref,remote_work_dir,remote_python_hint,remote_d2_overlay_dir)
                       VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (name) DO NOTHING RETURNING *""",
                    (profile_id, body.name, address["host"], address["port"], address["username"],
                     body.auth_kind, str(profile_id), work, python, overlay),
                ).fetchone()
                if not row:
                    raise HTTPException(409, "M3_PROFILE_NAME_EXISTS")
                vault.save(body.credential.get_secret_value())
        except VaultError:
            raise HTTPException(503, "M3_LOCAL_VAULT_UNAVAILABLE") from None
        return view(row)

    @api.delete("/{profile_id}")
    def delete_profile(profile_id: UUID):
        with db.transaction() as conn:
            result = retire_profile(conn, profile_id, delete=True)
        on_change()
        return result

    @api.post("/{profile_id}/clear-credential")
    def clear_credential(profile_id: UUID):
        with db.transaction() as conn:
            result = retire_profile(conn, profile_id, delete=False)
        on_change()
        return result

    @api.get("/{profile_id}/host-key")
    async def get_fingerprint(profile_id: UUID):
        with db.transaction() as conn:
            profile = profile_by_id(conn, profile_id)
        offered = fingerprint(await host_key(profile))
        return {"fingerprint": offered, "existing": profile["host_key_fingerprint"]}

    @api.post("/{profile_id}/trust")
    async def trust(profile_id: UUID, body: TrustInput):
        with db.transaction() as conn:
            profile = profile_by_id(conn, profile_id)
        if fingerprint(await host_key(profile)) != body.fingerprint:
            raise HTTPException(409, "M3_SSH_HOST_KEY_CHANGED")
        with db.transaction() as conn:
            row = conn.execute(
                """UPDATE m3_cloud_server_profile SET host_key_fingerprint=%s,
                     profile_revision=profile_revision+1, updated_at=now()
                   WHERE id=%s AND host_key_fingerprint IS NULL RETURNING *""",
                (body.fingerprint, profile_id),
            ).fetchone()
            if not row:
                raise HTTPException(409, "M3_SSH_RESET_FINGERPRINT_REQUIRED")
        return view(row)

    @api.post("/{profile_id}/reset-trust")
    def reset(profile_id: UUID):
        with db.transaction() as conn:
            lock_profile(conn, profile_id)
            if conn.execute("""SELECT 1 FROM m3_cloud_boltz_plan WHERE server_profile_id=%s
                               AND status IN ('APPROVED','MSA_FREEZING','RUNNING')""", (profile_id,)).fetchone():
                raise HTTPException(409, "M3_CLOUD_SERVER_BUSY")
            profile_by_id(conn, profile_id)
            row = conn.execute(
                """UPDATE m3_cloud_server_profile SET host_key_fingerprint=NULL, last_probe_json=NULL,
                     last_probed_at=NULL, profile_revision=profile_revision+1, updated_at=now()
                   WHERE id=%s RETURNING *""", (profile_id,),
            ).fetchone()
        on_change()
        return view(row)

    async def remote(profile_id, action, approved=False, sync=False):
        with db.transaction() as conn:
            profile = profile_by_id(conn, profile_id)
        async with connect(profile, secret_for(profile)) as session:
            transport = RunnerTransport(session, profile)
            result = await transport.command(action, approved=approved)
            from ..scientific.m2_d2_package import input_provider
            provider = input_provider()
            if not provider or result.get("boltz_source_sha256") != provider["parser_source_hashes"]:
                result["status"] = "UNVERIFIED"
                result.setdefault("unverified_reasons", []).append("BOLTZ_SOURCE_PIN_MISMATCH")
            overlay = (await transport.inspect_d2_overlay(profile, result, sync=True) if sync
                       else await transport.inspect_d2_overlay(profile, result))
            result["d2_overlay"] = result["d2"] = overlay
        with db.transaction() as conn:
            changed = conn.execute(
                """UPDATE m3_cloud_server_profile SET last_probe_json=%s,
                     last_probed_at=now(), updated_at=now() WHERE id=%s AND profile_revision=%s""",
                (json_value(result), profile_id, profile["profile_revision"]),
            ).rowcount
            if not changed:
                raise HTTPException(409, "M3_CLOUD_PROFILE_CHANGED")
        on_change()
        return result

    @api.post("/{profile_id}/sync-d2-overlay")
    async def sync_d2(profile_id: UUID):
        return await remote(profile_id, "probe", sync=True)

    @api.post("/{profile_id}/probe")
    async def probe(profile_id: UUID):
        return await remote(profile_id, "probe")

    @api.post("/{profile_id}/bootstrap")
    async def bootstrap(profile_id: UUID, body: ConfirmBootstrap):
        return await remote(profile_id, "bootstrap", approved=body.confirmed)

    return api
