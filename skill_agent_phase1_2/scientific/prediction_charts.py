"""Charts of one validated new-prediction snapshot; never a historical fallback."""
import math
from .contracts import digest
from .chart_specs import numeric, TEAL, INK


def prediction_chart(view, chart, molecule=None, seed=None, endpoint=None):
    per_chain = (view.get('schema_version') == 'MoleculeEvaluationCollection-1.0'
                 and view.get('qualification') == 'QUALIFIED_SEED_OUTPUTS_NOT_FORMAL_COMPARISON')
    if view.get('scope') != 'NEW_PREDICTION' or not (per_chain or view.get('execution_status') == 'COMPLETED'):
        raise ValueError('QUALIFIED_NEW_PREDICTION_SNAPSHOT_REQUIRED')
    records = [r for r in view['records'] if (molecule is None or r['molecule_id'] == molecule)
               and (seed is None or r['seed'] == seed)]
    if not records:
        raise ValueError('NO_DATA_FOR_CHART_FILTER')
    bound = per_chain or any('record_id' in r or 'evaluation_binding' in r for r in records)
    if bound:
        contexts, identifiers = set(), set()
        for r in records:
            try:
                b, c = r['evaluation_binding'], r['scientific_context']
                expected = {'run_id': view['run_id'], 'molecule_id': r['molecule_id'],
                    'full_inchikey': r['identity']['full_inchikey'], 'target_accession': c['target'],
                    'construct_sha256': c['construct_sha256'], 'protocol_sha256': c['protocol_sha256'],
                    'seed': r['seed'], 'job_id': r['job_id'], 'attempt_id': r['attempt_id'], 'scientific_key': r['scientific_key']}
                valid = (b == expected and r['run_id'] == view['run_id'] and r['record_id'] == digest(b)
                    and type(b['seed']) is int and b['seed'] in {17, 29, 43}
                    and all(isinstance(v, str) and v for k, v in b.items() if k != 'seed')
                    and r['scientific_status'] == 'ELIGIBLE' and r['contact_status'] == 'CONTACT_MAPPING_ELIGIBLE')
                if not valid or r['record_id'] in identifiers:
                    raise ValueError('PREDICTION_CHART_EVALUATION_BINDING_DRIFT')
                identifiers.add(r['record_id'])
                contexts.add((b['target_accession'], b['construct_sha256'], b['protocol_sha256']))
            except (KeyError, TypeError):
                raise ValueError('PREDICTION_CHART_EVALUATION_BINDING_REQUIRED') from None
        if len(contexts) != 1:
            raise ValueError('PREDICTION_CHART_MIXED_CONTEXT_REQUIRES_FACETING')
    def row_binding(record):
        return {'record_id': record['record_id'], 'evaluation_binding': record['evaluation_binding']} if bound else {}
    rows = []
    if chart == 'prediction_seeds':
        if endpoint:
            raise ValueError('ENDPOINT_FILTER_NOT_APPLICABLE')
        units, scale = 'nM', 'log10'
        for r in records:
            value = numeric(r['affinity'].get('predicted_ic50_like_nm'))
            if value is None or value <= 0:
                raise ValueError('INVALID_BOUND_AFFINITY')
            rows.append({'molecule_id': r['molecule_id'], 'seed': r['seed'], 'value': value,
                         'raw_affinity': r['affinity'].get('raw_affinity'),
                         'qualification': r['scientific_status'], 'formal_status': view['formal_comparison']['status'], **row_binding(r)})
    elif chart == 'prediction_contacts':
        if endpoint:
            raise ValueError('ENDPOINT_FILTER_NOT_APPLICABLE')
        units, scale = 'PLIP events per predicted pose', 'linear'
        # Count observed events only. This is not a 2/3-seed consensus frequency.
        for r in records:
            groups = {}
            for c in r['contacts']:
                key = (c['canonical_position'], c['chain'], str(c['auth_seq_id']), c['insertion_code'])
                groups.setdefault(key, []).append(c)
            for key, events in sorted(groups.items()):
                rows.append({'molecule_id': r['molecule_id'], 'seed': r['seed'],
                    'canonical_position': key[0], 'chain': key[1], 'auth_seq_id': key[2],
                    'insertion_code': key[3], 'mapping_manifest_sha256': r['structure']['mapping_manifest_sha256'],
                    'value': len(events), 'events': events, 'qualification': r['contact_status'], **row_binding(r)})
    elif chart == 'prediction_properties':
        # A single named descriptor has one scale. No unlike endpoint aggregation.
        endpoint = endpoint or 'MW'
        allowed = {'MW': 'g/mol', 'QED': 'dimensionless', 'TPSA': 'angstrom^2', 'cLogP': 'dimensionless'}
        if endpoint not in allowed:
            raise ValueError('UNREGISTERED_DESCRIPTOR_ENDPOINT')
        units, scale = allowed[endpoint], 'linear'
        seen = set()
        for r in records:
            if not bound and r['molecule_id'] in seen:
                continue
            seen.add(r['molecule_id'])
            value = numeric(r['descriptors'].get(endpoint))
            rows.append({'molecule_id': r['molecule_id'], **({'seed': r['seed']} if bound else {}), 'endpoint': endpoint, 'value': value,
                         'missing_reason': 'DESCRIPTOR_NOT_AVAILABLE' if value is None else None, **row_binding(r)})
    else:
        raise ValueError('UNREGISTERED_NEW_PREDICTION_CHART')
    if not rows:
        raise ValueError('NO_OBSERVED_VALUES_FOR_CHART')
    limits = list(dict.fromkeys(x for r in records for x in r.get('limitations', [])))
    for r in records:
        warning = r.get('model_warning', {})
        if warning.get('status') == 'OUTSIDE_TRAINING_SIZE_RANGE':
            limits.append(f"{r['molecule_id']}: {warning['heavy_atoms']} heavy atoms; training maximum {warning['training_max']}.")
    spec = {'schema_version': 'ChartSpec-2.0', 'snapshot_id': view['snapshot_id'], 'run_id': view['run_id'],
        'data_sha256': digest(rows), 'source_sha256': digest([r['artifacts'] for r in records]),
        'cohort_id': 'run:' + view['run_id'], 'source_class': 'NEW_PREDICTION', 'chart': chart,
        'filters': {'molecule': molecule, 'seed': seed, 'endpoint': endpoint},
        'statistics_version': 'BOUND_RAW_VALUES_V1_NO_FORMAL_COMPARISON', 'rows': rows,
        'width': 1000, 'height': max(560, 180 + 30 * len(rows)), 'marks': [],
        'limits': limits, 'missing_policy': 'NOT_ZERO', 'units': units, 'scale': scale,
        'formal_comparison': view['formal_comparison']}
    spec['execution_status'] = view['execution_status']
    spec['binding_scope'] = 'FULL_EVALUATION_BINDING' if bound else 'LEGACY_COMPLETED_COLLECTION'
    if bound:
        spec['evaluation_bindings'] = [row_binding(r) for r in records]
    marks = spec['marks']
    def text(x, y, value, size=12):
        marks.append({'kind': 'text', 'x': x, 'y': y, 'text': str(value), 'size': size, 'color': INK})
    text(40, 32, 'ASSIGN | ' + chart.replace('_', ' '), 22)
    text(40, 58, 'NEW PREDICTION | formal comparison: ' + view['formal_comparison']['status'])
    values = [r['value'] for r in rows if r['value'] is not None]
    scaled = [math.log10(v) if scale == 'log10' else v for v in values]
    lo, hi = (math.floor(min(scaled)), math.ceil(max(scaled))) if scale == 'log10' else (min(0, *scaled), max(0, *scaled)) if scaled else (0, 1)
    if lo == hi:
        hi = lo + 1
    spec['axis_domains'] = {'x': [lo, hi]}
    for i in range(5):
        v = lo + (hi-lo)*i/4
        text(280 + i*150, 90, f'{10**v if scale == "log10" else v:.4g}')
    for i, row in enumerate(rows):
        y = 118 + i * 30
        label = row['molecule_id'] + (f" / Seed {row['seed']}" if 'seed' in row else '')
        if bound:
            label += ' / ' + row['record_id'][:8]
        if 'canonical_position' in row:
            label += ' / ' + str(row['canonical_position'])
        text(24, y + 4, label, 11)
        v = row['value']
        if v is None:
            text(280, y + 4, 'MISSING — not zero')
        else:
            x = 280 + ((math.log10(v) if scale == 'log10' else v)-lo)/(hi-lo)*600
            marks.append({'kind':'circle','x':x,'y':y,'r':5,'color':TEAL})
            text(min(x+10, 920), y + 4, f'{v:.6g}')
    text(40, spec['height']-68, units + ' | ' + (endpoint or chart))
    text(40, spec['height']-44, 'Predicted values; not experimental activity. Seeds are not biological replicates.')
    text(40, spec['height']-20, 'Snapshot ' + view['snapshot_id'], 10)
    spec['chart_sha256'] = digest(spec)
    return spec
