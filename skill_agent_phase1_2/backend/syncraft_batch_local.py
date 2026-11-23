"""Fixed local chemistry bridge; no provider, network, database or credentials."""
import argparse
import json

from ..scientific.contracts import digest
from ..scientific.edit_validation import EditValidationError
from ..scientific.edit_catalog import process_request, resolve_parent_context
from ..scientific.parent_edit_catalog import VERSION, validate_choice
from ..run_paths import guarded, exclusive_json


def validate(payload):
    catalog, mode, content = payload['catalog'],payload['mode'],payload['content']
    generic = catalog.get('schema_version') == VERSION
    context = ({'source_binding':catalog['source_binding'], 'identity':catalog['parent']['identity']}
               if generic else resolve_parent_context())
    if context['source_binding'] != catalog['source_binding']:
        raise ValueError('LOCAL_PARENT_CATALOG_BINDING_DRIFT')
    entry_id = None
    selected_known_entry = False
    try:
        if isinstance(content,str):
            if len(content)>100_000:
                raise ValueError('BOUNDED_RESPONSE_REQUIRED')
            content = json.loads(content)
        if mode == 'RULE_ENUMERATED_MODEL_SELECTED':
            if (not isinstance(content,dict) or set(content) != {'catalog_entry_id','entry_sha256','brief_rationale'}
                    or any(not isinstance(content[k],str) for k in ('catalog_entry_id','entry_sha256','brief_rationale'))
                    or len(content['brief_rationale'])>600):
                raise ValueError('STRICT_CATALOG_SELECTION_SCHEMA_REQUIRED')
            selection = {k:content[k] for k in ('catalog_entry_id','entry_sha256')}
            selected_known_entry=any(e['catalog_entry_id']==selection['catalog_entry_id'] and
                e['entry_sha256']==selection['entry_sha256'] for e in catalog['entries'])
            validation = (validate_choice(catalog, selection) if generic else
                          process_request({'action':'VALIDATE_CATALOG_ENTRY','catalog':catalog,'content':selection})['validation'])
            entry_id = content['catalog_entry_id']
        elif mode == 'LLM_PROPOSED_BOUNDED_EDIT':
            if generic:
                raise ValueError('INDEPENDENT_PARENT_C_MODE_QUALIFICATION_REQUIRED')
            validation = process_request({'action':'VALIDATE_CONTROLLED_EDIT','content':content})['validation']
        else:
            raise ValueError('UNKNOWN_BATCH_MODE')
        reason = validation.get('error_code')
    except (ValueError,TypeError,KeyError,EditValidationError) as exc:
        # Confirmed bad responses are failed attempts, not UNKNOWN charges.
        reason = getattr(exc,'code','STRICT_BATCH_RESPONSE_REJECTED')
        validation = {'status':'HOLD','scientific_status':'BATCH_RESPONSE_REJECTED','error_code':reason}
    return {'schema_version':'assign.syncraft_batch_local.v1','input_sha256':digest(payload),
        'request_sha256':payload['request_sha256'],'validation':validation,'reason':reason,
        'catalog_execution_drift':bool(mode=='RULE_ENUMERATED_MODEL_SELECTED' and selected_known_entry and validation.get('status')!='PASS'),
        'parent_identity_hash':context['identity']['identity_hash'],'parent_full_inchikey':context['identity']['full_inchikey'],
        'edit_fingerprint_sha256':digest({'source':context['identity']['identity_hash'],
            'product_attributes':validation.get('product_attributes_sha256'),
            'product_identity':(validation.get('identity') or {}).get('identity_hash')}) if validation.get('chemical_status')=='QUALIFIED' else None,
        'operations':validation.get('operations'),'catalog_entry_id':entry_id}


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--input',required=True);parser.add_argument('--output',required=True)
    args=parser.parse_args()
    payload=json.loads(guarded(args.input).read_text(encoding='utf8'))
    exclusive_json(guarded(args.output),validate(payload))


if __name__ == '__main__':
    main()
