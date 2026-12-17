"""Standalone Protocol D launcher; import is inert. LOCAL_ONLY package.

Prediction requires separate human authorization, explicit environment opt-in, and
an authorized re-hashed frozen manifest. Never stages files or edits production.
"""
import csv
from datetime import datetime, timezone
import hashlib
import importlib
import importlib.metadata
import importlib.util
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
SITE = Path('/data/miniforge3/envs/boltz/lib/python3.10/site-packages')
BOLTZ2_SHA = 'c3f21a4c5e31bdcb81709da131b201944c48d11e00e52aaadd15b3e2512568ab'
MAIN_SHA = 'b5ded4dac1552af2e079c335d56e64ea580b4d5ca0202a9542385ce3e318c3b3'


def check_hash(path, expected):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(8 * 1024 * 1024), b''):
            digest.update(chunk)
    actual = digest.hexdigest()
    if actual != expected:
        raise ValueError('source hash gate rejected')
    return actual


def within(path, root):
    resolved = Path(path).resolve()
    if resolved == root.resolve() or root.resolve() not in resolved.parents:
        raise ValueError('path outside validation root or root itself')
    return resolved


def option(argv, name):
    values = []
    for index, item in enumerate(argv):
        if item == name:
            if index + 1 >= len(argv):
                raise ValueError('missing option value')
            values.append(argv[index + 1])
        elif item.startswith(name + '='):
            values.append(item.split('=', 1)[1])
    if len(values) != 1:
        raise ValueError('requires one explicit option value')
    return values[0]


def parse_cli(argv, root=ROOT):
    argv = list(argv)
    if len(argv) < 2 or argv[0] != 'predict' or argv[1].startswith('-'):
        raise ValueError('requires original predict INPUT arguments')
    source = within(argv[1], root)
    output = within(option(argv, '--out_dir'), root)
    seed = int(option(argv, '--seed'))
    if not source.exists() or output.exists():
        raise ValueError('input missing or output already exists')
    return {'argv': argv, 'input': str(source), 'out_dir': str(output), 'seed': seed}


def verify_source_manifest(root, required):
    path = root / '09_hash_manifest/SOURCE_HASH_MANIFEST.csv'
    with path.open(encoding='utf-8-sig', newline='') as stream:
        rows = list(csv.DictReader(stream))
    seen = set()
    for row in rows:
        name = row['relative_path']
        if name in seen:
            raise ValueError('duplicate package hash entry')
        seen.add(name)
        file = within(root / name, root)
        if file.stat().st_size != int(row['size_bytes']):
            raise ValueError('package file size mismatch')
        check_hash(file, row['sha256'])
    if not set(required).issubset(seen):
        raise ValueError('required gate files absent from package hash manifest')
    return hashlib.sha256(path.read_bytes()).hexdigest()


def expand_argv(template, root):
    if not isinstance(template, list) or not all(isinstance(value, str) for value in template):
        raise ValueError('argument template must be a string list')
    marker = '<TO_BE_STAGED>/'
    expanded = []
    for value in template:
        if value.startswith(marker):
            expanded.append(str(within(root / value[len(marker):], root)))
        elif '<TO_BE_STAGED>' in value:
            raise ValueError('invalid staging placeholder')
        else:
            expanded.append(value)
    return expanded


