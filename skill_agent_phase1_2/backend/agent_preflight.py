"""Expose verified preparation results to the existing, explicitly authorized planner."""
from uuid import UUID

from ..providers.base import ProviderDisabled
from ..scientific.contracts import digest
from .planner_runtime import validate_approval


TOOL = 'inspect_scientific_preflight'
TOOLS = {TOOL, 'compare_preflight_constructs', 'verify_preflight_materials'}


def readiness(conn, rid, record):
    row = conn.execute('SELECT state,snapshot,snapshot_sha256 FROM assign_agent_checkpoints WHERE research_id=%s',
                       (str(rid),)).fetchone()
    if not row:
        return 'NO_MODEL_AUTHORIZATION'
    snapshot = row['snapshot']
    authorization = snapshot.get('tool_authorization') or {}
    if (digest(snapshot) != row['snapshot_sha256'] or not authorization.get('approved') or
            not TOOLS.intersection(authorization.get('allowed_tools', ())) or
            record['parameters']['revision'] not in authorization.get('allowed_ids', ())):
        return 'NO_MATCHING_MODEL_AUTHORIZATION'
    try:
        identifier = UUID(snapshot['provider_authorization']['approval_id'])
        grant = conn.execute('SELECT a.*,r.research_id FROM approvals a JOIN runs r ON r.id=a.run_id WHERE a.id=%s',
                             (identifier,)).fetchone()
        validate_approval(grant, snapshot)
    except (KeyError, ValueError, ProviderDisabled):
        return 'NO_MATCHING_MODEL_AUTHORIZATION'
    return row['state']


def handlers(db, rid):
    from .scientific_preflight import latest
    from .independent_target_registry import artifact
    from .prospective_inputs import scientific_json
    from ..scientific.preflight_target import target_options

    def observe(arguments, context, operation):
        with db.transaction() as conn:
            row = latest(conn, rid)
            if (str(context.get('research_id')) != str(rid) or not row or
                    row['parameters']['revision'] != arguments['preflight_revision']):
                raise ValueError('SCIENTIFIC_PREFLIGHT_SCOPE_CHANGED')
            materials = (row['result'] or {}).get('materials') or {}
            if row['status'] != 'COMPLETED' or not materials:
                return {'status':'HOLD','message':'Deterministic preparation has no completed evidence receipt yet.'}
            evidence = materials['evidence']
            target = evidence.get('target') or {}
            # Observations sent to the model expose no sequences, chemistry, original files or storage paths.
            if operation == 'verify_preflight_materials':
                pins = evidence.get('sources', {})
                for pin in pins.values():
                    artifact(conn, rid, pin, 'PROSPECTIVE_SCIENTIFIC_INPUT')
                return {'status':'OBSERVED', 'scientific_status':materials['status'],
                        'message':f"Rechecked study ownership and bytes for {len(pins)} registered scientific source roles.",
                        'limitations':['Content integrity does not authorize a model protocol or GPU execution.']}
            if operation == 'compare_preflight_constructs':
                pin=evidence.get('sources', {}).get('uniprot')
                if not pin:
                    return {'status':'HOLD','message':'A verified canonical protein record is required.'}
                _,raw=artifact(conn,rid,pin,'PROSPECTIVE_SCIENTIFIC_INPUT')
                options=target_options(scientific_json(raw),row['parameters']['target_accession'])
                pdbs=[f"{s['id']} ({s.get('chain_coverage') or 'coverage unreported'})" for s in options['structures']
                      if s['source']=='PDB']
                return {'status':'OBSERVED','scientific_status':'COORDINATE_REVIEW_REQUIRED',
                        'message':f"Canonical length {options['sequence_length']}; "
                                  f"{len(options['transmembrane'])} annotated transmembrane segments; "
                                  f"{len(pdbs)} public structure references. "+', '.join(pdbs[:6]),
                        'limitations':['Structure coverage alone cannot establish receptor state or pocket compatibility.']}
            message = (f"Next action: {materials['next_action']}. "
                       f"Registered source roles: {', '.join(sorted(evidence.get('sources', {})))}. "
                       f"Structural records: {len(target.get('structures', []))}. "
                       f"Missing source roles: {', '.join(materials['missing_roles'])}.")
            return {'status':'OBSERVED','scientific_status':materials['status'],'message':message,
                    'limitations':['Preparation evidence cannot grant scientific, resource or launch authorization.']}
    def handler(operation):
        return lambda arguments,context:observe(arguments,context,operation)
    return {name:handler(name) for name in TOOLS}
