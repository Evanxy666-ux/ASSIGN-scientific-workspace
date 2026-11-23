"""Bounded Planner observation of existing recommendation/portfolio receipts."""
import json
from uuid import UUID

from .agent_science_actions import validate_call
from .artifacts import verified_bytes
from .planner_runtime import validate_approval
from ..agent.planner import parse_decision
from ..agent.policy_guard import ToolAuthorization, check_tool
from ..providers.base import ProviderDisabled
from ..scientific.contracts import digest, is_sha256


TOOLS = {'inspect_candidate_recommendation', 'inspect_optimization_portfolio'}


def _recommendation_summary(conn, rid, item):
    row = conn.execute('SELECT * FROM candidate_recommendations WHERE id=%s AND research_id=%s', (item,rid)).fetchone()
    if not row or row['sha256'] != digest(row['payload']):
        raise ValueError('REGISTERED_RECOMMENDATION_RECEIPT_REQUIRED')
    rec = row['payload']
    if rec.get('research_id') != str(rid) or rec['source']['snapshot_id'] != row['snapshot_id']:
        raise ValueError('RECOMMENDATION_RESEARCH_OR_SNAPSHOT_DRIFT')
    return {'receipt_sha256':row['sha256'], 'status':rec['status'], 'stage':row['stage'],
            'objective':rec['objective'], 'requested':rec['k'], 'recommended':len(rec['recommended_ids']),
            'editable':rec['editable_count'], 'comparable':rec['comparable_count'],
            'sensitivity_status':rec['robustness']['status']}


def _portfolio_summary(conn, rid, item):
    from .optimization_portfolio import _get, status
    portfolio = _get(conn, rid, item)
    view = status(conn, portfolio)
    return {'receipt_sha256':view['sha256'],'approval_status':view['status'],
            'parents':len(view['parents']), 'parents_with_accepted_children':len({v['parent_id'] for v in view['lineages']}),
            'bound_task_count':len(view['evaluations']), 'resource_hold_count':len(view['resource_holds'])}


def handlers(db, research_id, checkpoint_store):
    def read(tool, id_field, summary):
        def execute(arguments, context):
            call = validate_call(checkpoint_store(),research_id,tool,arguments,context)
            if call['approval_id'] != checkpoint_store().load(research_id)['tool_authorization']['approval_id']:
                raise ValueError('BOUND_SCIENTIFIC_REVIEW_APPROVAL_MISMATCH')
            with db.transaction() as conn:
                observation = summary(conn, research_id, UUID(arguments[id_field]))
            return {'status':'OBSERVED', 'message':json.dumps(observation, sort_keys=True),
                    'limitations':['Read-only registered research evidence. No selection, spending or nomination was authorized.']}
        return execute
    return {'inspect_candidate_recommendation':read('inspect_candidate_recommendation','recommendation_id',_recommendation_summary),
            'inspect_optimization_portfolio':read('inspect_optimization_portfolio','portfolio_id',_portfolio_summary)}


