"""Public-ID-only annotation acquisition with exact response preservation.

No automatic calls: an exact authorization is required, and production calls
must be invoked explicitly. Transport doubles remain labelled test evidence.
API/terms references: https://reactome.org/dev/content-service,
https://reactome.org/license, https://www.uniprot.org/api-documentation/support-data.
"""
import base64
from datetime import datetime, timezone
import hashlib
import json
import re
from urllib.error import HTTPError
from urllib.request import Request, build_opener, HTTPRedirectHandler, ProxyHandler

from .contracts import canonical_json, digest
from .pathway_analysis import load_annotation_snapshot
from .protein_target_resolution import protein_origin

MAX_BYTES = 8 * 1024 * 1024
ACCESSION = re.compile(r'(?:[OPQ][0-9][A-Z0-9]{3}[0-9]|[A-NR-Z][0-9](?:[A-Z][A-Z0-9]{2}[0-9]){1,2})\Z')
POLICIES = {
    'Reactome': {'license': 'CC0-1.0', 'license_source_url': 'https://reactome.org/license',
                 'source_url': 'https://reactome.org/ContentService'},
    'UniProt': {'license': 'CC-BY-4.0', 'license_source_url': 'https://www.uniprot.org/help/license',
                'source_url': 'https://rest.uniprot.org/uniprotkb'},
}
SAFE_HEADERS = {'content-type', 'date', 'etag', 'last-modified', 'x-uniprot-release', 'x-uniprot-release-date'}
NORMALIZATION_VERSION = 'TargetAnnotationNormalize-2.0'
UNIPROT_V2_FIELDS = {'qualifiers', 'negated', 'association_status', 'protein_species_taxid',
                     'protein_origin', 'host_virus_association'}


def public_query(source, accessions, *, species_taxid, species_name):
    if source not in POLICIES or not isinstance(accessions, (tuple, list)) or not 1 <= len(accessions) <= 100:
        raise ValueError('BOUNDED_PUBLIC_ANNOTATION_QUERY_REQUIRED')
    if any(not isinstance(a, str) or not ACCESSION.fullmatch(a) for a in accessions):
        raise ValueError('PUBLIC_UNIPROT_ACCESSIONS_ONLY')
    if len(set(accessions)) != len(accessions):
        raise ValueError('DUPLICATE_PUBLIC_ACCESSIONS')
    if type(species_taxid) is not int or not 1 <= species_taxid <= 10**9 or not re.fullmatch(r'[A-Za-z][A-Za-z ._-]{1,100}', species_name or ''):
        raise ValueError('EXPLICIT_SPECIES_ID_AND_NAME_REQUIRED')
    # Reactome mapping rows expose speciesName, not a taxon identifier. Limit
    # this adapter to the explicit human mapping instead of inventing conversion.
    if source=='Reactome' and (species_taxid,species_name)!=(9606,'Homo sapiens'):
        raise ValueError('REACTOME_HUMAN_SPECIES_BINDING_REQUIRED')
    return {'source': source, 'accessions': sorted(accessions), 'species_taxid': species_taxid,
            'species_name': species_name, 'purpose': 'DESCRIPTIVE_PUBLIC_TARGET_ANNOTATIONS',
            'private_material_sent': False, 'network_inference_requested': False, 'enrichment_requested': False}


def requests_for(query):
    clean = public_query(query['source'], query['accessions'], species_taxid=query['species_taxid'], species_name=query['species_name'])
    if clean != query:
        raise ValueError('EXACT_PUBLIC_QUERY_FIELDS_REQUIRED')
    if query['source'] == 'UniProt':
        return [{'accession': a, 'url': f'https://rest.uniprot.org/uniprotkb/{a}.json', 'accept': 'application/json'} for a in query['accessions']]
    version = {'accession': None, 'url': 'https://reactome.org/ContentService/data/database/version', 'accept': 'text/plain'}
    return [version] + [{'accession': a, 'url': f'https://reactome.org/ContentService/data/mapping/UniProt/{a}/pathways',
                         'accept': 'application/json'} for a in query['accessions']] + [version]


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        raise ValueError('ANNOTATION_REDIRECT_DENIED')


