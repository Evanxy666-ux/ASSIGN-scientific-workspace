"""Original Worker cleanup of verified terminal leases within the approved case.

No public endpoint, new executor, GPU submission, cancellation or budget change.
The remote helper preserves the frozen wrapper's control lock and job bytes.
"""
from pathlib import Path
import base64
import json
import subprocess

from .artifacts import verified_bytes, register
from . import queue
from ..scientific.operator_ssh import ssh_client_args
from ..scientific.cloud_deployment import DEPLOYMENT
from ..scientific.contracts import canonical_json, digest, file_hash


def need(ok, code):
    if not ok:
        raise ValueError(code)


def six_d2_pins(effective):
    pins = [p for p in effective['production_execution_revision']['contract']['tasks'] if p['kind'] == 'd2']
    need(len(pins) == len({p['task_id'] for p in pins}) == 6, 'LEASE_EXACT_SIX_CASE_TASKS_REQUIRED')
    return pins


def collect_material(conn, context, owner):
    """Adapt the reviewed operator's SELECT/registered-byte gates to current pins."""
    from .cloud_preparation import _guarded_maintenance, _production_busy
    from . import production_execution_revision as production
    root = context.root
    need(str(root['id']) == production.ROOT and _production_busy(conn) is None, 'LEASE_CASE_OR_ACTIVE_JOB_HOLD')
    effective = _guarded_maintenance(conn, root, context.run, context.target)
    return _read_registered_material(conn, context, owner, effective)


