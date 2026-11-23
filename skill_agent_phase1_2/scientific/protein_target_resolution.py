"""Local protein identity resolution from registered source bytes.

The loader is a trusted registry boundary, not a client-supplied PASS flag. This
module performs no network I/O and does not turn a filename into identity proof.
Supported source formats are UniProt JSON, RCSB polymer entity/instance JSON,
PDBe SIFTS residue XML, AlphaFold prediction JSON, and PDB coordinates. Unknown
formats, substitutions, chimeras and ambiguous chains fail closed.
"""
import hashlib
import json
import re
from xml.etree import ElementTree

from .contracts import DomainAnnotationSet, digest, sequence_hash
from .residue_mapping import one_letter

MAX_SOURCE_BYTES = 32 * 1024 * 1024
EVIDENCE_CLASSES = {'PUBLIC_SOURCE_RESPONSE_CAPTURED', 'ENGINEERING_TEST_ONLY'}


def protein_origin(organism):
    """Taxonomic identity is independent of pathway or host-virus association."""
    taxid = organism.get('taxonId')
    if type(taxid) is not int or taxid < 1:
        raise ValueError('EXPLICIT_PROTEIN_SPECIES_REQUIRED')
    if 'Viruses' in organism.get('lineage', []):
        return 'VIRAL_PROTEIN'
    return 'HUMAN_PROTEIN' if taxid == 9606 else 'OTHER_ORGANISM_PROTEIN'


def _evidence(references, role, loader, source):
    identifier = references.get(role)
    if not isinstance(identifier, str) or not identifier or not callable(loader):
        raise ValueError('REGISTERED_' + role + '_EVIDENCE_REQUIRED')
    item = loader(identifier)
    if not isinstance(item, dict):
        raise ValueError('REGISTERED_SOURCE_EVIDENCE_REQUIRED')
    content = item.get('content')
    if (item.get('artifact_id') != identifier or item.get('source') != source
            or item.get('evidence_class') not in EVIDENCE_CLASSES
            or not item.get('source_version') or not item.get('source_url')
            or not isinstance(content, bytes) or not 0 < len(content) <= MAX_SOURCE_BYTES
            or hashlib.sha256(content).hexdigest() != item.get('sha256')):
        raise ValueError('REGISTERED_SOURCE_BYTES_OR_PROVENANCE_MISMATCH')
    return content, {k: item[k] for k in ('artifact_id', 'source', 'source_url',
                                         'source_version', 'sha256', 'evidence_class')}


def _source_url(manifest, pattern):
    if not re.fullmatch(pattern, manifest['source_url']):
        raise ValueError('SOURCE_ENDPOINT_IDENTITY_MISMATCH')


def _uniprot(raw, manifest):
    payload = json.loads(raw)
    accession = payload.get('primaryAccession', '')
    if not re.fullmatch(r'[A-Z0-9]{6,10}', accession):
        raise ValueError('UNIPROT_PRIMARY_ACCESSION_REQUIRED')
    _source_url(manifest, r'https://rest\.uniprot\.org/uniprotkb/' + accession + r'\.json')
    organism = payload.get('organism', {})
    origin = protein_origin(organism)
    sequence = payload.get('sequence', {}).get('value', '')
    if (not re.fullmatch(r'[ACDEFGHIKLMNPQRSTVWY]+', sequence)
            or payload['sequence'].get('length') != len(sequence)):
        raise ValueError('UNIPROT_EXACT_SEQUENCE_REQUIRED')
    audit = payload.get('entryAudit', {})
    if any(type(audit.get(k)) is not int or audit[k] < 1 for k in ('sequenceVersion', 'entryVersion')):
        raise ValueError('UNIPROT_SEQUENCE_AND_ENTRY_VERSIONS_REQUIRED')
    domains, conflicts = [], []
    for feature in payload.get('features', []):
        if feature.get('type') != 'Domain':
            continue
        location = feature.get('location', {})
        start, end = location.get('start', {}), location.get('end', {})
        if (start.get('modifier') != 'EXACT' or end.get('modifier') != 'EXACT'
                or type(start.get('value')) is not int or type(end.get('value')) is not int
                or not 1 <= start['value'] <= end['value'] <= len(sequence)):
            conflicts.append({'reason': 'UNIPROT_DOMAIN_BOUNDARY_NOT_EXACT'})
            continue
        domains.append({'start': start['value'], 'end': end['value'],
                        'name': feature.get('description', ''), 'source_sha256': manifest['sha256']})
    annotation = DomainAnnotationSet(accession, 'canonical', sequence, sequence_hash(sequence),
        str(audit['sequenceVersion']), str(audit['entryVersion']), manifest['sha256'],
        'registered-artifact:' + manifest['artifact_id'], tuple(domains), (), tuple(conflicts))
    identity = {'accession': accession, 'isoform': 'canonical', 'species_taxid': organism['taxonId'],
                'species_name': organism.get('scientificName'), 'protein_origin': origin,
                'host_virus_association': 'NOT_ESTABLISHED_BY_PROTEIN_IDENTITY',
                'sequence': sequence, 'sequence_sha256': annotation.sequence_sha256,
                'sequence_version': annotation.sequence_version}
    return identity, annotation