def validate_msa_binding(root, row, yaml_path):
    """Read-only gate; use explicit protein MSA, never network/default fallback."""
    import yaml
    class UniqueSafeLoader(yaml.SafeLoader):
        pass
    def unique_mapping(loader, node, deep=False):
        result = {}
        for key_node, value_node in node.value:
            key = loader.construct_object(key_node, deep=deep)
            if key in result:
                raise ValueError('duplicate YAML key')
            result[key] = loader.construct_object(value_node, deep=deep)
        return result
    UniqueSafeLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, unique_mapping)
    if row.get('msa_binding_status') != 'FROZEN_EXPLICIT' or row.get('msa_remote_generation_allowed') != 'NO':
        raise ValueError('MSA binding or no-network policy missing')
    expected = row.get('raw_msa_sha256', '')
    if len(expected) != 64 or any(c not in '0123456789abcdef' for c in expected):
        raise ValueError('valid MSA hash required')
    if row.get('raw_msa_source_B_sha256') != expected:
        raise ValueError('B/D raw MSA hash mismatch')
    relative = row.get('raw_msa_relative_path', '')
    if not relative or Path(relative).is_absolute() or ':' in relative or '\\' in relative:
        raise ValueError('MSA must be a portable package-relative path')
    msa = within(root / relative, root)
    within(msa, root / '04_inputs/frozen_msa')
    check_hash(msa, expected)
    yaml_path = within(yaml_path, root)
    doc = yaml.load(yaml_path.read_text(encoding='utf-8-sig'), Loader=UniqueSafeLoader)
    if not isinstance(doc, dict) or doc.get('version') != 1:
        raise ValueError('invalid Protocol D YAML')
    entries = doc.get('sequences', [])
    if len(entries) != 2 or any(not isinstance(e, dict) or len(e) != 1 for e in entries):
        raise ValueError('requires exactly one protein and one ligand')
    proteins = [e['protein'] for e in entries if 'protein' in e]
    ligands = [e['ligand'] for e in entries if 'ligand' in e]
    if len(proteins) != 1 or len(ligands) != 1:
        raise ValueError('invalid protein/ligand entity coverage')
    protein, ligand = proteins[0], ligands[0]
    if protein.get('id') != 'A' or ligand.get('id') != 'B' or ligand.get('smiles') != row['frozen_isomeric_smiles']:
        raise ValueError('ligand identity or chain changed')
    if doc.get('properties') != [{'affinity': {'binder': 'B'}}]:
        raise ValueError('affinity binder changed')
    if protein.get('msa') != relative:
        raise ValueError('explicit frozen protein MSA reference required')
    sequence = protein.get('sequence', '')
    if len(sequence) != int(row['protein_length']) or hashlib.sha256(sequence.encode()).hexdigest() != row['protein_sequence_sha256']:
        raise ValueError('protein sequence changed')
    with msa.open(encoding='utf-8-sig', newline='') as f:
        reader = csv.DictReader(f)
        if reader.fieldnames != ['key', 'sequence']:
            raise ValueError('raw MSA CSV schema mismatch')
        first = next(reader, None)
        if first is None or first.get('sequence') != sequence:
            raise ValueError('raw MSA query sequence mismatch')
    return {'raw_msa_path': str(msa), 'raw_msa_sha256': expected,
            'protein_sequence_sha256': row['protein_sequence_sha256'],
            'to_generate': 0, 'msa_remote_generation_allowed': 'NO'}


class MSAGateViolation(BaseException):
    """Hard abort: Boltz process_input catches Exception and would otherwise skip."""


def compare_processed_msa(b_path, d_path):
    """Byte hashes are recorded; exact array identity decides MSA content match."""
    import numpy as np
    b_hash = hashlib.sha256(Path(b_path).read_bytes()).hexdigest()
    d_hash = hashlib.sha256(Path(d_path).read_bytes()).hexdigest()
    with np.load(b_path, allow_pickle=False) as b, np.load(d_path, allow_pickle=False) as d:
        required = {'sequences', 'deletions', 'residues'}
        if set(b.files) != required or set(d.files) != required:
            raise ValueError('processed MSA array schema mismatch')
        for name in sorted(required):
            if b[name].dtype != d[name].dtype or b[name].shape != d[name].shape or not np.array_equal(b[name], d[name]):
                raise ValueError('processed MSA content mismatch: ' + name)
    return {'b_sha256': b_hash, 'd_sha256': d_hash, 'byte_match': b_hash == d_hash,
            'content_match': True, 'comparison': 'MATCH' if b_hash == d_hash else 'ARRAY_IDENTICAL_SERIALIZATION_DIFFERENCE'}