def _read_registered_material(conn, context, owner, effective):
    """Read the immutable owner binding. This function grants no maintenance authority."""
    from . import production_execution_revision as production
    from .independent_source_revision import task_pin
    from .comparison_registry import artifact_store
    from .cloud_runtime import ResolvedCloudJob, verify_input_package
    from .remaining_ga_admission import GPU
    from ..scientific.cloud_identity import execution_identity, execution_key
    from ..scientific.reference_evaluation import _load_seed
    from ..scientific.new_output_evidence import inspect_collection
    from ..scientific.remote_boltz_wrapper import frozen_trace_directory, collection_source_name
    root = context.root
    pins = six_d2_pins(effective)
    need(str(context.target['id']) in {p['task_id'] for p in pins}, 'LEASE_PREPARATION_OUTSIDE_CASE')
    need(owner.get('gpu_uuid') == GPU, 'LEASE_OTHER_GPU_HOLD')
    rows = conn.execute('''SELECT t.id AS task_id,j.spec,j.spec_sha256,j.scientific_key,j.mode,
        a.state,a.receipt,e.request_hash FROM tasks t JOIN external_jobs e ON e.task_id=t.id
        JOIN assign_cloud_jobs j ON j.job_id=e.remote_id JOIN assign_cloud_attempts a USING(job_id)
        WHERE t.id=ANY(%s::uuid[]) AND e.provider='CLOUD_BOLTZ' AND j.mode='REGISTERED_PRODUCTION'
        AND a.attempt_id='attempt_0001' AND a.receipt->>'submission_key'=%s''',
        ([p['task_id'] for p in pins], owner.get('submission_key'))).fetchall()
    need(len(rows) == 1, 'LEASE_FOREIGN_OR_UNCONFIRMED_OWNER')
    ledger = rows[0]
    need(ledger['state'] == ledger['receipt'].get('state') == 'COMPLETED', 'LEASE_COMPLETED_OWNER_REQUIRED')
    d2 = conn.execute('SELECT * FROM tasks WHERE id=%s', (ledger['task_id'],)).fetchone()
    run = conn.execute('SELECT * FROM runs WHERE id=%s', (d2['run_id'],)).fetchone()
    need(run['research_id'] == root['research_id'] and task_pin(run, d2) in pins, 'LEASE_FROZEN_OWNER_DRIFT')
    tasks = conn.execute("""SELECT * FROM tasks WHERE run_id=%s AND kind IN ('d2','qc','plip')
        AND parameters->>'seed'=%s AND parameters->>'molecule_id'=%s AND parameters->>'target_accession'=%s""",
        (run['id'], str(d2['parameters']['seed']), d2['parameters']['molecule_id'], d2['parameters']['target_accession'])).fetchall()
    by = {t['kind']: t for t in tasks}
    need(len(tasks) == len(by) == 3 and by['d2']['id'] == d2['id']
        and all(t['status'] == 'COMPLETED' for t in tasks), 'LEASE_THREE_COMPLETED_NODES_REQUIRED')
    for t in tasks:
        need(all(t['parameters'].get(k) == d2['parameters'].get(k) for k in
            ('research_root_id', 'independent_execution_id', 'seed', 'molecule_id', 'target_accession', 'stage')),
            'LEASE_TASK_LINEAGE_DRIFT')
    for kind, parent in (('qc', 'd2'), ('plip', 'qc')):
        deps = conn.execute('''SELECT p.id FROM task_dependencies d JOIN tasks p ON p.run_id=d.run_id AND p.node_key=d.depends_on
            WHERE d.run_id=%s AND d.node_key=%s AND p.kind=%s''', (run['id'], by[kind]['node_key'], parent)).fetchall()
        need(len(deps) == 1 and deps[0]['id'] == by[parent]['id'], 'LEASE_EXACT_DEPENDENCY_REQUIRED')
    artifacts, results = {}, {}
    for kind, task in by.items():
        row = conn.execute("SELECT * FROM artifacts WHERE id=%s AND run_id=%s AND execution_id=%s AND kind='SCIENTIFIC_NODE_RESULT'",
            (task['result']['artifact_id'], run['id'], task['execution_id'])).fetchone()
        need(row, 'LEASE_NODE_ARTIFACT_REQUIRED')
        result = json.loads(verified_bytes(row))
        need(result == {k:v for k,v in task['result'].items() if k != 'artifact_id'}, 'LEASE_TASK_RESULT_ARTIFACT_DRIFT')
        artifacts[kind], results[kind] = row, result
    binding = results['d2']['binding']
    need(binding == results['qc']['binding'] == results['plip']['binding'] and binding['attempt_id'] == 'attempt_0001',
        'LEASE_SINGLE_ATTEMPT_BINDING_REQUIRED')
    snapshots = conn.execute("""SELECT * FROM artifacts WHERE run_id=%s AND execution_id=%s
        AND kind='CLOUD_SCIENTIFIC_PROVENANCE' AND relative_path LIKE '%%/CLOUD_SNAPSHOT.json'""",
        (run['id'], d2['execution_id'])).fetchall()
    need(len(snapshots) == 1, 'LEASE_ONE_REGISTERED_SNAPSHOT_REQUIRED')
    snapshot_row = snapshots[0]; snapshot = json.loads(verified_bytes(snapshot_row))
    record = snapshot['record']; spec = record['spec']
    need(snapshot_row['sha256'] == results['d2']['snapshot_sha256'] == results['qc']['parent_snapshot_sha256']
        and all(ledger[k] == record[k] for k in ('spec', 'scientific_key', 'mode', 'state', 'receipt'))
        and digest(spec) == ledger['spec_sha256'] and execution_identity(spec) == binding
        and execution_key(spec) == ledger['request_hash'] == owner['submission_key'], 'LEASE_LEDGER_SNAPSHOT_DRIFT')
    att = conn.execute("SELECT * FROM artifacts WHERE kind='CLOUD_ENVIRONMENT_ATTESTATION' AND sha256=%s",
        (spec['environment']['attestation_sha256'],)).fetchall()
    need(att, 'LEASE_REGISTERED_DEPLOYMENT_REQUIRED')
    observation = json.loads(verified_bytes(att[0]))
    need(observation.get('host_alias') == DEPLOYMENT.host_alias and observation.get('deployment_manifest_sha256') == DEPLOYMENT.sha256
        and spec['execution_profile']['gpu_uuid'] == ledger['receipt']['gpu_uuid'] == GPU, 'LEASE_EXACT_DEPLOYMENT_GPU_REQUIRED')
    from .independent_input_amendment import child as root_child
    child = root_child(conn, root_id=root['id'], slot_id=d2['parameters']['research_root_slot_id'], task_id=d2['id'])
    need(child and digest(child['binding']) == child['binding_sha256'] and child['binding']['job_spec_sha256'] == digest(spec),
        'LEASE_ORIGINAL_CHILD_SPEC_REQUIRED')
    loaded = _load_seed({'seed': d2['parameters']['seed'], 'snapshot_artifact_id': str(snapshot_row['id']),
        'qc_artifact_id': str(artifacts['qc']['id']), 'plip_artifact_id': str(artifacts['plip']['id'])},
        spec['molecule']['molecule_id'], spec['target']['accession'], artifact_store(conn, root['research_id']))
    need(loaded.get('independent_execution') == spec.get('independent_execution')
        and loaded['independent_execution']['independent_execution_id'] == production.AUTHORITY
        and loaded['independent_execution']['research_root_id'] == production.ROOT, 'LEASE_REGISTERED_SCIENTIFIC_SCOPE_DRIFT')
    package = ResolvedCloudJob(spec, Path(snapshot['input_package']), tuple(snapshot['input_files']), '')
    need(verify_input_package(package) == snapshot['input_manifest_sha256'], 'LEASE_FROZEN_INPUT_MANIFEST_DRIFT')
    manifest = ledger['receipt']['collection_manifest']
    inspect_collection(Path(snapshot['collection_root']) / binding['job_id'] / binding['attempt_id'], manifest,
        trace_directory=frozen_trace_directory(binding['job_id']))
    bound = {'schema_version': 'assign.worker_terminal_lease_binding.v1', 'root_id': production.ROOT,
        'independent_execution_id': production.AUTHORITY, 'production_revision': production.revision_pin(effective),
        'six_tasks_sha256': digest(pins), 'run_id': str(run['id']), 'task_ids': {k:str(t['id']) for k,t in by.items()},
        'binding': binding, 'spec_sha256': digest(spec), 'independent_execution': spec['independent_execution'],
        'child_binding_sha256': child['binding_sha256'], 'snapshot_sha256': snapshot_row['sha256'],
        'node_artifact_hashes': {k:r['sha256'] for k,r in artifacts.items()}, 'collection_manifest': manifest,
        'input_files': snapshot['input_files'], 'remote_collection_files': [
            {'name': collection_source_name(item, binding['job_id'], binding['attempt_id']),
             'sha256': item['sha256'], 'size_bytes': item['size_bytes']} for item in manifest['files']]}
    return {'pins': bound, 'expected': {k:v for k,v in ledger['receipt'].items() if k != 'collection_manifest'}}


