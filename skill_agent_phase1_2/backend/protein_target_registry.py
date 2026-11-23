"""Registered DrugCLIP return -> local source-qualified target panel.

HTTP accepts references only. Source capture/raw artifacts are admissible only
through an exact approved source-review proof; neither a caller's JSON nor an
HTTP 200 claim can create that proof. No fetch, worker, cloud or GPU operation.
"""
from datetime import datetime, timezone
import json
import re
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import external_handoffs as handoffs
from .db import json_value, serializable
from ..scientific.contracts import digest
from ..scientific.fishing_importer import parse_discovery_csv
from ..scientific.target_panel import qualify_discovery_panel, select_first_off_target

VERSION = 'ProteinTargetResolutionPanel-1.0'
PROOF_KIND = 'PROTEIN_TARGET_SOURCE_PROOF'
RAW_KIND = 'PROTEIN_TARGET_SOURCE_RAW_RESPONSE'
CAPTURE_KIND = 'PROTEIN_TARGET_SOURCE_CAPTURE'
ROLE_SOURCES = {'UNIPROT': 'UniProt', 'PDB_ENTITY': 'RCSB_PDB', 'PDB_CHAIN': 'RCSB_PDB',
                'SIFTS': 'PDBe_SIFTS', 'AF_METADATA': 'AlphaFold_DB', 'POCKET': 'TARGET_POCKET_DATASET'}
Role = Literal['UNIPROT', 'PDB_ENTITY', 'PDB_CHAIN', 'SIFTS', 'AF_METADATA', 'STRUCTURE', 'POCKET']


class RecordReferences(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)
    discovery_record_id: Annotated[str, Field(pattern=r'^[a-f0-9]{64}$')]
    evidence_artifact_ids: dict[Role, UUID] = Field(default_factory=dict, max_length=7)
    target_policy_id: Annotated[str, Field(min_length=1, max_length=160, pattern=r'^[A-Za-z0-9_.:-]+$')] | None = None


class ResolveTargets(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)
    records: list[RecordReferences] = Field(default_factory=list, max_length=200)

    @model_validator(mode='after')
    def unique_records(self):
        if len({r.discovery_record_id for r in self.records}) != len(self.records):
            raise ValueError('DUPLICATE_DISCOVERY_RECORD_REFERENCE')
        return self


def _reason(error):
    message = str(error.detail) if isinstance(error, HTTPException) else str(error)
    return message if re.fullmatch(r'[A-Z][A-Z0-9_]{0,159}', message) else 'PROTEIN_SOURCE_REVIEW_OR_REGISTRY_INVALID'


def _references(body):
    result = {}
    for record in body.records:
        if record.discovery_record_id in result:
            raise ValueError('DUPLICATE_DISCOVERY_RECORD_REFERENCE')
        result[record.discovery_record_id] = {
            'evidence_artifact_ids': {k: str(v) for k, v in record.evidence_artifact_ids.items()},
            'target_policy_id': record.target_policy_id}
    return result


def _registered_policy(conn, research_id, identifier, expected_hash):
    row = conn.execute('SELECT * FROM target_policies WHERE id=%s', (identifier,)).fetchone()
    if (not row or row['status'] != 'APPROVED' or not row['version']
            or row['policy'].get('research_id') != str(research_id)
            or row['policy'].get('accession') != row['target_accession']):
        raise ValueError('APPROVED_TARGET_POLICY_IN_RESEARCH_REQUIRED')
    binding = {k: row[k] for k in ('id', 'version', 'target_accession', 'status', 'policy')}
    if digest(binding) != expected_hash:
        raise ValueError('REVIEWED_TARGET_POLICY_HASH_MISMATCH')
    return row['policy'], {'id': row['id'], 'sha256': digest(binding), 'target_accession': row['target_accession']}


