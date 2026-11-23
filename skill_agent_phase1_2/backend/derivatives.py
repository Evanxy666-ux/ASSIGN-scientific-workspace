"""Repository for server-validated derivative records; no public authority flags."""
from .db import json_value
from ..scientific.derivative_registry import DerivativeRegistry
from ..scientific.contracts import digest

class PostgresDerivativeRepository:
    def __init__(self,db,research_id):self.db,self.research_id=db,research_id
    def get(self,record_id):
        with self.db.transaction() as conn:
            row=conn.execute('SELECT payload FROM derivative_records WHERE id=%s AND research_id=%s',(record_id,self.research_id)).fetchone()
            return row['payload'] if row else None
    def insert_immutable(self,record_id,record):
        with self.db.transaction() as conn:
            conn.execute('INSERT INTO derivative_records(id,research_id,payload) VALUES(%s,%s,%s) ON CONFLICT DO NOTHING',(record_id,self.research_id,json_value(record)))
            old=conn.execute('SELECT research_id,payload FROM derivative_records WHERE id=%s',(record_id,)).fetchone()
            if str(old['research_id'])!=str(self.research_id) or digest(old['payload'])!=digest(record):raise ValueError('IMMUTABLE_DERIVATIVE_CONFLICT')

class PostgresIdentityRegistry(DerivativeRegistry):
    """Legacy and batch entry points share one identity lock and claim table."""
    def register(self,parent,proposal,validation=None):
        from ..scientific.derivative_registry import derivative_record
        requested=derivative_record(parent,proposal,validation)
        with self.repository.db.transaction() as conn:
            old=conn.execute('SELECT payload FROM derivative_records WHERE id=%s AND research_id=%s',
                (requested['derivative_record_id'],self.repository.research_id)).fetchone()
            if old:
                if old['payload']!=requested:raise ValueError('IMMUTABLE_DERIVATIVE_CONFLICT')
                return {'record':old['payload'],'duplicate':True}
            result=register_unique_batch(conn,self.repository.research_id,None,parent,proposal,validation)
            return {'record':result['record'],'duplicate':result['duplicate_identity']}


def registry(db,research_id):return PostgresIdentityRegistry(PostgresDerivativeRepository(db,research_id))


def register_unique_batch(conn, research_id, batch_id, parent, proposal, validation, *, conditional_execution=None):
    """Retain every attempt while claiming new molecular identity atomically.

    The proposal-specific record hash is not an identity uniqueness key. Check
    older registry payloads and all registered input molecules under the same
    identity lock before recording a new claim.
    """
    from ..scientific.derivative_registry import derivative_record
    record = derivative_record(parent, proposal, validation)
    batch = None
    if batch_id is not None:
        from .syncraft_batch import get_batch, need
        batch = get_batch(conn, batch_id)
        stored = batch['contract'].get('conditional_execution')
        need(conditional_execution is None or conditional_execution == stored,
             'CONDITIONAL_DERIVATIVE_PROVENANCE_DRIFT')
        conditional_execution = stored
    if conditional_execution is not None:
        # Verify provenance against the immutable batch, before the record hash.
        from copy import deepcopy
        from .syncraft_batch import get_batch, need
        from .conditional_batch import scope_guard
        scope_guard(conn, batch)
        need(str(batch['research_id']) == str(research_id)
             and conditional_execution == batch['contract'].get('conditional_execution'),
             'CONDITIONAL_DERIVATIVE_PROVENANCE_DRIFT')
        record['conditional_execution'] = deepcopy(conditional_execution)
        stereo = (validation or {}).get('source_stereo_preservation') or {}
        if stereo.get('status') != 'PASS' or stereo.get('scope') != 'ALL_SOURCE_DEFINED_STEREO_PRESERVED':
            record['status'] = 'HOLD'
    product = record.get('product_identity') or {}
    identity_hash = product.get('identity_hash')
    full_key = product.get('full_inchikey')
    accepted = record['status'] == 'QUALIFIED_FOR_EVALUATION'
    duplicate = False
    if accepted:
        # All writers share this identity lock. Conditional novelty spans the
        # registered history across researches without exposing those records.
        conn.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',
                     ('derivative-global-identity:'+str(full_key or identity_hash),))
        conn.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', ('derivative-identity:'+str(research_id)+':'+str(full_key or identity_hash),))
        duplicate = identity_hash == parent['identity_hash'] or bool(full_key and full_key==parent.get('full_inchikey')) or bool(conn.execute('''
            SELECT 1 FROM derivative_records WHERE (%s OR research_id=%s) AND
              (payload->'product_identity'->>'identity_hash'=%s OR payload->'product_identity'->>'full_inchikey'=%s)
            AND payload->>'status'='QUALIFIED_FOR_EVALUATION'
            UNION ALL SELECT 1 FROM molecules m JOIN input_batches b ON b.id=m.batch_id
              WHERE (%s OR b.research_id=%s) AND (m.identity->>'identity_hash'=%s OR m.identity->>'full_inchikey'=%s)
              AND NOT EXISTS(SELECT 1 FROM runs r WHERE r.input_batch_id=b.id AND r.parameters->>'catalog_candidates_only'='true')
            UNION ALL SELECT 1 FROM derivative_identity_claims WHERE (%s OR research_id=%s) AND identity_hash=%s LIMIT 1''',
            (conditional_execution is not None,research_id,identity_hash,full_key,
             conditional_execution is not None,research_id,identity_hash,full_key,
             conditional_execution is not None,research_id,identity_hash)).fetchone())
        if duplicate:
            record['status'] = 'DUPLICATE_IDENTITY'
            accepted = False
    if batch_id is not None:
        record.update(batch_id=str(batch_id), identity_novel=accepted)
    record['derivative_record_id'] = 'derivative-'+digest({k:v for k,v in record.items() if k!='derivative_record_id'})
    conn.execute('INSERT INTO derivative_records(id,research_id,payload) VALUES(%s,%s,%s) ON CONFLICT DO NOTHING',
        (record['derivative_record_id'],research_id,json_value(record)))
    old = conn.execute('SELECT payload FROM derivative_records WHERE id=%s',(record['derivative_record_id'],)).fetchone()
    if old['payload'] != record:
        raise ValueError('IMMUTABLE_DERIVATIVE_CONFLICT')
    if accepted:
        conn.execute('INSERT INTO derivative_identity_claims(research_id,identity_hash,derivative_record_id,batch_id) VALUES(%s,%s,%s,%s)',
            (research_id,identity_hash,record['derivative_record_id'],batch_id))
    return {'record':record,'accepted':accepted,'duplicate_identity':duplicate}
