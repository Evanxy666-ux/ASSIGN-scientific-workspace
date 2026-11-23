"""Offline source-backed annotations; network and enrichment are separate claims.

No downloads, API calls or hidden species/gene-ID conversions. Snapshot bytes
must be registered by a trusted caller. A Top100 list is not an eligible universe.
"""
import hashlib
import json
import math
import re
from .contracts import digest, is_sha256

SOURCES = {'Reactome', 'GO', 'UniProt'}


def is_negative_annotation(row):
    """GO NOT is evidence of negation, never positive pathway membership."""
    qualifiers = row.get('qualifiers', row.get('qualifier', []))
    if isinstance(qualifiers, str):
        qualifiers = re.split(r'[|,;\s]+', qualifiers)
    if not isinstance(qualifiers, list) or any(not isinstance(q, str) for q in qualifiers):
        raise ValueError('ANNOTATION_QUALIFIERS_INVALID')
    if 'negated' in row and type(row['negated']) is not bool:
        raise ValueError('ANNOTATION_NEGATION_FLAG_INVALID')
    return row.get('negated') is True or any(token.upper() == 'NOT' for q in qualifiers
                                            for token in re.split(r'[|,;\s]+', q))


def annotation_conflicts(records):
    positive = {(r['accession'], r['term_id']) for r in records if not is_negative_annotation(r)}
    negative = {(r['accession'], r['term_id']) for r in records if is_negative_annotation(r)}
    return [{'accession': accession, 'term_id': term} for accession, term in sorted(positive & negative)]


def load_annotation_snapshot(content, *, manifest):
    """Validate explicit local snapshot bytes and preserve version/license/source."""
    if not isinstance(content, bytes) or not 0 < len(content) <= 32 * 1024 * 1024:
        raise ValueError('BOUNDED_ANNOTATION_SNAPSHOT_REQUIRED')
    required = ('source', 'source_url', 'version', 'license', 'retrieved_utc', 'sha256', 'species_taxid')
    if (not isinstance(manifest, dict) or not all(manifest.get(k) for k in required)
            or manifest['source'] not in SOURCES or not is_sha256(manifest['sha256'])
            or type(manifest['species_taxid']) is not int or manifest['species_taxid'] < 1):
        raise ValueError('ANNOTATION_SOURCE_VERSION_LICENSE_SPECIES_REQUIRED')
    if hashlib.sha256(content).hexdigest() != manifest['sha256']:
        raise ValueError('ANNOTATION_SNAPSHOT_HASH_MISMATCH')
    payload = json.loads(content)
    records = payload.get('records')
    if not isinstance(records, list) or len(records) > 200000:
        raise ValueError('BOUNDED_ANNOTATION_ROWS_REQUIRED')
    unique, rows = set(), []
    for row in records:
        if not isinstance(row, dict) or not all(isinstance(row.get(k), str) and row[k]
                for k in ('accession', 'term_id', 'term_name', 'source_row_id')):
            raise ValueError('ANNOTATION_ROW_IDENTITY_REQUIRED')
        key = (row['accession'], row['term_id'], row['source_row_id'])
        if key in unique:
            raise ValueError('DUPLICATE_ANNOTATION_SOURCE_ROW')
        unique.add(key)
        is_negative_annotation(row)
        if row.get('protein_species_taxid', manifest['species_taxid']) != manifest['species_taxid']:
            raise ValueError('ANNOTATION_ROW_SPECIES_MISMATCH')
        rows.append(dict(row))
    return {'schema_version': 1, 'manifest': dict(manifest), 'records': rows,
            'snapshot_id': 'annotation-' + digest({'manifest': manifest, 'records': rows}),
            'verification_scope': 'LOCAL_SOURCE_BYTES_NOT_DATABASE_AUTHENTICITY_ATTESTATION'}


def _validate_snapshot(snapshot):
    identity = 'annotation-' + digest({'manifest': snapshot['manifest'], 'records': snapshot['records']})
    if identity != snapshot['snapshot_id']:
        raise ValueError('ANNOTATION_SNAPSHOT_OBJECT_DRIFT')


