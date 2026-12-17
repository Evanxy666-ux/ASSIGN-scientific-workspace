"""Manage labels and navigation for immutable scientific research identities."""
import unicodedata
from difflib import SequenceMatcher
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import Field

from .db import new_id
from .models import StrictModel

FIELDS = ('display_name','species','target_name','objective','description','archived')
PROJECTION = """SELECT r.id,r.name,r.target_accession,r.created_at,
    COALESCE(m.display_name,r.name) display_name,COALESCE(m.species,'') species,
    COALESCE(m.target_name,'') target_name,COALESCE(m.objective,'') objective,
    COALESCE(m.description,'') description,COALESCE(m.archived,false) archived,
    COALESCE(m.revision,0) revision,COALESCE(m.updated_at,r.created_at) updated_at
    FROM researches r LEFT JOIN research_metadata m ON m.research_id=r.id"""


class MetadataUpdate(StrictModel):
    revision: int = Field(ge=0, strict=True)
    display_name: str | None = Field(default=None,min_length=1,max_length=160)
    species: str | None = Field(default=None,max_length=160)
    target_name: str | None = Field(default=None,max_length=160)
    objective: str | None = Field(default=None,max_length=2000)
    description: str | None = Field(default=None,max_length=4000)
    archived: bool | None = Field(default=None,strict=True)


def available(conn):
    # Existing 0027/0033 readers remain usable before the paired migration.
    return bool(conn.execute("SELECT to_regclass('research_metadata') AS relation").fetchone()['relation'])


def require_management(conn):
    if not available(conn):
        raise HTTPException(409,'RESEARCH_MANAGEMENT_MIGRATION_REQUIRED')


def summary(conn,include_archived):
    from .research_task_views import ATTEMPT_JOIN,workflow
    rows=conn.execute("""
        WITH base AS ("""+PROJECTION+"""), run_stats AS (
            SELECT research_id,count(*) runs,bool_or(status IN ('RUNNING','QUEUED','WAITING_EXTERNAL','WAITING_PROVIDER')) active,
                bool_or(status IN ('AWAITING_APPROVAL','WAITING_APPROVAL','PAUSED','HOLD','BLOCKED','FAILED','NEEDS_REVIEW')) needs,
                bool_or(status='COMPLETED') finished,
                bool_or(status IN ('FAILED','PAUSED','NEEDS_REVIEW','BLOCKED') OR desired_state='PAUSED') interrupted,
                max(updated_at) last_activity FROM runs GROUP BY research_id
        ), sources AS (
            SELECT research_id,bool_or(kind IN ('RAW_CSV','RAW_CSV_BYTES','SCREENING_DRAFT','MOLECULES')) raw,
                bool_or(kind='DRUGCLIP' AND metadata ? 'source_input_id') confirmed,
                max(created_at) last_activity FROM input_batches GROUP BY research_id
        ), identities AS (
            SELECT b.research_id,count(DISTINCT cb.identity_hash) registered FROM input_batches b
            JOIN molecules m ON m.batch_id=b.id JOIN source_chemical_bindings cb ON cb.source_record_id=m.source_record_id
            JOIN chemical_entities ce ON ce.identity_hash=cb.identity_hash AND ce.full_inchikey=m.identity->>'full_inchikey'
            WHERE cb.status='REGISTERED' AND m.identity_status='REGISTERED_AS_REPRESENTED'
              AND cb.identity_hash=m.identity->>'identity_hash' GROUP BY b.research_id
        ), nodes AS (
            SELECT r.research_id,count(*) FILTER(WHERE t.status='RUNNING' OR a.state='RUNNING') running,
              count(*) FILTER(WHERE t.status IN ('HOLD','FAILED','BLOCKED','NEEDS_REVIEW')) attention,
              count(DISTINCT t.result->'binding'->>'job_id') FILTER(WHERE t.kind='qc' AND t.status='COMPLETED'
                AND t.result->>'scientific_status'='ELIGIBLE' AND EXISTS(SELECT 1 FROM artifacts a
                  WHERE a.id::text=t.result->>'artifact_id' AND a.run_id=t.run_id AND a.execution_id=t.execution_id
                    AND a.kind='SCIENTIFIC_NODE_RESULT')) qualified
            FROM tasks t JOIN runs r ON r.id=t.run_id
            LEFT JOIN external_jobs e ON e.task_id=t.id AND e.provider='CLOUD_BOLTZ'
            """+ATTEMPT_JOIN+""" GROUP BY r.research_id
        ), results AS (
            SELECT r.research_id FROM literature_results l JOIN runs r ON r.id=l.run_id
              WHERE l.payload->>'retrieval_status'='PARTIAL'
            UNION SELECT research_id FROM candidate_prospective_screenings WHERE payload->'result'->>'status'='PARTIAL'
        ), final_reports AS (
            SELECT research_id FROM portfolio_reports UNION
            SELECT r.research_id FROM artifacts a JOIN runs r ON r.id=a.run_id WHERE a.kind='PROSPECTIVE_EVIDENCE_PACKAGE'
        )
        SELECT b.*,coalesce(i.registered,0) registered_molecule_count,coalesce(n.qualified,0) completed_prediction_count,
          coalesce(n.running,0) running_task_count,coalesce(n.attention,0) needs_attention_count,
          greatest(b.updated_at,rs.last_activity,s.last_activity) last_activity_at,array_remove(ARRAY[
          CASE WHEN rs.runs IS NULL AND NOT coalesce(s.raw OR s.confirmed,false) THEN 'NOT_STARTED' END,
          CASE WHEN rs.active OR (s.raw OR s.confirmed) AND fr.research_id IS NULL THEN 'IN_PROGRESS' END,
          CASE WHEN rs.needs OR s.raw AND NOT s.confirmed OR EXISTS
            (SELECT 1 FROM approvals a JOIN runs r ON r.id=a.run_id WHERE r.research_id=b.id AND a.status='PENDING')
            THEN 'NEEDS_ACTION' END,
          CASE WHEN p.research_id IS NOT NULL OR rs.finished AND fr.research_id IS NULL THEN 'PARTIAL' END,
          CASE WHEN fr.research_id IS NOT NULL THEN 'PARTIAL' END,
          CASE WHEN n.running>0 THEN 'RUNNING' END,
          CASE WHEN rs.interrupted THEN 'FAILED_OR_PAUSED' END,
          CASE WHEN coalesce(n.qualified,0)=0 THEN 'NO_PREDICTIONS' END,
          CASE WHEN b.archived THEN 'ARCHIVED' END],NULL) study_filters
        FROM base b LEFT JOIN run_stats rs ON rs.research_id=b.id LEFT JOIN sources s ON s.research_id=b.id
        LEFT JOIN results p ON p.research_id=b.id LEFT JOIN final_reports fr ON fr.research_id=b.id
        LEFT JOIN identities i ON i.research_id=b.id LEFT JOIN nodes n ON n.research_id=b.id
        WHERE %s OR NOT b.archived ORDER BY b.created_at DESC,b.id DESC""",(include_archived,)).fetchall()
    for row in rows:
        stages=workflow(conn,row['id'])['stages']
        row['next_action']=next((s for s in stages if s['current']),None)
        flags=set(row['study_filters'])
        if row['next_action'] is None and stages[-1]['state']=='COMPLETE' and not flags.intersection(
                {'NEEDS_ACTION','RUNNING','FAILED_OR_PAUSED'}):
            flags.difference_update({'PARTIAL','IN_PROGRESS'})
            flags.add('COMPLETED')
        row['study_filters']=sorted(flags)
    return {'items':rows}


