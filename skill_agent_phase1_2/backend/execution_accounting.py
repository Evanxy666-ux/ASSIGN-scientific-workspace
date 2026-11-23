"""Read the frozen batch and its durable cloud intents without reserving resources."""
from collections import Counter
from datetime import datetime
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json

from .prospective_batch import KIND

OWNER_KIND = 'LOCAL_OWNER_EXPLORATORY_BATCH'
OWNER_SCHEMA = 'LocalOwnerResearchBatch.v1'
from ..scientific.contracts import digest


def cohort_occupancy(conn, rid, policy_id, slots):
    """Observed occupancy for this frozen input selection, independent of selection size."""
    selected={(s['identity_hash'],s['full_inchikey'],s['seed']):s for s in slots}
    if not selected:
        return []
    rows=conn.execute("""SELECT r.id AS run_id,f.value->>'identity_hash' AS identity_hash,
        f.value->>'full_inchikey' AS full_inchikey,
        (t.parameters->>'seed')::integer AS seed,t.status,e.id AS association,a.state,j.job_id
        FROM runs r JOIN tasks t ON t.run_id=r.id AND t.kind='d2'
        JOIN approvals root ON root.run_id=r.id AND root.kind='PROSPECTIVE_EXECUTION_SCOPE'
        JOIN LATERAL jsonb_array_elements(root.scope->'slots') f(value)
            ON f.value->>'molecule_id'=t.parameters->>'registry_molecule_id'
            AND f.value->>'seed'=t.parameters->>'seed'
        LEFT JOIN external_jobs e ON e.task_id=t.id AND e.provider='CLOUD_BOLTZ'
        LEFT JOIN approvals signed ON signed.run_id=r.id AND signed.kind IN (%s,%s)
        LEFT JOIN LATERAL (SELECT value->>'job_id' AS job_id FROM jsonb_array_elements(signed.scope->'slots')
            WHERE value->>'task_id'=t.id::text) s ON true
        LEFT JOIN assign_cloud_jobs j ON j.job_id=coalesce(e.remote_id,s.job_id)
        LEFT JOIN assign_cloud_attempts a ON a.job_id=j.job_id
        WHERE r.research_id=%s AND r.target_policy_id=%s AND f.value->>'identity_hash'=ANY(%s)
        AND (j.job_id IS NOT NULL OR e.id IS NOT NULL OR (
            EXISTS(SELECT FROM events WHERE run_id=r.id AND kind IN ('USER_PREDICTION_LAUNCHED','SIGNED_RESEARCH_BATCH_SCHEDULED'))
            AND NOT EXISTS(SELECT FROM events WHERE run_id=r.id AND kind='OWNER_LAUNCH_REPLACED_BEFORE_TRANSFER')))
        ORDER BY t.created_at,a.attempt_id""",
        (KIND,OWNER_KIND,rid,policy_id,sorted({s['identity_hash'] for s in slots}))).fetchall()
    observations={}
    for r in rows:
        key=(r['identity_hash'],r['full_inchikey'],r['seed'])
        if key not in selected:
            continue
        original=(r['run_id'],key)
        if original in observations:
            state='RECONCILIATION_REQUIRED'
        elif r['state']=='COMPLETED':
            state='COMPLETED_REUSE_REVIEW_REQUIRED'
        elif (r['association'] or r['job_id']) and r['state'] not in ('SUBMITTED','RUNNING'):
            state='RECONCILIATION_REQUIRED'
        else:
            state='IN_ORIGINAL_BATCH'
        observations[original]={'molecule_id':selected[key]['molecule_id'],'seed':r['seed'],
                                'original_run_id':str(r['run_id']),'status':state,
                                'slot_sha256':selected[key]['slot_sha256']}
    return list(observations.values())


def other_launched_scientific_key(conn,rid,run_id,scientific_keys):
    """Called during readiness and under the shared study row lock during actual launch."""
    return conn.execute("""SELECT r.id FROM runs r JOIN approvals b ON b.run_id=r.id
        CROSS JOIN LATERAL jsonb_array_elements(b.scope->'slots') s
        LEFT JOIN assign_cloud_jobs j ON j.job_id=s->>'job_id'
        WHERE r.research_id=%s AND r.id<>%s AND b.kind IN (%s,%s)
        AND s->>'scientific_key'=ANY(%s)
        AND (j.job_id IS NOT NULL OR EXISTS(SELECT FROM external_jobs e
            WHERE e.task_id::text=s->>'task_id' AND e.provider='CLOUD_BOLTZ') OR (
            EXISTS(SELECT FROM events WHERE run_id=r.id AND kind IN ('USER_PREDICTION_LAUNCHED','SIGNED_RESEARCH_BATCH_SCHEDULED'))
            AND NOT EXISTS(SELECT FROM events WHERE run_id=r.id AND kind='OWNER_LAUNCH_REPLACED_BEFORE_TRANSFER')))
        LIMIT 1""",(rid,run_id,KIND,OWNER_KIND,scientific_keys)).fetchone()


