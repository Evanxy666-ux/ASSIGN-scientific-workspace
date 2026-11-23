"""Read-only runtime/stage metadata, without network or credential access."""
import json
import hashlib
from uuid import UUID

from .artifacts import verified_bytes
from .db import serializable
from ..scientific.contracts import digest
from ..execution_context import PLATFORM_ROOT


def provider_runtime_status(db, startup_status=None):
    from .provider_bootstrap import provider_bootstrap_status
    runtime = provider_bootstrap_status(db)
    if (runtime['reason'] == 'PROVIDER_RUNTIME_ACTIVATION_REQUIRES_VALIDATED_STARTUP'
        and startup_status and startup_status['status'] == 'BLOCKED'):
        return startup_status
    return runtime


def agent_runtime_status(db, runtime):
    from .provider_budget import status as budget_status
    with db.transaction() as conn:
        items = conn.execute('''SELECT a.research_id,a.revision,a.state,a.updated_at
            FROM assign_agent_checkpoints a JOIN researches r ON r.id::text=a.research_id''').fetchall()
        budgets = budget_status(conn)['items']
        calls = conn.execute('SELECT purpose,status,count(*) AS count FROM provider_budget_calls GROUP BY purpose,status ORDER BY purpose,status').fetchall()
    active = next((p for p in budgets if p['id'] == runtime.get('pool_id')), None)
    configured = bool(runtime.get('configured') and runtime.get('factory_installed'))
    return serializable({'enabled': configured and bool(runtime.get('purpose_ready', {}).get('PLANNER_DECISION')),
        'provider': active['provider_id'] if active else runtime['status'] if configured else 'NOT_CONFIGURED',
        'model': active['model_id'] if active else None, 'provider_runtime': runtime,
        'provider_configured': configured, 'paid_execution_enabled': bool(runtime.get('paid_execution_enabled')),
        'purpose_ready': runtime.get('purpose_ready', {}), 'controller': 'INDEPENDENT_LLM',
        'provider_budget': {'scope': 'PAID_MODEL_CALLS_ONLY', 'items': budgets, 'active_pool_id': runtime.get('pool_id')},
        'gpu_budget_scope': 'SEPARATE_EXACT_CLOUD_EXECUTION_GRANTS',
        'model_calls': calls, 'actual_model_benchmark': 'NOT_INFERRED_FROM_TRANSPORT_CALLS',
        'items': items, 'live_connection_performed': False, 'credential_read_performed': False,
        'execution_requires': ['EXACT_RESEARCH_PURPOSE_APPROVAL', 'REGISTERED_REQUEST', 'CURRENT_BUDGET_PREFLIGHT']})


