"""Prospective initial-screen intake. Raw uploads and the frozen importer retain their original semantics."""
import base64
import csv
import hashlib
import io
import json
import subprocess
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import Field

from .config import PROJECT, rdkit_command
from .db import json_value, new_id
from .models import StrictModel
from ..scientific.contracts import digest


class Columns(StrictModel):
    molecule_id: str = Field(min_length=1, max_length=160)
    smiles: str | None = None
    target: str | None = None


class ScreeningIntake(StrictModel):
    research_id: UUID
    source_input_id: UUID
    target_accession: str = Field(min_length=1, max_length=40)
    columns: Columns
    start_row: int = Field(default=1, ge=1)
    end_row: int | None = Field(default=None, ge=1)
    # CSV data-record ordinal (1 based) -> registered structure, selected by the operator.
    structures: dict[int, UUID] = Field(default_factory=dict, max_length=1000)
    vina_below: Decimal | None = None
    original_source_id: UUID | None = None
    confirm_preview_sha256: str | None = Field(default=None, pattern=r'^[0-9a-f]{64}$')


def read_source(conn, research_id, source_id):
    source = conn.execute("""SELECT * FROM input_batches WHERE id=%s AND research_id=%s
        AND kind='RAW_CSV_BYTES'""", (source_id, research_id)).fetchone()
    if not source:
        raise HTTPException(404, 'SCREENING_SOURCE_NOT_IN_RESEARCH')
    raw = base64.b64decode(source['metadata']['bytes_base64'], validate=True)
    if hashlib.sha256(raw).hexdigest() != source['content_sha256']:
        raise HTTPException(409, 'UPLOADED_SOURCE_HASH_DRIFT')
    try:
        reader = csv.reader(io.StringIO(raw.decode('utf-8-sig'), newline=''), strict=True)
        headers = next(reader, [])
        if not headers or len(set(headers)) != len(headers) or not all(h.strip() for h in headers):
            raise HTTPException(422, 'SCREENING_HEADERS_INVALID')
        normalized = {h.strip().lower() for h in headers}
        if {'pdb id','score'} <= normalized:
            raise HTTPException(422, 'TARGET_FISHING_USE_HANDOFF')
        if {'source_file','entity_id','mol_id','smiles','library_name','drugclip_score','vina_docking_score'} <= normalized:
            raise HTTPException(422, 'SELECTION_REQUIRES_ORIGINAL_SCREEN_FILES')
        rows = []
        for values in reader:
            if not values:
                continue
            rows.append((reader.line_num, values))
            if len(rows) > 50000:
                raise HTTPException(422, 'CSV_ROW_SHAPE_OR_COUNT_INVALID')
        if not rows:
            raise HTTPException(422, 'SCREENING_EMPTY')
    except (csv.Error, UnicodeError):
        raise HTTPException(422, 'SCREENING_CSV_ENCODING_OR_SYNTAX') from None
    return source, headers, rows


def structure_options(conn, research_id):
    return conn.execute("""SELECT m.id,m.external_id,b.metadata->>'filename' AS filename,
        s.ordinal+1 AS ordinal,s.raw_record->>'source_title' AS title FROM molecules m
        JOIN input_batches b ON b.id=m.batch_id JOIN source_records s ON s.id=m.source_record_id
        WHERE b.research_id=%s AND b.kind='MOLECULES' AND m.smiles IS NOT NULL
        ORDER BY b.created_at,s.ordinal""", (research_id,)).fetchall()


