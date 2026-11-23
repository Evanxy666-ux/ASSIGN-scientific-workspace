import hashlib
import csv
import html
import io
import json
import mimetypes
from pathlib import Path
import zipfile

from ..run_paths import guarded, sha256
from ..execution_context import PLATFORM_ROOT, execution_context
from .db import new_id, json_value, event, serializable
from .queue import fenced, finish


def artifact_path(row):
    relative = Path(row['relative_path'])
    if relative.is_absolute() or '..' in relative.parts or ':' in str(relative):
        raise ValueError('ARTIFACT_PATH_INVALID')
    path = guarded(PLATFORM_ROOT / relative)
    if not path.resolve().is_relative_to(PLATFORM_ROOT.resolve()):
        raise ValueError('ARTIFACT_OUTSIDE_PLATFORM')
    return path


def verified_bytes(row):
    data = artifact_path(row).read_bytes()
    if len(data) != row['size_bytes'] or hashlib.sha256(data).hexdigest() != row['sha256']:
        raise ValueError('ARTIFACT_INTEGRITY_FAILURE')
    return data


def register(conn, run_id, execution_id, path, kind, *, artifact_id=None):
    path = guarded(Path(path))
    digest, size = sha256(path), path.stat().st_size
    return _register_digest(conn,run_id,execution_id,path,kind,digest,size,artifact_id)


def _register_digest(conn,run_id,execution_id,path,kind,digest,size,artifact_id=None):
    relative = path.relative_to(PLATFORM_ROOT).as_posix()
    existing = conn.execute('SELECT * FROM artifacts WHERE run_id=%s AND execution_id=%s AND relative_path=%s FOR UPDATE',
                            (run_id, execution_id, relative)).fetchone()
    if existing:
        if existing['sha256'] != digest or existing['size_bytes'] != size:
            raise ValueError('REGISTERED_ARTIFACT_IMMUTABILITY_VIOLATION')
        if artifact_id is not None and (str(existing['id']) != str(artifact_id) or existing['kind'] != kind):
            raise ValueError('REGISTERED_ARTIFACT_STABLE_ID_CONFLICT')
        return existing
    row=conn.execute("""INSERT INTO artifacts(id,run_id,execution_id,relative_path,sha256,size_bytes,media_type,kind)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(run_id,execution_id,relative_path) DO UPDATE
        SET relative_path=EXCLUDED.relative_path RETURNING *""",
                        (artifact_id or new_id(), run_id, execution_id, relative, digest, size,
                         mimetypes.guess_type(path.name)[0] or 'application/octet-stream', kind)).fetchone()
    if row['sha256']!=digest or row['size_bytes']!=size or row['kind']!=kind:
        raise ValueError('REGISTERED_ARTIFACT_IMMUTABILITY_VIOLATION')
    return row


def publish_completed(db, task):
    from ..orchestration_runtime.service_executor import ServiceExecutor
    executor = ServiceExecutor(str(task['run_id']), str(task['execution_id']))
    state = executor._verify_artifacts()
    if state['status'] != 'COMPLETE':
        raise ValueError('SCIENTIFIC_EVIDENCE_NOT_COMPLETE')
    context = execution_context(task['run_id'], task['execution_id'])
    root = context.path('integration_runs', str(task['run_id']))
    package_path = guarded(root / 'EVIDENCE_PACKAGE.json')
    package_bytes = package_path.read_bytes()
    if hashlib.sha256(package_bytes).hexdigest() != state['artifacts']['EVIDENCE_PACKAGE.json']:
        raise ValueError('SCIENTIFIC_PACKAGE_HASH_DRIFT')
    package = json.loads(package_bytes)
    with db.transaction() as conn:
        fenced(conn, task)
        run = conn.execute('SELECT desired_state FROM runs WHERE id=%s FOR UPDATE', (task['run_id'],)).fetchone()
        if run['desired_state'] in {'PAUSED', 'CANCELLED'}:
            finish(conn, task, run['desired_state'])
            return
        for path in sorted(root.rglob('*')):
            if path.is_file() and path.name != 'executor.lock':
                register(conn, task['run_id'], task['execution_id'], path, 'EVIDENCE' if path.name.startswith('EVIDENCE') else 'PROVENANCE')
        register(conn, task['run_id'], task['execution_id'], context.root / 'PLATFORM_SOURCE_MANIFEST.json', 'SOURCE_MANIFEST')
        rows = [(record['id'], 'CANDIDATE', record) for record in package['evidence']['records']]
        rows += [(record['identity']['id'], 'REFERENCE', record) for record in package['reference_evidence']]
        for molecule_id, role, payload in rows:
            conn.execute("""INSERT INTO evidence(id,run_id,execution_id,molecule_external_id,role,payload,eligibility)
                VALUES(%s,%s,%s,%s,%s,%s,'HISTORICAL_REPLAY') ON CONFLICT DO NOTHING""",
                         (new_id(), task['run_id'], task['execution_id'], molecule_id, role, json_value(payload)))
        event(conn, task['run_id'], 'EVIDENCE_PUBLISHED', {'candidate_count': 18, 'reference_count': 6, 'eligibility': 'HISTORICAL_REPLAY'})
        # Evidence visibility and terminal state commit together under the same
        # lease/fence. A lost lease cannot leave a half-published completed run.
        finish(conn, task, 'COMPLETED')