def reviewed_source_registry(conn, handoff, result, requested):
    """Build a loader exclusively from reviewed proof -> capture -> raw bytes.

    Reviews have no public authoring route. They bind this request/result and
    the complete role set and policy for each discovery row before resolution.
    """
    matches = handoffs._reviewed_proofs(conn, handoff, PROOF_KIND)
    if not matches:
        raise ValueError('APPROVED_PROTEIN_SOURCE_REVIEW_REQUIRED')
    discovery_ids = {r['discovery_record_id'] for r in result['payload']['discovery']['records']}
    registered, expected, policies, policy_bindings, proofs = {}, {}, {}, {}, []
    for approval, proof_artifact, proof in matches:
        if (proof.get('schema_version') != 'ProteinTargetSourceProof-1.0'
                or proof.get('result_binding_sha256') != result['binding_sha256']
                or not isinstance(proof.get('records'), list) or not proof['records']
                or len(proof['records']) > 200):
            raise ValueError('PROTEIN_SOURCE_REVIEW_RESULT_BINDING_REQUIRED')
        proofs.append({'approval_id': str(approval['id']), 'proof_artifact_id': str(proof_artifact['id']),
                       'proof_sha256': proof_artifact['sha256']})
        for record in proof['records']:
            row_id = record.get('discovery_record_id')
            if row_id not in discovery_ids or row_id in expected:
                raise ValueError('AMBIGUOUS_OR_UNRETURNED_SOURCE_REVIEW_ROW')
            evidence = record.get('evidence')
            if (not isinstance(evidence, dict) or not evidence or len(evidence) > 7
                    or any(role not in {*ROLE_SOURCES, 'STRUCTURE'} for role in evidence)):
                raise ValueError('REVIEWED_PROTEIN_SOURCE_ROLES_REQUIRED')
            expected[row_id] = {'evidence_artifact_ids': {}, 'target_policy_id': record.get('target_policy_id')}
            for role, binding in evidence.items():
                capture_artifact, capture_bytes = handoffs._bound_artifact(conn, handoff['research_id'],
                    binding.get('capture_artifact_id'), binding.get('capture_sha256'), CAPTURE_KIND)
                capture = json.loads(capture_bytes)
                raw_artifact, raw = handoffs._bound_artifact(conn, handoff['research_id'],
                    binding.get('artifact_id'), binding.get('sha256'), RAW_KIND)
                raw_id = str(raw_artifact['id'])
                if (capture.get('schema_version') != 'ProteinSourceCapture-1.0'
                        or capture.get('raw_artifact_id') != raw_id or capture.get('raw_sha256') != raw_artifact['sha256']
                        or capture.get('acquisition_status') != 'PUBLIC_SOURCE_RESPONSE_CAPTURED'
                        or capture.get('observation_method') not in {'CONTROLLED_PUBLIC_SOURCE_CAPTURE', 'REVIEWED_SOURCE_DATASET_EXPORT'}
                        or capture.get('source') not in {'UniProt', 'RCSB_PDB', 'PDBe_SIFTS', 'AlphaFold_DB', 'TARGET_POCKET_DATASET'}
                        or not capture.get('source_url') or not capture.get('source_version')):
                    raise ValueError('REVIEWED_RAW_SOURCE_CAPTURE_CHAIN_REQUIRED')
                if role == 'STRUCTURE':
                    if capture['source'] not in {'RCSB_PDB', 'AlphaFold_DB'}:
                        raise ValueError('SOURCE_CAPTURE_ROLE_MISMATCH')
                elif capture['source'] != ROLE_SOURCES[role]:
                    raise ValueError('SOURCE_CAPTURE_ROLE_MISMATCH')
                retrieved = datetime.fromisoformat(capture['retrieved_utc'].replace('Z', '+00:00'))
                if retrieved.tzinfo is None or retrieved > datetime.now(timezone.utc):
                    raise ValueError('SOURCE_CAPTURE_RETRIEVAL_TIME_INVALID')
                item = {'artifact_id': raw_id, 'content': raw, 'sha256': raw_artifact['sha256'],
                        'source': capture['source'], 'source_url': capture['source_url'],
                        'source_version': capture['source_version'], 'evidence_class': 'PUBLIC_SOURCE_RESPONSE_CAPTURED'}
                if raw_id in registered and registered[raw_id] != item:
                    raise ValueError('AMBIGUOUS_REGISTERED_SOURCE_PROVENANCE')
                registered[raw_id] = item
                expected[row_id]['evidence_artifact_ids'][role] = raw_id
            policy_id = record.get('target_policy_id')
            if policy_id:
                policy, policy_binding = _registered_policy(conn, handoff['research_id'], policy_id, record.get('target_policy_sha256'))
                accession = policy['accession']
                if accession in policies and policies[accession] != policy:
                    raise ValueError('AMBIGUOUS_REVIEWED_TARGET_POLICIES')
                policies[accession] = policy
                policy_bindings[row_id] = policy_binding
    # A caller cannot omit an already reviewed earlier row or swap policy IDs
    # in order to select a later target after observing prediction outcomes.
    if requested != expected:
        raise ValueError('EXACT_COMPLETE_REVIEWED_SOURCE_REFERENCES_REQUIRED')
    return registered.__getitem__, policies, policy_bindings, sorted(proofs, key=lambda p: p['proof_artifact_id'])


