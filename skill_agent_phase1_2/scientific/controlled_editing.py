"""Offline controlled-edit grammar and compiler. This is not LLM qualification."""
import copy
from .contracts import digest
from .edit_validation import EditValidationError, validate_operations
from .catalog_chemistry import reconstruct_preserving_attributes

CONTROLLED_VERSION = 'assign.syncraft_controlled_edit.v1'
HARD_MAX_OPERATIONS = 128
ACTUAL_MAX_OPERATIONS = 16
MAX_REGIONS = 2
MAX_NEW_ATOMS = 2
REGIONS = {}
FIELDS = {'DEL_ATOM': ('map_id',), 'MUTATE_ATOM': ('map_id', 'element'),
    'ADD_ATOM': ('map_id', 'element'), 'ADD_BOND': ('map_a', 'map_b', 'order'),
    'DEL_BOND': ('map_a', 'map_b'), 'CHANGE_BOND': ('map_a', 'map_b', 'order'),
    'SET_EXPLICIT_HS': ('map_id', 'count'), 'STOP': ()}


def fail(code):
    raise EditValidationError(code, stage='CONTROLLED_GRAMMAR')


def controlled_schema():
    variants = []
    for name, fields in FIELDS.items():
        props = {'op': {'type': 'string', 'enum': [name]}}
        for field in fields:
            props[field] = ({'type': 'string', 'enum': ['C', 'N', 'O', 'F', 'Cl', 'Br', 'I', 'H']}
                if field == 'element' else {'type': 'string', 'enum': ['SINGLE', 'DOUBLE', 'TRIPLE']}
                if field == 'order' else {'type': 'integer'})
        variants.append({'type': 'object', 'properties': props, 'required': list(props), 'additionalProperties': False})
    return {'type': 'object', 'additionalProperties': False,
        'properties': {'schema_version': {'const': CONTROLLED_VERSION},
            'source_binding_sha256': {'type': 'string'},
            'regions': {'type': 'array', 'items': {'enum': list(REGIONS)}, 'minItems': 1, 'maxItems': MAX_REGIONS},
            'operations': {'type': 'array', 'items': {'anyOf': variants}, 'minItems': 2, 'maxItems': ACTUAL_MAX_OPERATIONS}},
        'required': ['schema_version', 'source_binding_sha256', 'regions', 'operations']}


def compile_controlled_operations(proposal, source_binding_sha256):
    if not REGIONS:
        fail('PRIVATE_HISTORICAL_BINDING_UNAVAILABLE')
    if not isinstance(proposal, dict) or set(proposal) != {'schema_version', 'source_binding_sha256', 'regions', 'operations'}:
        fail('EXACT_CONTROLLED_PROPOSAL_SCHEMA_REQUIRED')
    if proposal['schema_version'] != CONTROLLED_VERSION or proposal['source_binding_sha256'] != source_binding_sha256:
        fail('CONTROLLED_SOURCE_OR_VERSION_BINDING_MISMATCH')
    regions, typed = proposal['regions'], proposal['operations']
    if (not isinstance(regions, list) or not 1 <= len(regions) <= MAX_REGIONS or
            any(not isinstance(r, str) or r not in REGIONS for r in regions) or len(regions) != len(set(regions))):
        fail('ONE_OR_TWO_FROZEN_REGIONS_REQUIRED')
    if (not isinstance(typed, list) or not 2 <= len(typed) <= ACTUAL_MAX_OPERATIONS or
            typed[-1] != {'op': 'STOP'} or typed.count({'op': 'STOP'}) != 1):
        fail('BOUNDED_OPERATIONS_AND_ONE_FINAL_STOP_REQUIRED')
    compiled, hydrogen_edits, new_ids = [], [], set()
    memberships = {i: r for r in regions for i in REGIONS[r]['editable_maps'] + [REGIONS[r]['anchor_map']]}
    editable = {i for r in regions for i in REGIONS[r]['editable_maps']}
    anchors = {REGIONS[r]['anchor_map'] for r in regions}
    touched = set()
    for op in typed:
        if not isinstance(op, dict) or not isinstance(op.get('op'), str) or op['op'] not in FIELDS or set(op) != {'op', *FIELDS[op['op']]}:
            fail('UNKNOWN_TYPED_OPERATION_OR_FIELDS')
        name = op['op']
        ids = [op[k] for k in ('map_id', 'map_a', 'map_b') if k in op]
        if any(type(i) is not int or i < 1 for i in ids):
            fail('ATOM_MAP_IDS_MUST_BE_POSITIVE_INTEGERS')
        if name == 'ADD_ATOM':
            if op['map_id'] < 500 or op['map_id'] in new_ids:
                fail('NEW_MAP_ID_REUSED_OR_BELOW_500')
            new_ids.add(op['map_id'])
            if len(new_ids) > MAX_NEW_ATOMS:
                fail('MAX_TWO_NEW_ATOMS')
        elif name in {'DEL_ATOM', 'MUTATE_ATOM'}:
            if op['map_id'] not in editable:
                fail('RING_OR_CONNECTING_CORE_EDIT_FORBIDDEN')
        elif name == 'SET_EXPLICIT_HS':
            if (op['map_id'] not in editable | anchors | new_ids or type(op['count']) is not int or not 0 <= op['count'] <= 4):
                fail('DECLARED_H_COUNT_OUTSIDE_REGION_OR_NOT_EXACT_INTEGER')
            hydrogen_edits.append({'map_id': op['map_id'], 'count': op['count']})
        elif name in {'ADD_BOND', 'DEL_BOND', 'CHANGE_BOND'}:
            if not set(ids) <= editable | anchors | new_ids or set(ids) <= anchors:
                fail('CORE_BOND_OR_CROSS_REGION_EDIT_FORBIDDEN')
            existing_regions = {memberships[i] for i in ids if i in memberships}
            if len(existing_regions) > 1:
                fail('CROSS_REGION_BOND_FORBIDDEN')
        if name in {'ADD_ATOM', 'MUTATE_ATOM'} and (not isinstance(op['element'], str) or op['element'] not in {'C', 'N', 'O', 'F', 'Cl', 'Br', 'I', 'H'}):
            fail('CONTROLLED_ELEMENT_NOT_SUPPORTED')
        if name in {'ADD_BOND', 'CHANGE_BOND'} and (not isinstance(op['order'], str) or op['order'] not in {'SINGLE', 'DOUBLE', 'TRIPLE'}):
            fail('CONTROLLED_BOND_ORDER_NOT_SUPPORTED')
        touched.update(memberships[i] for i in ids if i in memberships)
        if name != 'SET_EXPLICIT_HS':
            compiled.append([name] + [op[field] for field in FIELDS[name]])
    if touched != set(regions):
        fail('DECLARED_REGIONS_MUST_MATCH_TOUCHED_REGIONS')
    validate_operations(compiled)
    # New atoms may only attach inside one selected outer region, never bridge
    # regions through a sequence of two bonds.
    adjacency = {}
    for op in typed:
        if op['op'] == 'ADD_BOND':
            a, b = op['map_a'], op['map_b']
            adjacency.setdefault(a, set()).add(b); adjacency.setdefault(b, set()).add(a)
    for new_id in new_ids:
        reached, pending = set(), [new_id]
        while pending:
            value = pending.pop()
            if value in reached:
                continue
            reached.add(value)
            if value in new_ids:
                pending.extend(adjacency.get(value, []))
        if len({memberships[i] for i in reached if i in memberships}) != 1:
            fail('NEW_ATOMS_MUST_ATTACH_TO_EXACTLY_ONE_REGION')
    return {'compiled_operations': compiled, 'hydrogen_edits': hydrogen_edits,
        'typed_operations': copy.deepcopy(typed), 'regions': list(regions),
        'limits': {'hard_max_operations': HARD_MAX_OPERATIONS, 'actual_max_operations': ACTUAL_MAX_OPERATIONS,
                   'max_regions': MAX_REGIONS, 'max_new_atoms': MAX_NEW_ATOMS},
        'grammar_sha256': digest(controlled_schema())}