def run_protocol(folder, material, transport, *, persist, boundary, read_intent=None):
    """Durable intent precedes the sole mutation; subsequent invocations only read."""
    from ..run_paths import exclusive_json
    folder = Path(folder); folder.mkdir(parents=True, exist_ok=True)
    intent_path = folder / 'lease_intent.json'
    boundary()
    if intent_path.exists():
        intent = read_intent() if read_intent else json.loads(intent_path.read_bytes())
        need(intent['material'] == material, 'LEASE_PERSISTED_INTENT_BINDING_DRIFT')
        action = 'reconcile'
    else:
        prior = transport.terminal_lease('observe', material)
        need(prior.get('status') == 'TERMINAL_LEASE_SAFE_TO_ARCHIVE'
            and prior.get('binding_sha256') == digest(material['pins'])
            and prior.get('job_id') == material['expected']['job_id'], 'LEASE_READONLY_BINDING_DRIFT')
        boundary()
        intent = {'schema_version': 'assign.worker_terminal_lease_intent.v1', 'material': material, 'prior': prior}
        # Exclusive creation prevents another stale Worker from issuing a second archive.
        try:
            exclusive_json(intent_path, intent)
            persist(intent_path, 'CLOUD_TERMINAL_LEASE_INTENT')
            action = 'archive'
        except FileExistsError:
            prior_intent = read_intent() if read_intent else json.loads(intent_path.read_bytes())
            need(prior_intent == intent, 'LEASE_CONCURRENT_INTENT_DRIFT')
            action = 'reconcile'
    boundary()
    try:
        result = transport.terminal_lease(action, {**material, 'prior': intent['prior']})
        need(result.get('status') == 'CONFIRMED_TERMINAL_LEASE_ARCHIVED'
            and result.get('binding_sha256') == digest(material['pins'])
            and result.get('job_id') == material['expected']['job_id']
            and result.get('lease_sha256') == intent['prior']['lease_sha256']
            and result.get('job_file_hashes') == intent['prior']['job_file_hashes'], 'LEASE_ARCHIVE_RESPONSE_BINDING_DRIFT')
    except Exception:
        unknown = folder / 'lease_unknown.json'
        if not unknown.exists():
            try: exclusive_json(unknown, {'status': 'UNKNOWN', 'binding_sha256': digest(material['pins']), 'automatic_archive_retry': False})
            except FileExistsError: pass
        persist(unknown, 'CLOUD_TERMINAL_LEASE_UNKNOWN')
        raise ValueError('LEASE_ARCHIVE_OUTCOME_UNKNOWN_READ_ONLY_RECONCILIATION_REQUIRED') from None
    boundary()
    path = folder / ('lease_result_' + digest(result)[:16] + '.json')
    if not path.exists(): exclusive_json(path, result)
    persist(path, 'CLOUD_TERMINAL_LEASE_RESULT')
    return result


