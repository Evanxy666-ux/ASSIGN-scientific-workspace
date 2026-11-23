"""New-run qualification only. Historical Current4 and nominations are immutable."""
from collections import defaultdict


def _reuse_node(node):
    p=node.get('parameters',{});r=node.get('result') or {};pin=p.get('reuse_reference') or {}
    return (node.get('kind')=='reused_seed_gate' and node.get('status')=='COMPLETED'
        and type(p.get('seed')) is int and p['seed']==17
        and r.get('scientific_status')=='ORIGINAL_REGISTERED_EVIDENCE_VERIFIED'
        and r.get('source_class')=='REUSED_REGISTERED_PRODUCTION_EVIDENCE'
        and r.get('new_prediction_claim') is False and r.get('new_prediction_performed') is False
        and r.get('original_artifacts')==pin.get('artifacts') and bool(r.get('original_artifacts'))
        and r.get('original_binding')==pin.get('original_binding') and bool(r.get('original_binding'))
        and r.get('scientific_contract_sha256')==pin.get('scientific_contract_sha256'))


def _comparison_node_molecule(comparison,nodes):
    subject = comparison.get('subject', {})
    # The registered input label and the frozen scientific candidate label can
    # differ. Only a verified reuse node supplies this exact server-owned map.
    aliases=[n for n in nodes if _reuse_node(n)
        and n['parameters']['reuse_reference'].get('candidate_id')==subject.get('molecule_id')
        and n['parameters'].get('target_accession')==subject.get('target_accession')]
    return aliases[0]['parameters']['molecule_id'] if len(aliases)==1 else subject.get('molecule_id')


def _comparison_bound_to_nodes(comparison, nodes):
    """An old comparison cannot qualify another Run with the same molecule label."""
    subject = comparison.get('subject', {})
    node_molecule=_comparison_node_molecule(comparison,nodes)
    seeds = comparison.get('seed_evidence', {}).get('subject', [])
    if len(seeds) != 3 or sorted(s.get('seed', -1) for s in seeds) != [17, 29, 43]:
        return False
    for seed in seeds:
        reused=[node for node in nodes if _reuse_node(node)
            and node['parameters'].get('molecule_id')==node_molecule
            and node['parameters'].get('target_accession')==subject.get('target_accession') and seed['seed']==17]
        if reused:
            if len(reused)!=1 or any(node.get('kind') in {'qc','plip'}
                and node.get('parameters',{}).get('molecule_id')==node_molecule
                and node.get('parameters',{}).get('target_accession')==subject.get('target_accession')
                and node.get('parameters',{}).get('seed')==17 for node in nodes):
                return False
            result=reused[0]['result']
            if result['original_binding']!=seed.get('binding') or any(
                str(seed.get('artifacts',{}).get(key))!=str(value['artifact_id'])
                for key,value in result['original_artifacts'].items()):
                return False
            continue
        for kind, status, source in (
            ('qc', 'ELIGIBLE', 'NEW_D2_OUTPUT'),
            ('plip', 'CONTACT_MAPPING_ELIGIBLE', 'NEW_D2_SELECTED_POSE_CONTACTS'),
        ):
            matches = [node for node in nodes if node.get('kind') == kind
                and node.get('parameters', {}).get('molecule_id') == node_molecule
                and node.get('parameters', {}).get('target_accession') == subject.get('target_accession')
                and node.get('parameters', {}).get('seed') == seed['seed']]
            if len(matches) != 1:
                return False
            node = matches[0]
            result = node.get('result') or {}
            expected_id = seed.get('artifacts', {}).get(kind + '_artifact_id')
            if (not expected_id or node.get('status') != 'COMPLETED'
                    or result.get('scientific_status') != status or result.get('source_class') != source
                    or str(result.get('artifact_id')) != str(expected_id)
                    or not seed.get('binding') or result.get('binding') != seed['binding']):
                return False
    return True


