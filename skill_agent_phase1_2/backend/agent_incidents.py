"""Research-scoped lookup of existing incident receipts and fixed recovery instructions."""
import json

from ..scientific.incident_knowledge import VERSION, BOOK_IDS, active_playbook, related_incidents
from .agent_science_actions import validate_call
from .research_task_views import ATTEMPT_JOIN




def _observations(conn, research_id, run_id=None, field=None, ident=None):
    # Caller-selected ids are bound values. Current and legacy external attempt
    # ownership uses the identical guard as the original task monitoring query.
    scope = "r.research_id=%(rid)s"
    if run_id is not None:
        scope += " AND r.id=%(run)s"
    query = """
        SELECT DISTINCT ON (task_id) task_id,fp FROM (
            SELECT t.id AS task_id, ev.payload->'fingerprint' AS fp,ev.created_at,ev.id
              FROM runs r JOIN events ev ON ev.run_id=r.id JOIN tasks t
                ON t.run_id=r.id AND t.id::text=ev.payload->>'task_id'
             WHERE """ + scope + """ AND ev.kind IN ('TASK_INCIDENT','STAGING_TRANSPORT_DIAGNOSIS')
               AND ev.payload ? 'fingerprint'
            UNION ALL
            SELECT t.id,ce.detail->'fingerprint',ce.created_at,ce.id
              FROM runs r JOIN tasks t ON t.run_id=r.id JOIN external_jobs e
                ON e.task_id=t.id AND e.provider='CLOUD_BOLTZ'
            """ + ATTEMPT_JOIN + """
              JOIN assign_cloud_events ce ON ce.job_id=a.job_id AND ce.attempt_id=a.attempt_id
             WHERE """ + scope + """ AND ce.detail ? 'fingerprint'
        ) scoped WHERE fp->>'schema'=%(schema)s"""
    if field is not None:
        query += " AND fp->>%(field)s=%(ident)s"
    query += " ORDER BY task_id,created_at DESC,id DESC"
    if field is not None:
        query += " LIMIT 1"
    return conn.execute(query, {'rid':research_id, 'run':run_id, 'schema':VERSION,
                                'field':field, 'ident':ident}).fetchall()


def find_receipt(conn, research_id, ident, *, by_book=False):
    field = 'playbook_id' if by_book else 'fingerprint_id'
    rows = _observations(conn, research_id, field=field, ident=ident)
    return rows[0] if rows else None


def attach_incidents(conn, research_id, run_id, items):
    """Expose the latest sanitized observation for each task to its owning study."""
    rows = _observations(conn, research_id, run_id)
    latest = {str(row['task_id']):row['fp'] for row in rows}
    for item in items:
        fp = latest.get(str(item['id']))
        if fp:
            book = active_playbook(fp.get('playbook_id'), fp['stage'])
            item['last_incident'] = {'stage':fp['stage'], 'playbook_id':book['id'] if book else None}


def handlers(db, research_id, checkpoint_store):
    def validate(tool, arguments, context):
        store = checkpoint_store()
        call = validate_call(store, research_id, tool, arguments, context)
        if call['approval_id'] != store.load(research_id)['tool_authorization']['approval_id']:
            raise ValueError('INCIDENT_TOOL_APPROVAL_MISMATCH')

    def lookup(arguments, context):
        validate('search_incident_knowledge', arguments, context)
        with db.transaction() as conn:
            row = find_receipt(conn, research_id, arguments['fingerprint_id'])
        if row is None:
            return {'status':'HOLD','message':'No incident matching this research and fingerprint version.'}
        fp = row['fp']
        return {'status':'OBSERVED', 'message':json.dumps({
            'boundary':fp['boundary'], 'stage':fp['stage'], 'code':fp['code'],
            'playbook_id':fp['playbook_id'], 'related_records':related_incidents(fp['stage'])}),
            'limitations':['Read-only observation. Related records provide diagnostic comparisons.']}

    def verified(arguments, context):
        validate('get_verified_playbook', arguments, context)
        ident = arguments['playbook_id']
        if ident not in BOOK_IDS:
            return {'status':'HOLD','message':'Unregistered playbook.'}
        with db.transaction() as conn:
            row = find_receipt(conn, research_id, ident, by_book=True)
        if row is None:
            return {'status':'HOLD','message':'No matching incident in the approved research.'}
        book = active_playbook(ident, row['fp']['stage'])
        if book is None:
            return {'status':'HOLD','message':'Playbook withdrawn or inapplicable to this incident.'}
        return {'status':'OBSERVED','message':book['explanation'],'limitations':book['constraints']}

    return {'search_incident_knowledge':lookup, 'get_verified_playbook':verified}