def _coordinates(raw):
    """Preserve author residue numbers/insertion codes; alternate atoms collapse."""
    rows, models = {}, set()
    model = '1'
    for line in raw.decode('ascii').splitlines():
        if line.startswith('MODEL '):
            model = line[10:14].strip()
        if not line.startswith('ATOM  '):
            continue
        if len(line) < 54 or not model:
            raise ValueError('PDB_COORDINATE_RECORD_INVALID')
        chain, number, insertion = line[21:22], line[22:26].strip(), line[26:27].strip()
        if not chain.strip() or not re.fullmatch(r'-?[0-9]+', number):
            raise ValueError('PDB_EXPLICIT_CHAIN_AND_RESIDUE_REQUIRED')
        aa = one_letter(line[17:20].strip())
        key = (chain, number, insertion)
        if key in rows and rows[key]['aa'] != aa:
            raise ValueError('PDB_AMBIGUOUS_RESIDUE_IDENTITY')
        rows[key] = {'chain': chain, 'auth_seq_id': number, 'insertion_code': insertion,
                     'aa': aa, 'model_id': model}
        models.add(model)
    if not rows or len(models) != 1:
        raise ValueError('SINGLE_NONEMPTY_STRUCTURE_MODEL_REQUIRED')
    return rows


def _pdb_identity(references, loader, identity, evidence):
    entity_raw, entity_m = _evidence(references, 'PDB_ENTITY', loader, 'RCSB_PDB')
    chain_raw, chain_m = _evidence(references, 'PDB_CHAIN', loader, 'RCSB_PDB')
    sifts_raw, sifts_m = _evidence(references, 'SIFTS', loader, 'PDBe_SIFTS')
    structure_raw, structure_m = _evidence(references, 'STRUCTURE', loader, 'RCSB_PDB')
    entity, instance = json.loads(entity_raw), json.loads(chain_raw)
    ids = instance.get('rcsb_polymer_entity_instance_container_identifiers', {})
    entry, entity_id, asym, chain = (str(ids.get(k, '')) for k in ('entry_id', 'entity_id', 'asym_id', 'auth_asym_id'))
    if not re.fullmatch(r'[0-9][A-Za-z0-9]{3}', entry) or not all((entity_id, asym, chain)):
        raise ValueError('PDB_ENTRY_ENTITY_CHAIN_IDENTITY_REQUIRED')
    entry = entry.upper()
    _source_url(entity_m, rf'https://data\.rcsb\.org/rest/v1/core/polymer_entity/{entry}/{re.escape(entity_id)}')
    _source_url(chain_m, rf'https://data\.rcsb\.org/rest/v1/core/polymer_entity_instance/{entry}/{re.escape(asym)}')
    _source_url(structure_m, rf'https://files\.rcsb\.org/download/{entry}\.pdb')
    _source_url(sifts_m, rf'https://(?:ftp\.ebi\.ac\.uk/pub/databases/msd/sifts/xml|www\.ebi\.ac\.uk/pdbe/entry-files/download)/{entry.lower()}\.xml')
    entity_ids = entity.get('rcsb_polymer_entity_container_identifiers', {})
    if (entity_ids.get('entry_id', '').upper() != entry or str(entity_ids.get('entity_id')) != entity_id
            or asym not in entity_ids.get('asym_ids', []) or chain not in entity_ids.get('auth_asym_ids', [])):
        raise ValueError('PDB_POLYMER_ENTITY_CHAIN_MISMATCH')
    taxa = {r.get('ncbi_taxonomy_id') for r in entity.get('rcsb_entity_source_organism', [])}
    if taxa != {identity['species_taxid']}:
        raise ValueError('PDB_CHAIN_SPECIES_AMBIGUOUS_OR_MISMATCH')
    polymer = re.sub(r'\s+', '', entity.get('entity_poly', {}).get('pdbx_seq_one_letter_code_can', ''))
    if not re.fullmatch(r'[ACDEFGHIKLMNPQRSTVWY]+', polymer):
        raise ValueError('PDB_CANONICAL_POLYMER_SEQUENCE_REQUIRED')
    if b'<!DOCTYPE' in sifts_raw.upper() or b'<!ENTITY' in sifts_raw.upper():
        raise ValueError('SIFTS_EXTERNAL_OR_CUSTOM_ENTITIES_DENIED')
    root = ElementTree.fromstring(sifts_raw)
    if root.attrib.get('dbAccessionId', '').upper() != entry:
        raise ValueError('SIFTS_ENTRY_MISMATCH')
    mapping, entity_positions, canonical_positions = {}, {}, set()
    for residue in root.iter():
        if residue.tag.rsplit('}', 1)[-1] != 'residue':
            continue
        refs = [r.attrib for r in residue if r.tag.rsplit('}', 1)[-1] == 'crossRefDb']
        pdb_refs = [r for r in refs if r.get('dbSource') == 'PDB' and r.get('dbChainId') == chain]
        if not pdb_refs:
            continue
        uni_refs = [r for r in refs if r.get('dbSource') == 'UniProt']
        if len(pdb_refs) != 1 or len(uni_refs) != 1 or uni_refs[0].get('dbAccessionId') != identity['accession']:
            raise ValueError('SIFTS_AMBIGUOUS_OR_CHIMERIC_UNIPROT_MAPPING')
        pdb, uni = pdb_refs[0], uni_refs[0]
        if pdb.get('dbAccessionId', '').upper() != entry:
            raise ValueError('SIFTS_PDB_ENTRY_MISMATCH')
        auth = re.fullmatch(r'(-?[0-9]+)([A-Za-z]?)', pdb.get('dbResNum', ''))
        if not auth or not re.fullmatch(r'[0-9]+', uni.get('dbResNum', '')) or not re.fullmatch(r'[0-9]+', residue.attrib.get('dbResNum', '')):
            raise ValueError('SIFTS_EXPLICIT_RESIDUE_NUMBER_REQUIRED')
        pos, local = int(uni['dbResNum']), int(residue.attrib['dbResNum'])
        aa = one_letter(pdb.get('dbResName'))
        key = (chain, auth[1], auth[2])
        if (not 1 <= pos <= len(identity['sequence']) or not 1 <= local <= len(polymer)
                or aa != identity['sequence'][pos - 1] or aa != polymer[local - 1]
                or one_letter(uni.get('dbResName')) != aa
                or key in mapping or local in entity_positions or pos in canonical_positions):
            raise ValueError('SIFTS_SEQUENCE_OR_UNIQUE_MAPPING_MISMATCH')
        mapping[key] = {'canonical_position': pos, 'aa': aa, 'entity_position': local}
        entity_positions[local] = pos
        canonical_positions.add(pos)
    if set(entity_positions) != set(range(1, len(polymer) + 1)):
        raise ValueError('SIFTS_COMPLETE_CHAIN_SEQUENCE_MAPPING_REQUIRED')
    if list(entity_positions[k] for k in sorted(entity_positions)) != sorted(canonical_positions):
        raise ValueError('SIFTS_NONMONOTONIC_CANONICAL_MAPPING')
    coords = _coordinates(structure_raw)
    selected_coords = {k: v for k, v in coords.items() if k[0] == chain}
    if not selected_coords or any(k not in mapping or mapping[k]['aa'] != r['aa'] for k, r in selected_coords.items()):
        raise ValueError('PDB_COORDINATES_DISAGREE_WITH_SIFTS_CHAIN')
    evidence.extend((entity_m, chain_m, sifts_m, structure_m))
    return {'source': 'PDB', 'model_id': entry, 'chain': chain, 'label_asym_id': asym,
            'entity_id': entity_id, 'structure_sha256': structure_m['sha256'],
            'polymer_sequence_sha256': sequence_hash(polymer), 'mapping': mapping,
            'coordinates': selected_coords, 'coverage_positions': sorted(canonical_positions)}


