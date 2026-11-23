"""Candidate prioritization over immutable, research-owned scientific evidence."""
import json
import math
import os
from pathlib import Path
import subprocess
import sys
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field

from .artifacts import verified_bytes
from .config import PROJECT
from .db import json_value, new_id, serializable
from .external_handoffs import Strict, assert_research, identity_blockers, registered_molecule
from ..scientific.affinity_outputs import ic50_like_nm
from ..scientific.contracts import digest

Stage = Literal['EARLY', 'EVIDENCE_INFORMED']
Objective = Literal['BALANCED_OPTIMIZATION', 'TARGET_EVIDENCE_PRIORITY',
                    'DEVELOPABILITY_OPPORTUNITY', 'CHEMICAL_DIVERSITY']


class SourceSelector(Strict):
    screening_artifact_id: UUID
    snapshot_id: str = Field(pattern=r'^[0-9a-f]{64}$')
    stage: Stage


class PreferenceAxis(Strict):
    lower: float = Field(allow_inf_nan=False)
    upper: float = Field(allow_inf_nan=False)
    weight: float = Field(ge=0, le=1, allow_inf_nan=False)


class Preference(Strict):
    axes: dict[str,PreferenceAxis] = Field(min_length=1,max_length=5)
    band_width: float = Field(gt=0, le=1, allow_inf_nan=False)


class RecommendationRequest(SourceSelector):
    objective: Objective
    k: int = Field(ge=0, le=100, strict=True)
    locked_ids: list[UUID] = Field(default_factory=list, max_length=100)
    weights: Preference | None = None
    perturbations: dict[str,float] | None = Field(default=None, max_length=5)


class SelectionRequest(SourceSelector):
    mode: Literal['MANUAL', 'RECOMMENDED', 'HYBRID']
    selected_ids: list[UUID] = Field(max_length=100)
    recommendation_id: UUID | None = None
    previous_decision_id: UUID | None = None
    reason: str | None = Field(default=None, max_length=1000)


def require(value, code, status=409):
    if not value:
        raise HTTPException(status, code)


def save_screening_receipt(conn, plan, result, selectors):
    """Preserve a completed formal assessment without writing into an old Run."""
    if not result.get('result_sha256'):
        return None
    require(result['result_sha256'] == digest({k: v for k, v in result.items() if k != 'result_sha256'}),
            'SCREENING_RESULT_HASH_DRIFT')
    value = {'schema': 'assign.screening_receipt.v1', 'plan_id': str(plan['id']),
             'plan_sha256': plan['plan_sha256'], 'selectors': selectors, 'result': result}
    sha = digest(value)
    params = (plan['research_id'], plan['id'], sha)
    conn.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', ('screening-receipt:' + sha,))
    row = conn.execute('SELECT id FROM candidate_screening_receipts WHERE research_id=%s AND plan_id=%s AND sha256=%s',
                       params).fetchone()
    if not row:
        row = conn.execute('INSERT INTO candidate_screening_receipts(id,research_id,plan_id,sha256,payload) '
                           'VALUES(%s,%s,%s,%s,%s) RETURNING id', (new_id(), *params, json_value(value))).fetchone()
    return str(row['id'])


def _sources(conn, research_id):
    return serializable(conn.execute("""
        SELECT a.id AS artifact_id,a.run_id,a.created_at,a.sha256,'REGISTERED_ARTIFACT' AS source_kind
        FROM artifacts a JOIN runs r ON r.id=a.run_id
        WHERE r.research_id=%s AND a.kind='FORMAL_SCREENING_RESULT'
        UNION ALL SELECT id,NULL,created_at,sha256,'REGISTERED_SCREENING_RECEIPT'
        FROM candidate_screening_receipts WHERE research_id=%s
        UNION ALL SELECT id,NULL,created_at,sha256,'PROSPECTIVE_SCREENING_RECEIPT'
        FROM candidate_prospective_screenings WHERE research_id=%s ORDER BY created_at DESC,artifact_id
    """, (research_id, research_id, research_id)).fetchall())