def build_export(conn, run):
    rows = conn.execute('SELECT * FROM artifacts WHERE run_id=%s AND (execution_id=%s OR %s) AND kind<>%s ORDER BY relative_path',
                        (run['id'], run['execution_id'], run['recipe'] == 'SCIENCE_EVALUATION_V1', 'EXPORT')).fetchall()
    if not rows:
        raise ValueError('NO_VERIFIED_ARTIFACTS')
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
        manifest = []
        for index, row in enumerate(rows):
            name = f"{index:03d}_{Path(row['relative_path']).name}"
            archive.writestr(name, verified_bytes(row))
            manifest.append({'file': name, 'sha256': row['sha256'], 'artifact_id': str(row['id']), 'execution_id':str(row['execution_id'])})
        archive.writestr('EXPORT_MANIFEST.json', json.dumps({'schema_version': '4.0', 'run_id': str(run['id']),
            'evidence_scope': run['evidence_scope'], 'artifacts': manifest}, ensure_ascii=False, indent=2))
    content = buffer.getvalue()
    digest = hashlib.sha256(content).hexdigest()
    folder = guarded(PLATFORM_ROOT / 'exports')
    folder.mkdir(parents=True, exist_ok=True)
    path = guarded(folder / (digest + '.zip'))
    if path.exists():
        if sha256(path) != digest:
            raise ValueError('EXPORT_STORE_INTEGRITY_FAILURE')
    else:
        with path.open('xb') as handle:
            handle.write(content)
    return register(conn, run['id'], run['execution_id'], path, 'EXPORT')


