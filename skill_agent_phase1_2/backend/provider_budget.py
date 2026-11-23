"""Shared parent budget, independent of the existing purpose-specific guards.

Registration/activation are trusted local operations, never public API or LLM
tools. INTENT/UNKNOWN remain reserved; retrying an unknown call cannot send it.
"""
from decimal import Decimal, ROUND_CEILING
from datetime import datetime, timezone
from uuid import uuid4

from .db import json_value, serializable
from ..providers.base import ProviderDisabled, ProviderUnknown, ProviderResult
from ..scientific.contracts import digest, is_sha256

LIMITS = {'SYNCRAFT_GENERATION': 1, 'PLANNER_DECISION': 32}
REQUIRED_CONDITIONS = ('account_balance_verified', 'prior_usage_reconciled',
                       'retention_permission_verified', 'model_and_pricing_verified',
                       'exact_call_list_registered')


def _base_allowance(pool):
    return {'version': 1, 'pool_id': str(pool['id']), 'authority_sha256': pool['authority_sha256'],
            'limit_usd': str(pool['limit_usd']), 'max_calls': LIMITS.copy()}


def _allowances(conn, pool):
    rows = conn.execute('SELECT * FROM provider_allowance_amendments WHERE pool_id=%s ORDER BY version',
                        (pool['id'],)).fetchall()
    previous_sha=digest(_base_allowance(pool))
    previous_version=previous_limit=1
    approvals,requests=set(),set()
    for row in rows:
        payload = row['payload']
        if (not isinstance(payload, dict) or digest(payload) != row['amendment_sha256']
                or row['previous_allowance_sha256'] != previous_sha
                or row['version'] != previous_version+1 or row['purpose'] != 'SYNCRAFT_GENERATION'
                or row['cumulative_max_calls'] != previous_limit+1
                or payload.get('schema_version') != ('assign.provider_allowance.v2' if row['version']==2 else 'assign.provider_allowance.v3')
                or payload.get('counts_reset') is not False or payload.get('new_pool_created') is not False
                or row['approval_id'] in approvals or row['request_sha256'] in requests
                or any(str(payload.get(key)) != str(row[key]) for key in (
                    'amendment_key', 'pool_id', 'version', 'purpose', 'cumulative_max_calls',
                    'authority_sha256', 'previous_allowance_sha256', 'approval_id', 'request_sha256', 'config_sha256'))):
            raise ProviderDisabled('IMMUTABLE_ALLOWANCE_BINDING_INVALID')
        previous_sha=row['amendment_sha256']
        previous_version,previous_limit=row['version'],row['cumulative_max_calls']
        approvals.add(row['approval_id']);requests.add(row['request_sha256'])
    return rows


def effective_limits(conn, pool):
    limits = LIMITS.copy()
    for row in _allowances(conn, pool):
        limits[row['purpose']] = row['cumulative_max_calls']
    return limits