def _screening(conn, research_id, source):
    identifier = source['artifact_id']
    if source['source_kind'] == 'PROSPECTIVE_SCREENING_RECEIPT':
        from .prospective_screening import read_result
        return read_result(conn,research_id,identifier,source['sha256'])
    if source['source_kind'] == 'REGISTERED_SCREENING_RECEIPT':
        row = conn.execute('SELECT * FROM candidate_screening_receipts WHERE research_id=%s AND id=%s',
                           (research_id, identifier)).fetchone()
        require(row and digest(row['payload']) == source['sha256'], 'SCREENING_RECEIPT_HASH_DRIFT')
        report = row['payload']['result']
        plan = conn.execute('SELECT * FROM evaluation_plans WHERE id=%s AND research_id=%s',
                            (row['plan_id'], research_id)).fetchone()
        require(plan and plan['plan_sha256'] == row['payload']['plan_sha256'], 'SCREENING_PLAN_BINDING_DRIFT')
    else:
        row = conn.execute("SELECT a.* FROM artifacts a JOIN runs r ON r.id=a.run_id "
                           "WHERE a.id=%s AND r.research_id=%s AND a.kind='FORMAL_SCREENING_RESULT'",
                           (identifier, research_id)).fetchone()
        require(row and row['sha256'] == source['sha256'], 'SCREENING_ARTIFACT_BINDING_DRIFT')
        try:
            report = json.loads(verified_bytes(row))
        except (OSError, ValueError):
            raise HTTPException(409, 'SCREENING_ARTIFACT_INTEGRITY_FAILURE') from None
        require(report.get('run_id') == source['run_id'] and report.get('research_id') == str(research_id),
                'SCREENING_ARTIFACT_RUN_MISMATCH')
        # Source record ownership matters even when remote historical evidence was reused.
        plans = conn.execute("""SELECT * FROM evaluation_plans WHERE research_id=%s
            AND plan->'scientific_protocol'->>'plan_sha256'=%s ORDER BY id""",
            (research_id, report.get('plan_sha256'))).fetchall()
        require(plans, 'SCREENING_PLAN_NOT_REGISTERED_IN_RESEARCH')
        plan = plans[0]
    protocol = plan['plan']['scientific_protocol']
    require(plan['plan_sha256'] == digest(plan['plan'])
            and protocol['plan_sha256'] == digest({k: v for k, v in protocol.items() if k != 'plan_sha256'})
            and report.get('plan_sha256') == protocol['plan_sha256']
            and report.get('schema_version') == 'FormalScreeningResult-1.0'
            and report.get('candidate_count') == len(report['candidate_set']), 'SCREENING_PLAN_RESULT_BINDING_DRIFT')
    return report, protocol


def _metric(value, unit, scope, source, status='QUALIFIED'):
    return {'value': value, 'unit': unit, 'scope': scope, 'source': source, 'status': status}


def _scientific_metrics(candidate, dimension, report, protocol, artifact_id):
    scope = digest({key: protocol[key] for key in ('policy_sha256', 'construct', 'protocol_sha256', 'seeds')})
    props = dimension['rules'].get('admet_annotations') or {}
    descriptors = props.get('descriptors') or {}
    heavy = descriptors.get('HeavyAtomCount')
    warnings = []
    status = 'QUALIFIED'
    if type(heavy) is not int or heavy < 1:
        warnings.append('TRAINING_RANGE_HEAVY_ATOM_COUNT_UNAVAILABLE')
        status = 'MODEL_DOMAIN_UNVERIFIED'
    elif heavy > 56:
        warnings.append('ABOVE_REPORTED_TRAINING_MAX_56_HEAVY_ATOMS')
        status = 'OUTSIDE_REPORTED_MODEL_DOMAIN'
    metrics = {'predicted_median_nm': _metric(candidate['predicted_median_ic50_like_nm'], 'nM', scope, artifact_id, status)}
    # Always use the first frozen reference. Choosing a different best reference
    # for each parent would silently change the meaning of the contact axis.
    reference = protocol['references'][0]
    matched = [r for r in report['registered_comparisons'] if r.get('reference_id') == reference
               and r.get('subject', {}).get('molecule_id') == candidate['molecule_id']
               and r.get('formal_ranking_eligible') is True]
    if len(matched) == 1:
        comparison = matched[0]
        affinity, contacts = comparison['subject_affinity'], comparison['contacts']
        raw = affinity.get('raw_values', [])
        if affinity.get('seeds') == protocol['seeds'] and len(raw) == len(protocol['seeds']):
            values = [ic50_like_nm(v) for v in raw]
            metrics['seed_spread_nm'] = _metric(max(values) - min(values), 'nM', scope, artifact_id, status)
        contact_scope = digest({'scope': scope, 'reference': reference, 'coverage': contacts['common_coverage']})
        metrics['reference_jaccard'] = _metric(contacts['consensus_j_res'], 'fraction', contact_scope, artifact_id)
        anchors = contacts['seven_anchor_contacts']
        if anchors and all(a['common_coverage'] and type(a['subject']['consensus_2_of_3']) is bool for a in anchors):
            count = sum(a['subject']['consensus_2_of_3'] for a in anchors)
            metrics['anchor_coverage'] = _metric(count / len(anchors), 'fraction', contact_scope, artifact_id)
    return metrics, warnings, descriptors, props.get('invalid_admet_endpoints', [])


