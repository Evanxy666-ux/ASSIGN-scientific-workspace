"""Data-only versioned wire contract, separate from legacy SynCraft edits."""
from ..scientific.contracts import digest
from ..providers.base import ProviderDisabled

BATCH_CONTRACT_VERSION = 'assign.syncraft_batch_transport.v1'
B = 'RULE_ENUMERATED_MODEL_SELECTED'
C = 'LLM_PROPOSED_BOUNDED_EDIT'
FUNCTION_NAME = 'submit_syncraft_batch_response'


def response_schema(mode):
    if mode == B:
        return {'type':'object','additionalProperties':False,'properties':{
            'catalog_entry_id':{'type':'string'},'entry_sha256':{'type':'string'},'brief_rationale':{'type':'string'}},
            'required':['catalog_entry_id','entry_sha256','brief_rationale']}
    if mode == C:
        from ..scientific.controlled_editing import controlled_schema
        def wire(value):
            if isinstance(value,list):return [wire(v) for v in value]
            if not isinstance(value,dict):return value
            result={k:wire(v) for k,v in value.items() if k not in {'minItems','maxItems','minLength','maxLength','const'}}
            if 'const' in value:result.update(type='string',enum=[value['const']])
            if 'enum' in result and 'type' not in result:result['type']='string'
            return result
        # The official strict-wire subset enforces object shape; the independent
        # local compiler still enforces every region/atom/operation bound.
        return wire(controlled_schema())
    raise ProviderDisabled('UNKNOWN_BATCH_TRANSPORT_MODE')


def binding(mode):
    return {'contract_version':BATCH_CONTRACT_VERSION,'mode':mode,'response_schema_sha256':digest(response_schema(mode))}


def require_binding(data):
    if (not isinstance(data,dict) or not isinstance(data.get('mode'),str) or data['mode'] not in {B,C}
            or data.get('batch_contract_binding') != binding(data['mode'])
            or 'contract_binding' in data):
        raise ProviderDisabled('BATCH_TRANSPORT_BINDING_INVALID')
    return data['batch_contract_binding']


def strict_tool(mode):
    return {'type':'function','function':{'name':FUNCTION_NAME,'description':'Return one bounded SynCraft batch response.',
        'strict':True,'parameters':response_schema(mode)}}