def _derive(conn, handoff, body):
    result = conn.execute('SELECT * FROM external_handoff_results WHERE handoff_id=%s', (handoff['id'],)).fetchone()
    requested = _references(body)
    report = {'schema_version': VERSION, 'research_id': str(handoff['research_id']), 'handoff_id': str(handoff['id']),
        'request_manifest_sha256': handoff['manifest_sha256'], 'result_binding_sha256': result['binding_sha256'] if result else None,
        'requested_references': requested, 'status': 'HOLD', 'hold_reasons': [], 'targets': [],
        'qualification': {'status': 'HOLD'}, 'query_proof': None, 'source_reviews': [], 'policy_bindings': {},
        'resolution_panel': None, 'selection': None, 'source_manifest': None,
        'network_request_performed': False, 'new_prediction_performed': False, 'submit_allowed': False,
        'external_budget': 0, 'mode': 'REGISTERED_DISCOVERY_RESULT'}
    if not result:
        report['hold_reasons'] = ['REGISTERED_DRUGCLIP_RESULT_REQUIRED']
        return report
    try:
        proof, errors = handoffs.current_query_proof(conn, handoff, result)
    except (HTTPException, ValueError, KeyError, TypeError, AttributeError, OSError) as error:
        proof, errors = None, [_reason(error)]
    report['query_proof'] = proof
    if errors:
        report['hold_reasons'] = sorted(set(errors))
        return report
    try:
        source, raw = handoffs.uploaded_bytes(conn, handoff['research_id'], result['source_input_id'])
        discovered = parse_discovery_csv(raw)
        if discovered != result['payload'].get('discovery'):
            raise ValueError('REGISTERED_DISCOVERY_PARSE_DRIFT')
        loader, policies, policy_bindings, reviews = reviewed_source_registry(conn, handoff, result, requested)
        source_manifest = {'source_id': str(result['id']), 'version': discovered['schema_version'],
            'sha256': source['content_sha256'], 'verified_discovery_receipt_id': proof['proof_artifact_id']}
        panel = qualify_discovery_panel(discovered['records'], source_manifest=source_manifest,
            evidence_by_record={key: row['evidence_artifact_ids'] for key, row in requested.items()},
            evidence_loader=loader, policies=policies, approved=True,
            discovery_receipt_verifier=lambda candidate: candidate == source_manifest,
            study_accession=handoff['manifest'].get('excluded_primary_accession'))
        selection = select_first_off_target(panel)
        report.update(source_reviews=reviews, policy_bindings=policy_bindings, resolution_panel=panel,
                      selection=selection, source_manifest=source_manifest)
        if selection['status'] == 'SELECTED_FOR_PREDICTION':
            selected = selection['selected']
            # A record may use only its own reviewed policy, even if another
            # source row happens to resolve to the same accession.
            binding = policy_bindings.get(selected['source_record_id'])
            if not binding or binding['target_accession'] != selected['target']['accession']:
                raise ValueError('SELECTED_ROW_REVIEWED_POLICY_REQUIRED')
            report.update(status='SOURCE_TARGET_SELECTED', targets=[selected['target']],
                          qualification=selected['qualification'])
        else:
            report['hold_reasons'] = [selection['reason']]
    except (HTTPException, ValueError, KeyError, TypeError, AttributeError, OSError, UnicodeError) as error:
        report['hold_reasons'] = [_reason(error)]
    return report


def _panel_id(research_id, payload):
    return str(research_id) + ':protein-resolution-' + digest(payload)


def load_resolution_panel(conn, handoff_id, panel_id):
    """Live registry revalidation for downstream assessors; never trusts PASS."""
    handoff = handoffs.get_handoff(conn, handoff_id)
    panel = conn.execute('SELECT * FROM target_panels WHERE id=%s AND research_id=%s',
                         (panel_id, handoff['research_id'])).fetchone()
    if not panel or panel['payload'].get('schema_version') != VERSION or panel['payload'].get('handoff_id') != str(handoff_id):
        raise ValueError('REGISTERED_PROTEIN_PANEL_IN_HANDOFF_REQUIRED')
    payload = panel['payload']
    if panel['id'] != _panel_id(handoff['research_id'], payload):
        raise ValueError('REGISTERED_PROTEIN_PANEL_HASH_DRIFT')
    records = [{'discovery_record_id': key, **value} for key, value in payload['requested_references'].items()]
    current = _derive(conn, handoff, ResolveTargets(records=records))
    if current != payload:
        raise ValueError('PROTEIN_PANEL_SOURCE_OR_REVIEW_DRIFT')
    return panel