def _catalogs(conn, research_id):
    from .syncraft_batch import CATALOG_KIND, registered_catalog
    rows = conn.execute("""SELECT a.id FROM artifacts a JOIN runs r ON r.id=a.run_id
        WHERE r.research_id=%s AND a.kind=%s AND a.execution_id=r.execution_id ORDER BY a.id""",
        (research_id, CATALOG_KIND)).fetchall()
    by_parent = {}
    for item in rows:
        row, catalog = registered_catalog(conn, item['id'], research_id)
        binding, identity = catalog['source_binding'], catalog['parent']['identity']
        if not (catalog.get('source_binding_sha256') == digest(binding)
                and binding.get('parent_identity_hash') == identity.get('identity_hash')
                and binding.get('full_inchikey') == identity.get('full_inchikey') and binding.get('source_run_id')):
            continue
        parents = conn.execute("""SELECT m.id,m.source_record_id,m.identity FROM runs r JOIN molecules m ON m.batch_id=r.input_batch_id
            WHERE r.id=%s AND r.research_id=%s AND m.identity->>'full_inchikey'=%s
            AND m.identity->>'canonical_isomeric_smiles'=%s ORDER BY m.id""",
            (binding['source_run_id'], research_id, identity['full_inchikey'], identity['canonical_isomeric_smiles'])).fetchall()
        if len(parents) != 1:
            continue
        matched=parents[0]
        if binding.get('registry_identity_hash') is not None:
            if not (binding['registry_identity_hash']==matched['identity'].get('identity_hash')
                    and binding.get('parent_id')==str(matched['id'])
                    and binding.get('source_record_id')==str(matched['source_record_id'])
                    and binding.get('research_id')==str(research_id)):
                continue
        by_parent.setdefault(str(matched['id']), []).append((row, catalog))
    return by_parent


def _editor(conn, catalogs, row):
    editable, opportunities, refs = [], [], []
    preview = None
    for artifact, catalog in catalogs:
        binding = catalog['source_binding']
        if not (isinstance(binding.get('protected_maps'),list) and binding.get('regions')):
            continue
        entries = [e for e in catalog['entries'] if e.get('chemical_status') == 'QUALIFIED'
                   and e.get('novelty_status') == 'NOT_IN_BOUND_INDEX' and e.get('typed_operations') and e.get('edited_maps')
                   and e.get('validation', {}).get('status') == 'PASS'
                   and e['validation'].get('source_stereo_preservation', {}).get('status') == 'PASS'
                   and e['validation'].get('identity_roundtrip', {}).get('status') == 'PASS'
                   and e.get('source_binding_sha256') == catalog['source_binding_sha256']]
        if not entries:
            continue
        ref = str(artifact['id'])
        refs.append({'artifact_id': ref, 'sha256': artifact['sha256'], 'source_run_id': binding['source_run_id'],
                     'source_binding_sha256': catalog['source_binding_sha256'], 'mode': catalog['mode'],
                     'editable_maps': sorted({m for e in entries for m in e.get('edited_maps', [])})})
        editable.extend(e['catalog_entry_id'] for e in entries)
        for entry in entries:
            delta = entry.get('descriptors', {}).get('mw_reduction_da')
            if type(delta) in (float, int) and delta > 0:
                opportunities.append((delta, ref))
        svg_hash = catalog['parent'].get('artifacts', {}).get('svg_sha256')
        if svg_hash and not preview:
            image = conn.execute("""SELECT * FROM artifacts WHERE run_id=%s AND execution_id=%s
                AND kind='SYNCRAFT_CATALOG_SVG' AND sha256=%s ORDER BY id LIMIT 1""",
                (artifact['run_id'], artifact['execution_id'], svg_hash)).fetchone()
            if image:
                verified_bytes(image)
                preview = f"/api/v1/artifacts/{image['id']}/download"
    row.update(optimization_editable=row['screening_eligible'] and bool(editable), catalog_bindings=refs,
               editability_reasons=[] if editable else ['NO_BOUND_QUALIFIED_EDIT_STRATEGY'], structure_2d_url=preview)
    row['source_artifact_ids'].extend(r['artifact_id'] for r in refs)
    if opportunities:
        value, ref = max(opportunities)
        row['metrics']['editable_property_opportunity'] = _metric(
            value, 'Da', 'MAX_OBSERVED_QUALIFIED_CATALOG_MW_REDUCTION_V1', ref)


