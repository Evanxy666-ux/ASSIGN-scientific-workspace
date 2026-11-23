"""Purpose-bound queue tools; old controller authorizations gain no new tools."""
import json
from uuid import UUID
from .db import event
from ..scientific.contracts import digest


def validate_call(store, research_id, tool, arguments, context):
    snapshot = store.load(research_id)
    calls = [c for c in snapshot['calls'] if c['call_id'] == context.get('call_id') and c['kind'] == 'TOOL']
    if (len(calls) != 1 or calls[0]['status'] not in {'INTENT','UNKNOWN'} or calls[0]['tool'] != tool
        or calls[0]['arguments'] != arguments or context.get('research_id') != research_id
        or calls[0]['request_sha256'] != digest({'tool':tool,'arguments':arguments})
        or context.get('request_sha256') != calls[0]['request_sha256']):
        raise ValueError('SCIENTIFIC_AGENT_CALL_BINDING_MISMATCH')
    # Re-check immutable tool scope here, not just in the Planner loop.
    from ..agent.policy_guard import ToolAuthorization, check_tool
    check_tool({'tool':tool,'arguments':arguments}, ToolAuthorization(**snapshot['tool_authorization']), snapshot)
    return calls[0]


def handlers(db, research_id, checkpoint_store):
    def inspect_plan(arguments, context):
        validate_call(checkpoint_store(),research_id,'inspect_evaluation_plan',arguments,context)
        with db.transaction() as conn:
            plan=conn.execute('SELECT * FROM evaluation_plans WHERE id=%s AND research_id=%s',
                              (UUID(arguments['plan_id']),research_id)).fetchone()
            if not plan or digest(plan['plan'])!=plan['plan_sha256']:
                return {'status':'HOLD','message':'Registered intact evaluation plan required'}
            return {'status':'OBSERVED','message':json.dumps({'plan_sha256':plan['plan_sha256'],
                'hold_reasons':plan['plan'].get('hold_reasons',[]),'external_submission_authorized':False})[:580],
                'limitations':['Reading a frozen plan does not authorize or submit GPU computation.']}

    def continue_handoff(arguments, context):
        validate_call(checkpoint_store(),research_id,'continue_verified_handoff',arguments,context)
        from .external_handoffs import get_handoff
        from .handoff_continuation import enqueue_continuation
        with db.transaction() as conn:
            handoff=get_handoff(conn,UUID(arguments['handoff_id']),lock=True)
            if str(handoff['research_id'])!=research_id:
                raise ValueError('AGENT_HANDOFF_RESEARCH_MISMATCH')
            result=enqueue_continuation(conn,handoff,UUID(arguments['approval_id']))
            continuation=result.get('continuation') or {}
            return {'status':'QUEUED' if continuation.get('task_created') else 'HOLD',
                'message':json.dumps(continuation)[:580],
                'limitations':['Only local qualification preflight may be queued. No GPU permission is granted.']}

    def generation(arguments, context):
        call=validate_call(checkpoint_store(),research_id,'enqueue_approved_generation',arguments,context)
        from .syncraft_queue import enqueue_generation
        from .syncraft_dispatch import DispatchRequest
        with db.transaction() as conn:
            source=conn.execute('SELECT id FROM runs WHERE id=%s AND research_id=%s',
                                (UUID(arguments['source_run_id']),research_id)).fetchone()
            if not source:
                raise ValueError('AGENT_GENERATION_RESEARCH_MISMATCH')
            run=enqueue_generation(conn,db,source['id'],DispatchRequest(
                request_artifact_id=arguments['request_artifact_id'],approval_id=arguments['approval_id']))
            # The queue enforces request idempotency, separate purpose approval,
            # account preflight and the existing shared budget. No direct model call.
            event(conn,run['id'],'AGENT_REFERENCED_GENERATION_QUEUE',{'call_id':call['call_id'],
                'request_sha256':call['request_sha256'],'research_id':research_id,'new_authorization':False})
            return {'status':'QUEUED','message':json.dumps({'generation_run_id':str(run['id']),'status':run['status']}),
                'limitations':['Queue acceptance is not a model response, derivative registration, or scientific improvement.']}
    return {'inspect_evaluation_plan':inspect_plan,'continue_verified_handoff':continue_handoff,
            'enqueue_approved_generation':generation}