def install_msa_guards(main_module, root, row):
    """In-memory execution safety wrappers, not changes to scientific source."""
    yaml_path = within(root / row['input_yaml'], root)
    binding = validate_msa_binding(root, row, yaml_path)
    original_parse = main_module.parse_yaml
    original_process = main_module.process_inputs
    state = {'actual_parser_checked': False, 'processed_content_checked': False}
    def forbidden_generation(*args, **kwargs):
        raise MSAGateViolation('STOP: remote MSA generation forbidden; to_generate must be empty')
    def guarded_parse(*args, **kwargs):
        try:
            actual_path = args[0] if args else kwargs['path']
            if Path(actual_path).resolve() != yaml_path:
                raise ValueError('unregistered parser input')
            validate_msa_binding(root, row, yaml_path)
            target = original_parse(*args, **kwargs)
            protein = [c for c in target.record.chains if c.mol_type == 0]
            if len(protein) != 1 or protein[0].chain_name != 'A' or target.record.id != row['input_record_id']:
                raise ValueError('actual parser protein/record mismatch')
            c = protein[0]
            if not isinstance(c.msa_id, (str, Path)) or str(c.msa_id) in ('', 'empty'):
                raise ValueError('actual parser requests automatic/empty MSA')
            if within(root / c.msa_id, root) != Path(binding['raw_msa_path']):
                raise ValueError('actual parser MSA does not equal frozen MSA')
            sequence = target.sequences[c.entity_id]
            if hashlib.sha256(sequence.encode()).hexdigest() != row['protein_sequence_sha256']:
                raise ValueError('actual parser sequence mismatch')
            state['actual_parser_checked'] = True
            return target
        except Exception as e:
            raise MSAGateViolation('STOP: actual parser MSA gate: ' + str(e)) from e
    def guarded_process(*args, **kwargs):
        import inspect
        try:
            arguments = inspect.signature(original_process).bind(*args, **kwargs).arguments
            out = within(arguments['out_dir'], root)
            data = arguments['data']
            if len(data) != 1 or Path(data[0]).resolve() != yaml_path:
                raise ValueError('only the registered single input may be processed')
            if (out / 'processed').exists():
                raise ValueError('B/old processed reuse forbidden')
            # Exactly one input uses the original serial process_input branch.
            result = original_process(*args, **kwargs)
            if not state['actual_parser_checked']:
                raise ValueError('actual parse_yaml preflight not completed')
            d_msa = out / 'processed/msa' / (row['input_record_id'] + '_0.npz')
            b_msa = within(root / row['processed_msa_reference_path'], root)
            check_hash(b_msa, row['processed_msa_reference_sha256'])
            state['processed_msa_comparison'] = compare_processed_msa(b_msa, d_msa)
            state['processed_content_checked'] = True
            return result
        except Exception as e:
            raise MSAGateViolation('STOP before prediction: ' + str(e)) from e
    main_module.parse_yaml = guarded_parse
    main_module.compute_msa = forbidden_generation
    main_module.process_inputs = guarded_process
    return state


def bind_job(root, job, trace, cli, overlay_hash, main_overlay_hash):
    manifest = root / '05_manifest/PROTOCOL_D_VALIDATION_MANIFEST.csv'
    with manifest.open(encoding='utf-8-sig', newline='') as stream:
        matches = [row for row in csv.DictReader(stream) if row['job_id'] == job]
    if len(matches) != 1:
        raise ValueError('job not uniquely registered')
    row = matches[0]
    if row.get('execution_authorized') != 'YES':
        raise ValueError('manifest lacks separate prediction authorization')
    if '--affinity_use_physical_guidance' not in cli['argv'] or '--use_potentials' not in cli['argv']:
        raise ValueError('Protocol D requires both explicit physical-guidance and structure potentials flags')
    if row.get('source_overlay_hash') != main_overlay_hash or row.get('source_original_hash') != MAIN_SHA:
        raise ValueError('main source differs from frozen manifest')
    if row.get('patched_module_hash') != overlay_hash:
        raise ValueError('patched model source differs from frozen manifest')
    if cli['argv'] != expand_argv(json.loads(row['expected_argv_json']), root):
        raise ValueError('argument vector differs from frozen manifest')
    if cli['seed'] != int(row['seed']) or Path(cli['input']).resolve() != within(root / row['input_yaml'], root):
        raise ValueError('seed or input differs from frozen manifest')
    if Path(cli['out_dir']).resolve() != within(root / row['output_dir'], root) or Path(trace).resolve() != within(root / row['trace_dir'], root):
        raise ValueError('output or trace differs from frozen manifest')
    if row['instrumented_source_hash'] != overlay_hash or row['original_boltz2_hash'] != BOLTZ2_SHA:
        raise ValueError('model source differs from frozen manifest')
    sdf = within(root / row['authoritative_sdf'], root)
    msa_binding = validate_msa_binding(root, row, Path(cli['input']))
    return {'job_id': job, 'manifest_sha256': hashlib.sha256(manifest.read_bytes()).hexdigest(),
            'msa_binding': msa_binding,
            'input_yaml_sha256': check_hash(Path(cli['input']), row['input_yaml_hash']),
            'authoritative_sdf_sha256': check_hash(sdf, row['sdf_hash'])}