def execution_budget(conn, run_id):
    rows = conn.execute("""SELECT id,kind,scope,status,decision,statement_timestamp() AS observed_at
        FROM approvals WHERE run_id=%s AND kind IN (%s,%s)""",(run_id,KIND,OWNER_KIND)).fetchall()
    if not rows:
        return None
    if len(rows)!=1:
        return {'status':'RECONCILIATION_REQUIRED','reason':'AMBIGUOUS_BATCH_AUTHORITY'}
    row=rows[0]
    doc=row['scope']
    try:
        expiry=datetime.fromisoformat(doc.get('expires_at',''))
        unexpired=expiry>row['observed_at']
    except (TypeError,ValueError):
        return {'status':'RECONCILIATION_REQUIRED','reason':'INVALID_SCOPE_EXPIRY'}
    slots=doc.get('slots')
    limits=doc.get('limits')
    if (not isinstance(slots,list) or not slots or
            any(not isinstance(s,dict) or not all(isinstance(s.get(k),str) and s[k] for k in ('task_id','job_id','scientific_key'))
                for s in slots) or not isinstance(limits,dict) or
            any(type(limits.get(k)) is not int or limits[k]<=0 for k in ('per_job_seconds','gpu_jobs','gpu_seconds'))):
        return {'status':'RECONCILIATION_REQUIRED','reason':'INVALID_FROZEN_LIMITS_OR_SLOTS'}
    slot_ids={s['job_id'] for s in slots}
    if len(slots)!=len(slot_ids) or doc.get('run_id')!=str(run_id) or not slots:
        return {'status':'RECONCILIATION_REQUIRED','reason':'BATCH_SLOT_IDENTITY_DRIFT'}
    decision=row['decision'] or {}
    if row['kind']==OWNER_KIND:
        valid=doc.get('schema')==OWNER_SCHEMA and decision.get('owner_receipt_sha256')==digest(doc)
    else:
        raw=decision.get('original_json')
        try:
            valid=isinstance(raw,str) and sha256(raw.encode()).hexdigest()==decision.get('signed_sha256') and json.loads(raw)==doc
        except ValueError:
            valid=False
    if not valid:
        return {'status':'RECONCILIATION_REQUIRED','reason':'BATCH_RECEIPT_DRIFT'}
    # Find durable intents even after a crash between create_intent and external_jobs registration.
    attempts=conn.execute("""SELECT j.job_id,j.scientific_key,a.attempt_id,a.grant_id,a.state,
        a.reserved_seconds,a.receipt,g.reserved_jobs,g.reserved_seconds AS grant_reserved_seconds
        FROM assign_cloud_jobs j LEFT JOIN assign_cloud_attempts a USING(job_id)
        LEFT JOIN assign_cloud_grants g ON g.grant_id=a.grant_id
        WHERE j.job_id=ANY(%s) OR j.spec->'grant'->>'run_id'=%s""",(list(slot_ids),str(run_id))).fetchall()
    links=conn.execute("""SELECT e.remote_id,t.id AS task_id FROM external_jobs e JOIN tasks t ON t.id=e.task_id
        WHERE t.run_id=%s AND e.provider='CLOUD_BOLTZ'""",(run_id,)).fetchall()
    slots_by_job={s['job_id']:s for s in slots}
    jobs={a['job_id'] for a in attempts}
    bound={l['remote_id'] for l in links}
    drift=(len(jobs)!=len(attempts) or len(bound)!=len(links) or bool((jobs|bound)-slot_ids)
           or any(l['remote_id'] not in jobs or str(l['task_id'])!=slots_by_job.get(l['remote_id'],{}).get('task_id')
                  for l in links))
    measured=Decimal(0)
    reserved=Decimal(0)
    unknown=0
    missing_elapsed=0
    grant_counts=Counter(a['grant_id'] for a in attempts)
    for attempt in attempts:
        slot=slots_by_job.get(attempt['job_id'],{})
        if (attempt['scientific_key']!=slot.get('scientific_key') or attempt['attempt_id']!='attempt_0001'
                or grant_counts[attempt['grant_id']]!=1 or attempt['reserved_jobs']!=1
                or attempt['reserved_seconds'] is None or attempt['reserved_seconds']!=attempt['grant_reserved_seconds']):
            drift=True
        reserved+=attempt['reserved_seconds'] or 0
        if attempt['state'] in ('EXTERNAL_JOB_UNKNOWN','SUBMIT_INTENT') or attempt['job_id'] not in bound:
            unknown+=1
        if attempt['state'] in ('COMPLETED','FAILED','CANCELLED'):
            value=(attempt['receipt'] or {}).get('elapsed_seconds')
            if value is None:
                missing_elapsed+=1
            else:
                try:
                    elapsed=Decimal(str(value))
                    if not elapsed.is_finite() or elapsed<0:
                        raise InvalidOperation
                    measured+=elapsed
                except InvalidOperation:
                    drift=True
    unconsumed=slot_ids-(jobs|bound)
    max_seconds=min(len(unconsumed)*limits['per_job_seconds'],limits['gpu_seconds']-reserved)
    if reserved>limits['gpu_seconds'] or len(slots)>limits['gpu_jobs'] or max_seconds<0:
        drift=True
    return {'schema':'ProspectiveCloudBudgetRead.v1','status':'RECONCILIATION_REQUIRED' if drift else 'OBSERVED',
            'scope_status':row['status'],'expires_at':doc['expires_at'],'unexpired':unexpired,
            'authorized_limits':limits,'frozen_job_slots':len(slots),'unique_intents':len(jobs),
            'reserved_seconds':float(reserved),'observed_elapsed_seconds':float(measured),
            'terminal_without_meter':missing_elapsed,'unconfirmed_intents':unknown,
            'unconsumed_slots':None if drift else len(unconsumed),
            'unconsumed_maximum_seconds':None if drift else float(max_seconds),
            'observation_only':True}
