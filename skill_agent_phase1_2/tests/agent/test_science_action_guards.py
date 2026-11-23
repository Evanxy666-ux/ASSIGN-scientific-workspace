"""Synthetic stored-call boundary tests; no DB, provider, network or real job."""
from copy import deepcopy
from types import SimpleNamespace
import pytest
from skill_agent_phase1_2.agent.policy_guard import ToolAuthorization, PolicyViolation
from skill_agent_phase1_2.agent.tool_catalog import tool_schemas
from skill_agent_phase1_2.backend.agent_science_actions import validate_call
from skill_agent_phase1_2.scientific.contracts import digest


def stored_call(tool='inspect_evaluation_plan', arguments=None, research='synthetic-research'):
    arguments = arguments or {'plan_id': 'synthetic-plan'}
    call = {'call_id': 'synthetic-model:tool', 'kind': 'TOOL', 'status': 'INTENT',
            'tool': tool, 'arguments': arguments, 'approval_id': 'synthetic-tool-approval',
            'request_sha256': digest({'tool': tool, 'arguments': arguments})}
    snapshot = {'research_id': research, 'calls': [call], 'node_specs': {}, 'completed_nodes': [],
        'tool_authorization': ToolAuthorization(research, call['approval_id'],
            allowed_tools=(tool,), allowed_ids=tuple(arguments.values()), approved=True).to_dict()}
    context = {'research_id': research, 'call_id': call['call_id'], 'request_sha256': call['request_sha256']}
    return snapshot, context, arguments


def store(snapshot):
    return SimpleNamespace(load=lambda research: deepcopy(snapshot))


@pytest.mark.parametrize('tool,arguments', [
    ('inspect_evaluation_plan', {'plan_id': 'plan'}),
    ('continue_verified_handoff', {'handoff_id': 'handoff', 'approval_id': 'exact-local-approval'}),
    ('enqueue_approved_generation', {'source_run_id': 'source', 'request_artifact_id': 'request', 'approval_id': 'exact-purpose-approval'})])
def test_only_exact_persisted_scientific_call_is_accepted(tool, arguments):
    snapshot, context, arguments = stored_call(tool, arguments)
    assert validate_call(store(snapshot), snapshot['research_id'], tool, arguments, context) == snapshot['calls'][0]
    snapshot['calls'][0]['status'] = 'UNKNOWN'
    assert validate_call(store(snapshot), snapshot['research_id'], tool, arguments, context)['status'] == 'UNKNOWN'


@pytest.mark.parametrize('tamper', ['missing', 'duplicate', 'complete', 'wrong_kind', 'tool', 'arguments', 'call_hash', 'context_hash', 'context_research'])
def test_stale_or_mismatched_call_never_reaches_scientific_handler(tamper):
    snapshot, context, arguments = stored_call()
    call = snapshot['calls'][0]
    if tamper == 'missing': snapshot['calls'] = []
    elif tamper == 'duplicate': snapshot['calls'].append(deepcopy(call))
    elif tamper == 'complete': call['status'] = 'COMPLETED'
    elif tamper == 'wrong_kind': call['kind'] = 'MODEL'
    elif tamper == 'tool': call['tool'] = 'enqueue_approved_generation'
    elif tamper == 'arguments': call['arguments'] = {'plan_id': 'other'}
    elif tamper == 'call_hash': call['request_sha256'] = '0' * 64
    elif tamper == 'context_hash': context['request_sha256'] = '0' * 64
    elif tamper == 'context_research': context['research_id'] = 'other-research'
    with pytest.raises(ValueError, match='CALL_BINDING_MISMATCH'):
        validate_call(store(snapshot), snapshot['research_id'], 'inspect_evaluation_plan', arguments, context)


@pytest.mark.parametrize('tamper', ['not_approved', 'old_tools', 'foreign_scope', 'missing_id', 'free_path'])
def test_new_catalog_does_not_expand_old_authorization(tamper):
    snapshot, context, arguments = stored_call()
    authority = snapshot['tool_authorization']
    if tamper == 'not_approved': authority['approved'] = False
    elif tamper == 'old_tools': authority['allowed_tools'] = ['inspect_task', 'list_capabilities']
    elif tamper == 'foreign_scope': authority['research_id'] = 'other'
    elif tamper == 'missing_id': authority['allowed_ids'] = []
    elif tamper == 'free_path':
        arguments['plan_id'] = 'C:/unregistered.json'
        authority['allowed_ids'] = [arguments['plan_id']]
        snapshot['calls'][0]['request_sha256'] = digest({'tool':'inspect_evaluation_plan','arguments':arguments})
        context['request_sha256'] = snapshot['calls'][0]['request_sha256']
    with pytest.raises(PolicyViolation):
        validate_call(store(snapshot), snapshot['research_id'], 'inspect_evaluation_plan', arguments, context)
    assert {item['name'] for item in tool_schemas(['inspect_task', 'list_capabilities'])} == {'inspect_task', 'list_capabilities'}