def validate_controlled_edit(parent_context, proposal):
    from .edit_catalog import resolve_parent_context, historical_index
    try:
        context = resolve_parent_context(parent_context)
        compiled = compile_controlled_operations(proposal, context['source_binding_sha256'])
        result = reconstruct_preserving_attributes(context['mapped_smiles'],
            compiled['compiled_operations'], compiled['hydrogen_edits'])
        index = historical_index()
        matches = [{'id': r['id'], 'source_id': r['source_id'],
            'full_identity_match': result['identity']['full_inchikey'] == r['identity']['full_inchikey'] and result['identity']['identity_hash'] == r['identity']['identity_hash'],
            'graph_match': result['identity']['graph_sha256'] == r['identity']['graph_sha256']}
            for r in index['records'] if result['identity']['full_inchikey'] == r['identity']['full_inchikey'] or result['identity']['graph_sha256'] == r['identity']['graph_sha256']]
        novelty = 'MATCHES_KNOWN' if any(r['full_identity_match'] for r in matches) else 'UNKNOWN' if index['errors'] else 'NOT_IN_BOUND_INDEX'
        result.update(novelty_status=novelty, historical_matches=matches,
            historical_index_sha256=digest(index), known_index_binding=index['known_index_binding'])
        if novelty != 'NOT_IN_BOUND_INDEX':
            result.update(status='HOLD', scientific_status='KNOWN_OR_AMBIGUOUS_IDENTITY_NOT_ELIGIBLE',
                error_code='HISTORICAL_OR_REGISTERED_IDENTITY_DUPLICATE' if novelty == 'MATCHES_KNOWN' else 'HISTORICAL_IDENTITY_INDEX_UNRESOLVED')
        return {**result, **compiled, 'schema_version': CONTROLLED_VERSION,
            'mode': 'CONTROLLED_EDIT', 'source_binding': context['source_binding'],
            'source_binding_sha256': context['source_binding_sha256'],
            'qualification_scope': 'LOCAL_OFFLINE_GRAMMAR_AND_CHEMISTRY_NOT_REAL_LLM'}
    except EditValidationError as exc:
        return {'status': 'HOLD', 'chemical_status': 'HOLD', 'goal_status': 'NOT_EVALUATED',
            'scientific_status': 'CONTROLLED_EDIT_REJECTED', 'error_code': exc.code,
            'error_detail': exc.detail(), 'schema_version': CONTROLLED_VERSION,
            'qualification_scope': 'LOCAL_OFFLINE_GRAMMAR_AND_CHEMISTRY_NOT_REAL_LLM'}