def verify_assets(evidence):
    assets = evidence['assets']
    if not assets:
        raise ValueError('empty production asset gate')
    verified, seen = [], set()
    for asset in assets:
        path = Path(asset['path'])
        if str(path) in seen:
            raise ValueError('duplicate production asset')
        seen.add(str(path))
        expected = asset.get('expected_sha256', asset.get('sha256'))
        if path.stat().st_size != int(asset['size']):
            raise ValueError('production asset size mismatch')
        verified.append({'path': str(path), 'sha256': check_hash(path, expected), 'size_bytes': path.stat().st_size})
    return verified


def distribution_versions():
    return {name: importlib.metadata.version(name) for name in ('boltz', 'torch', 'numpy', 'rdkit', 'pytorch-lightning')}


def runtime_metadata(modules, metadata_versions):
    actual = {name: str(module.__version__) for name, module in modules.items() if name in ('torch', 'numpy', 'rdkit')}
    if 'torch' in modules:
        actual['cuda_build'] = modules['torch'].version.cuda
    return {'captured_at_utc': datetime.now(timezone.utc).isoformat(),
            'python_version': sys.version, 'python_executable': sys.executable,
            'metadata_versions': dict(metadata_versions), 'actual_module_versions': actual,
            'module_origins': {name: str(Path(module.__file__).resolve()) for name, module in modules.items()}}


def verify_runtime(runtime, evidence):
    for key in ('metadata_versions', 'actual_module_versions'):
        if runtime[key] != evidence[key]:
            raise ValueError('runtime version drift from frozen production evidence')