def syncraft_stages(result, *, confirmed_call=False):
    """An executed provider call and an accepted chemical proposal are separate."""
    proposal = result.get('proposal') or {}
    validation = result.get('validation')
    proposal_status = proposal.get('status')
    format_status = 'FAIL' if proposal_status == 'REJECTED_PROPOSAL' else (
        'PASS' if proposal_status == 'PROPOSED_PENDING_RECONSTRUCTION' and proposal.get('proposal') else 'NOT_RUN')
    pending = 'NOT_RUN_DEPENDENCY_FAILED' if format_status == 'FAIL' else 'NOT_RUN'
    reconstruction = pending if validation is None else ('PASS' if validation.get('status') == 'PASS' else 'HOLD')
    reconstruction_reason = (validation or {}).get('error_code') or (validation or {}).get('scientific_status')
    after_reconstruction = 'NOT_RUN_DEPENDENCY_FAILED' if reconstruction == 'HOLD' else pending
    stereo = (validation or {}).get('source_stereo_preservation')
    stereo_status = after_reconstruction if stereo is None else ('PASS' if stereo.get('status') == 'PASS' and reconstruction == 'PASS' else 'HOLD')
    downstream = 'NOT_RUN_DEPENDENCY_FAILED' if stereo_status in {'HOLD','NOT_RUN_DEPENDENCY_FAILED'} else pending
    stages = [
        {'id': 'provider_call', 'status': 'PASS' if confirmed_call else 'NOT_VERIFIED', 'scope': 'TRANSPORT_AND_USAGE_RECEIPT_ONLY'},
        {'id': 'proposal_format', 'status': format_status, 'reason': proposal.get('error')},
        {'id': 'reconstruction', 'status': reconstruction, 'reason': reconstruction_reason, 'performed': validation is not None},
        {'id': 'identity_stereo_qc', 'status': stereo_status},
        {'id': 'derivative_registration', 'status': 'PASS' if result.get('status') == 'QUALIFIED_FOR_EVALUATION' and stereo_status == 'PASS' and result.get('derivative_record_id') else downstream},
        {'id': 'on_target_d2', 'status': downstream},
        {'id': 'off_target_d2', 'status': downstream},
        {'id': 'plip_admet', 'status': downstream},
        {'id': 'parent_derivative_comparison', 'status': downstream},
    ]
    mode = result.get('mode', proposal.get('mode', 'UNKNOWN'))
    return {'execution_complete_is_scientific_success': False, 'proposal_status': proposal_status,
        'mode': mode, 'source_class': 'REGISTERED_PRODUCTION' if mode == 'REGISTERED_PRODUCTION' and confirmed_call else 'TEST_DOUBLE' if mode == 'TEST_DOUBLE' else 'UNVERIFIED',
        'scientific_status': 'PROPOSAL_FORMAT_REJECTED' if format_status == 'FAIL' else 'HOLD' if reconstruction == 'HOLD' else 'NOT_EVALUATED',
        'scientific_reason': (validation or {}).get('scientific_status') if reconstruction == 'HOLD' else None,
        'reconstruction_performed': validation is not None,
        'stages': [{**stage, 'dependencies': [] if i == 0 else [stages[i - 1]['id']]} for i, stage in enumerate(stages)],
        'automatic_regeneration': False}


def syncraft_run_status(conn, run):
    rows = conn.execute("""SELECT a.* FROM artifacts a JOIN tasks t ON t.run_id=a.run_id AND t.execution_id=a.execution_id
        WHERE a.run_id=%s AND a.kind='SYNCRAFT_PROPOSAL_RESULT' AND t.result->>'proposal_artifact_id'=a.id::text""",
        (run['id'],)).fetchall()
    if len(rows) != 1:
        attempt = registered_generation_attempt(conn, run)
        if attempt:
            stages = syncraft_stages({}, confirmed_call=False)['stages']
            for stage in stages:
                stage['status'] = attempt['call_status'] if stage['id'] == 'provider_call' else 'NOT_RUN'
            return {**attempt, 'execution_complete_is_scientific_success': False,
                    'mode': 'REGISTERED_PRODUCTION', 'source_class': 'REGISTERED_PRODUCTION',
                    'scientific_status': 'NOT_EVALUATED', 'proposal_status': 'NOT_RECEIVED',
                    'received_proposal_count': 0, 'qualified_derivative_count': 0,
                    'stages': stages, 'automatic_regeneration': False,
                    'missing_reason': 'PROVIDER_OUTCOME_UNCONFIRMED_NO_PROPOSAL_NO_RESUBMIT'}
        return {'execution_complete_is_scientific_success': False, 'scientific_status': 'NOT_EVALUATED',
                'stages': [], 'missing_reason': 'UNIQUE_REGISTERED_PROPOSAL_RESULT_REQUIRED', 'automatic_regeneration': False}
    result = json.loads(verified_bytes(rows[0]))
    receipt = (result.get('proposal') or {}).get('provider_receipt') or {}
    call = conn.execute("""SELECT receipt FROM provider_budget_calls WHERE request_id=%s AND status='CONFIRMED'
        AND research_id=%s AND purpose='SYNCRAFT_GENERATION'""", (receipt.get('request_id'),run.get('research_id'))).fetchone()
    confirmed = bool(call and result.get('mode') == 'REGISTERED_PRODUCTION' and receipt.get('purpose') == 'SYNCRAFT_GENERATION' and receipt.get('response_sha256') and all(
        call['receipt'].get(k) == receipt.get(k) for k in ('request_id', 'request_sha256', 'response_sha256', 'purpose', 'provider_id', 'model_id')))
    stages = syncraft_stages(result, confirmed_call=confirmed)
    return {**stages, 'result_artifact_id': str(rows[0]['id']), 'result_artifact_sha256': rows[0]['sha256'],
            'request_id': receipt.get('request_id'), 'call_attempt_count': int(confirmed),
            'received_proposal_count': int(confirmed and stages['proposal_status'] in {'REJECTED_PROPOSAL','PROPOSED_PENDING_RECONSTRUCTION'}),
            'qualified_derivative_count': int(confirmed and any(s['id']=='derivative_registration' and s['status']=='PASS' for s in stages['stages'])),
            'derivative_record_id': result.get('derivative_record_id') if confirmed else None,
            'call_status': 'CONFIRMED' if confirmed else 'NOT_VERIFIED',
            'budget_status': 'USAGE_CONFIRMED_ESTIMATE_NOT_INVOICE' if confirmed else 'NOT_VERIFIED',
            'resubmission_allowed': False}