def lookup(conn,rid,*,lock=False):
    # Metadata resides in a separate, optional row. A join snapshot taken before
    # waiting on the base lock could otherwise miss a concurrent metadata update.
    if lock:
        conn.execute("SELECT id FROM researches WHERE id=%s FOR UPDATE",(rid,)).fetchone()
    row=conn.execute(PROJECTION+" WHERE r.id=%s",(rid,)).fetchone()
    if not row:
        raise HTTPException(404,'RESEARCH_NOT_FOUND')
    return row


def name_key(value):
    return ' '.join(unicodedata.normalize('NFKC',value).casefold().split())


def match_reason(requested,stored):
    if requested==stored:
        return 'EXACT'
    # Punctuation/space variations of the same label, or a close spelling
    # variation of a substantial name, are advisory matches within one target.
    left=''.join(c for c in requested if c.isalnum())
    right=''.join(c for c in stored if c.isalnum())
    if left and (left==right or (min(len(left),len(right))>=6 and
            SequenceMatcher(None,left,right,autojunk=False).ratio()>=0.88)):
        return 'SIMILAR'
    return None


def event(conn,rid,kind,revision,fields):
    conn.execute("""INSERT INTO research_management_events(research_id,kind,revision,fields)
                    VALUES (%s,%s,%s,%s)""",(rid,kind,revision,fields))


