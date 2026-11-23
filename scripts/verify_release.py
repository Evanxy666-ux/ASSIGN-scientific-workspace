"""Verify every distributed artifact against MANIFEST.json, using the Python standard library."""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--tracked', action='store_true', help='also require the exact Git tracked file set')
    args = parser.parse_args()
    manifest = json.loads((ROOT / 'MANIFEST.json').read_bytes())
    entries = {item['path']: item for item in manifest['files']}
    if len(entries) != len(manifest['files']):
        raise ValueError('Duplicate manifest path')
    for name, item in entries.items():
        relative = PurePosixPath(name)
        if relative.is_absolute() or '..' in relative.parts or '\\' in name or ':' in name:
            raise ValueError('Invalid distribution path')
        path = ROOT / relative
        if path.resolve() != path or not path.is_file():
            raise ValueError('Missing or indirect file: ' + name)
        raw = path.read_bytes()
        if len(raw) != item['bytes'] or hashlib.sha256(raw).hexdigest() != item['sha256']:
            raise ValueError('Content mismatch: ' + name)
    if args.tracked:
        raw = subprocess.check_output(['git', '-C', str(ROOT), 'ls-files', '-z'])
        if set(raw.decode('utf8').strip('\0').split('\0')) != set(entries) | {'MANIFEST.json'}:
            raise ValueError('Git tracked file set differs from the manifest')
    print(f'Verified {len(entries)} payload files and the manifest index.')


if __name__ == '__main__':
    main()