def annotate_targets(accessions, snapshots, *, species_taxid, query_binding_status='UNKNOWN_HISTORICAL_QUERY'):
    targets = sorted(set(accessions))
    if not targets or len(targets) > 10000 or not all(isinstance(a, str) and a for a in targets):
        raise ValueError('EXPLICIT_TARGET_ACCESSIONS_REQUIRED')
    rows, sources = [], []
    for snapshot in snapshots:
        _validate_snapshot(snapshot)
        if snapshot['manifest']['species_taxid'] != species_taxid:
            raise ValueError('ANNOTATION_SPECIES_MISMATCH')
        sources.append(snapshot['manifest'])
        for row in snapshot['records']:
            if row['accession'] in targets:
                rows.append({**row, 'source': snapshot['manifest']['source'],
                             'source_snapshot_sha256': snapshot['manifest']['sha256']})
    negatives = [r for r in rows if is_negative_annotation(r)]
    positives = [r for r in rows if not is_negative_annotation(r)]
    origins = {r['protein_origin'] for r in rows if r.get('protein_origin')}
    return {'schema_version': 1, 'status': 'SOURCE_BACKED_DESCRIPTIVE_ANNOTATION' if sources else 'HOLD',
        'targets': targets, 'records': rows, 'sources': sources,
        'positive_annotations': positives, 'negative_annotations': negatives,
        'protein_origin': next(iter(origins)) if len(origins) == 1 else 'UNRESOLVED',
        'query_species_taxid': species_taxid,
        'host_virus_association': 'NOT_DETERMINED_FROM_TERM_LABEL',
        'negative_annotations_used_as_positive_membership': False,
        'annotation_conflicts': annotation_conflicts(rows),
        'unannotated_targets': sorted(set(targets) - {r['accession'] for r in rows}),
        'query_binding_status': query_binding_status, 'query_identity_upgraded': False,
        'network': {'status': 'NOT_PERFORMED', 'edges': []},
        'enrichment': {'status': 'NOT_PERFORMED', 'p_values': None, 'fdr': None},
        'virus_research_purpose': 'UNRESOLVED', 'research_goal_changed': False,
        'interpretation': 'SOURCE_ANNOTATIONS_NOT_BINDING_SELECTIVITY_TOXICITY_OR_MECHANISM',
        'single_target_scope': 'DESCRIPTIVE_ONLY' if len(targets) == 1 else 'MULTI_TARGET_DESCRIPTIVE',
        'absence_means_nonbinding': False}


def hypergeometric_survival(k, population, successes, draws):
    """Exact one-sided P[X >= k] using integer combinations; no dependencies."""
    if (any(type(v) is not int for v in (k, population, successes, draws))
            or population < 1 or not 0 <= successes <= population or not 0 <= draws <= population):
        raise ValueError('HYPERGEOMETRIC_COUNTS_INVALID')
    lo, hi = max(0, draws - (population - successes)), min(successes, draws)
    if k <= lo:
        return 1.0
    if k > hi:
        return 0.0
    numerator = sum(math.comb(successes, i) * math.comb(population - successes, draws - i) for i in range(k, hi + 1))
    return min(1.0, numerator / math.comb(population, draws))


def bh_fdr(values):
    if any(isinstance(p, bool) or not isinstance(p, (int, float)) or not math.isfinite(p) or not 0 <= p <= 1 for p in values):
        raise ValueError('P_VALUES_INVALID')
    result, running = [None] * len(values), 1.0
    ordered = sorted(enumerate(values), key=lambda item: (item[1], item[0]))
    for rank in range(len(ordered), 0, -1):
        index, value = ordered[rank - 1]
        running = min(running, value * len(values) / rank)
        result[index] = running
    return result