def public_get(request):
    """Fixed-host GET transport; no credentials, proxy, redirect, upload or retries."""
    url = request['url']
    if not (re.fullmatch(r'https://rest\.uniprot\.org/uniprotkb/[A-Z0-9]{6,10}\.json', url)
            or re.fullmatch(r'https://reactome\.org/ContentService/data/(?:database/version|mapping/UniProt/[A-Z0-9]{6,10}/pathways)', url)):
        raise ValueError('ANNOTATION_ENDPOINT_NOT_ALLOWLISTED')
    opener = build_opener(ProxyHandler({}), _NoRedirect())
    try:
        response = opener.open(Request(url, headers={'Accept': request['accept'], 'User-Agent': 'ASSIGN-public-annotation/1.0'}, method='GET'), timeout=20)
        with response:
            raw = response.read(MAX_BYTES + 1)
            return {'url': response.geturl(), 'status': response.status, 'headers': dict(response.headers), 'body': raw}
    except HTTPError as error:
        # Error bodies can contain arbitrary server material. Do not persist them.
        raise ValueError('ANNOTATION_HTTP_' + str(error.code)) from None


def _response(request, response):
    if response.get('url') != request['url'] or response.get('status') != 200:
        raise ValueError('EXACT_SUCCESSFUL_ANNOTATION_RESPONSE_REQUIRED')
    raw = response.get('body')
    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_BYTES:
        raise ValueError('BOUNDED_RAW_ANNOTATION_RESPONSE_REQUIRED')
    headers = {str(k).lower(): str(v) for k,v in response.get('headers', {}).items() if str(k).lower() in SAFE_HEADERS}
    return {**request, 'status': 200, 'headers': headers, 'sha256': hashlib.sha256(raw).hexdigest(),
            'size_bytes': len(raw), 'raw_base64': base64.b64encode(raw).decode('ascii')}


def parse_uniprot(raw, accession, species_taxid):
    payload = json.loads(raw)
    if payload.get('primaryAccession') != accession or payload.get('organism', {}).get('taxonId') != species_taxid:
        raise ValueError('UNIPROT_ACCESSION_OR_SPECIES_MISMATCH')
    entry_version = payload.get('entryAudit', {}).get('entryVersion')
    if type(entry_version) is not int or entry_version < 1:
        raise ValueError('UNIPROT_ENTRY_VERSION_REQUIRED')
    records = []
    for ordinal, row in enumerate(payload.get('uniProtKBCrossReferences', [])):
        database = row.get('database')
        if database not in {'Reactome', 'GO'}:
            continue
        term = row.get('id', '')
        if not re.fullmatch(r'R-[A-Z]{3}-[0-9]+(?:\.[0-9]+)?' if database == 'Reactome' else r'GO:[0-9]{7}', term):
            raise ValueError('PUBLIC_ANNOTATION_TERM_ID_INVALID')
        properties = {p['key']:p['value'] for p in row.get('properties', [])}
        name = properties.get('PathwayName' if database == 'Reactome' else 'GoTerm')
        if not isinstance(name,str) or not name.strip():
            raise ValueError('SOURCE_TERM_NAME_REQUIRED')
        qualifiers = []
        for prop in row.get('properties', []):
            if prop.get('key', '').lower() in {'qualifier', 'goqualifier', 'qualifiers'}:
                qualifiers.extend(re.split(r'[|,;\s]+', str(prop.get('value', '')).strip()))
        explicit = row.get('qualifier', row.get('qualifiers', []))
        if isinstance(explicit, str):
            qualifiers.extend(re.split(r'[|,;\s]+', explicit.strip()))
        elif isinstance(explicit, list) and all(isinstance(q, str) for q in explicit):
            for qualifier in explicit:
                qualifiers.extend(re.split(r'[|,;\s]+', qualifier.strip()))
        else:
            raise ValueError('GO_QUALIFIER_FORMAT_UNSUPPORTED')
        qualifiers = sorted({q for q in qualifiers if q})
        negated = database == 'GO' and any(q.upper() == 'NOT' for q in qualifiers)
        records.append({'accession': accession, 'term_id': term, 'term_name': name,
            'source_row_id': f'{accession}:entry-{entry_version}:xref-{ordinal}', 'annotation_database': database,
            'entry_version': entry_version, 'entry_type': payload.get('entryType'), 'raw_properties': row.get('properties', []),
            'qualifiers': qualifiers, 'negated': negated,
            'association_status': 'EXPLICIT_NEGATIVE_ANNOTATION' if negated else 'SOURCE_ANNOTATION',
            'protein_species_taxid': species_taxid, 'protein_origin': protein_origin(payload['organism']),
            'host_virus_association': 'NOT_DETERMINED_FROM_TERM_LABEL'})
    return records