def registered_generation_attempt(conn, run):
    """An immutable request, purpose approval, scope and call prove an attempt.

    Run parameters or a caller's production flag alone are never sufficient.
    This reads existing records only, including UNKNOWN calls without proposals.
    """
    try:
        p = run.get('parameters') or {}
        if run.get('recipe') != 'SYNCRAFT_PROPOSAL' or p.get('purpose') != 'SYNCRAFT_GENERATION':
            return None
        source_id, artifact_id, approval_id = (UUID(p[k]) for k in ('source_run_id','request_artifact_id','approval_id'))
        source = conn.execute('SELECT * FROM runs WHERE id=%s AND research_id=%s', (source_id,run['research_id'])).fetchone()
        if not source or str(source['execution_id']) != p['source_execution_id']:
            return None
        tasks = conn.execute("""SELECT t.* FROM tasks t JOIN external_jobs e ON e.task_id=t.id
            WHERE t.run_id=%s AND t.execution_id=%s AND t.kind='SYNCRAFT_PROPOSAL'
            AND e.provider='SYNCRAFT_GENERATION' AND e.request_hash=%s AND e.remote_id=%s""",
            (run['id'],run['execution_id'],p['request_sha256'],p['request_id'])).fetchall()
        if len(tasks) != 1 or tasks[0]['parameters'] != p:
            return None
        artifact = conn.execute("""SELECT * FROM artifacts WHERE id=%s AND run_id=%s
            AND execution_id=%s AND kind='SYNCRAFT_REQUEST_DRAFT'""", (artifact_id,source_id,source['execution_id'])).fetchone()
        if not artifact:
            return None
        draft = json.loads(verified_bytes(artifact))
        request = draft['request']
        if (draft.get('schema_version') != 'assign.syncraft_request_draft.v1'
                or draft.get('run_id') != str(source_id) or draft.get('research_id') != str(run['research_id'])
                or draft['request_sha256'] != p['request_sha256'] or digest(request) != p['request_sha256']
                or request['request_id'] != p['request_id'] or request['purpose'] != 'SYNCRAFT_GENERATION'
                or request['research_id'] != str(run['research_id'])):
            return None
        approval = conn.execute("SELECT * FROM approvals WHERE id=%s AND run_id=%s", (approval_id,source_id)).fetchone()
        if (not approval or approval['kind'] != 'SYNCRAFT_GENERATION' or approval['status'] != 'APPROVED'
                or (approval.get('decision') or {}).get('decision') != 'APPROVE'
                or approval['scope'].get('request_sha256') != p['request_sha256']
                or approval['scope'].get('provider_config_sha256') != p['provider_config_sha256']
                or approval['scope'].get('draft_config_sha256') != draft['provider_config']['config_sha256']):
            return None
        call = conn.execute("""SELECT c.*,b.provider_id,b.model_id FROM provider_budget_calls c
            JOIN provider_budget_scopes s ON s.approval_id=c.approval_id AND s.pool_id=c.pool_id
              AND s.research_id=c.research_id AND s.purpose=c.purpose AND s.config_sha256=c.config_sha256
            JOIN provider_budget_pools b ON b.id=c.pool_id
            WHERE c.request_id=%s AND c.request_sha256=%s AND c.approval_id=%s
              AND c.research_id=%s AND c.purpose='SYNCRAFT_GENERATION' AND c.config_sha256=%s""",
            (p['request_id'],p['request_sha256'],str(approval_id),run['research_id'],p['provider_config_sha256'])).fetchone()
        if not call or call['status'] not in {'INTENT','UNKNOWN','CONFIRMED'}:
            return None
        intents = conn.execute("""SELECT * FROM artifacts WHERE run_id=%s AND execution_id=%s
            AND kind='SYNCRAFT_DISPATCH_INTENT'""", (source_id,source['execution_id'])).fetchall()
        matched = []
        for row in intents:
            intent = json.loads(verified_bytes(row))
            if intent.get('request_sha256') == p['request_sha256']:
                matched.append(intent)
        if len(matched) != 1:
            return None
        intent = matched[0]
        expected = {'mode':'REGISTERED_PRODUCTION','request_id':p['request_id'],
            'run_id':str(source_id),'research_id':str(run['research_id']),'approval_id':str(approval_id),
            'provider_config_sha256':p['provider_config_sha256'],'provider_id':call['provider_id'],'model_id':call['model_id']}
        if any(intent.get(k) != v for k,v in expected.items()):
            return None
        return {'production_binding_status':'REGISTERED_REQUEST_SCOPE_APPROVAL_CALL_VERIFIED',
            'request_id':p['request_id'],'request_sha256':p['request_sha256'],'approval_id':str(approval_id),
            'request_artifact_id':str(artifact['id']),'request_artifact_sha256':artifact['sha256'],
            'call_status':call['status'],'call_attempt_count':1,
            'budget_status':'RESERVATION_RETAINED_PENDING_RECONCILIATION' if call['status'] != 'CONFIRMED' else 'USAGE_CONFIRMED_ESTIMATE_NOT_INVOICE',
            'reserved_usd':str(call['reserved_usd']) if call['status'] != 'CONFIRMED' else None,
            'usage_status':'NOT_REPORTED' if call['status'] != 'CONFIRMED' else 'CONFIRMED',
            'resubmission_allowed':False, **_safe_transport_status(p,call)}
    except (KeyError,ValueError,TypeError,OSError,UnicodeError,AttributeError):
        return None


def _safe_transport_status(parameters, call):
    """Read only known allowlisted metadata; never expose provider error text."""
    path = PLATFORM_ROOT / 'provider_receipts' / (digest({'request_id':parameters['request_id']}) + '.response.json')
    try:
        if path.stat().st_size > 2_000_000:
            return {}
        raw = path.read_bytes()
        value = json.loads(raw)
        if not isinstance(value,dict):
            return {}
        expected = {'request_id':parameters['request_id'],'request_sha256':parameters['request_sha256'],
                    'provider_config_sha256':parameters['provider_config_sha256'],'purpose':'SYNCRAFT_GENERATION',
                    'provider_id':call['provider_id'],'model_id':call['model_id'],'stage':'response'}
        code = value.get('http_status')
        if any(value.get(k) != v for k,v in expected.items()) or type(code) is not int or not 100 <= code <= 599:
            return {}
        return {'http_status':code,'transport_receipt_sha256':hashlib.sha256(raw).hexdigest()}
    except (OSError,ValueError,TypeError,UnicodeError):
        return {}
