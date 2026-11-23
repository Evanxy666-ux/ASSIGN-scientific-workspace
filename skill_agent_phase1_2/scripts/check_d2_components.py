"""Verify an operator-supplied D2 component tree without importing its code."""
import argparse
import ast
import hashlib
import json
from pathlib import Path


def constants(path, names):
    values = {}
    for node in ast.parse(path.read_text(encoding="utf-8-sig")).body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            name = getattr(node.targets[0], "id", None)
            if name in names:
                values[name] = ast.literal_eval(node.value)
    if set(values) != names:
        raise ValueError("Installed adapter lacks the expected frozen component inventory")
    return values


def check(package):
    science = Path(__file__).resolve().parents[1] / "scientific"
    remote = constants(science / "remote_boltz_wrapper.py", {"CORE", "CORE_HASHES", "V2_HELPER_HASHES"})
    local = constants(science / "new_output_evidence.py", {"QC_SOURCES"})
    expected = dict(remote["V2_HELPER_HASHES"])
    for key, name in remote["CORE"].items():
        expected["02_protocol_d_overlay/" + name] = remote["CORE_HASHES"][key]
    for name, digest in local["QC_SOURCES"].items():
        expected["07_qc/" + name] = digest
    root = package.resolve(strict=True)
    if not root.is_dir():
        raise ValueError("A D2 package directory is required")
    rows = []
    for name, digest in sorted(expected.items()):
        path = root / name
        observed = None
        if path.resolve() != path:
            status = "INDIRECT_PATH"
        elif not path.is_file():
            status = "MISSING"
        elif path.stat().st_size > 16 * 1024 * 1024:
            status = "SIZE_LIMIT"
        else:
            observed = hashlib.sha256(path.read_bytes()).hexdigest()
            status = "MATCH" if observed == digest else "MISMATCH"
        rows.append({"path": name, "expected_sha256": digest, "observed_sha256": observed, "status": status})
    return {"schema": "D2ComponentCheck.v1", "components": rows, "matched": all(r["status"] == "MATCH" for r in rows)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path, help="Directory containing 01_source_baseline, 02_protocol_d_overlay and 07_qc")
    result = check(parser.parse_args().package)
    print(json.dumps(result, indent=2))
    raise SystemExit(0 if result["matched"] else 1)