def bounded_acceptance(conn, rid):
    """Evidence gate for a prospective real, separately authorized tool choice.

    A read-only acceptance query never performs the missing model call. Only a
    linked, settled provider call and an intact registered tool receipt count.
    """
    from .external_handoffs import assert_research
    assert_research(conn,rid)
    row = conn.execute('SELECT snapshot,snapshot_sha256 FROM assign_agent_checkpoints WHERE research_id=%s',
                       (str(rid),)).fetchone()
    result = {'qualification':'BOUNDED_LLM_AGENT_AUTONOMY_ACCEPTANCE', 'status':'NOT_VERIFIED',
              'evidence':[], 'scientific_scope':'ONE_AUTHORIZED_OBSERVATION_OF_REGISTERED_EVIDENCE'}
    if not row:
        return result
    state = row['snapshot']
    if digest(state) != row['snapshot_sha256']:
        raise ValueError('AGENT_CHECKPOINT_HASH_MISMATCH')
    if state.get('mode') != 'INDEPENDENT_LLM' or state.get('research_id') != str(rid):
        return result
    tool_scope = ToolAuthorization(**state['tool_authorization'])
    if not set(tool_scope.allowed_tools) <= TOOLS or tool_scope.executable_nodes:
        return result
    models = {c['call_id']:c for c in state['calls'] if c['kind']=='MODEL' and c['status']=='COMPLETED'}
    for call in state['calls']:
        if call['kind']!='TOOL' or call['status']!='COMPLETED' or call.get('tool') not in TOOLS:
            continue
        model = models.get(call['call_id'].removesuffix(':tool'))
        if not model or call['call_id'] != model['call_id']+':tool':
            continue
        joined = conn.execute("""SELECT c.*,s.authorization_sha256 FROM provider_budget_calls c
            JOIN provider_budget_scopes s ON s.approval_id=c.approval_id AND s.research_id=c.research_id
            AND s.pool_id=c.pool_id AND s.purpose=c.purpose AND s.config_sha256=c.config_sha256
            WHERE c.request_id=%s AND c.research_id=%s AND c.status='CONFIRMED' AND c.purpose='PLANNER_DECISION'""",
            (model['call_id'],rid)).fetchone()
        if not joined:
            continue
        receipt = joined['receipt']
        auth = state['provider_authorization']
        if (joined['approval_id'] != auth.get('approval_id') or joined['authorization_sha256'] != digest(auth)
                or joined['config_sha256'] != state['provider_config_sha256']
                or joined['request_sha256'] != model['request_sha256'] or digest(model['request']) != joined['request_sha256']
                or receipt.get('mode') != 'REGISTERED_PRODUCTION' or not receipt.get('response_id')
                or not is_sha256(receipt.get('response_sha256')) or receipt.get('request_id') != model['call_id']
                or receipt.get('request_sha256') != model['request_sha256']
                or receipt.get('purpose') != 'PLANNER_DECISION' or receipt.get('model_id') != auth.get('model_id')
                or receipt.get('provider_id') != auth.get('provider_id')
                or {k:v for k,v in receipt.items() if k!='content'} != model.get('receipt')):
            continue
        grant = conn.execute("""SELECT a.*,r.research_id FROM approvals a JOIN runs r ON r.id=a.run_id
            WHERE a.id::text=%s AND r.research_id=%s""", (joined['approval_id'],rid)).fetchone()
        try:
            validate_approval(grant,state,now=joined['created_at'])
            decision = parse_decision(receipt['content'])
            check_tool(decision,tool_scope,state)
        except (ValueError, KeyError, ProviderDisabled):
            continue
        action = {'tool':call['tool'], 'arguments':call['arguments']}
        if (decision != model.get('decision') or decision.get('action') != 'TOOL'
                or not all(decision.get(k)==v for k,v in action.items()) or digest(action) != call['request_sha256']
                or call.get('approval_id') != tool_scope.approval_id):
            continue
        artifact = conn.execute("""SELECT a.* FROM assign_agent_artifact_bindings b JOIN artifacts a ON a.id=b.artifact_id
            JOIN runs r ON r.id=a.run_id AND r.research_id=b.research_id WHERE b.research_id=%s AND b.call_id=%s
            AND b.request_sha256=%s AND b.mode='INDEPENDENT_LLM' AND b.execution_status='COMPLETED'
            AND b.artifact_type='TOOL_EXECUTION_RECEIPT' AND a.kind='AGENT_TOOL_RECEIPT'""",
            (rid,call['call_id'],call['request_sha256'])).fetchall()
        if len(artifact) != 1:
            continue
        proof = json.loads(verified_bytes(artifact[0]))
        obs = call.get('observation') or {}
        if (proof.get('call_id') == call['call_id'] and proof.get('research_id') == str(rid)
                and proof.get('request_sha256') == call['request_sha256'] and proof.get('tool') == call['tool']
                and proof.get('approval_id') == tool_scope.approval_id and proof.get('mode') == state['mode']
                and proof.get('execution_status') == 'COMPLETED' and obs.get('status') == 'OBSERVED'
                and proof.get('observation') == obs and proof.get('observation_sha256') == digest(obs) == call.get('response_sha256')):
            result['evidence'].append({'tool':call['tool'],'tool_receipt_sha256':artifact[0]['sha256'],
                                       'model_response_sha256':receipt['response_sha256']})
    if result['evidence']:
        result['status'] = 'PASS'
    return result