def register_allowance_amendment(conn, pool_id, *, amendment_key, authority_sha256,
                                 approval_id, request_sha256, config_sha256,
                                 cumulative_max_calls=2, approved=False):
    """Trusted explicit approval only; retains the same USD pool and every call.

    No route, model tool, migration or startup calls this function. The extra
    allowance is bound to one new exact request/config/approval, not reusable.
    """
    if (approved is not True or not amendment_key or type(cumulative_max_calls) is not int
            or cumulative_max_calls < 2 or not all(is_sha256(value) for value in
                (authority_sha256, request_sha256, config_sha256))):
        raise ProviderDisabled('EXPLICIT_SINGLE_CALL_ALLOWANCE_APPROVAL_REQUIRED')
    pool = conn.execute('SELECT * FROM provider_budget_pools WHERE id=%s FOR UPDATE', (pool_id,)).fetchone()
    if not pool or pool['status'] == 'REVOKED' or usd(pool['limit_usd']) != usd('10'):
        raise ProviderDisabled('EXISTING_SHARED_TEN_USD_POOL_REQUIRED')
    scope = conn.execute('SELECT * FROM provider_budget_scopes WHERE approval_id=%s', (approval_id,)).fetchone()
    if (not scope or str(scope['pool_id']) != str(pool_id) or scope['purpose'] != 'SYNCRAFT_GENERATION'
            or scope['config_sha256'] != config_sha256):
        raise ProviderDisabled('NEW_EXACT_GENERATION_SCOPE_REQUIRED')
    existing = _allowances(conn, pool)
    for old in existing:
        if old['amendment_key']==amendment_key:
            if any(str(old[key])!=str(value) for key,value in {
                    'authority_sha256':authority_sha256,'approval_id':approval_id,
                    'request_sha256':request_sha256,'config_sha256':config_sha256,
                    'cumulative_max_calls':cumulative_max_calls}.items()):
                raise ProviderDisabled('IMMUTABLE_ALLOWANCE_AMENDMENT_CONFLICT')
            return old  # Exact replay only; no new grant or mutation.
    previous_version=existing[-1]['version'] if existing else 1
    previous_limit=existing[-1]['cumulative_max_calls'] if existing else 1
    if cumulative_max_calls!=previous_limit+1:
        raise ProviderDisabled('ALLOWANCE_MUST_INCREMENT_LATEST_BY_EXACTLY_ONE')
    if any(row['approval_id']==approval_id or row['request_sha256']==request_sha256 for row in existing):
        raise ProviderDisabled('ALLOWANCE_REQUIRES_UNUSED_APPROVAL_AND_REQUEST')
    approval=conn.execute('''SELECT a.*,r.research_id AS bound_research_id FROM approvals a
        JOIN runs r ON r.id=a.run_id WHERE a.id::text=%s''',(str(approval_id),)).fetchone()
    grant=approval.get('scope',{}) if approval else {}
    decision=approval.get('decision') or {} if approval else {}
    try:
        expires=datetime.fromisoformat(grant['expires_at'].replace('Z','+00:00'))
        fresh=expires.tzinfo is not None and expires>datetime.now(timezone.utc)
    except (KeyError,TypeError,ValueError):fresh=False
    if (not approval or approval['kind']!='SYNCRAFT_GENERATION' or approval['status']!='APPROVED'
            or str(approval['bound_research_id'])!=str(scope['research_id'])
            or decision.get('decision')!='APPROVE' or decision.get('authority_sha256')!=authority_sha256
            or type(decision.get('additional_calls')) is not int or decision['additional_calls']!=1
            or decision.get('automatic_retry') is not False or not fresh
            or type(grant.get('max_calls')) is not int or grant['max_calls']!=1
            or grant.get('request_sha256')!=request_sha256
            or grant.get('provider_config_sha256')!=config_sha256):
        raise ProviderDisabled('PERSISTED_EXACT_SINGLE_CALL_APPROVAL_REQUIRED')
    calls=conn.execute('''SELECT approval_id,request_sha256 FROM provider_budget_calls
        WHERE pool_id=%s AND purpose='SYNCRAFT_GENERATION' AND batch_id IS NULL ''',(pool_id,)).fetchall()
    if len(calls)!=previous_limit:
        raise ProviderDisabled('PREVIOUS_ALLOWANCE_MUST_BE_CONSUMED_BEFORE_INCREMENT')
    if any(row['approval_id']==approval_id or row['request_sha256']==request_sha256 for row in calls):
        raise ProviderDisabled('ALLOWANCE_REQUIRES_UNUSED_APPROVAL_AND_REQUEST')
    payload = {'schema_version': 'assign.provider_allowance.v2' if previous_version==1 else 'assign.provider_allowance.v3', 'amendment_key': amendment_key,
        'pool_id': str(pool_id), 'version': previous_version+1, 'purpose': 'SYNCRAFT_GENERATION',
        'cumulative_max_calls': cumulative_max_calls, 'authority_sha256': authority_sha256,
        'previous_allowance_sha256': existing[-1]['amendment_sha256'] if existing else digest(_base_allowance(pool)), 'approval_id': approval_id,
        'request_sha256': request_sha256, 'config_sha256': config_sha256,
        'counts_reset': False, 'new_pool_created': False}
    return conn.execute('''INSERT INTO provider_allowance_amendments
        (amendment_key,pool_id,version,purpose,cumulative_max_calls,authority_sha256,
         previous_allowance_sha256,amendment_sha256,approval_id,request_sha256,config_sha256,payload)
        VALUES(%s,%s,%s,'SYNCRAFT_GENERATION',%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *''',
        (amendment_key,pool_id,payload['version'],cumulative_max_calls,authority_sha256,payload['previous_allowance_sha256'],digest(payload),
         approval_id,request_sha256,config_sha256,json_value(payload))).fetchone()


def usd(value):
    try:
        result = Decimal(str(value))
        if not result.is_finite() or result < 0:
            raise ValueError()
        return result.quantize(Decimal('0.0000000001'), rounding=ROUND_CEILING)
    except Exception:
        raise ProviderDisabled('FINITE_NONNEGATIVE_USD_REQUIRED') from None


