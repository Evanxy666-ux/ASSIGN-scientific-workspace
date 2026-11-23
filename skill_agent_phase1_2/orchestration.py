"""Deterministic planning and capability routing only. Never executes a plan."""
DEPENDENCIES={'identity':[],'contacts':['identity'],'admet':['identity'],
              'evidence':['contacts','admet'],'d2-replay':[],'prediction':['identity']}

def plan(goals):
    skills=[]
    def visit(n):
        if n not in DEPENDENCIES:raise ValueError('UNKNOWN_GOAL')
        for d in DEPENDENCIES[n]:visit(d)
        if n not in skills:skills.append(n)
    for goal in goals:visit('evidence' if goal=='evidence-report' else goal)
    return {'skills':skills,'execution_authorized':False,
            'state':'WAITING_HUMAN_AUTHORIZATION' if 'prediction' in skills else 'PLAN_ONLY',
            'remote_executor':'OpenClaw_AFTER_SEPARATE_AUTHORIZATION',
            'planner_lease':'ONE_NAMED_PLANNER_PER_TASK_REQUIRED',
            'history_note':'OpenClaw historical agent planning is not disabled or reassigned by this design.'}

def select_backend(capabilities,protocol_hash,environment_hash,preferred=None):
    """Only exact, current capabilities qualify. No fallback to a different protocol."""
    eligible=[c for c in capabilities if c.get('verification')=='CURRENTLY_VERIFIED'
              and c.get('protocol_hash')==protocol_hash and c.get('environment_hash')==environment_hash
              and c.get('backend') in ['LOCAL_WINDOWS','CLOUD_OPENCLAW']]
    if preferred:eligible=[c for c in eligible if c['backend']==preferred]
    if len(eligible)!=1:return {'state':'CAPABILITY_VERIFICATION_REQUIRED','execution_authorized':False}
    c=eligible[0]
    return {'backend':c['backend'],'state':'WAITING_HUMAN_AUTHORIZATION' if c['backend']=='CLOUD_OPENCLAW' else 'LOCAL_FIXTURE_ONLY',
            'execution_authorized':False,'remote_transport_implemented':False}

def transfer_plan(artifacts):
    """Validate metadata for a future read-only transfer; no SSH/SFTP is imported."""
    import re
    destinations=set()
    for a in artifacts:
        if set(a)!={'job_id','source','destination','sha256','attempt_id','protocol_id'}:raise ValueError('TRANSFER_SCHEMA')
        if not re.fullmatch('[a-f0-9]{64}',a['sha256']):raise ValueError('HASH_REQUIRED')
        if a['destination'] in destinations:raise ValueError('DESTINATION_COLLISION')
        destinations.add(a['destination'])
    return {'state':'DRAFT_ONLY','artifacts':artifacts,'overwrite':False,'execution_authorized':False}

def remote_intent(intent):
    """Prepare an immutable, non-dispatchable remote action contract only."""
    import re
    required={'task_id','planner_owner','action','job_ids','protocol_id','protocol_hash',
              'environment_hash','input_manifest_hash','authorization_id','prior_attempt_id'}
    if set(intent)!=required:raise ValueError('REMOTE_INTENT_SCHEMA')
    if intent['planner_owner'] not in ['Codex','OpenClaw']:raise ValueError('PLANNER_OWNER_REQUIRED')
    if intent['action'] not in ['READ_STATUS','FETCH_RESULTS','SUBMIT','RESUME','RETRY']:raise ValueError('ACTION_NOT_ALLOWED')
    if not intent['task_id'] or not intent['protocol_id']:raise ValueError('TASK_PROTOCOL_REQUIRED')
    if not intent['job_ids'] or len(set(intent['job_ids']))!=len(intent['job_ids']):raise ValueError('JOB_SCOPE_NOT_UNIQUE')
    for k in ['protocol_hash','environment_hash','input_manifest_hash']:
        if not re.fullmatch('[a-f0-9]{64}',intent[k]):raise ValueError('BINDING_HASH_REQUIRED')
    if intent['action'] in ['RESUME','RETRY'] and not intent['prior_attempt_id']:raise ValueError('PRIOR_ATTEMPT_REQUIRED')
    # An arbitrary caller-supplied authorization_id is NOT an approval verifier.
    return {'intent':intent,'state':'WAITING_REVIEW','dispatch_enabled':False,
            'authorization_verified':False,'remote_connected':False,
            'reason':'NO_REMOTE_TRANSPORT_OR_APPROVAL_VERIFIER_IN_PHASE1_2'}