def parse_reactome(raw, accession, species_name):
    payload = json.loads(raw)
    if not isinstance(payload,list) or len(payload)>20000:
        raise ValueError('REACTOME_PATHWAY_LIST_REQUIRED')
    rows, seen = [], set()
    for row in payload:
        term = row.get('stId','')
        if not re.fullmatch(r'R-[A-Z]{3}-[0-9]+(?:\.[0-9]+)?',term) or not row.get('displayName'):
            raise ValueError('REACTOME_STABLE_PATHWAY_ID_REQUIRED')
        if row.get('speciesName') != species_name:
            raise ValueError('REACTOME_EXPLICIT_SPECIES_MISMATCH')
        if row.get('schemaClass') not in {'Pathway', 'TopLevelPathway'}:
            raise ValueError('REACTOME_PATHWAY_CLASS_REQUIRED')
        if term in seen:
            raise ValueError('DUPLICATE_REACTOME_PATHWAY')
        seen.add(term)
        rows.append({'accession':accession,'term_id':term,'term_name':row['displayName'],
            'source_row_id':f'{accession}:{term}', 'species_name': row['speciesName'],
            'is_inferred':row.get('isInferred'), 'annotation_database':'Reactome'})
    return rows


def capture_annotations(query, *, authorization, transport=None, retrieved_utc=None):
    requests = requests_for(query)
    expected_scope = {'kind':'PUBLIC_TARGET_ANNOTATION_FETCH','query_sha256':digest(query),
                      'destinations':sorted({r['url'].split('/')[2] for r in requests})}
    if (not isinstance(authorization,dict) or authorization.get('status')!='APPROVED'
            or not authorization.get('approval_id') or authorization.get('scope')!=expected_scope):
        raise ValueError('EXACT_PUBLIC_ANNOTATION_FETCH_AUTHORIZATION_REQUIRED')
    is_double = transport is not None and transport is not public_get
    transport = transport or public_get
    responses = [_response(request,transport(dict(request))) for request in requests]
    records = []
    if query['source']=='Reactome':
        before = base64.b64decode(responses[0]['raw_base64']).decode('ascii').strip()
        after = base64.b64decode(responses[-1]['raw_base64']).decode('ascii').strip()
        if not re.fullmatch(r'[0-9]{1,6}',before) or before!=after:
            raise ValueError('REACTOME_RELEASE_MISSING_OR_CHANGED_DURING_FETCH')
        version = before
        for response in responses[1:-1]:
            records.extend(parse_reactome(base64.b64decode(response['raw_base64']),response['accession'],query['species_name']))
    else:
        versions = {r['headers'].get('x-uniprot-release') for r in responses}
        if len(versions)!=1 or not next(iter(versions)) or not re.fullmatch(r'[0-9]{4}_[0-9]{2}',next(iter(versions))):
            raise ValueError('UNIPROT_RELEASE_MISSING_OR_MIXED')
        version = next(iter(versions))
        for response in responses:
            records.extend(parse_uniprot(base64.b64decode(response['raw_base64']),response['accession'],query['species_taxid']))
    moment = retrieved_utc or datetime.now(timezone.utc).isoformat()
    parsed_time = datetime.fromisoformat(moment.replace('Z','+00:00'))
    if parsed_time.tzinfo is None:
        raise ValueError('ANNOTATION_RETRIEVAL_TIMEZONE_REQUIRED')
    content = canonical_json({'records':records}).encode('utf8')
    policy = POLICIES[query['source']]
    manifest = {**policy,'source':query['source'],'version':version,'retrieved_utc':moment,
        'sha256':hashlib.sha256(content).hexdigest(),'species_taxid':query['species_taxid'],
        'species_name':query['species_name'],'query_sha256':digest(query),
        'acquisition_status':'SYNTHETIC_TRANSPORT_DOUBLE' if is_double else 'PUBLIC_SOURCE_RESPONSE_CAPTURED',
        'external_query_scope':'PUBLIC_ACCESSIONS_ONLY','response_sha256':[r['sha256'] for r in responses]}
    snapshot = load_annotation_snapshot(content,manifest=manifest)
    capture = {'schema_version':'TargetAnnotationCapture-1.0','normalization_version':NORMALIZATION_VERSION,
        'query':query,'authorization_id':authorization['approval_id'],
        'responses':responses,'snapshot':snapshot,'normalized_base64':base64.b64encode(content).decode('ascii'),
        'new_annotation_fetched':not is_double,'new_prediction_performed':False,'network_edges_inferred':False}
    capture['capture_sha256']=digest(capture)
    return capture