def _off_target(conn, research_id, row, protocol):
    # Use a registered, immutable objective assessment for this very parent and
    # panel. A Target Fishing hit, handoff or proposed panel alone is insufficient.
    assessments = conn.execute("""SELECT o.contract,o.contract_sha256,a.id,a.report,a.report_sha256,
        a.request,a.request_sha256 FROM optimization_objective_assessments a
        JOIN optimization_objectives o ON o.id=a.objective_id WHERE o.research_id=%s
        AND o.contract->>'parent_molecule_id'=%s AND a.report->>'formal_optimization_ready'='true'
        ORDER BY a.created_at DESC,a.id""", (research_id, row['molecule_id'])).fetchall()
    scopes = {}
    for assessment in assessments:
        report, contract, request = assessment['report'], assessment['contract'], assessment['request']
        require(digest(report) == assessment['report_sha256'] == request.get('evidence_assessment_sha256')
                and digest(request) == assessment['request_sha256']
                and digest(contract) == report.get('objective_sha256') == assessment['contract_sha256'],
                'OFFTARGET_ASSESSMENT_HASH_DRIFT')
        binding = contract['bindings']
        if (binding.get('parent_full_inchikey') != row['full_inchikey']
                or binding.get('scientific_target_policy_sha256') != protocol['policy_sha256']):
            continue
        evidence = report['evidence']['OFF_TARGET_THREE_SEEDS']
        if (report.get('status') != 'READY_FOR_FORMAL_OBJECTIVE_USE' or not report.get('off_target_selection')
                or evidence.get('status') != 'QUALIFIED_REGISTERED_PREDICTION'
                or sorted(s['seed'] for s in evidence['seeds']) != sorted(protocol['seeds'])):
            continue
        from .external_handoffs import current_query_proof, get_handoff
        selection = report['off_target_selection']
        handoff = get_handoff(conn, selection['handoff_id'])
        if (str(handoff['research_id']) != str(research_id) or str(handoff['molecule_id']) != row['molecule_id']
                or handoff['manifest'].get('contract_version') != '2.0'
                or (handoff.get('qualification') or {}).get('target_panel_id') != selection['target_panel_id']):
            continue
        result = conn.execute('SELECT * FROM external_handoff_results WHERE handoff_id=%s', (handoff['id'],)).fetchone()
        proof, reasons = current_query_proof(conn, handoff, result)
        if reasons or not proof:
            continue
        selected = report['off_target_selection']['selected']
        group = digest({'target': evidence['target_accession'], 'qualification': selected['qualification'],
                        'protocol': protocol['protocol_sha256'], 'seeds': sorted(protocol['seeds'])})
        scopes.setdefault(group, {'status': 'QUALIFIED', 'scope': group, 'source': assessment['report_sha256'],
                                  'assessment_id': str(assessment['id']), 'query_proof_sha256': digest(serializable(proof))})
    pairs=conn.execute("""SELECT id,payload,sha256 FROM candidate_target_pairs WHERE research_id=%s AND molecule_id=%s
        ORDER BY created_at,id""",(research_id,row['molecule_id'])).fetchall()
    for pair in pairs:
        value=pair['payload']
        require(digest(value)==pair['sha256'],'CANDIDATE_TARGET_PAIR_RECEIPT_DRIFT')
        primary=value['on_target']
        median_nm=row['metrics'].get('predicted_median_nm',{}).get('value')
        if (value['identity_hash']!=row['identity_hash'] or value['full_inchikey']!=row['full_inchikey']
                or primary['physical_policy_sha256']!=protocol['policy_sha256'] or primary['protocol_sha256']!=protocol['protocol_sha256']
                or primary['construct_segments']!=protocol['construct'].get('segments')
                or primary['construct_sequence_sha256']!=protocol['construct'].get('sequence_sha256')
                or type(median_nm) not in (int,float) or not math.isclose(median_nm,primary['predicted_median_nm'],rel_tol=1e-8)):
            continue
        from .external_handoffs import current_query_proof,get_handoff
        handoff=get_handoff(conn,value['handoff_id'])
        original=conn.execute('SELECT * FROM external_handoff_results WHERE handoff_id=%s',(handoff['id'],)).fetchone()
        proof,errors=current_query_proof(conn,handoff,original)
        if errors or not proof or digest(serializable(proof))!=value['query_proof_sha256']:
            continue
        from .comparison_registry import artifact_store
        store=artifact_store(conn,research_id)
        try:
            for side in ('on_target','off_target'):
                for seed in value[side]['seeds']:
                    for pin in seed['artifacts'].values():
                        registered,_=store.read(pin['id'],kind=pin['kind'])
                        require(registered['sha256']==pin['sha256'],'PAIR_ARTIFACT_DRIFT')
        except (ValueError,OSError,HTTPException):
            row['scientific_limits'].append('PAIR_ARTIFACT_REVALIDATION_REQUIRED')
            continue
        oid=value['selection_scope_sha256']
        # Conflicting independently registered values in one comparison scope require review.
        pair_view={'status':'QUALIFIED','scope':oid,'source':pair['sha256'],'assessment_id':str(pair['id']),
                   'target_accession':value['off_target']['target_accession'],'predicted_median_nm':value['off_target']['predicted_median_nm'],
                   'query_proof_sha256':value['query_proof_sha256']}
        if oid in scopes and scopes[oid].get('predicted_median_nm')!=pair_view['predicted_median_nm']:
            scopes['CONFLICT:'+pair['sha256']]=pair_view
        else:
            scopes[oid]=pair_view
    if len(scopes) == 1:
        row['off_target_evidence'] = next(iter(scopes.values()))


