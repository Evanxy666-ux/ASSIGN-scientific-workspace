"""Opt-in, synchronous observational snapshots; never imported from production site-packages.

Every public observation catches its own failures. A TRACE_ERROR.json anywhere in an
attempt invalidates even a previously COMPLETE manifest. Payloads are never replaced.
No Torch import, RNG call, coordinate selection, inference, or source mutation occurs here.
"""
import hashlib
import json
import os
from pathlib import Path
import sys

import numpy as np

FEATURE_KEYS = ('ref_atom_name_chars', 'ref_element', 'ref_charge', 'ref_space_uid',
                'atom_pad_mask', 'atom_to_token', 'affinity_token_mask', 'token_pad_mask',
                'asym_id', 'residue_index', 'token_index', 'mol_type', 'ref_pos',
                'ref_chirality', 'affinity_mw')
VALIDATION_ROOT = Path(__file__).resolve().parent.parent


def tensor_metadata(array):
    header = {'dtype': array.dtype.str, 'shape': list(array.shape)}
    raw = json.dumps(header, sort_keys=True, separators=(',', ':')).encode('utf-8') + b'\n'
    return {**header, 'sha256': hashlib.sha256(raw + array.tobytes(order='C')).hexdigest()}


def snapshot(tensor):
    # Only the detached clone is moved to CPU. No cast, indexing or in-place write.
    return tensor.detach().clone().cpu().numpy()


class Noop:
    def head_input(self, *args):
        return None
    def head_output(self, *args):
        return None
    def finish(self, *args):
        return None


