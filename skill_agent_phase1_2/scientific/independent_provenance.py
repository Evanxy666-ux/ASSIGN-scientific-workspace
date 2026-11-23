"""Purpose provenance stays separate from valid pose and numerical QC."""
from .contracts import ScientificError, digest, is_sha256

TRACK = 'INDEPENDENT_EXPLORATORY_D2'


def need(ok, reason):
    if not ok: raise ScientificError('AFFINITY_OUTPUT_INVALID', reason)


def seed_scope(spec, qc, plip):
    pin = spec.get('independent_execution')
    outputs = [qc.get('independent_execution'), plip.get('independent_execution')]
    if pin is None:
        need(not any(outputs), 'INDEPENDENT_OUTPUT_WITHOUT_JOB_PROVENANCE')
        return {'formal_evidence_eligible': True}
    need(isinstance(pin, dict) and pin.get('execution_track') == TRACK
         and pin.get('query_provenance') == 'CONDITIONAL_PROVENANCE'
         and pin.get('formal_optimization_ready') is False
         and pin.get('original_pocket_reproduction_status') == 'HOLD'
         and pin.get('research_root_id') and pin.get('independent_execution_id')
         and all(is_sha256(pin.get(k)) for k in ('independent_contract_sha256', 'independent_selection_sha256')),
         'INDEPENDENT_JOB_PROVENANCE_INVALID')
    for output in outputs:
        need(isinstance(output, dict) and all(output.get(k) == v for k,v in pin.items())
             and output.get('verified_query_binding') is False
             and output.get('original_pocket_mapping_claim') == 'NONE'
             and output.get('experimental_validation') is False
             and output.get('retroactive_formal_relabel_allowed') is False,
             'INDEPENDENT_QC_PLIP_PROVENANCE_DRIFT')
    return {'formal_evidence_eligible': False, 'independent_execution': dict(pin),
        'provenance_scope': TRACK, 'query_provenance': 'CONDITIONAL_PROVENANCE'}


def comparison_scope(sides):
    pins = []
    for rows in sides:
        scopes = [row.get('independent_execution') for row in rows]
        need(not any(scopes) or all(scopes), 'MIXED_EXECUTION_PURPOSE_WITHIN_THREE_SEEDS')
        pins.extend(pin for pin in scopes if pin)
    if not pins: return {}
    need(len({digest(pin) for pin in pins}) == 1, 'INDEPENDENT_COMPARISON_AUTHORITY_OR_TARGET_SELECTION_DRIFT')
    return {'provenance_scope': TRACK, 'independent_execution': pins[0], 'formal_ranking_eligible': False,
        'formal_optimization_ready': False, 'verified_query_binding': False,
        'query_provenance': 'CONDITIONAL_PROVENANCE', 'original_pocket_reproduction_status': 'HOLD',
        'original_pocket_mapping_claim': 'NONE', 'retroactive_formal_relabel_allowed': False}


def require_formal_seed(seed):
    need(seed.get('formal_evidence_eligible') is not False and not seed.get('independent_execution'),
         'INDEPENDENT_EVIDENCE_CANNOT_AUTHORIZE_FORMAL_OPTIMIZATION')
    return seed