def _candidate_rows(conn, research_id, source, report, protocol, stage):
    candidates = {r['source_id']: r for r in report['candidate_set']}
    dimensions = {r['molecule_id']: r for r in report['qualification_dimensions']}
    require(len(candidates) == len(report['candidate_set'])
            and len(dimensions) == len(report['qualification_dimensions']), 'AMBIGUOUS_SCREENING_RESULT')
    catalogs = _catalogs(conn, research_id)
    result = []
    for subject in protocol['sources']:
        found = conn.execute("""SELECT m.id FROM molecules m JOIN input_batches b ON b.id=m.batch_id
            WHERE m.source_record_id=%s AND b.research_id=%s""", (subject['source_id'], research_id)).fetchall()
        require(len(found) == 1, 'SCREENING_REGISTERED_PARENT_BINDING_REQUIRED')
        mol = registered_molecule(conn, research_id, found[0]['id'])
        ident = mol['identity'] or {}
        blockers = identity_blockers(conn, mol)
        matches = all(ident.get(k) == subject.get(k) for k in
                      ('identity_hash', 'full_inchikey', 'canonical_isomeric_smiles'))
        require(matches and mol['external_id'] == subject.get('source_external_id', subject['molecule_id'])
                and str(mol['id']) == subject.get('registry_molecule_id', str(mol['id']))
                and mol['input_sha256'] == subject.get('source_input_batch_sha256', mol['input_sha256']),
                'SCREENING_PARENT_IDENTITY_DRIFT')
        dimension = dimensions.get(subject['molecule_id'], {})
        candidate = candidates.get(subject['source_id'])
        if candidate:
            require(candidate['identity_hash'] == ident['identity_hash'] and candidate['molecule_id'] == subject['molecule_id']
                    and dimension.get('decision') == 'MEETS_EXISTING_RULES'
                    and dimension.get('formal_ranking_eligible') is True, 'SCREENING_CANDIDATE_DECISION_DRIFT')
        reasons = blockers + list(dimension.get('missing_reasons', [])) + list(dimension.get('rules', {}).get('threshold_failures', []))
        if not candidate and not reasons:
            reasons.append('SCREENING_RULES_NOT_MET')
        row = {'molecule_id': str(mol['id']), 'display_name': subject['molecule_id'], 'source_record_id': subject['source_id'],
               **{k: ident[k] for k in ('identity_hash', 'full_inchikey', 'canonical_isomeric_smiles')},
               'screening_eligible': bool(candidate) and not reasons, 'eligibility_reasons': sorted(set(reasons)),
               'metrics': {}, 'scientific_limits': [], 'source_artifact_ids': [],
               'source_run_id': source['run_id'], 'input_sha256': subject.get('input_sha256')}
        if candidate:
            metrics, limits, descriptors, invalid = _scientific_metrics(candidate, dimension, report, protocol, source['artifact_id'])
            row.update(metrics=metrics, scientific_limits=limits, descriptors=descriptors, invalid_admet_endpoints=invalid)
            if candidate.get('gate0') == 'EXPLICIT_CONDITIONAL':
                row['scientific_limits'].append('SOURCE_GATE0_EXPLICIT_CONDITIONAL')
        if source['source_kind'] == 'REGISTERED_ARTIFACT':
            row['source_artifact_ids'].append(source['artifact_id'])
        _editor(conn, catalogs.get(row['molecule_id'], []), row)
        if stage == 'EVIDENCE_INFORMED':
            _off_target(conn, research_id, row, protocol)
            if not row.get('off_target_evidence'):
                row['scientific_limits'].append('QUALIFIED_OFFTARGET_PANEL_EVIDENCE_MISSING')
        result.append(row)
    return sorted(result, key=lambda r: r['molecule_id'])