def assess_evaluation(nodes, evidence, *, comparison_artifact_ids=(), artifact_store=None):
    groups = defaultdict(list)
    for node in nodes:
        if node['kind'] == 'qc' or _reuse_node(node):
            p = node['parameters']
            groups[(p['molecule_id'], p['target_accession'])].append(node)
    dimensions = []
    for (molecule, target), rows in sorted(groups.items()):
        eligible = [row for row in rows if row['status'] == 'COMPLETED'
                    and row.get('result', {}).get('scientific_status') == 'ELIGIBLE'
                    and row['result'].get('source_class') == 'NEW_D2_OUTPUT'
                    and row['result'].get('binding', {}).get('job_id')]
        reused=[row for row in rows if _reuse_node(row)]
        seeds = [row['parameters']['seed'] for row in eligible+reused]
        missing = sorted({17, 29, 43} - set(seeds))
        contacts = [node for node in nodes if node['kind'] == 'plip'
                    and node['parameters'].get('molecule_id') == molecule
                    and node['parameters'].get('target_accession') == target
                    and node['status'] == 'COMPLETED'
                    and node.get('result', {}).get('scientific_status') == 'CONTACT_MAPPING_ELIGIBLE'
                    and node['result'].get('source_class') == 'NEW_D2_SELECTED_POSE_CONTACTS']
        reasons = []
        if missing:
            reasons.append('MISSING_SEEDS')
        if len(seeds) != len(set(seeds)):
            reasons.append('DUPLICATE_SEED_IDENTITY')
        if {n['parameters']['seed'] for n in contacts+reused} != {17, 29, 43}:
            reasons.append('INCOMPLETE_CANONICAL_CONTACT_SEEDS')
        # A complete prediction is not a registered reference comparison. There
        # is deliberately no inference from old Current4 or another Run's values.
        reasons.append('MATCHED_REFERENCE_COMPARISON_NOT_REGISTERED')
        dimensions.append({'molecule_id': molecule, 'target_accession': target,
            'qualified_seeds': sorted(set(seeds)), 'required_seeds': [17, 29, 43],
            'reused_seeds':[r['parameters']['seed'] for r in reused],
            'reused_original_artifacts':[r['result']['original_artifacts'] for r in reused],
            'missing_seeds': missing, 'qualification': 'HOLD', 'reasons': reasons,
            'construct_comparability': 'NOT_EVALUATED', 'formal_ranking_eligible': False})
    result = {'scientific_status': 'HOLD', 'qualification_dimensions': dimensions,
        'missing_reason': 'MISSING_SEEDS' if any(d['missing_seeds'] for d in dimensions)
                          else 'MATCHED_REFERENCE_COMPARISON_NOT_REGISTERED',
        'current4_modified': False, 'experimental_nomination_created': False,
        'limitations': ['Execution completion and scientific qualification are separate.',
            'Single-seed Pilot is not a three-seed potency or contact comparison.',
            'Formal reference comparison requires a separately registered, qualified evaluation.'],
        'evidence_record_count': len(evidence)}
    if comparison_artifact_ids:
        if artifact_store is None:
            result['missing_reason'] = 'TRUSTED_ARTIFACT_RESOLVER_REQUIRED'
            return result
        from .reference_evaluation import assess_registered_comparison
        comparisons = [assess_registered_comparison(artifact_id, artifact_store)
                       for artifact_id in sorted(set(map(str, comparison_artifact_ids)))]
        for comparison in comparisons:
            if comparison['formal_ranking_eligible'] and not _comparison_bound_to_nodes(comparison, nodes):
                comparison.update(scientific_status='HOLD', formal_ranking_eligible=False,
                    reasons=['COMPARISON_NOT_BOUND_TO_CURRENT_NODE_ARTIFACTS'])
        result['registered_comparisons'] = comparisons
        # Node summaries are execution diagnostics only. Eligibility is derived
        # exclusively from the explicit artifact comparison above.
        for dimension in dimensions:
            matched = [c for c in comparisons if _comparison_node_molecule(c,nodes)==dimension['molecule_id']
                and c.get('subject',{}).get('target_accession')==dimension['target_accession']]
            references = [c for c in matched if c.get('comparison') == 'REFERENCE']
            qualified = [c for c in references if c['formal_ranking_eligible']]
            if references and len(qualified) == len(references):
                dimension.update(qualification='QUALIFIED_COMPUTATIONAL_COMPARISON', reasons=[],
                    construct_comparability='COMPARABLE', formal_ranking_eligible=True,
                    qualified_seeds=[17, 29, 43], missing_seeds=[],
                    comparison_artifact_ids=[c['registration_artifact_id'] for c in qualified])
            elif references:
                dimension['reasons'] = sorted(set(reason for c in references for reason in c['reasons'])) or ['ENGINEERING_EVIDENCE_ONLY']
            elif matched:
                dimension['reasons'] = sorted(set(dimension['reasons'] + ['MATCHED_REFERENCE_COMPARISON_NOT_REGISTERED']))
        references = [c for c in comparisons if c.get('comparison') == 'REFERENCE']
        eligible = (bool(dimensions) and all(d['formal_ranking_eligible'] for d in dimensions)
                    and bool(references) and all(c['formal_ranking_eligible'] for c in references))
        result['scientific_status'] = 'QUALIFIED_COMPUTATIONAL_COMPARISON' if eligible else 'HOLD'
        result['missing_reason'] = None if eligible else 'REGISTERED_COMPARISON_NOT_QUALIFIED'
    return result
