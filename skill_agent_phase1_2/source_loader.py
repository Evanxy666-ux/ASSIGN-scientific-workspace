"""Hash-bound reuse of named existing functions. Never imports historical mains."""
import ast
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CATALOG = Path(__file__).with_name('source_bindings.json')


def digest(path):
    with Path(path).open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def bound_source(key, used):
    rows = json.loads(CATALOG.read_text(encoding='utf-8'))
    row = next(x for x in rows if x['id'] == key)
    p = (ROOT / row['path']).resolve()
    if not p.is_relative_to(ROOT) or digest(p) != row['sha256']:
        raise ValueError('SOURCE_HASH_DRIFT_STOP: ' + key)
    used.append(dict(row, absolute_path=str(p)))
    return p


def symbols(key, names, namespace, used):
    """Execute only the explicitly named top-level function/assignment AST nodes.

    Source bytes and node names are allowlisted; all original main, imports,
    top-level I/O, CLI and remote code are excluded. This is not a general sandbox.
    """
    p = bound_source(key, used)
    tree = ast.parse(p.read_text(encoding='utf-8-sig'), filename=str(p))
    selected=[]
    for name in names:
        matches=[n for n in tree.body if
                 isinstance(n,ast.FunctionDef) and n.name==name or
                 isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id==name for t in n.targets)]
        if len(matches)!=1:
            raise ValueError('SOURCE_SYMBOL_UNRESOLVED: '+name)
        selected.append(matches[0])
        used[-1].setdefault('symbols',[]).append({'name':name,'line':matches[0].lineno})
    exec(compile(ast.Module(body=selected,type_ignores=[]),str(p),'exec'),namespace)
    return namespace
