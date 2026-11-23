"""Portable, run-scoped evidence selected by the verified three-seed summary."""
import hashlib
import json
import os
from pathlib import PurePosixPath
from tempfile import NamedTemporaryFile
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from .candidate_selection import require
from .comparison_registry import artifact_store
from .prediction_report import render_report
from ..scientific.affinity_outputs import ic50_like_nm
from ..run_paths import guarded, sha256


def _entry(name):
    item = ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
    item.compress_type = ZIP_DEFLATED
    item.external_attr = 0o644 << 16
    return item


def _json_bytes(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, indent=2).encode('utf-8')


def write_package(output, store, summary):
    entries = []
    schema = summary.get('evidence_package_schema', 'ProspectiveThreeSeedEvidence.v1')
    require(schema in ('ProspectiveThreeSeedEvidence.v1', 'ProspectiveThreeSeedEvidence.v2'), 'UNSUPPORTED_EVIDENCE_PACKAGE_SCHEMA')
    def copy(archive, name, source):
        row, path = source
        checksum = hashlib.sha256()
        size = 0
        with path.open('rb') as src, archive.open(_entry(name), 'w') as dst:
            while chunk := src.read(1024 * 1024):
                dst.write(chunk)
                size += len(chunk)
                checksum.update(chunk)
        require(size == row['size_bytes'] and checksum.hexdigest() == row['sha256'],
                'EVIDENCE_MEMBER_BYTES_CHANGED')
        entries.append({'path':name,'artifact_id':str(row['id']),'run_id':str(row['run_id']),
                        'execution_id':str(row['execution_id']),'sha256':row['sha256'],'size_bytes':size})

    with ZipFile(output, 'w') as archive:
        summary_bytes = _json_bytes(summary)
        archive.writestr(_entry('summary.json'), summary_bytes)
        for index, molecule in enumerate(summary['molecules'], 1):
            seeds = sorted(molecule['seeds'], key=lambda s:s['seed'])
            require([s['seed'] for s in seeds] == [17,29,43], 'COMPLETE_UNIQUE_EVIDENCE_SEEDS_REQUIRED')
            for seed in seeds:
                prefix = f"molecules/{index:03d}/seed-{seed['seed']}/"
                nodes = {}
                for name in ('qc','plip'):
                    pin = seed['artifacts'][name+'_artifact_id']
                    row, path = store.read(pin['id'], kind='SCIENTIFIC_NODE_RESULT')
                    require(row['sha256'] == pin['sha256'], 'EVIDENCE_NODE_BINDING_DRIFT')
                    nodes[name] = row
                    copy(archive, prefix+name+'.json', (row,path))
                anchor = nodes['plip']
                require(anchor['run_id'] == nodes['qc']['run_id'], 'EVIDENCE_SEED_SOURCE_RUN_DRIFT')
                if schema == 'ProspectiveThreeSeedEvidence.v2':
                    evidence = seed['affinity_evidence']
                    pin = evidence['source']
                    item = store.read(pin['id'], kind='CLOUD_COLLECTED_OUTPUT')
                    raw_row, raw_path = item
                    require(raw_row['sha256'] == pin['sha256'] and str(raw_row['run_id']) == pin['run_id']
                            and raw_row['run_id'] == anchor['run_id'] and str(raw_row['execution_id']) == pin['execution_id'],
                            'EVIDENCE_AFFINITY_SOURCE_DRIFT')
                    snapshot = seed['artifacts']['snapshot_artifact_id']
                    original, _ = store.read(snapshot['id'], kind='CLOUD_SCIENTIFIC_PROVENANCE')
                    require(original['sha256'] == snapshot['sha256'] and original['execution_id'] == raw_row['execution_id']
                            and original['run_id'] == raw_row['run_id'], 'EVIDENCE_AFFINITY_EXECUTION_DRIFT')
                    raw = json.loads(raw_path.read_text(encoding='utf-8-sig'))
                    require(all(raw.get(k) == v for k,v in evidence['raw_fields'].items())
                            and raw['affinity_probability_binary'] == seed['predicted_binder_probability']
                            and ic50_like_nm(raw['affinity_pred_value']) == seed['predicted_nm'],
                            'EVIDENCE_AFFINITY_VALUE_DRIFT')
                    copy(archive, prefix+'affinity_input.json', item)
                folder = store.root / PurePosixPath(anchor['relative_path']).parent
                for name in ('report.xml','selected_complex.pdb'):
                    item = store.related(anchor, folder/name, kind='CLOUD_SCIENTIFIC_PROVENANCE', same_execution=True)
                    if name == 'selected_complex.pdb':
                        require(str(item[0]['id']) == seed['selected_structure_artifact_id']
                                and item[0]['sha256'] == seed['selected_structure_sha256'], 'EVIDENCE_SELECTED_POSE_DRIFT')
                    copy(archive, prefix+name, item)
        manifest = {'schema_version':schema,'run_id':summary['run_id'],
                    'scope_sha256':summary['scope_sha256'],'summary_sha256':hashlib.sha256(summary_bytes).hexdigest(),
                    'molecules':[{'directory':f'molecules/{i:03d}','molecule_id':m['molecule_id'],
                                  'registry_molecule_id':m['registry_molecule_id']}
                                 for i,m in enumerate(summary['molecules'], 1)],'entries':entries}
        if schema == 'ProspectiveThreeSeedEvidence.v2':
            manifest['reports'] = {}
            for name,locale,kind in [('predictions.csv','en','csv'),('report.en.html','en','html'),('report.zh.html','zh','html')]:
                data = render_report(summary,locale,kind,manifest['summary_sha256'])
                manifest['reports'][name] = hashlib.sha256(data).hexdigest()
                archive.writestr(_entry(name),data)
        archive.writestr(_entry('manifest.json'), _json_bytes(manifest))


def prepare_package(conn, run, folder, summary):
    with NamedTemporaryFile(dir=guarded(folder), prefix='evidence-', suffix='.pending', delete=False) as tmp:
        pending = guarded(folder / os.path.basename(tmp.name))
    try:
        write_package(pending, artifact_store(conn,run['research_id']), summary)
        fingerprint = sha256(pending)
        prefix = '' if summary.get('evidence_package_schema') == 'ProspectiveThreeSeedEvidence.v2' else 'three-seed-evidence-'
        path = guarded(folder / (prefix+fingerprint+'.zip'))
        try:
            # CreateHardLinkW needs extended-length names for deep local study
            # paths even when the same files can already be opened for reading.
            if os.name == 'nt':
                os.link('\\\\?\\'+str(pending), '\\\\?\\'+str(path))
            else:
                os.link(pending, path)
        except FileExistsError:
            require(sha256(path) == fingerprint, 'EVIDENCE_PACKAGE_DRIFT')
        return path
    finally:
        pending.unlink(missing_ok=True)


def register_package(conn,run,task,folder,summary):
    from .artifacts import register
    path=prepare_package(conn,run,folder,summary)
    return register(conn,run['id'],task['execution_id'],path,'PROSPECTIVE_EVIDENCE_PACKAGE')