def _public(conn, handoff, panel):
    gate = {'status': 'HOLD', 'hold_reasons': list(panel['payload']['hold_reasons']), 'existing_qualification_applied': False}
    try:
        load_resolution_panel(conn, handoff['id'], panel['id'])
        if panel['payload']['status'] == 'SOURCE_TARGET_SELECTED':
            result = conn.execute('SELECT * FROM external_handoff_results WHERE handoff_id=%s', (handoff['id'],)).fetchone()
            _, errors = handoffs.trusted_target_proof(conn, handoff, result, panel)
            gate.update(status='READY_FOR_EXISTING_QUALIFICATION' if not errors else 'AWAITING_FULL_TARGET_REVIEW',
                        hold_reasons=errors)
            applied = handoff['qualification'] or {}
            if (not errors and applied.get('status') == 'QUALIFIED'
                    and applied.get('target_panel_id') == panel['id']
                    and applied.get('panel_sha256') == digest(panel['payload'])
                    and applied.get('result_binding_sha256') == result['binding_sha256']):
                gate.update(status='QUALIFIED', existing_qualification_applied=True)
    except (ValueError, KeyError, TypeError, AttributeError, OSError) as error:
        gate['hold_reasons'] = [_reason(error)]
    return serializable({'panel': panel, 'current_status': gate['status'], 'qualification_gate': gate,
                         'network_request_performed': False, 'new_prediction_performed': False, 'submit_allowed': False})


def resolve_targets(conn, handoff_id, body):
    from .handoff_continuation import lock_research_roots_for_handoff
    lock_research_roots_for_handoff(conn, handoff_id)
    handoff = handoffs.get_handoff(conn, handoff_id, lock=True)
    payload = _derive(conn, handoff, body)
    identifier = _panel_id(handoff['research_id'], payload)
    existing = conn.execute('SELECT * FROM target_panels WHERE id=%s', (identifier,)).fetchone()
    if existing:
        if existing['research_id'] != handoff['research_id'] or existing['payload'] != payload:
            raise HTTPException(409, 'IMMUTABLE_PROTEIN_PANEL_CONFLICT')
        panel = existing
    else:
        panel = conn.execute('INSERT INTO target_panels(id,research_id,payload) VALUES(%s,%s,%s) RETURNING *',
                             (identifier, handoff['research_id'], json_value(payload))).fetchone()
    response = _public(conn, handoff, panel)
    if response['qualification_gate']['status'] == 'READY_FOR_EXISTING_QUALIFICATION':
        if handoff['qualification'] and handoff['qualification'].get('target_panel_id') != identifier:
            response['qualification_gate'].update(status='HOLD', hold_reasons=['EXISTING_HANDOFF_QUALIFICATION_DIFFERENT_PANEL'])
        else:
            applied = handoffs.qualify_result(conn, handoff_id, handoffs.Qualify(target_panel_id=identifier))
            response['qualification_gate'].update(existing_qualification_applied=True,
                status=applied['qualification']['status'], hold_reasons=applied['qualification']['hold_reasons'])
        response['current_status'] = response['qualification_gate']['status']
    return response


def create_protein_target_registry_router(db, mutate):
    router = APIRouter(prefix='/api/v1')

    @router.post('/drugclip-handoffs/{handoff_id}/resolve-targets')
    async def resolve(handoff_id: UUID, body: ResolveTargets, request: Request):
        return await mutate(request, lambda conn: resolve_targets(conn, handoff_id, body), offload=True)

    @router.post('/drugclip-handoffs/{handoff_id}/resolve-reviewed-targets')
    async def resolve_reviewed(handoff_id:UUID, body:handoffs.Strict, request:Request):
        def operation(conn):
            handoff = handoffs.get_handoff(conn,handoff_id)
            refs = []
            for _,_,proof in handoffs._reviewed_proofs(conn,handoff,PROOF_KIND):
                for record in proof.get('records',[]):
                    try:
                        refs.append(RecordReferences(discovery_record_id=record['discovery_record_id'],
                            evidence_artifact_ids={role:binding['artifact_id'] for role,binding in record['evidence'].items()},
                            target_policy_id=record.get('target_policy_id')))
                    except (KeyError,TypeError,ValueError):
                        raise HTTPException(409,'REVIEWED_SOURCE_REFERENCES_INVALID') from None
            if not refs:
                raise HTTPException(409,'APPROVED_PROTEIN_SOURCE_REVIEW_REQUIRED')
            try:
                complete = ResolveTargets(records=refs)
            except ValueError:
                raise HTTPException(409,'AMBIGUOUS_REVIEWED_TARGET_REFERENCES') from None
            return resolve_targets(conn,handoff_id,complete)
        return await mutate(request,operation,offload=True)

    @router.get('/drugclip-handoffs/{handoff_id}/resolve-targets')
    def listing(handoff_id: UUID):
        with db.transaction() as conn:
            conn.execute('SET TRANSACTION READ ONLY')
            handoff = handoffs.get_handoff(conn, handoff_id)
            panels = conn.execute("SELECT * FROM target_panels WHERE research_id=%s AND payload->>'handoff_id'=%s "
                "AND payload->>'schema_version'=%s ORDER BY created_at,id", (handoff['research_id'], str(handoff_id), VERSION)).fetchall()
            return {'items': [_public(conn, handoff, panel) for panel in panels], 'network_request_performed': False}

    return router