def _alphafold_identity(references, loader, identity, evidence):
    metadata_raw, metadata_m = _evidence(references, 'AF_METADATA', loader, 'AlphaFold_DB')
    structure_raw, structure_m = _evidence(references, 'STRUCTURE', loader, 'AlphaFold_DB')
    _source_url(metadata_m, rf'https://alphafold\.ebi\.ac\.uk/api/prediction/{identity["accession"]}')
    payload = json.loads(metadata_raw)
    if not isinstance(payload, list):
        raise ValueError('ALPHAFOLD_SOURCE_LIST_REQUIRED')
    matching = [r for r in payload if r.get('pdbUrl') == structure_m['source_url']]
    if len(matching) != 1:
        raise ValueError('ALPHAFOLD_UNIQUE_MODEL_URL_REQUIRED')
    row = matching[0]
    model_id, version = row.get('entryId'), row.get('latestVersion')
    if (not isinstance(model_id, str) or not re.fullmatch(r'AF-' + identity['accession'] + r'-F[1-9][0-9]*', model_id)
            or type(version) is not int or version < 1 or row.get('uniprotAccession') != identity['accession']
            or row.get('uniprotSequence') != identity['sequence']
            or row.get('taxId') != identity['species_taxid']):
        raise ValueError('ALPHAFOLD_ACCESSION_VERSION_SEQUENCE_SPECIES_MISMATCH')
    _source_url(structure_m, rf'https://alphafold\.ebi\.ac\.uk/files/{model_id}-model_v{version}\.pdb')
    start, end = row.get('uniprotStart'), row.get('uniprotEnd')
    if type(start) is not int or type(end) is not int or not 1 <= start <= end <= len(identity['sequence']):
        raise ValueError('ALPHAFOLD_EXPLICIT_SEQUENCE_COVERAGE_REQUIRED')
    coords = _coordinates(structure_raw)
    chains = {r['chain'] for r in coords.values()}
    if len(chains) != 1:
        raise ValueError('ALPHAFOLD_AMBIGUOUS_MODEL_CHAIN')
    mapping = {}
    for key, residue in coords.items():
        pos = int(residue['auth_seq_id'])
        if residue['insertion_code'] or not start <= pos <= end or residue['aa'] != identity['sequence'][pos - 1]:
            raise ValueError('ALPHAFOLD_COORDINATE_SEQUENCE_OR_NUMBERING_MISMATCH')
        mapping[key] = {'canonical_position': pos, 'aa': residue['aa']}
    if {r['canonical_position'] for r in mapping.values()} != set(range(start, end + 1)):
        raise ValueError('ALPHAFOLD_MODEL_COVERAGE_INCOMPLETE')
    evidence.extend((metadata_m, structure_m))
    return {'source': 'AlphaFold_DB', 'model_id': model_id, 'model_version': version,
            'chain': next(iter(chains)), 'structure_sha256': structure_m['sha256'],
            'mapping': mapping, 'coordinates': coords, 'coverage_positions': list(range(start, end + 1))}


