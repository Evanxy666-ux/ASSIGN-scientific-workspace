"""Only fixed, audited local versions can become append-only source authorities."""
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict

from .db import json_value, serializable
from ..scientific.source_authority import CURRENT_AUTHORITY_ID, load_authority, verify_authority
from ..scientific.contracts import digest


class AuthorityRegistration(BaseModel):
    model_config = ConfigDict(extra='forbid')
    version_id: str


def register_authority(conn, version_id=CURRENT_AUTHORITY_ID):
    record = load_authority(version_id)
    if version_id == CURRENT_AUTHORITY_ID:
        verify_authority(record)
    predecessor = record.get('predecessor_version_id')
    if predecessor:
        register_authority(conn, predecessor)
    conn.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', ('source-authority:' + version_id,))
    existing = conn.execute('SELECT * FROM source_authority_versions WHERE version_id=%s', (version_id,)).fetchone()
    if existing:
        if existing['payload'] != record or existing['authority_sha256'] != record['authority_sha256']:
            raise ValueError('IMMUTABLE_SOURCE_AUTHORITY_CONFLICT')
        return existing
    return conn.execute('''INSERT INTO source_authority_versions(version_id,authority_sha256,predecessor_version_id,status,payload)
        VALUES(%s,%s,%s,'APPROVED',%s) RETURNING *''',
        (version_id, record['authority_sha256'], predecessor, json_value(record))).fetchone()


def registered_authority(conn, version_id):
    row = conn.execute('SELECT * FROM source_authority_versions WHERE version_id=%s', (version_id,)).fetchone()
    if not row:
        raise ValueError('SOURCE_AUTHORITY_VERSION_NOT_REGISTERED')
    if digest({k: v for k, v in row['payload'].items() if k != 'authority_sha256'}) != row['authority_sha256']:
        raise ValueError('SOURCE_AUTHORITY_INTEGRITY_FAILURE')
    if row['payload'] != load_authority(version_id):
        raise ValueError('SOURCE_AUTHORITY_CATALOG_CONFLICT')
    return row


def create_source_authority_router(db, mutate):
    router = APIRouter(prefix='/api/v1')

    @router.get('/source-authorities')
    def listing():
        with db.transaction() as conn:
            return {'items': serializable(conn.execute('SELECT * FROM source_authority_versions ORDER BY created_at,version_id').fetchall()),
                    'approved_catalog_version': CURRENT_AUTHORITY_ID, 'automatic_snapshot_repin': False}

    @router.post('/source-authorities/register')
    async def register(body: AuthorityRegistration, request: Request):
        def perform(conn):
            try:
                return serializable(register_authority(conn, body.version_id))
            except (ValueError, OSError) as error:
                raise HTTPException(409, str(error)) from None
        return await mutate(request, perform, offload=True)

    return router