def _receipt(row):
    if row is None:
        return None
    require(row['sha256'] == digest(row['payload']), 'SELECTION_RECORD_HASH_DRIFT')
    return serializable({k: row[k] for k in ('id', 'created_at', 'payload', 'sha256')})


def _latest(conn, research_id, source_id, stage):
    return _receipt(conn.execute("""SELECT d.* FROM candidate_selection_decisions d
        WHERE d.research_id=%s AND d.source_id=%s AND d.stage=%s AND NOT EXISTS
            (SELECT 1 FROM candidate_selection_decisions child WHERE child.previous_decision_id=d.id)""",
        (research_id, source_id, stage)).fetchone())


def collection(conn, research_id, identifier, stage):
    assert_research(conn, research_id)
    choices = _sources(conn, research_id)
    source = None
    if identifier:
        matches = [s for s in choices if s['artifact_id'] == str(identifier)]
        require(len(matches) == 1, 'SCREENING_SOURCE_NOT_IN_RESEARCH', 404)
        source = dict(matches[0])
    elif len(choices) == 1:
        source = dict(choices[0])
    if source is None:
        return {'collections': choices, 'source': None, 'candidates': [], 'latest_decision': None}
    report, protocol = _screening(conn, research_id, source)
    rows = _candidate_rows(conn, research_id, source, report, protocol, stage)
    source.update(target_policy_id=protocol['policy_id'], target_policy_sha256=protocol['policy_sha256'],
                  protocol_sha256=protocol['protocol_sha256'], scientific_plan_sha256=protocol['plan_sha256'])
    source['snapshot_id'] = digest({'research_id': str(research_id),
        'source': {k: v for k, v in source.items() if k != 'created_at'}, 'stage': stage, 'candidates': rows})
    return {'collections': choices, 'source': source, 'candidates': rows,
            'latest_decision': _latest(conn, research_id, source['artifact_id'], stage)}


