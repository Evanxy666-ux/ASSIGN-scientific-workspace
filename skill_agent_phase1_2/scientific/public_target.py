"""Exact public identifiers admitted by the target literature recipe."""
import re


def canonical_accession(value):
    return isinstance(value, str) and bool(re.fullmatch(
        r'(?:[OPQ][0-9][A-Z0-9]{3}[0-9]|[A-NR-Z][0-9](?:[A-Z][A-Z0-9]{2}[0-9]){1,2})', value))


def literature_policy_id(accession):
    if not canonical_accession(accession):
        raise ValueError('PUBLIC_CANONICAL_ACCESSION_REQUIRED')
    return f'public-literature-{accession}-v2'


def public_target_identity(record, accession):
    organism = record.get('organism') or {}
    audit = record.get('entryAudit') or {}
    if (record.get('primaryAccession') != accession or organism.get('taxonId') != 9606
            or organism.get('scientificName') != 'Homo sapiens'
            or type(audit.get('entryVersion')) is not int or audit['entryVersion'] < 1
            or type(audit.get('sequenceVersion')) is not int or audit['sequenceVersion'] < 1):
        raise ValueError('EXACT_HUMAN_UNIPROT_RECORD_REQUIRED')
    genes = sorted({g.get('geneName', {}).get('value', '') for g in record.get('genes', [])})
    genes = [g for g in genes if re.fullmatch(r'[A-Z0-9][A-Z0-9-]{0,39}', g)]
    return {'accession': accession, 'species_taxid': 9606, 'entry_version': audit['entryVersion'],
            'sequence_version': audit['sequenceVersion'], 'gene_symbols': genes}