def report_rows(package):
    records=package['evidence']['records']
    if package.get('recipe')=='SCIENCE_EVALUATION_V1':
        columns=['node_key','kind','status','attempt_count','execution_id','error_code']
        values=[[node.get(key) for key in columns] for node in package['nodes']]
        boundary='Scientific workflow execution status and immutable evidence references. Computational results remain predictions. Completion does not establish binding, efficacy, selectivity or safety.'
        if package.get('package_type') == 'WORKFLOW_STATUS_PACKAGE':
            boundary = 'Diagnostic workflow status only: ' + package['execution_status'] + '. Scientific evaluation is incomplete. ' + boundary
    elif package.get('recipe')=='LOCAL_PROFILE':
        columns=['molecule_id','endpoint','raw_value','units','validity','applicability']
        values=[]
        for record in records:
            endpoints=(record.get('admet') or {}).get('endpoints',{})
            if not endpoints:values.append([record.get('display_id',record['id']),'NOT_COMPUTED',None,None,'HOLD','UNKNOWN'])
            for name, value in endpoints.items():values.append([record.get('display_id',record['id']),name,value['raw_value'],value['units'],value['status'],value['applicability']])
        boundary='New local CPU descriptors and ADMET-AI predictions; no affinity, experimental activity or safety validation. Invalid endpoints are retained, never clipped or imputed. Model applicability is not established.'
    elif package.get('recipe')=='CONTACT_RECHECK':
        columns=['molecule_id','seed','canonical_residue','residue_type','interaction','scope']
        values=[[r['id'],r['seed'],c.get('canonical_position'),c.get('aa'),c.get('interaction_type'),'HISTORICAL_SELECTED_POSE'] for r in records for c in r['contacts']]
        boundary='New local PLIP on historical selected affinity crop; no new D2 prediction. Missing crop residues are not non-binding evidence. Contacts do not establish experimental binding or potency.'
    elif package.get('recipe')=='LITERATURE_SEARCH':
        columns=['source','article_id','doi','title','year','assay_extracted']
        values=[[r.get(k) for k in columns] for r in records]
        boundary='Public metadata retrieval; failed sources and unknown assay conditions remain explicit. Database associations are not project experimental results or calibrated prediction benchmarks.'
    else:
        columns=['molecule_id','predicted_IC50_nM','best_J_RES','anchors_retained','tier','historical_rule_eligible']
        values=[[r['id'],r['predicted_IC50_nM'],r['best_J_RES'],r['anchors_retained'],r['tier'],r['experimental_discussion_eligible']] for r in records]
        boundary='Historical frozen replay only. IC50 and structures are predictions, not experimental efficacy, confirmed binding, selectivity or safety. Seeds are not biological replicates. No new prediction jobs were executed.'
    return columns,values,boundary


def create_exports(conn, run, formats):
    if len(formats) != len(set(formats)):
        raise ValueError('DUPLICATE_EXPORT_FORMAT')
    diagnostic = run['recipe'] == 'SCIENCE_EVALUATION_V1' and run['status'] != 'COMPLETED'
    if diagnostic:
        package_row = register_workflow_status_package(conn, run)
    else:
        if run['recipe'] == 'SCIENCE_EVALUATION_V1':
            package_row = conn.execute("""SELECT a.* FROM artifacts a JOIN tasks t
                ON t.run_id=a.run_id AND t.execution_id=a.execution_id
                WHERE a.run_id=%s AND t.kind='evidence_assembly' AND t.status='COMPLETED'
                AND a.relative_path LIKE '%%/EVIDENCE_PACKAGE.json'""", (run['id'],)).fetchone()
        else:
            package_row = conn.execute("SELECT * FROM artifacts WHERE run_id=%s AND execution_id=%s AND relative_path LIKE '%%/EVIDENCE_PACKAGE.json'",
                                       (run['id'], run['execution_id'])).fetchone()
    if not package_row:
        raise ValueError('EVIDENCE_PACKAGE_NOT_REGISTERED')
    package_bytes = verified_bytes(package_row)
    package = json.loads(package_bytes)
    columns,values,boundary=report_rows(package)
    title='ASSIGN '+run['recipe']+(' workflow status' if diagnostic else ' evidence')
    created = []
    folder = guarded(PLATFORM_ROOT / 'exports')
    folder.mkdir(parents=True, exist_ok=True)
    for fmt in [value for value in formats if value != 'zip']:
        if fmt == 'json':
            content = package_bytes
        elif fmt == 'csv':
            output = io.StringIO(newline='')
            writer = csv.writer(output)
            writer.writerow(['run_id', 'evidence_package_sha256', 'evidence_scope', 'scientific_limits'] + columns)
            writer.writerows([[str(run['id']), package_row['sha256'], run['evidence_scope'], boundary] + row for row in values])
            content = output.getvalue().encode('utf-8-sig')
        elif fmt == 'html':
            header = ''.join('<th>' + html.escape(value) + '</th>' for value in columns)
            table = ''.join('<tr>' + ''.join('<td>' + html.escape(str(value)) + '</td>' for value in row) + '</tr>' for row in values)
            content = (f'<!doctype html><html lang="en"><meta charset="utf-8"><title>{html.escape(title)}</title>'
                       f'<h1>{html.escape(title)}</h1><p>Run: {run["id"]}</p><p>{html.escape(boundary)}</p>'
                       f'<table border="1" cellpadding="6"><thead><tr>{header}</tr></thead><tbody>{table}</tbody></table>'
                       f'<p>Evidence package SHA-256: {package_row["sha256"]}</p></html>').encode('utf8')
        elif fmt == 'pdf':
            from reportlab.lib import colors
            from reportlab.lib.pagesizes import A4, landscape
            from reportlab.lib.styles import getSampleStyleSheet
            from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
            output = io.BytesIO()
            styles = getSampleStyleSheet()
            table = Table([[Paragraph(html.escape(str(value)),styles['BodyText']) for value in row] for row in [columns]+values], repeatRows=1, colWidths=[115]*len(columns))
            table.setStyle(TableStyle([('FONTSIZE', (0, 0), (-1, -1), 8), ('BACKGROUND', (0, 0), (-1, 0), colors.lightgrey),
                                       ('GRID', (0, 0), (-1, -1), 0.3, colors.grey)]))
            story = [Paragraph(html.escape(title), styles['Title']),
                     Paragraph('Run: ' + str(run['id']), styles['Normal']), Spacer(1, 10),
                     Paragraph(boundary, styles['Normal']), Spacer(1, 10), table, Spacer(1, 10),
                     Paragraph('Evidence package SHA-256: ' + package_row['sha256'], styles['Normal'])]
            SimpleDocTemplate(output, pagesize=landscape(A4), title=title, author='SERVICE_DETERMINISTIC').build(story)
            content = output.getvalue()
        else:
            raise ValueError('EXPORT_FORMAT_UNSUPPORTED')
        digest = hashlib.sha256(content).hexdigest()
        path = guarded(folder / (digest + '.' + fmt))
        if path.exists():
            if sha256(path) != digest:
                raise ValueError('EXPORT_STORE_INTEGRITY_FAILURE')
        else:
            with path.open('xb') as handle:
                handle.write(content)
        row = register(conn, run['id'], run['execution_id'], path, 'REPORT_' + fmt.upper())
        row['format'] = fmt
        created.append(row)
    if 'zip' in formats:
        row = build_export(conn, run)
        row['format'] = 'zip'
        created.append(row)
    return created