class FixedTerminalLeaseTransport:
    """Only reviewed local helper bytes, fixed host/root, fixed actions, bounded SSH."""
    def terminal_lease(self, action, payload):
        from ..scientific import terminal_lease as core
        need(action in {'probe', 'observe', 'archive', 'reconcile'}, 'LEASE_ACTION_NOT_ALLOWED')
        source = Path(core.__file__).read_bytes(); encoded = base64.b64encode(source).decode('ascii')
        program = ('import base64,json,hashlib\nsource=base64.b64decode(' + repr(encoded) + ')\n'
            + 'assert hashlib.sha256(source).hexdigest()==' + repr(file_hash(core.__file__)) + '\n'
            + 'exec(compile(source,"reviewed_worker_terminal_lease.py","exec"))\n'
            + 'payload=json.loads(' + repr(canonical_json(payload)) + ')\n'
            + ('result=probe_lease(' + repr(DEPLOYMENT.job_root) + ')\n' if action == 'probe' else
               'result=terminal_operation(' + repr(DEPLOYMENT.job_root) + ',payload["expected"],payload["pins"],archive_enabled='
               + repr(action == 'archive') + ',reconcile_only=' + repr(action == 'reconcile') + ',prior=payload.get("prior"))\n')
            + 'print(json.dumps(result,sort_keys=True))\n')
        command = [*ssh_client_args(), '-T', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes', '-o', 'UpdateHostKeys=no',
            '-o', 'ForwardAgent=no', '-o', 'ClearAllForwardings=yes', '-o', 'PermitLocalCommand=no', '-o', 'ConnectTimeout=10',
            '-o', 'ConnectionAttempts=1', DEPLOYMENT.host_alias, DEPLOYMENT.python + ' -B -I -']
        try:
            response = subprocess.run(command, input=program, capture_output=True, text=True, encoding='utf8', timeout=60, check=False)
            need(response.returncode == 0 and len(response.stdout.encode('utf8')) <= 2*1024*1024, 'LEASE_REMOTE_OUTCOME_UNKNOWN')
            return json.loads(response.stdout)
        except Exception:
            raise ValueError('LEASE_REMOTE_OUTCOME_UNKNOWN') from None


def reconcile_terminal_lease(db, task, request, transport, heartbeat):
    from .cloud_preparation import _authority, _folder
    from .config import PLATFORM_ROOT
    folder = _folder(task, request) / 'lease'
    intent = folder / 'lease_intent.json'
    def boundary():
        heartbeat.check()
        need(queue.boundary(db, task, 'cloud_prepare.terminal_lease'), 'LEASE_PREPARATION_STOPPED')
        with db.transaction() as conn: _authority(conn, task, request)
    def persist(path, kind):
        with db.transaction() as conn:
            queue.fenced(conn, task)
            register(conn, task['run_id'], task['execution_id'], path, kind)
    def read_intent():
        with db.transaction() as conn:
            queue.fenced(conn, task)
            rows = conn.execute("""SELECT * FROM artifacts WHERE run_id=%s
                AND relative_path=%s AND kind='CLOUD_TERMINAL_LEASE_INTENT'""",
                (task['run_id'], intent.relative_to(PLATFORM_ROOT).as_posix())).fetchall()
            need(len(rows) == 1, 'LEASE_REGISTERED_INTENT_REQUIRED')
            return json.loads(verified_bytes(rows[0]))
    boundary()
    if intent.exists():
        old = read_intent()
        owner = {k: old['material']['expected'][k] for k in ('gpu_uuid', 'submission_key')}
    else:
        probe = transport.terminal_lease('probe', {})
        if probe.get('status') == 'ABSENT': return {'status': 'LEASE_ABSENCE_OBSERVED', 'new_gpu_submissions': 0}
        need(probe.get('status') == 'PRESENT', 'LEASE_OWNER_UNCONFIRMED')
        owner = probe['owner']
    with db.transaction() as conn:
        context = _authority(conn, task, request, fenced=False)
        material = collect_material(conn, context, owner)
    return run_protocol(folder, material, transport, persist=persist, boundary=boundary, read_intent=read_intent)