def enrich_targets(accessions, snapshot, *, eligible_background, analysis_registration,
                   query_binding_status='UNKNOWN_HISTORICAL_QUERY'):
    """Pure statistical interface; caller supplies a pre-registered full universe.

    analysis_registration is server-owned design metadata, never a request flag.
    It binds the complete term family and background before outcomes are read.
    """
    report = {'status': 'HOLD', 'reasons': [], 'results': [], 'method': 'ONE_SIDED_HYPERGEOMETRIC_BH_FDR',
              'virus_research_purpose': 'UNRESOLVED', 'research_goal_changed': False,
              'query_identity_upgraded': False, 'mechanism_established': False}
    try:
        _validate_snapshot(snapshot)
        if annotation_conflicts(snapshot['records']):
            report['reasons'].append('CONFLICTING_POSITIVE_AND_NEGATIVE_ANNOTATIONS')
        targets, background = set(accessions), set(eligible_background or [])
        registration = analysis_registration or {}
        if len(targets) < 2:
            report['reasons'].append('SINGLE_TARGET_DESCRIPTIVE_ONLY')
        if query_binding_status != 'REGISTERED_INPUT_EVIDENCE':
            report['reasons'].append('QUERY_IDENTITY_NOT_RUNTIME_BOUND')
        if (not background or registration.get('background_scope') != 'EXPLICIT_ELIGIBLE_UNIVERSE'
                or registration.get('coverage') != 'COMPLETE'
                or registration.get('registered_before_outcomes') is not True
                or not registration.get('registration_id')
                or registration.get('background_sha256') != digest(sorted(background))):
            report['reasons'].append('ELIGIBLE_BACKGROUND_UNKNOWN_OR_INCOMPLETE')
        if not targets <= background:
            report['reasons'].append('TARGETS_OUTSIDE_ELIGIBLE_BACKGROUND')
        terms = {}
        for row in snapshot['records']:
            # Keep the predefined term family, including zero positive overlap.
            terms.setdefault(row['term_id'], set())
            if is_negative_annotation(row):
                continue
            terms.setdefault(row['term_id'], set()).add(row['accession'])
        family = sorted(terms)
        if (registration.get('snapshot_sha256') != snapshot['manifest']['sha256']
                or registration.get('term_family_sha256') != digest(family)):
            report['reasons'].append('PREDEFINED_COMPLETE_TERM_FAMILY_REQUIRED')
        if not family:
            report['reasons'].append('EMPTY_ANNOTATION_TERM_FAMILY')
        if report['reasons']:
            return report
        rows = []
        for term in family:
            members = terms[term] & background
            overlap = sorted(targets & members)
            rows.append({'term_id': term, 'overlap_accessions': overlap, 'overlap_count': len(overlap),
                         'background_term_count': len(members), 'background_count': len(background),
                         'query_count': len(targets),
                         'p_value': hypergeometric_survival(len(overlap), len(background), len(members), len(targets))})
        for row, adjusted in zip(rows, bh_fdr([r['p_value'] for r in rows])):
            row['bh_fdr'] = adjusted
        report.update(status='DESCRIPTIVE_ENRICHMENT_COMPLETE', results=rows,
            analysis_registration=dict(registration), source=snapshot['manifest'],
            negative_annotations_used_as_positive_membership=False,
            interpretation='ASSOCIATION_WITH_PREDEFINED_ANNOTATIONS_NOT_CAUSAL_PATHWAY_ACTIVATION')
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        report['reasons'].append(str(exc))
    return report


def describe_source_network(accessions, edge_snapshot, *, manifest):
    """Report only separately supplied, hash-bound network edges; no inferred links."""
    if (not isinstance(edge_snapshot, bytes) or len(edge_snapshot) > 32 * 1024 * 1024
            or not all(manifest.get(k) for k in ('source', 'source_url', 'version', 'license', 'sha256'))
            or hashlib.sha256(edge_snapshot).hexdigest() != manifest['sha256']):
        raise ValueError('NETWORK_SOURCE_VERSION_LICENSE_HASH_REQUIRED')
    targets = set(accessions)
    rows = json.loads(edge_snapshot)['edges']
    if not isinstance(rows, list) or any(not all(r.get(k) for k in ('source_accession', 'target_accession', 'source_row_id')) for r in rows):
        raise ValueError('NETWORK_SOURCE_EDGE_IDENTITY_REQUIRED')
    return {'status': 'SOURCE_BACKED_DESCRIPTIVE_NETWORK', 'source': dict(manifest),
            'edges': [r for r in rows if r['source_accession'] in targets and r['target_accession'] in targets],
            'inferred_edges': [], 'enrichment_performed': False, 'mechanism_established': False}