def main(argv=None):
    if os.environ.get('BOLTZ_PROTOCOL_D_EXECUTION_AUTHORIZED') != '1':
        raise ValueError('separate Protocol D prediction authorization is required')
    if os.environ.get('BOLTZ_AFFINITY_TRACE') != '1':
        raise ValueError('strict trace opt-in is required')
    job = os.environ.get('BOLTZ_AFFINITY_TRACE_JOB_ID', '')
    if not job or any(char not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-' for char in job):
        raise ValueError('invalid job identifier')
    trace = Path(os.environ['BOLTZ_AFFINITY_TRACE_ROOT']).resolve()
    if trace != (ROOT / '11_future_trace' / job / 'attempt_0001').resolve() or trace.exists():
        raise ValueError('trace path invalid or already exists')
    cli = parse_cli(sys.argv[1:] if argv is None else argv)
    here = Path(__file__).resolve().parent
    within(here, ROOT)
    original = SITE / 'boltz/model/models/boltz2.py'
    original_main = SITE / 'boltz/main.py'
    hashes = {'boltz2_original': check_hash(original, BOLTZ2_SHA),
              'main_original': check_hash(original_main, MAIN_SHA)}
    for key, name in [('boltz2_overlay', 'boltz2_overlay.py'), ('trace_helper', 'affinity_trace.py'), ('launcher', 'launch_protocol_d.py'), ('main_overlay', 'main_protocol_d.py')]:
        hashes[key] = hashlib.sha256((here / name).read_bytes()).hexdigest()
    required = ['02_protocol_d_overlay/' + name for name in ('boltz2_overlay.py', 'affinity_trace.py', 'launch_protocol_d.py', 'main_protocol_d.py')]
    required += ['05_manifest/PROTOCOL_D_VALIDATION_MANIFEST.csv', '01_source_baseline/EXPECTED_PRODUCTION_ASSETS.json',
                 '04_inputs/frozen_msa/ROR1_Q01973_473_746_B_raw.csv']
    package_hash = verify_source_manifest(ROOT, required)
    preflight = bind_job(ROOT, job, trace, cli, hashes['boltz2_overlay'], hashes['main_overlay'])
    preflight['source_hash_manifest_sha256'] = package_hash
    evidence = json.loads((ROOT / '01_source_baseline/EXPECTED_PRODUCTION_ASSETS.json').read_text(encoding='utf-8'))
    required_assets = {str(original), str(original_main), '/data/boltz/weights/boltz2_aff.ckpt', '/data/boltz/weights/boltz2_conf.ckpt'}
    if not required_assets.issubset({asset['path'] for asset in evidence['assets']}):
        raise ValueError('required sources or checkpoints missing from asset gate')
    preflight['verified_production_assets'] = verify_assets(evidence)
    versions = distribution_versions()
    if versions['boltz'] != evidence['required_boltz_version']:
        raise ValueError('Boltz version differs from frozen production')
    package_spec = importlib.util.find_spec('boltz')
    if package_spec is None or Path(package_spec.origin).resolve() != (SITE / 'boltz/__init__.py').resolve():
        raise ValueError('Boltz import origin differs from gated production package')
    if 'boltz.main' in sys.modules or 'boltz.model.models.boltz2' in sys.modules:
        raise ValueError('Boltz already imported before overlay')
    context = {'job_id': job, 'cli': cli, 'source_hashes': hashes, 'preflight': preflight}
    # Suppress bytecode writes, including to installed packages. No RNG seeding here.
    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location('boltz.model.models.boltz2', here / 'boltz2_overlay.py')
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    # Bind the model overlay first, then load the main overlay under its real module name.
    main_spec = importlib.util.spec_from_file_location('boltz.main', here / 'main_protocol_d.py')
    main_module = importlib.util.module_from_spec(main_spec)
    sys.modules[main_spec.name] = main_module
    main_spec.loader.exec_module(main_module)
    if Path(main_module.__file__).resolve() != (here / 'main_protocol_d.py').resolve():
        raise ValueError('loaded main differs from gated standalone overlay')
    if main_module.Boltz2 is not module.Boltz2:
        raise ValueError('main did not bind the gated model overlay')
    if Path(module.__file__).resolve() != (here / 'boltz2_overlay.py').resolve():
        raise ValueError('loaded model differs from gated standalone overlay')
    modules = {name: importlib.import_module(name) for name in ('boltz', 'torch', 'numpy', 'rdkit')}
    modules.update({'boltz_main': main_module, 'boltz2_loaded': module})
    context['runtime'] = runtime_metadata(modules, versions)
    verify_runtime(context['runtime'], evidence)
    with (ROOT / '05_manifest/PROTOCOL_D_VALIDATION_MANIFEST.csv').open(encoding='utf-8-sig', newline='') as f:
        msa_row = next(r for r in csv.DictReader(f) if r['job_id'] == job)
    # Relative MSA paths resolve from package root, independent of caller cwd.
    # The real parse_yaml wrapper validates its returned MSA before generation;
    # compute_msa is unconditionally denied, including unexpected fallback.
    os.chdir(ROOT)
    install_msa_guards(main_module, ROOT, msa_row)
    os.environ['BOLTZ_AFFINITY_TRACE_CONTEXT'] = json.dumps(context, sort_keys=True)
    # Click receives the exact frozen vector, including the explicit Protocol D flag.
    main_module.cli(args=cli['argv'], prog_name='boltz')


if __name__ == '__main__':
    main()