def register_pool(conn, *, authorization_key, authority_sha256,
                  provider_id='DeepSeek Official API', model_id='deepseek-v4-pro'):
    """Record the confirmed grant with execution OFF pending explicit checks."""
    if not is_sha256(authority_sha256) or not authorization_key:
        raise ProviderDisabled('AUTHORITY_RECEIPT_REQUIRED')
    row = conn.execute('''INSERT INTO provider_budget_pools
        (id,authorization_key,authority_sha256,provider_id,model_id,currency,limit_usd,status,conditions)
        VALUES(%s,%s,%s,%s,%s,'USD',10,'HOLD_RECONCILIATION',%s)
        ON CONFLICT(authorization_key) DO NOTHING RETURNING *''',
        (uuid4(),authorization_key,authority_sha256,provider_id,model_id,
         json_value({k:False for k in REQUIRED_CONDITIONS}))).fetchone()
    if row is None:
        row = conn.execute('SELECT * FROM provider_budget_pools WHERE authorization_key=%s',
                           (authorization_key,)).fetchone()
        if (row['authority_sha256'], row['provider_id'], row['model_id']) != (authority_sha256,provider_id,model_id):
            raise ProviderDisabled('SHARED_AUTHORIZATION_CONFLICT')
    return row


def activate_pool(conn, pool_id, *, conditions, prior_spend_usd):
    """Caller supplies reviewed evidence hashes; no automatic assumption of $0."""
    if any(conditions.get(k) is not True for k in REQUIRED_CONDITIONS):
        raise ProviderDisabled('PROVIDER_EXECUTION_CONDITIONS_NOT_MET')
    if not all(is_sha256(conditions.get(k+'_sha256')) for k in REQUIRED_CONDITIONS):
        raise ProviderDisabled('PROVIDER_CONDITION_EVIDENCE_REQUIRED')
    amount = usd(prior_spend_usd)
    pool = conn.execute('SELECT * FROM provider_budget_pools WHERE id=%s FOR UPDATE',(pool_id,)).fetchone()
    if not pool or pool['status']=='REVOKED' or amount < pool['prior_spend_usd'] or amount>=pool['limit_usd']:
        raise ProviderDisabled('PROVIDER_POOL_UNAVAILABLE')
    summary = pool_summary(conn,pool)
    if amount + usd(summary['confirmed_call_spend_usd']) + usd(summary['reserved_usd']) > pool['limit_usd']:
        raise ProviderDisabled('SHARED_BUDGET_EXHAUSTED')
    conn.execute('UPDATE provider_budget_pools SET status=%s,conditions=%s,prior_spend_usd=%s WHERE id=%s',
                 ('READY',json_value(conditions),amount,pool_id))


def bind_scope(conn, pool_id, config, authorization):
    config.validate()
    pool = conn.execute('SELECT * FROM provider_budget_pools WHERE id=%s FOR UPDATE',(pool_id,)).fetchone()
    if not pool or (pool['provider_id'],pool['model_id']) != (config.provider_id,config.model_id):
        raise ProviderDisabled('SHARED_POOL_PROVIDER_MISMATCH')
    if authorization.purpose not in LIMITS or authorization.max_calls > effective_limits(conn,pool)[authorization.purpose]:
        raise ProviderDisabled('PURPOSE_CALL_LIMIT_EXCEEDS_USER_SCOPE')
    values=(authorization.approval_id,pool_id,authorization.research_id,authorization.purpose,
            config.sha256,digest(authorization.to_dict()))
    conn.execute('''INSERT INTO provider_budget_scopes
        (approval_id,pool_id,research_id,purpose,config_sha256,authorization_sha256)
        VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT(approval_id) DO NOTHING''',values)
    row=conn.execute('SELECT * FROM provider_budget_scopes WHERE approval_id=%s',(authorization.approval_id,)).fetchone()
    if tuple(str(row[k]) for k in ('approval_id','pool_id','research_id','purpose','config_sha256','authorization_sha256')) != tuple(map(str,values)):
        raise ProviderDisabled('PROVIDER_PURPOSE_SCOPE_CONFLICT')