def create(conn,body):
    if not available(conn):
        if body.model_fields_set-{'name','target_accession'}:
            raise HTTPException(409,'RESEARCH_MANAGEMENT_MIGRATION_REQUIRED')
        return conn.execute('INSERT INTO researches(id,name,target_accession) VALUES(%s,%s,%s) RETURNING *',
                            (new_id(),body.name,body.target_accession)).fetchone()
    accession=body.target_accession.upper()
    normalized=name_key(body.name)
    conn.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',
                 ('research-name:'+accession,))
    matches=[]
    for row in conn.execute(PROJECTION+" WHERE upper(r.target_accession)=%s ORDER BY r.created_at,r.id",(accession,)).fetchall():
        reasons=[match_reason(normalized,name_key(row[k])) for k in ('name','display_name')]
        if any(reasons):
            matches.append(dict(row,match_reason='EXACT' if 'EXACT' in reasons else 'SIMILAR'))
    choices=[{k:str(r[k]) if k=='id' else r[k] for k in ('id','name','display_name','target_accession','archived','match_reason')} for r in matches]
    if body.existing_research_id and body.duplicate_action!='continue':
        raise HTTPException(422,'EXISTING_RESEARCH_REQUIRES_CONTINUE')
    if body.duplicate_action=='continue':
        if body.existing_research_id:
            matches=[r for r in matches if r['id']==body.existing_research_id]
        if len(matches)!=1 or (matches[0]['match_reason']=='SIMILAR' and not body.existing_research_id):
            raise HTTPException(409,{'code':'RESEARCH_CONTINUE_MATCH_REQUIRED','matches':choices})
        row=lookup(conn,matches[0]['id'],lock=True)
        event(conn,row['id'],'RESEARCH_CONTINUED',row['revision'],[])
        return {**row,'action':'CONTINUED'}
    if matches and body.duplicate_action!='create_separate':
        raise HTTPException(409,{'code':'RESEARCH_NAME_TARGET_MATCH','matches':choices})
    rid=new_id()
    conn.execute('INSERT INTO researches(id,name,target_accession) VALUES(%s,%s,%s)',(rid,body.name,accession))
    conn.execute("""INSERT INTO research_metadata
        (research_id,display_name,species,target_name,objective,description,revision)
        VALUES(%s,%s,%s,%s,%s,%s,1)""",(rid,body.display_name or body.name,body.species,
                                        body.target_name,body.objective,body.description))
    event(conn,rid,'RESEARCH_CREATED',1,sorted(body.model_fields_set.intersection(FIELDS)))
    return {**lookup(conn,rid),'action':'CREATED'}


def update(conn,rid,body):
    require_management(conn)
    row=lookup(conn,rid,lock=True)
    changes=body.model_dump(exclude_unset=True,exclude={'revision'})
    if not changes or any(v is None for v in changes.values()):
        raise HTTPException(422,'RESEARCH_METADATA_FIELDS_REQUIRED')
    if row['revision']!=body.revision:
        raise HTTPException(409,'RESEARCH_METADATA_REVISION_CHANGED')
    changed=sorted(k for k,v in changes.items() if row[k]!=v)
    if not changed:
        return row
    values={**row,**changes}
    conn.execute("""INSERT INTO research_metadata
        (research_id,display_name,species,target_name,objective,description,archived,revision)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(research_id) DO UPDATE SET
        display_name=excluded.display_name,species=excluded.species,target_name=excluded.target_name,
        objective=excluded.objective,description=excluded.description,archived=excluded.archived,
        revision=excluded.revision,updated_at=now()""",(rid,*(values[k] for k in FIELDS),body.revision+1))
    kind='RESEARCH_METADATA_UPDATED'
    if 'archived' in changed:
        kind='RESEARCH_ARCHIVED' if values['archived'] else 'RESEARCH_RESTORED'
    event(conn,rid,kind,body.revision+1,changed)
    return lookup(conn,rid)


def router(db,mutate):
    commands=APIRouter(prefix='/api/v1/researches')

    @commands.get('/{rid}/executions/{run_id}/stage-predictions')
    def stage_predictions(rid:UUID,run_id:UUID):
        from .new_prediction_views import stage_predictions as read_stage
        with db.transaction() as conn:
            return read_stage(conn,rid,run_id)

    @commands.get('/creation-receipt')
    def receipt(key: str=Query(min_length=8,max_length=120,pattern=r'^[A-Za-z0-9_-]+$')):
        with db.transaction() as conn:
            row=conn.execute("""SELECT response->>'id' research_id,
                COALESCE(response->>'action','CREATED') action,created_at FROM idempotency_keys
                WHERE key=%s AND endpoint='POST:/api/v1/researches'""",(key,)).fetchone()
            if not row:
                raise HTTPException(404,'RESEARCH_CREATION_RECEIPT_NOT_FOUND')
            return row

    @commands.post('/{rid}/metadata')
    async def metadata(rid:UUID,body:MetadataUpdate,request:Request):
        return await mutate(request,lambda conn:update(conn,rid,body))

    return commands


def cpu_study_list(conn):
    """Summarize CPU records without loading structures or provider responses."""
    rows = conn.execute(PROJECTION + " ORDER BY r.created_at DESC,r.id").fetchall()
    summaries = conn.execute("""
        SELECT research_id,
               max(metadata->>'purpose') FILTER (WHERE kind='CPU_STUDY_PURPOSE') AS purpose,
               count(DISTINCT (metadata->>'version_id',metadata->>'identity_hash'))
                   FILTER (WHERE kind='CPU_SELECTION') AS parents,
               count(DISTINCT metadata->>'identity_hash')
                   FILTER (WHERE kind='CPU_DERIVATIVE') AS derivatives
        FROM input_batches
        WHERE kind IN ('CPU_STUDY_PURPOSE','CPU_SELECTION','CPU_DERIVATIVE')
        GROUP BY research_id
    """).fetchall()
    by_id = {summary["research_id"]: summary for summary in summaries}
    items = []
    for row in rows:
        summary = by_id.get(row["id"], {})
        purpose = summary.get("purpose")
        items.append({**row, "study_purpose": purpose or "UNCLASSIFIED",
                      "selected_parent_count": summary.get("parents", 0),
                      "accepted_derivative_count": summary.get("derivatives", 0)})
    return items