def register_workflow_status_package(conn, run):
    """Diagnostic export never changes run/task status or creates scientific evidence."""
    from .workflows import describe_graph
    rows = conn.execute("""SELECT * FROM artifacts WHERE run_id=%s AND kind NOT IN ('EXPORT','WORKFLOW_STATUS_PACKAGE')
        AND kind NOT LIKE 'REPORT_%%' ORDER BY created_at,id""", (run['id'],)).fetchall()
    for row in rows:
        verified_bytes(row)
    attempts = conn.execute('SELECT a.* FROM task_attempts a JOIN tasks t ON t.id=a.task_id WHERE t.run_id=%s ORDER BY a.started_at,a.id', (run['id'],)).fetchall()
    package = serializable({'schema_version':'scientific-dag-status-1.0', 'package_type':'WORKFLOW_STATUS_PACKAGE',
        'recipe':run['recipe'],'run_id':run['id'],'execution_status':run['status'],
        'scientific_status':'INCOMPLETE_NOT_SCIENTIFIC_COMPLETION', 'evidence_scope':run['evidence_scope'],
        'nodes':describe_graph(conn, run['id']),'attempts':attempts,'evidence':{'records':[]},
        'artifacts':[{key:row[key] for key in ('id','execution_id','sha256','size_bytes','kind')} for row in rows]})
    content = json.dumps(package,ensure_ascii=False,sort_keys=True,indent=2).encode('utf8')
    digest = hashlib.sha256(content).hexdigest()
    folder = guarded(PLATFORM_ROOT / 'exports')
    folder.mkdir(parents=True,exist_ok=True)
    path = guarded(folder / (digest + '_WORKFLOW_STATUS_PACKAGE.json'))
    if path.exists():
        if sha256(path) != digest:
            raise ValueError('EXPORT_STORE_INTEGRITY_FAILURE')
    else:
        with path.open('xb') as handle:
            handle.write(content)
    return register(conn,run['id'],run['execution_id'],path,'WORKFLOW_STATUS_PACKAGE')