def pool_summary(conn,pool):
    allowances = _allowances(conn, pool)
    limits = LIMITS.copy()
    for amendment in allowances:
        limits[amendment['purpose']] = amendment['cumulative_max_calls']
    calls=conn.execute('SELECT purpose,status,reserved_usd,actual_usd FROM provider_budget_calls WHERE pool_id=%s',(pool['id'],)).fetchall()
    spent=sum((r['actual_usd'] for r in calls if r['status']=='CONFIRMED'),Decimal(0))
    reserved=sum((r['reserved_usd'] for r in calls if r['status']!='CONFIRMED'),Decimal(0))
    available=max(Decimal(0),pool['limit_usd']-pool['prior_spend_usd']-spent-reserved)
    return {'id':str(pool['id']),'authorization_key':pool['authorization_key'],
        'provider_id':pool['provider_id'],'model_id':pool['model_id'],'currency':pool['currency'],
        'limit_usd':str(pool['limit_usd']),'confirmed_spend_usd':str(pool['prior_spend_usd']+spent),
        'confirmed_call_spend_usd':str(spent),'reserved_usd':str(reserved),'available_usd':str(available),
        # Keep the two confirmed_* fields for existing accounting clients: they
        # confirm response usage, not the provider's invoiced monetary charge.
        'accounted_spend_usd':str(pool['prior_spend_usd']+spent),
        'estimated_call_spend_usd':str(spent),'prior_reconciled_spend_usd':str(pool['prior_spend_usd']),
        'provider_invoice':False,
        'cost_basis':{'kind':'CONSERVATIVE_USD_MAXIMUM_ESTIMATE','currency':'USD',
            'method':'REPORTED_TOKEN_USAGE_TIMES_REGISTERED_MAXIMUM_UNIT_PRICES',
            'applies_to':'estimated_call_spend_usd','provider_invoice':False},
        'prior_reconciliation':{'reviewed':pool['conditions'].get('prior_usage_reconciled') is True,
            'evidence_sha256':pool['conditions'].get('prior_usage_reconciled_sha256')},
        'status':'EXHAUSTED' if pool['status']=='READY' and available==0 else pool['status'],
        'max_calls':limits, 'base_max_calls': LIMITS.copy(),
        'allowance_version': allowances[-1]['version'] if allowances else 1,
        'allowance_amendments': [{k: row[k] for k in ('amendment_key', 'amendment_sha256', 'authority_sha256',
            'purpose', 'cumulative_max_calls', 'approval_id', 'request_sha256', 'config_sha256')} for row in allowances],
        'calls_used':{p:sum(r['purpose']==p for r in calls) for p in LIMITS},
        **{k:pool['conditions'].get(k) is True for k in REQUIRED_CONDITIONS},
        'account_balance_is_research_spend':False,'currency_conversion_performed':False}


def status(conn):
    pools=conn.execute('SELECT * FROM provider_budget_pools ORDER BY created_at').fetchall()
    return {'schema_version':'assign.provider_budgets.v1','items':[pool_summary(conn,p) for p in pools],
            'paid_execution_enabled':False,
            'note':'Budget readiness alone does not install a production Provider or grant tool execution.'}