def _bound_collection(conn, research_id, body):
    view = collection(conn, research_id, body.screening_artifact_id, body.stage)
    require(view['source']['snapshot_id'] == body.snapshot_id, 'CANDIDATE_SNAPSHOT_CHANGED')
    return view


def _recommend(args):
    # Only the trusted operator selects the interpreter. Scientific rows travel
    # on stdin. This operation is local CPU geometry and creates no Worker task.
    executable = os.environ.get('ASSIGN_RDKIT_PYTHON')
    if not executable:
        from importlib.util import find_spec
        executable = sys.executable if find_spec('rdkit') else os.environ.get('ASSIGN_RDKIT_PYTHON', '')
    executable = Path(executable)
    require(executable.is_absolute() and executable.is_file(), 'LOCAL_RDKIT_ENVIRONMENT_REQUIRED')
    try:
        proc = subprocess.run([str(executable), '-B', '-m', 'skill_agent_phase1_2.scientific.candidate_prioritization'],
                              cwd=PROJECT, input=json.dumps(args, allow_nan=False).encode('utf8'),
                              capture_output=True, timeout=90, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        result = json.loads(proc.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        raise HTTPException(409, 'LOCAL_RECOMMENDATION_UNAVAILABLE') from None
    if proc.returncode or result.get('error'):
        raise HTTPException(422, str(result.get('error') or 'RECOMMENDATION_INPUT_NOT_QUALIFIED')[:160])
    return result


def _insert(conn, table, research_id, body, payload):
    # Unique content plus a short per-content transaction lock protects concurrent
    # requests with different HTTP idempotency keys.
    sha = digest(payload)
    conn.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', ('candidate-receipt:' + sha,))
    params = (research_id, body.screening_artifact_id, body.snapshot_id, body.stage, json_value(payload), sha)
    if table == 'recommendation':
        sql = """INSERT INTO candidate_recommendations(id,research_id,source_id,snapshot_id,stage,payload,sha256)
            VALUES(%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(research_id,sha256) DO NOTHING RETURNING *"""
        lookup = 'SELECT * FROM candidate_recommendations WHERE research_id=%s AND sha256=%s'
    else:
        sql = """INSERT INTO candidate_selection_decisions(id,research_id,source_id,snapshot_id,stage,payload,sha256,
            previous_decision_id,recommendation_id) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT(research_id,sha256) DO NOTHING RETURNING *"""
        lookup = 'SELECT * FROM candidate_selection_decisions WHERE research_id=%s AND sha256=%s'
        params += (body.previous_decision_id, body.recommendation_id)
    row = conn.execute(sql, (new_id(), *params)).fetchone()
    return _receipt(row or conn.execute(lookup, (research_id, sha)).fetchone())


def recommendation(conn, research_id, body):
    view = _bound_collection(conn, research_id, body)
    replay_input = {'candidates': view['candidates'], 'stage': body.stage, 'objective': body.objective,
                    'k': body.k, 'locked_ids': list(map(str, body.locked_ids))}
    if body.weights is not None:
        replay_input['weights']=body.weights.model_dump(mode='json')
    if body.perturbations is not None:
        require(all(math.isfinite(v) and v>0 for v in body.perturbations.values()),'INVALID_SENSITIVITY_POLICY',422)
        replay_input['perturbations']=body.perturbations
    result = _recommend(replay_input)
    return _insert(conn, 'recommendation', research_id, body, {**result, 'source': view['source'],
                   'research_id': str(research_id), 'replay_input': replay_input, 'approval_granted': False})


def decision(conn, research_id, body):
    conn.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',
                 (f'candidate-decision:{research_id}:{body.screening_artifact_id}:{body.stage}',))
    view = _bound_collection(conn, research_id, body)
    selected = sorted(str(i) for i in body.selected_ids)
    parents = {r['molecule_id']: r for r in view['candidates']}
    require(len(selected) == len(set(selected)) and set(selected) <= set(parents), 'DUPLICATE_OR_UNKNOWN_PARENT', 422)
    chosen = [parents[i] for i in selected]
    require(len({r['full_inchikey'] for r in chosen}) == len(chosen), 'DUPLICATE_CHEMICAL_IDENTITY', 422)
    require(all(r['screening_eligible'] and r['optimization_editable'] for r in chosen), 'PARENT_NOT_QUALIFIED_FOR_EDITING')
    require(body.stage != 'EVIDENCE_INFORMED' or all(r.get('off_target_evidence') for r in chosen),
            'QUALIFIED_OFFTARGET_PANEL_EVIDENCE_MISSING')
    recommended, locked = [], []
    if body.mode == 'MANUAL':
        require(body.recommendation_id is None, 'MANUAL_SELECTION_HAS_NO_RECOMMENDATION', 422)
    else:
        require(body.recommendation_id is not None, 'RECOMMENDATION_REQUIRED', 422)
        rec = _receipt(conn.execute('SELECT * FROM candidate_recommendations WHERE id=%s AND research_id=%s '
                                    'AND source_id=%s AND snapshot_id=%s AND stage=%s',
                                    (body.recommendation_id, research_id, body.screening_artifact_id,
                                     body.snapshot_id, body.stage)).fetchone())
        require(rec is not None, 'RECOMMENDATION_SOURCE_MISMATCH')
        require(rec['payload']['status'] == 'READY', 'RECOMMENDATION_REQUIRES_REVISED_REQUEST')
        recommended, locked = rec['payload']['recommended_ids'], rec['payload']['locked_ids']
        require(set(locked) <= set(selected), 'LOCKED_PARENT_REMOVAL_REJECTED')
        require(len(selected) <= rec['payload']['k'], 'SELECTION_ABOVE_REQUESTED_COUNT')
        if body.mode == 'RECOMMENDED':
            require(not locked and set(selected) == set(recommended), 'RECOMMENDED_SELECTION_MUST_MATCH')
        if set(selected) != set(recommended):
            require(body.reason and body.reason.strip(), 'MANUAL_OVERRIDE_REASON_REQUIRED', 422)
    payload = {'schema': 'assign.selection_decision.v1', 'research_id': str(research_id), 'source': view['source'],
               **body.model_dump(mode='json', exclude={'screening_artifact_id', 'snapshot_id', 'selected_ids'}),
               'selected_ids': selected, 'selected_parents': chosen, 'recommended_ids': recommended, 'locked_ids': locked,
               'approval_granted': False}
    old = conn.execute('SELECT * FROM candidate_selection_decisions WHERE research_id=%s AND sha256=%s',
                       (research_id, digest(payload))).fetchone()
    if old:
        return _receipt(old)
    latest = view['latest_decision']
    expected = str(body.previous_decision_id) if body.previous_decision_id else None
    require((latest['id'] if latest else None) == expected, 'SELECTION_REVISION_CHANGED')
    return _insert(conn, 'decision', research_id, body, payload)


def create_selection_router(db, mutate):
    router = APIRouter(prefix='/api/v1/researches/{research_id}')

    @router.get('/eligible-parents')
    def eligible(research_id: UUID, screening_artifact_id: UUID | None = None, stage: Stage = 'EARLY'):
        with db.transaction() as conn:
            return collection(conn, research_id, screening_artifact_id, stage)

    @router.post('/candidate-recommendations')
    async def recommend_parents(research_id: UUID, body: RecommendationRequest, request: Request):
        return await mutate(request, lambda c: recommendation(c, research_id, body), offload=True)

    @router.post('/selection-decisions')
    async def select(research_id: UUID, body: SelectionRequest, request: Request):
        return await mutate(request, lambda c: decision(c, research_id, body), offload=True)

    @router.get('/candidate-recommendations/{identifier}')
    def read_rec(research_id: UUID, identifier: UUID):
        with db.transaction() as conn:
            row = conn.execute('SELECT * FROM candidate_recommendations WHERE id=%s AND research_id=%s',
                               (identifier, research_id)).fetchone()
            require(row, 'RECOMMENDATION_NOT_FOUND', 404)
            return _receipt(row)

    @router.get('/selection-decisions/{identifier}')
    def read_decision(research_id: UUID, identifier: UUID):
        with db.transaction() as conn:
            row = conn.execute('SELECT * FROM candidate_selection_decisions WHERE id=%s AND research_id=%s',
                               (identifier, research_id)).fetchone()
            require(row, 'SELECTION_DECISION_NOT_FOUND', 404)
            return _receipt(row)

    return router
