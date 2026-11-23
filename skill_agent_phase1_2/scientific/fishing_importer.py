"""Lossless target-discovery imports; hints are not qualified target panels."""
import csv
import hashlib
import io
import math
import re
from .contracts import digest


def parse_discovery_csv(content, *, query_binding=None, query_binding_verifier=None):
    if not isinstance(content, bytes) or not 1 <= len(content) <= 4 * 1024 * 1024:
        raise ValueError('BOUNDED_CSV_REQUIRED')
    reader = csv.DictReader(io.StringIO(content.decode('utf-8-sig')))
    columns = reader.fieldnames
    if not columns or len(set(columns)) != len(columns) or not {'pdb ID', 'score'} <= set(columns):
        raise ValueError('TARGET_DISCOVERY_COLUMNS_REQUIRED')
    binding = query_binding or {'status': 'UNKNOWN_HISTORICAL_QUERY'}
    if binding.get('status') not in {'UNKNOWN_HISTORICAL_QUERY', 'REGISTERED_INPUT_EVIDENCE'}:
        raise ValueError('QUERY_BINDING_STATUS_INVALID')
    if binding['status'] == 'REGISTERED_INPUT_EVIDENCE' and not all(binding.get(k) for k in ('molecule_id', 'identity_hash', 'input_artifact_id', 'input_sha256')):
        raise ValueError('QUERY_RUNTIME_INPUT_EVIDENCE_REQUIRED')
    if (binding['status'] == 'REGISTERED_INPUT_EVIDENCE'
            and (query_binding_verifier is None or query_binding_verifier(dict(binding)) is not True)):
        raise ValueError('TRUSTED_QUERY_RUNTIME_INPUT_VERIFIER_REQUIRED')
    records = []
    for ordinal, raw in enumerate(reader, 1):
        if ordinal > 10000 or None in raw or any(v is None for v in raw.values()):
            raise ValueError('INVALID_OR_OVERSIZED_TARGET_DISCOVERY_ROWS')
        try:
            score = float(raw['score'])
        except ValueError:
            raise ValueError('DISCOVERY_SCORE_NOT_NUMERIC') from None
        if not math.isfinite(score) or not raw['pdb ID'].strip():
            raise ValueError('DISCOVERY_SCORE_OR_MODEL_INVALID')
        match = re.match(r'^AF-([A-Z0-9]+)-F\d+-', raw['pdb ID'])
        hint = raw.get('uniprot_accession') or (match.group(1) if match else None)
        record = {'source_ordinal': ordinal, 'raw_record': raw, 'model_pocket_identifier': raw['pdb ID'], 'score': score,
                  'target_accession_hint': hint, 'accession_status': 'UNVERIFIED_HINT' if hint else 'UNKNOWN',
                  'species_taxid': raw.get('species_taxid') or None, 'chain': raw.get('chain') or None,
                  'binding_region': raw.get('binding_region') or None, 'search_coverage': raw.get('search_coverage') or 'UNKNOWN',
                  'target_policy_id': None, 'construct_qualification': 'HOLD', 'submit_allowed': False,
                  'missing_reason': 'TARGET_IDENTITY_SEQUENCE_DOMAIN_POCKET_POLICY_NOT_QUALIFIED'}
        record['discovery_record_id'] = digest({'file_sha256': hashlib.sha256(content).hexdigest(), 'ordinal': ordinal, 'raw': raw})
        records.append(record)
    if not records:
        raise ValueError('EMPTY_TARGET_DISCOVERY')
    result = {'schema_version': 'TargetDiscovery-2.0', 'source_sha256': hashlib.sha256(content).hexdigest(),
              'source_class': 'HISTORICAL_IMPORT', 'query_binding': binding, 'columns': columns, 'records': records,
              'row_count': len(records), 'discovery_status': 'IMPORTED_NOT_NEW_SEARCH', 'new_prediction_performed': False,
              'comparability': 'NOT_CALIBRATED_SELECTIVITY', 'search_coverage': 'UNKNOWN',
              'query_identity_upgraded_by_filename': False,
              'pathway_enrichment': 'HOLD_UNKNOWN_ELIGIBLE_SEARCH_UNIVERSE',
              'virus_research_purpose': 'UNRESOLVED',
              'limitations': ['Filename is not proof of query molecule identity.', 'Row ordinal is not a common target column.',
                             'Multiple pockets are preserved separately.', 'Absence is not evidence of non-binding.',
                             'Safety target hypotheses do not establish toxicity.']}
    result['batch_key'] = digest({'source_sha256': result['source_sha256'], 'query_binding': binding})
    return result