class SharedBudgetLedger:
    def __init__(self,db,pool_id):
        self.db,self.pool_id=db,str(pool_id)

    def reserve(self,config,authorization,request,preflight):
        with self.db.transaction() as conn:
            pool=conn.execute('SELECT * FROM provider_budget_pools WHERE id=%s FOR UPDATE',(self.pool_id,)).fetchone()
            if not pool or pool['status']!='READY' or any(pool['conditions'].get(k) is not True for k in REQUIRED_CONDITIONS):
                raise ProviderDisabled('SHARED_BUDGET_RECONCILIATION_REQUIRED')
            scope=conn.execute('SELECT * FROM provider_budget_scopes WHERE approval_id=%s',(authorization.approval_id,)).fetchone()
            expected=(self.pool_id,authorization.research_id,authorization.purpose,config.sha256,digest(authorization.to_dict()))
            if not scope or tuple(str(scope[k]) for k in ('pool_id','research_id','purpose','config_sha256','authorization_sha256')) != expected:
                raise ProviderDisabled('SHARED_BUDGET_SCOPE_NOT_REGISTERED')
            old=conn.execute('SELECT * FROM provider_budget_calls WHERE request_id=%s',(request['request_id'],)).fetchone()
            if old:
                if (str(old['pool_id']),old['approval_id'],old['request_sha256'],old['config_sha256']) != (self.pool_id,authorization.approval_id,preflight['request_sha256'],config.sha256):
                    raise ProviderDisabled('PROVIDER_REQUEST_ID_CONFLICT')
                if old['status']=='CONFIRMED':return old['receipt']
                raise ProviderUnknown('PROVIDER_INTENT_REQUIRES_RECONCILIATION_NO_RESEND')
            summary=pool_summary(conn,pool)
            # A root-bound request consumes this same ledger and pool. The
            # immutable root adds narrower purpose caps; no costs are copied.
            from .research_execution import provider_reserve_guard
            is_research_root = provider_reserve_guard(conn,authorization,request,
                {**preflight,'config_sha256':config.sha256},pool,config)
            # Batch grants use independent bounded derived single-call scopes.
            # Legacy allowance counts/chain remain unchanged and still include
            # their historical receipts; no budget pool or ledger is reset.
            batch_id = batch_ordinal = None
            is_batch = authorization.approval_id.startswith('batch:')
            if is_batch:
                from .syncraft_batch import reserve_guard
                batch_id, batch_ordinal = reserve_guard(conn,authorization,request,preflight,pool)
            used = conn.execute('SELECT count(*) AS n FROM provider_budget_calls WHERE pool_id=%s AND purpose=%s AND batch_id IS NULL',
                (self.pool_id,authorization.purpose)).fetchone()['n']
            if not is_batch and not is_research_root and used>=summary['max_calls'][authorization.purpose]:
                raise ProviderDisabled('SHARED_PURPOSE_CALL_LIMIT_EXHAUSTED')
            if not is_batch and not is_research_root and used >= LIMITS[authorization.purpose] and not any(
                    row['purpose'] == authorization.purpose and row['approval_id'] == authorization.approval_id
                    and row['request_sha256'] == preflight['request_sha256'] and row['config_sha256'] == config.sha256
                    for row in summary['allowance_amendments']):
                raise ProviderDisabled('AMENDED_ALLOWANCE_EXACT_NEW_REQUEST_REQUIRED')
            amount=usd(preflight['reserve_cost'])
            if amount<=0 or amount>usd(summary['available_usd']):
                raise ProviderDisabled('SHARED_BUDGET_EXHAUSTED')
            conn.execute('''INSERT INTO provider_budget_calls
                (request_id,pool_id,approval_id,research_id,purpose,request_sha256,config_sha256,
                 reserved_usd,reserved_tokens,status,batch_id,batch_ordinal) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,'INTENT',%s,%s)''',
                (request['request_id'],self.pool_id,authorization.approval_id,authorization.research_id,
                 authorization.purpose,preflight['request_sha256'],config.sha256,amount,preflight['reserve_tokens'],batch_id,batch_ordinal))
        return None

    def unknown(self,request_id):
        with self.db.transaction() as conn:
            conn.execute("UPDATE provider_budget_calls SET status='UNKNOWN' WHERE request_id=%s AND pool_id=%s AND status='INTENT'",(request_id,self.pool_id))

    def settle(self,result):
        with self.db.transaction() as conn:
            conn.execute('SELECT id FROM provider_budget_pools WHERE id=%s FOR UPDATE',(self.pool_id,))
            row=conn.execute('SELECT * FROM provider_budget_calls WHERE request_id=%s AND pool_id=%s FOR UPDATE',(result.request_id,self.pool_id)).fetchone()
            receipt=result.to_dict()
            amount=usd(result.actual_cost)
            tokens=result.input_tokens+result.output_tokens
            if (not row or row['request_sha256']!=result.request_sha256 or row['purpose']!=result.purpose
                    or amount>row['reserved_usd'] or type(tokens) is not int or not 0<=tokens<=row['reserved_tokens']):
                raise ProviderUnknown('PROVIDER_USAGE_RECONCILIATION_REQUIRED')
            if row['status']=='CONFIRMED':
                if row['receipt']!=receipt:raise ProviderUnknown('CONFIRMED_RECEIPT_CONFLICT')
                return
            conn.execute("UPDATE provider_budget_calls SET status='CONFIRMED',actual_usd=%s,actual_tokens=%s,receipt=%s,settled_at=now() WHERE request_id=%s AND pool_id=%s",
                         (amount,tokens,json_value(receipt),result.request_id,self.pool_id))


class SharedBudgetProvider:
    """Composition keeps original purpose authorization and token limits intact."""
    shared_budget_enforced = True
    def __init__(self,provider,ledger):
        self.provider,self.ledger=provider,ledger
        self.config,self.mode=provider.config,provider.mode

    def preflight(self,request,authorization,budget):
        return self.provider.preflight(request,authorization,budget)

    def complete(self,request,authorization,budget):
        preflight=self.preflight(request,authorization,budget)
        receipt=self.ledger.reserve(self.config,authorization,request,preflight)
        if receipt is not None:return ProviderResult(**receipt)
        try:
            result=self.provider.complete(request,authorization,budget)
            self.ledger.settle(result)
            return result
        except Exception:
            self.ledger.unknown(request['request_id'])
            raise