def validate_capture(capture):
    if digest({k:v for k,v in capture.items() if k!='capture_sha256'})!=capture.get('capture_sha256'):
        raise ValueError('ANNOTATION_CAPTURE_INTEGRITY_FAILURE')
    requests = requests_for(capture['query'])
    if len(requests)!=len(capture['responses']):
        raise ValueError('ANNOTATION_CAPTURE_RESPONSE_COUNT_MISMATCH')
    for request,response in zip(requests,capture['responses']):
        raw=base64.b64decode(response['raw_base64'],validate=True)
        validated=_response(request,{**response,'body':raw})
        if validated!=response:
            raise ValueError('ANNOTATION_CAPTURE_RESPONSE_DRIFT')
    query, responses = capture['query'], capture['responses']
    normalization_version = capture.get('normalization_version')
    if normalization_version not in {None, NORMALIZATION_VERSION}:
        raise ValueError('ANNOTATION_NORMALIZATION_VERSION_UNSUPPORTED')
    manifest = capture['snapshot']['manifest']
    if (manifest.get('acquisition_status') not in {'SYNTHETIC_TRANSPORT_DOUBLE','PUBLIC_SOURCE_RESPONSE_CAPTURED'}
        or capture.get('new_annotation_fetched') != (manifest.get('acquisition_status')=='PUBLIC_SOURCE_RESPONSE_CAPTURED')):
        raise ValueError('ANNOTATION_ACQUISITION_STATUS_CONFLICT')
    records = []
    if query['source']=='Reactome':
        versions=[base64.b64decode(responses[i]['raw_base64']).decode('ascii').strip() for i in (0,-1)]
        if versions[0]!=versions[1] or not re.fullmatch(r'[0-9]{1,6}',versions[0]):
            raise ValueError('ANNOTATION_CAPTURE_VERSION_DRIFT')
        version=versions[0]
        for response in responses[1:-1]:
            records.extend(parse_reactome(base64.b64decode(response['raw_base64']),response['accession'],query['species_name']))
    else:
        versions={r['headers'].get('x-uniprot-release') for r in responses}
        if len(versions)!=1 or not next(iter(versions)):
            raise ValueError('ANNOTATION_CAPTURE_VERSION_DRIFT')
        version=next(iter(versions))
        for response in responses:
            records.extend(parse_uniprot(base64.b64decode(response['raw_base64']),response['accession'],query['species_taxid']))
        if normalization_version is None:
            # Frozen v1 snapshots remain readable without silently rewriting
            # derived rows. A negative annotation requires explicit re-review.
            if any(r['negated'] for r in records):
                raise ValueError('LEGACY_NEGATIVE_ANNOTATION_REQUIRES_REVIEW')
            records = [{k: v for k, v in r.items() if k not in UNIPROT_V2_FIELDS} for r in records]
    if (manifest['version']!=version or manifest['source']!=query['source']
        or manifest['species_taxid']!=query['species_taxid'] or manifest.get('species_name')!=query['species_name']
        or manifest.get('query_sha256')!=digest(query)
        or any(manifest.get(k)!=v for k,v in POLICIES[query['source']].items())
        or manifest.get('response_sha256')!=[r['sha256'] for r in responses]
        or capture['snapshot']['records']!=records):
        raise ValueError('ANNOTATION_CAPTURE_DERIVATION_DRIFT')
    content=base64.b64decode(capture['normalized_base64'],validate=True)
    if load_annotation_snapshot(content,manifest=capture['snapshot']['manifest'])!=capture['snapshot']:
        raise ValueError('ANNOTATION_CAPTURE_SNAPSHOT_DRIFT')
    return capture