def identities(values):
    if not values:
        return {}
    try:
        result = subprocess.run(rdkit_command('skill_agent_phase1_2.scientific.screening_identities'),
            input=json.dumps(sorted(values)).encode(), cwd=PROJECT, capture_output=True, check=True,
            timeout=120, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        records = json.loads(result.stdout)
        if set(records) != values:
            raise ValueError()
        return records
    except (ValueError, OSError, subprocess.SubprocessError):
        raise HTTPException(409, 'REGISTERED_RDKIT_READER_UNAVAILABLE') from None


def screening_source_router(db):
    router = APIRouter()

    @router.get('/researches/{research_id}/screening-sources')
    def sources(research_id: UUID):
        with db.transaction() as conn:
            rows = conn.execute("""SELECT id, metadata->>'filename' AS filename, created_at
                FROM input_batches WHERE research_id=%s AND kind='RAW_CSV_BYTES'
                ORDER BY created_at DESC,id""", (research_id,)).fetchall()
            return {'items': rows}

    @router.get('/researches/{research_id}/screening-sources/{source_id}/review')
    def review(research_id: UUID, source_id: UUID):
        with db.transaction() as conn:
            _, headers, rows = read_source(conn, research_id, source_id)
            saved = conn.execute("""SELECT b.metadata,b.kind,b.content_sha256,b.id FROM input_batches b
                WHERE b.research_id=%s AND b.metadata->>'source_input_id'=%s
                  AND b.kind IN ('SCREENING_DRAFT','DRUGCLIP')
                ORDER BY GREATEST(b.created_at,(SELECT max(c.created_at) FROM input_batches c
                    WHERE c.research_id=b.research_id AND c.kind='SCREENING_FILTER_CHOICE'
                    AND c.metadata->>'source_input_id'=b.metadata->>'source_input_id'
                    AND c.content_sha256=b.content_sha256)) DESC, b.created_at DESC,b.id DESC LIMIT 1""",
                (research_id,str(source_id))).fetchone()
            confirmed = conn.execute("""SELECT id,content_sha256 FROM input_batches WHERE
                research_id=%s AND metadata->>'source_input_id'=%s AND kind='DRUGCLIP'
                ORDER BY created_at DESC,id DESC""", (research_id,str(source_id))).fetchall()
            draft = result = None
            if saved:
                meta = saved['metadata']
                draft = meta.get('request') or {'columns':meta['column_mapping'],
                    'structures':meta.get('structure_links',{}),'start_row':1,'end_row':min(1000,len(rows))}
                result = meta.get('result') or {'rows':meta['source_row_review'],
                    'row_count':meta['source_row_count'],'unique_count':meta['selected_row_count'],
                    'preview_sha256':saved['content_sha256']}
                hit = next((item for item in confirmed if item['content_sha256']==result['preview_sha256']),None)
                if hit:
                    result = {**result,'batch_id':str(hit['id'])}
            from .scientific_preflight import current_revision
            return {'headers':headers,'row_count':len(rows),'structures':structure_options(conn,research_id),
                    'scope_revision':current_revision(conn,research_id),
                    'request':draft,'result':result}
    return router


def verified_subset(conn, body, headers, rows):
    if not body.original_source_id:
        return None
    if body.source_input_id == body.original_source_id or body.vina_below is None:
        raise HTTPException(422, 'SUBSET_NEEDS_DISTINCT_ORIGINAL_AND_FILTER')
    original, fields, original_rows = read_source(conn, body.research_id, body.original_source_id)
    if fields != headers:
        raise HTTPException(409, 'SUBSET_SOURCE_COLUMNS_DIFFER')
    normalized = [field.strip().lower() for field in fields]
    score_index = normalized.index('vina_docking_score') if 'vina_docking_score' in normalized else -1
    if score_index < 0:
        raise HTTPException(422, 'VINA_COLUMN_REQUIRED')
    selected = []
    for _, values in original_rows:
        try:
            score = Decimal(values[score_index])
            if len(values)!=len(fields) or not score.is_finite():
                raise ValueError()
        except (InvalidOperation, ValueError, IndexError):
            raise HTTPException(409, 'SUBSET_ORIGINAL_ROW_UNVERIFIABLE') from None
        if score < body.vina_below:
            selected.append(tuple(values))
    if Counter(selected) != Counter(tuple(values) for _,values in rows):
        raise HTTPException(409, 'SUBSET_SOURCE_ROWS_DIFFER')
    return {'source_input_id':str(body.original_source_id),'sha256':original['content_sha256'],
            'original_rows':len(original_rows),'matched_rows':len(selected)}


def screen(conn, body, *, register_qualified=False):
    research = conn.execute('SELECT target_accession FROM researches WHERE id=%s', (body.research_id,)).fetchone()
    if not research or body.target_accession != research['target_accession']:
        raise HTTPException(409, 'SCREENING_STUDY_TARGET_MISMATCH')
    source, headers, rows = read_source(conn, body.research_id, body.source_input_id)
    fields = [v for v in body.columns.model_dump().values() if v is not None]
    if not set(fields) <= set(headers) or len(fields) != len(set(fields)):
        raise HTTPException(422, 'SCREENING_FIELD_MAPPING_INVALID')
    declared = {h.strip().lower():h for h in headers}
    if body.vina_below is not None and 'vina_docking_score' not in declared:
        raise HTTPException(422, 'VINA_COLUMN_REQUIRED')
    original = verified_subset(conn, body, headers, rows)
    # A user can map novel headers, but cannot ignore conflicting source structures or targets.
    if 'smiles' in declared and body.columns.smiles != declared['smiles']:
        raise HTTPException(422, 'SCREENING_SOURCE_SMILES_COLUMN_REQUIRED')
    end = body.end_row if body.end_row is not None else len(rows)
    if not body.start_row <= end <= len(rows) or end - body.start_row + 1 > 1000:
        raise HTTPException(422, 'SCREENING_BATCH_LIMIT_1000')
    if any(i < body.start_row or i > end for i in body.structures):
        raise HTTPException(422, 'STRUCTURE_LINK_ROW_INVALID')
    links = {}
    if body.structures:
        linked = conn.execute("""SELECT m.id,m.smiles,s.raw_record FROM molecules m
            JOIN input_batches b ON b.id=m.batch_id JOIN source_records s ON s.id=m.source_record_id
            WHERE b.research_id=%s AND b.kind='MOLECULES' AND m.id=ANY(%s::uuid[])""",
            (body.research_id, list(set(body.structures.values())))).fetchall()
        links = {r['id']:r for r in linked}
        if set(links) != set(body.structures.values()):
            raise HTTPException(422, 'STRUCTURE_LINK_NOT_IN_RESEARCH')
    records, all_smiles = [], set()
    excluded = 0
    for i, (line, values) in enumerate(rows[body.start_row-1:end], body.start_row):
        raw = dict(zip(headers, values))
        name = raw.get(body.columns.molecule_id, '').strip()
        smiles = raw.get(body.columns.smiles, '').strip()
        link = links.get(body.structures.get(i))
        target_columns = {h for h in [body.columns.target, declared.get('target_accession'), declared.get('uniprot_accession')] if h}
        errors = []
        if body.vina_below is not None:
            try:
                value = Decimal(raw.get(declared['vina_docking_score'],'').strip())
                if not value.is_finite():
                    raise ValueError()
                if len(values)==len(headers) and value >= body.vina_below:
                    excluded += 1
                    continue
            except (InvalidOperation, ValueError):
                errors.append('INVALID_SOURCE_SCORE')
        if len(values) != len(headers): errors.append('ROW_SHAPE')
        if not name or len(name) > 100: errors.append('MOLECULE_ID')
        if any(raw.get(h,'').strip() != body.target_accession for h in target_columns): errors.append('TARGET_MISMATCH')
        for score_field in ('drugclip_score','vina_docking_score'):
            score = raw.get(declared.get(score_field), '').strip()
            if score:
                try:
                    if not Decimal(score).is_finite():
                        raise ValueError()
                except (InvalidOperation,ValueError):
                    errors.append('INVALID_SOURCE_SCORE')
                    break
        structures = [s for s in (smiles, link['smiles'] if link else None) if s]
        if not structures: errors.append('STRUCTURE_NEEDED')
        all_smiles.update(structures)
        records.append({'row':i,'line':line,'molecule_id':name,'structures':structures,'errors':errors})
    if body.confirm_preview_sha256 or register_qualified:
        # A concurrent confirmation from another source can introduce an ID conflict.
        conn.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',
                     ('initial-screen-study:'+str(body.research_id),))
    prior = conn.execute("""SELECT m.external_id,m.smiles FROM molecules m JOIN input_batches b
        ON b.id=m.batch_id WHERE b.research_id=%s AND m.external_id=ANY(%s::text[])
        AND (b.kind='MOLECULES' OR (b.kind='DRUGCLIP' AND b.metadata->>'source_input_id' IS DISTINCT FROM %s))""",
        (body.research_id,list({r['molecule_id'] for r in records}),str(body.source_input_id))).fetchall()
    qc = identities(all_smiles | {p['smiles'] for p in prior if p['smiles']})
    by_name = defaultdict(set)
    for item in prior:
        identity = qc.get(item['smiles'],{}).get('identity')
        if identity:
            by_name[item['external_id']].add(identity['identity_hash'])
    for record in records:
        candidates = [qc[s] for s in record['structures']]
        if any('error' in r for r in candidates):
            record['errors'].extend(sorted({r['error'] for r in candidates if 'error' in r}))
        elif candidates:
            identity = candidates[0]['identity']
            if any(r['identity']['identity_hash'] != identity['identity_hash'] for r in candidates[1:]):
                record['errors'].append('STRUCTURE_CONFLICT')
            link = links.get(body.structures.get(record['row']))
            if link and link['raw_record'].get('full_inchikey_as_parsed', identity['full_inchikey']) != identity['full_inchikey']:
                record['errors'].append('STRUCTURE_CONFLICT')
            if not record['errors']:
                record['identity'] = identity
                by_name[record['molecule_id']].add(identity['identity_hash'])
    unique = {}
    for record in records:
        if len(by_name[record['molecule_id']]) > 1:
            record['errors'].append('AMBIGUOUS_SOURCE_ID')
        if not record['errors']:
            key = record['identity']['identity_hash']
            record['representative_row'] = unique.setdefault(key, record['row'])
    results = [{k:v for k,v in r.items() if k in {'row','line','molecule_id','errors','representative_row'}} for r in records]
    request = body.model_dump(mode='json',exclude={'confirm_preview_sha256'})
    for optional in ('vina_below','original_source_id'):
        if request[optional] is None:
            del request[optional]
    pin = digest({'schema':'ProspectiveInitialScreening.v1','input':request,
        'bytes':source['content_sha256'],'rows':results,'identities':[r.get('identity') for r in records]})
    response = {'headers':headers,'row_count':len(rows),'reviewed_row_count':len(records),'unique_count':len(unique),'rows':results,
                'excluded_row_count':excluded,'original_source':original,'preview_sha256':pin}
    if not body.confirm_preview_sha256 and (not register_qualified or not unique):
        conn.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', ('initial-screen:'+pin,))
        conn.execute("""INSERT INTO input_batches(id,research_id,kind,status,content_sha256,metadata)
            SELECT %s,%s,'SCREENING_DRAFT','PREVIEWED',%s,%s WHERE NOT EXISTS
            (SELECT 1 FROM input_batches WHERE research_id=%s AND content_sha256=%s
            AND kind IN ('SCREENING_DRAFT','DRUGCLIP'))""",(new_id(),body.research_id,pin,
            json_value({'source_input_id':str(body.source_input_id),'request':request,'result':response}),
            body.research_id,pin))
        return response
    if (not register_qualified and body.confirm_preview_sha256 != pin) or not unique:
        raise HTTPException(409, 'SCREENING_PREVIEW_STALE_OR_NO_QUALIFIED_MOLECULE')
    conn.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', ('initial-screen:'+pin,))
    old = conn.execute("SELECT id FROM input_batches WHERE research_id=%s AND kind='DRUGCLIP' AND content_sha256=%s",
        (body.research_id,pin)).fetchone()
    if old:
        return {**response,'batch_id':str(old['id'])}
    batch_id = new_id()
    metadata = {'source_row_count':len(rows),'selected_row_count':len(unique),'source_input_id':str(body.source_input_id),
        'source_sha256':source['content_sha256'],'target_accession':body.target_accession,'source_filename':source['metadata']['filename'],
        'scientific_status':'REGISTERED_STRUCTURES_PENDING_PROSPECTIVE_RESEARCH_GATES','source_row_review':results,
        'column_mapping':body.columns.model_dump(),'structure_links':body.model_dump(mode='json')['structures'],
        'request':request,'result':response}
    conn.execute("""INSERT INTO input_batches(id,research_id,kind,status,content_sha256,metadata)
        VALUES(%s,%s,'DRUGCLIP','IMPORTED',%s,%s)""",(batch_id,body.research_id,pin,json_value(metadata)))
    selected = []
    for r in records:
        if r.get('representative_row') != r['row']: continue
        ident = r['identity']
        sid = new_id()
        selected.append(str(sid))
        raw = {'values':{'smiles':ident['original_smiles'],'mol_id':r['molecule_id']},
               'original_columns':dict(zip(headers,rows[r['row']-1][1],strict=True)),'source_line':r['line'],
               'source_file':source['metadata']['filename'],'source_input_id':str(body.source_input_id)}
        conn.execute('INSERT INTO source_records(id,batch_id,ordinal,raw_record) VALUES(%s,%s,%s,%s)',(sid,batch_id,r['row']-1,json_value(raw)))
        conn.execute('INSERT INTO chemical_entities(identity_hash,full_inchikey,identity) VALUES(%s,%s,%s) ON CONFLICT DO NOTHING',
            (ident['identity_hash'],ident['full_inchikey'],json_value(ident)))
        conn.execute("INSERT INTO source_chemical_bindings(source_record_id,identity_hash,status,detail) VALUES(%s,%s,'REGISTERED',%s)",
            (sid,ident['identity_hash'],json_value(ident)))
        conn.execute("""INSERT INTO molecules(id,batch_id,source_record_id,external_id,role,smiles,identity_status,identity)
            VALUES(%s,%s,%s,%s,'CANDIDATE',%s,'REGISTERED_AS_REPRESENTED',%s)""",
            (new_id(),batch_id,sid,r['molecule_id'],ident['original_smiles'],json_value(ident)))
    conn.execute('INSERT INTO selection_sets(id,batch_id,policy,selected_ids) VALUES(%s,%s,%s,%s)',
        (new_id(),batch_id,json_value({'method':'EXPLICIT_CONFIRMED_SCREENING_PREVIEW','sha256':pin}),json_value(selected)))
    return {**response,'batch_id':str(batch_id)}
