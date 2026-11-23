"""ID-only Agent actions over the same root guards and persistent queues.

Adding these handlers never extends an existing controller's allowed tools or
IDs. No handler approves a root, installs a runtime, reads credentials, or calls
a model/SSH transport directly. Queue acceptance is not scientific completion.
"""
import json
from uuid import UUID

from .agent_science_actions import validate_call
from .research_execution import get_root, need, _source_guard


def handlers(db, research_id, checkpoint_store):
    def checked(conn, tool, arguments, context):
        call = validate_call(checkpoint_store(), research_id, tool, arguments, context)
        root = get_root(conn, UUID(arguments['root_id']))
        need(str(root['research_id']) == str(research_id), 'AGENT_ROOT_RESEARCH_MISMATCH')
        _source_guard(conn, root)
        return root, call

    def inspect(arguments, context):
        from .research_execution import root_status
        with db.transaction() as conn:
            root, _ = checked(conn, 'inspect_research_execution', arguments, context)
            result = root_status(conn, root)
            # Deliberately exclude input chemistry, paths, coordinates and full
            # scientific records from the default Planner observation.
            return {'status': 'OBSERVED', 'message': json.dumps({
                'root_id': str(root['id']), 'status': result['status'],
                'approval_status': result['approval_status'],
                'hold_reasons': [str(reason)[:70] for reason in result['hold_reasons'][:4]],
                'remaining_reason_count': max(0, len(result['hold_reasons'])-4)}, ensure_ascii=True),
                'limitations': ['Execution state is separate from scientific qualification.']}

    def local(arguments, context):
        from .research_compiler import queue_local_dependencies
        with db.transaction() as conn:
            root, call = checked(conn, 'queue_research_local_dependencies', arguments, context)
            result = queue_local_dependencies(conn, root['id'], UUID(arguments['run_id']))
            return {'status': 'QUEUED' if result['local_tasks_queued'] else 'OBSERVED',
                'message': json.dumps({'run_id': arguments['run_id'], **result}),
                'limitations': ['D2 remains paused until its exact root-derived execution gate passes.']}

    def gpu(arguments, context):
        from .research_execution import queue_root_gpu_slot, QueueGpuSlot
        from ..scientific.contracts import digest
        with db.transaction() as conn:
            root, call = checked(conn, 'queue_research_gpu_slot', arguments, context)
            # Resolve target selectors only from the server-frozen branch; the
            # model cannot introduce a target, construct or MSA in arguments.
            branch = conn.execute('''SELECT b.* FROM research_compiler_branches b
                JOIN tasks t ON t.run_id=b.run_id
                WHERE b.root_id=%s AND t.id=%s''',
                (root['id'], UUID(arguments['task_id']))).fetchone()
            need(branch and digest(branch['binding']) == branch['binding_sha256'],
                 'AGENT_REGISTERED_ROOT_BRANCH_REQUIRED')
            need(any(slot['slot_id'] == arguments['slot_id'] for slot in branch['binding']['slots']),
                 'AGENT_FROZEN_ROOT_SLOT_REQUIRED')
            selected = branch['binding'].get('selection') or {}
            result = queue_root_gpu_slot(conn, db, root['id'], arguments['slot_id'],
                QueueGpuSlot(task_id=UUID(arguments['task_id']),
                    handoff_id=selected.get('handoff_id'), target_panel_id=selected.get('target_panel_id')))
            return {'status': 'QUEUED', 'message': json.dumps({
                'root_id': str(root['id']), 'slot_id': arguments['slot_id'],
                'task_id': arguments['task_id'], 'task_status': result['task_status'],
                'cloud_submission_performed_by_tool': False}),
                'limitations': ['The independent Worker rechecks approval, identity, environment and budget before any submission. No prediction is complete.']}

    def batch(arguments, context):
        from .syncraft_batch import start_batch
        from .research_execution import _approval
        with db.transaction() as conn:
            root, call = checked(conn, 'start_research_syncraft_batch', arguments, context)
            approval, _ = _approval(conn, root, require_approved=True)
            record = conn.execute('SELECT * FROM syncraft_batches WHERE id=%s AND research_id=%s',
                (UUID(arguments['batch_id']), root['research_id'])).fetchone()
            need(record and record['contract'].get('research_root_id') == str(root['id'])
                 and record['contract'].get('research_root_contract_sha256') == root['contract_sha256'],
                 'AGENT_ROOT_BATCH_BINDING_REQUIRED')
            result = start_batch(conn, db, record['id'], approval['id'])
            return {'status': 'QUEUED', 'message': json.dumps({
                'batch_id': arguments['batch_id'], 'status': result['status']}),
                'limitations': ['B is rule enumeration with model-guided selection. Queue acceptance is not an accepted derivative.']}

    def assess(arguments, context):
        from .optimization_objectives import register_objective_assessment, ObjectiveAssessment
        with db.transaction() as conn:
            root, _ = checked(conn, 'assess_research_objective', arguments, context)
            result = register_objective_assessment(conn, root['objective_id'], ObjectiveAssessment())
            report = result['report']
            return {'status': 'OBSERVED', 'scientific_status': 'READY' if report['formal_optimization_ready'] else 'HOLD',
                'message': json.dumps({'assessment_id': str(result['id']), 'assessment_sha256': result['report_sha256']}),
                'limitations': ['Only existing source-bound evidence is assessed; this grants no execution authority.']}

    return {'inspect_research_execution': inspect, 'queue_research_local_dependencies': local,
            'queue_research_gpu_slot': gpu, 'start_research_syncraft_batch': batch,
            'assess_research_objective': assess}