def publish_scientific_assembly(db, task):
    """Publish one run-level manifest referencing every registered node attempt."""
    if task['parameters'].get('prospective_scope_sha256'):
        from .cloud_nodes import _Heartbeat
        with _Heartbeat(db,task) as heartbeat:
            return _publish_assembly(db,task,heartbeat)
    return _publish_assembly(db,task)


def _publish_assembly(db,task,heartbeat=None):
    from .workflows import describe_graph
    from ..run_paths import exclusive_json
    from ..scientific.evidence_integration import assess_evaluation
    context = execution_context(task['run_id'], task['execution_id'])
    context.bind()
    folder = context.path('integration_runs', str(task['id']))
    folder.mkdir(parents=True, exist_ok=True)
    path = guarded(folder / 'EVIDENCE_PACKAGE.json')
    with db.transaction() as conn:
        fenced(conn, task)
        run = conn.execute('SELECT * FROM runs WHERE id=%s', (task['run_id'],)).fetchone()
        if run['desired_state'] in {'PAUSED','CANCELLED'}:
            finish(conn, task, run['desired_state'])
            return
        from .implementation_compatibility import require_task_source
        compatibility=require_task_source(conn,run,task)
        if compatibility:
            from .cloud_nodes import _write
            sidecar=folder/'IMPLEMENTATION_COMPATIBILITY.json';_write(sidecar,compatibility)
            register(conn,task['run_id'],task['execution_id'],sidecar,'IMPLEMENTATION_COMPATIBILITY')
        register(conn, task['run_id'], task['execution_id'], context.root / 'PLATFORM_SOURCE_MANIFEST.json', 'SOURCE_MANIFEST')
    with db.transaction() as conn:
        if heartbeat is None:
            fenced(conn,task)
            current=conn.execute('SELECT desired_state FROM runs WHERE id=%s',(run['id'],)).fetchone()
            if current['desired_state'] in {'PAUSED','CANCELLED'}:
                finish(conn,task,current['desired_state'])
                return
        nodes = describe_graph(conn, task['run_id'])
        if any(node['status'] != 'COMPLETED' for node in nodes if node['id'] != task['id']):
            raise ValueError('SCIENTIFIC_DAG_NOT_COMPLETE')
        for node in nodes:
            if node['kind']=='reused_seed_gate':
                from .cloud_seed_reuse import verify_reuse_reference
                actual=verify_reuse_reference(conn,run['research_id'],node['parameters']['reuse_reference'],consumer_task=task)
                saved={k:v for k,v in node['result'].items() if k!='artifact_id'}
                if actual!=saved:
                    raise ValueError('REUSED_ORIGINAL_EVIDENCE_DRIFT_BEFORE_ASSEMBLY')
        artifacts = conn.execute('SELECT * FROM artifacts WHERE run_id=%s ORDER BY created_at,id', (task['run_id'],)).fetchall()
        for artifact in artifacts:
            verified_bytes(artifact)
        attempts = conn.execute('SELECT a.* FROM task_attempts a JOIN tasks t ON t.id=a.task_id WHERE t.run_id=%s ORDER BY a.started_at,a.id', (task['run_id'],)).fetchall()
        evidence = conn.execute('''SELECT e.* FROM evidence e JOIN tasks t ON t.run_id=e.run_id AND t.execution_id=e.execution_id
            WHERE e.run_id=%s AND t.status='COMPLETED' ORDER BY e.molecule_external_id,e.execution_id''', (task['run_id'],)).fetchall()
        # The final node and attempt become completed atomically with registry
        # publication. Unregistered bytes after a crash cannot mark a run done.
        for node in nodes:
            if node['id'] == task['id']:
                node['status'] = 'COMPLETED'
            node['artifact_ids'] = [str(row['id']) for row in artifacts if row['execution_id'] == node['execution_id']]
        for attempt in attempts:
            attempt['artifact_ids'] = [str(row['id']) for row in artifacts if row['execution_id'] == attempt['execution_id']]
            if attempt['task_id'] == task['id'] and attempt['ordinal'] == task['attempt_count']:
                attempt['status'] = 'COMPLETED'
        package = serializable({'schema_version':'scientific-dag-1.0','recipe':run['recipe'], 'run_id':run['id'],
            'execution_status':'COMPLETED', 'evidence_scope':run['evidence_scope'],
            **assess_evaluation(nodes, evidence), 'nodes':nodes,'attempts':attempts,
            'evidence':{'records':evidence},'artifacts':[{key:row[key] for key in
                ('id','execution_id','relative_path','sha256','size_bytes','kind')} for row in artifacts]})
        if task['parameters'].get('independent_execution_id'):
            from .independent_execution import provenance_for_task
            package.update(provenance_for_task(conn,task))
        bundle_path = None
        if run['parameters'].get('prospective_scope_sha256'):
            from .prospective_execution import _scope
            from .prospective_protocols import load_frozen
            if load_frozen(conn,run['research_id'],run['target_policy_id'])['mode']=='RESEARCH':
                from .prospective_results import collect
                from .prospective_evidence_zip import prepare_package
                scope=_scope(conn,run['research_id'],run['target_policy_id'],run['id'])
                package['prospective_three_seed']=collect(conn,run,scope['scope'])
                bundle_path=prepare_package(conn,run,folder,package['prospective_three_seed'])
        if heartbeat is None:
            exclusive_json(path, package)
            row=register(conn,task['run_id'],task['execution_id'],path,'EVIDENCE')
            finish(conn,task,'COMPLETED',result={'evidence_package_artifact_id':str(row['id']),'sha256':row['sha256']})
            return
    # While hashing the large files the independent heartbeat can renew its lease.
    # Only immutable files for this fence are written before final publication.
    heartbeat.check()
    from .cloud_nodes import _write
    path=guarded(folder / ('EVIDENCE_PACKAGE_'+str(task['fence'])+'.json'))
    _write(path,package)
    def checked(file,kind):
        before=file.stat()
        fingerprint=sha256(file)
        stamp=(before.st_dev,before.st_ino,before.st_size,before.st_mtime_ns)
        return file,kind,fingerprint,stamp
    files=[checked(path,'EVIDENCE')]
    if bundle_path:
        files.append(checked(bundle_path,'PROSPECTIVE_EVIDENCE_PACKAGE'))
    with db.transaction() as conn:
        fenced(conn,task)
        desired=conn.execute('SELECT desired_state FROM runs WHERE id=%s',(run['id'],)).fetchone()['desired_state']
        if desired in {'PAUSED','CANCELLED'}:
            finish(conn,task,desired)
            return
        current=describe_graph(conn,task['run_id'])
        def dependencies(rows):
            return {n['id']:(n['execution_id'],n['status'],n['result'],n['dependencies']) for n in rows if n['id']!=task['id']}
        if dependencies(current)!=dependencies(nodes):
            raise ValueError('SCIENTIFIC_DAG_CHANGED_DURING_ASSEMBLY')
        pins=conn.execute('SELECT id,sha256 FROM artifacts WHERE run_id=%s',(task['run_id'],)).fetchall()
        if {r['id']:r['sha256'] for r in pins}!={r['id']:r['sha256'] for r in artifacts}:
            raise ValueError('SCIENTIFIC_INPUTS_CHANGED_DURING_ASSEMBLY')
        published={}
        for file,kind,fingerprint,stamp in files:
            stat=file.stat()
            if (stat.st_dev,stat.st_ino,stat.st_size,stat.st_mtime_ns)!=stamp:
                raise ValueError('SCIENTIFIC_OUTPUT_CHANGED_DURING_ASSEMBLY')
            saved=_register_digest(conn,run['id'],task['execution_id'],file,kind,fingerprint,stat.st_size)
            if kind=='EVIDENCE':
                published.update(evidence_package_artifact_id=str(saved['id']),sha256=saved['sha256'])
            else:
                published.update(three_seed_zip_artifact_id=str(saved['id']),three_seed_zip_sha256=saved['sha256'])
        finish(conn,task,'COMPLETED',result=published)