def resolve_discovery_target(record, *, evidence_references, evidence_loader):
    """Return HOLD or fully hash-bound identity; never fetch missing evidence.

    evidence_loader(artifact_id) must return a trusted registered-byte record.
    Evidence class remains visible even when fixture parsing succeeds.
    """
    report = {'status': 'HOLD', 'hold_reasons': [], 'new_prediction_performed': False,
              'automatic_window_fallback': False, 'scientific_use_allowed': False,
              'source_record_id': record.get('discovery_record_id'), 'raw_record': record.get('raw_record'),
              'model_pocket_identifier': record.get('model_pocket_identifier')}
    try:
        if not report['source_record_id'] or not report['model_pocket_identifier']:
            raise ValueError('DISCOVERY_SOURCE_ROW_IDENTITY_REQUIRED')
        raw, manifest = _evidence(evidence_references, 'UNIPROT', evidence_loader, 'UniProt')
        identity, annotation = _uniprot(raw, manifest)
        evidence = [manifest]
        has_pdb, has_af = 'PDB_ENTITY' in evidence_references, 'AF_METADATA' in evidence_references
        if has_pdb == has_af:
            raise ValueError('EXACTLY_ONE_STRUCTURE_SOURCE_REQUIRED')
        structure = (_pdb_identity if has_pdb else _alphafold_identity)(evidence_references, evidence_loader, identity, evidence)
        pocket_raw, pocket_m = _evidence(evidence_references, 'POCKET', evidence_loader, 'TARGET_POCKET_DATASET')
        pocket = json.loads(pocket_raw)
        if (pocket.get('schema_version') != 'RegisteredPocketResidues-1.0'
                or pocket.get('discovery_record_id') != report['source_record_id']
                or pocket.get('model_pocket_identifier') != report['model_pocket_identifier']
                or pocket.get('structure_sha256') != structure['structure_sha256']
                or pocket.get('chain') != structure['chain'] or not pocket.get('pocket_id')
                or not isinstance(pocket.get('residues'), list) or not pocket['residues']):
            raise ValueError('POCKET_SOURCE_MODEL_CHAIN_BINDING_REQUIRED')
        pocket_mapping, seen = [], set()
        for residue in pocket['residues']:
            key = (pocket['chain'], str(residue.get('auth_seq_id')), residue.get('insertion_code', ''))
            mapped = structure['mapping'].get(key)
            if key in seen or mapped is None or key not in structure['coordinates'] or one_letter(residue.get('aa')) != mapped['aa']:
                raise ValueError('POCKET_RESIDUE_UNMAPPED_AMBIGUOUS_OR_UNOBSERVED')
            if 'canonical_position' in residue and residue['canonical_position'] != mapped['canonical_position']:
                raise ValueError('POCKET_CANONICAL_MAPPING_DISAGREES_WITH_SOURCE')
            seen.add(key)
            pocket_mapping.append({**structure['coordinates'][key], **mapped})
        evidence.append(pocket_m)
        hint = record.get('target_accession_hint')
        if hint and hint != identity['accession']:
            raise ValueError('DISCOVERY_ACCESSION_HINT_CONFLICTS_WITH_SOURCE')
        classes = {m['evidence_class'] for m in evidence}
        engineering = 'ENGINEERING_TEST_ONLY' in classes
        public_structure = {k: v for k, v in structure.items() if k not in {'mapping', 'coordinates'}}
        report.update(status='RESOLVED_ENGINEERING_FIXTURE' if engineering else 'RESOLVED',
            target=identity, annotation=annotation.to_dict(), structure=public_structure,
            pocket_id=pocket['pocket_id'], pocket_mapping=pocket_mapping, evidence=evidence,
            evidence_class='ENGINEERING_TEST_ONLY' if engineering else 'PUBLIC_SOURCE_RESPONSE_CAPTURED',
            scientific_use_allowed=not engineering, identity_verified_from_filename=False)
    except (ValueError, KeyError, TypeError, AttributeError, OSError, ElementTree.ParseError, UnicodeError) as error:
        reason = str(error)
        report['hold_reasons'].append(reason if re.fullmatch(r'[A-Z][A-Z0-9_]{0,159}', reason) else 'PROTEIN_SOURCE_EVIDENCE_INVALID_OR_UNSUPPORTED')
    report['resolution_sha256'] = digest(report)
    return report


def validate_resolution(resolution):
    if digest({k: v for k, v in resolution.items() if k != 'resolution_sha256'}) != resolution.get('resolution_sha256'):
        raise ValueError('PROTEIN_RESOLUTION_OBJECT_DRIFT')
    if resolution.get('status') != 'RESOLVED' or resolution.get('scientific_use_allowed') is not True:
        raise ValueError('REGISTERED_PUBLIC_PROTEIN_RESOLUTION_REQUIRED')
    return resolution