class Recorder(Noop):
    def __init__(self, root, context):
        self.root = Path(root)
        self.context = dict(context)
        self.failed = False
        self.payloads = {}
        self.tensors = {}
        self.head_hashes = {}
        self.outputs = {}

    def error(self, stage, error):
        self.failed = True
        record = {'status': 'INCOMPLETE', 'stage': stage, 'error_type': type(error).__name__}
        # Do not leak exception strings, credentials, tensor contents or paths in logs.
        try:
            print('TRACE_ERROR ' + json.dumps(record, sort_keys=True), file=sys.stderr, flush=True)
        except Exception:
            pass
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            with (self.root / 'TRACE_ERROR.json').open('x', encoding='utf-8') as stream:
                json.dump(record, stream, sort_keys=True)
        except Exception:
            pass

    def write(self, filename, value, npz=False):
        path = self.root / filename
        if npz:
            with path.open('xb') as stream:
                np.savez(stream, **value)
            for key, array in value.items():
                self.tensors[filename + ':' + key] = tensor_metadata(array)
        else:
            with path.open('x', encoding='utf-8', newline='\n') as stream:
                json.dump(value, stream, sort_keys=True, indent=2, allow_nan=False)
                stream.write('\n')
        data = path.read_bytes()
        self.payloads[filename] = {'sha256': hashlib.sha256(data).hexdigest(), 'size_bytes': len(data)}

    def begin(self, coords, iptm, best_idx, selected, feats):
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            with (self.root / 'INVOCATION_STARTED').open('x', encoding='utf-8') as stream:
                stream.write('one affinity invocation only\n')
            if (self.root / 'TRACE_ERROR.json').exists():
                raise ValueError('prior invalid attempt')
            records = feats['record']
            if not isinstance(records, (list, tuple)) or len(records) != 1:
                raise ValueError('requires one registry record')
            record = records[0]
            record_id = record['id'] if isinstance(record, dict) else record.id
            if not isinstance(record_id, str) or not record_id:
                raise ValueError('registry record id missing')
            self.context['record_id'] = record_id
            all_coords = snapshot(coords)
            scores = snapshot(iptm)
            chosen = snapshot(selected)
            if all_coords.ndim != 3 or all_coords.shape[0] != 5 or all_coords.shape[-1] != 3:
                raise ValueError('requires five affinity samples')
            if scores.shape != (5,) or type(best_idx) is not int or not 0 <= best_idx < 5:
                raise ValueError('invalid original selection metadata')
            if chosen.shape != (1, 1, all_coords.shape[1], 3):
                raise ValueError('unexpected original selected shape')
            features = {key: snapshot(feats[key]) for key in FEATURE_KEYS if key != 'affinity_mw'}
            mw = feats['affinity_mw']
            # Collation retains affinity_mw as list[float], not a Torch tensor.
            features['affinity_mw'] = snapshot(mw) if hasattr(mw, 'detach') else np.asarray(mw).copy()
            if features['affinity_mw'].dtype.kind not in 'iuf':
                raise ValueError('non-numeric molecular weight metadata')
            self.write('all_affinity_samples.npz', {'coords': all_coords}, npz=True)
            self.write('selected_affinity_sample.npz', {'coords': chosen}, npz=True)
            self.write('mapping_features.npz', features, npz=True)
            self.write('sample_metadata.json', {'original_indices': [0, 1, 2, 3, 4], 'iptm': scores.tolist()})
            self.write('selected_index.json', {'best_idx': best_idx})
            self.head_hashes['selected'] = tensor_metadata(chosen)
        except Exception as exc:
            self.error('begin', exc)
        return self

    def head_input(self, name, coords):
        if self.failed:
            return
        try:
            if name not in ('head1', 'head2') or name in self.head_hashes:
                raise ValueError('unexpected or duplicate head')
            array = snapshot(coords)
            self.write(name + '_input.npz', {'coords': array}, npz=True)
            self.head_hashes[name] = tensor_metadata(array)
        except Exception as exc:
            self.error('head_input', exc)

    def head_output(self, name, values):
        if self.failed:
            return
        try:
            if name not in ('head1', 'head2') or name + '_raw' in self.outputs:
                raise ValueError('unexpected or duplicate head result')
            raw = {key: snapshot(value) for key, value in values.items()}
            self.outputs[name + '_raw'] = {key: value.tolist() for key, value in raw.items()}
            for key, value in raw.items():
                self.tensors['affinity_outputs.json:' + name + '_raw.' + key] = tensor_metadata(value)
        except Exception as exc:
            self.error('head_output', exc)

    def finish(self, ensemble, mw_correction):
        if self.failed:
            return
        try:
            if set(self.head_hashes) != {'selected', 'head1', 'head2'} or set(self.outputs) != {'head1_raw', 'head2_raw'}:
                raise ValueError('incomplete ensemble trace')
            if (self.root / 'TRACE_ERROR.json').exists():
                raise ValueError('invalidated attempt')
            final = {key: snapshot(value) for key, value in ensemble.items()}
            self.outputs['ensemble_final'] = {key: value.tolist() for key, value in final.items()}
            self.outputs['affinity_mw_correction'] = bool(mw_correction)
            for key, value in final.items():
                self.tensors['affinity_outputs.json:ensemble_final.' + key] = tensor_metadata(value)
            self.write('head_input_hash.json', self.head_hashes)
            self.write('affinity_outputs.json', self.outputs)
            manifest = {'schema_version': 1, 'status': 'COMPLETE', 'attempt': 'attempt_0001',
                        **self.context, 'payloads': dict(self.payloads), 'tensors': self.tensors}
            self.write('affinity_trace_manifest.json', manifest)
        except Exception as exc:
            self.error('finish', exc)


def begin(coords, iptm, best_idx, selected, feats):
    if os.environ.get('BOLTZ_AFFINITY_TRACE') != '1':
        return Noop()
    recorder = None
    try:
        root = Path(os.environ['BOLTZ_AFFINITY_TRACE_ROOT']).resolve()
        job_id = os.environ['BOLTZ_AFFINITY_TRACE_JOB_ID']
        if not job_id or any(char not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-' for char in job_id):
            raise ValueError('invalid job identifier')
        expected = (VALIDATION_ROOT / '11_future_trace' / job_id / 'attempt_0001').resolve()
        if root != expected:
            raise ValueError('trace outside authorized root')
        context = json.loads(os.environ['BOLTZ_AFFINITY_TRACE_CONTEXT'])
        if context['job_id'] != job_id:
            raise ValueError('job identity mismatch')
        recorder = Recorder(root, context)
        return recorder.begin(coords, iptm, best_idx, selected, feats)
    except Exception as exc:
        if recorder is not None:
            recorder.error('optin', exc)
        else:
            try:
                print('TRACE_ERROR optin ' + type(exc).__name__, file=sys.stderr, flush=True)
            except Exception:
                pass
        return Noop()
