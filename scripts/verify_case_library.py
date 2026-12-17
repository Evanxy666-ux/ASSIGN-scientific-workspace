"""Offline integrity check for the installed read-only case library."""
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from skill_agent_phase1_2.backend import case_library as cases


def main():
    root, entries = cases.catalog()
    expected = {root / "catalog.json"}
    verified = []
    for entry in entries:
        directory, card = cases.record(entry.summary.id)
        expected.add(directory / "case.json")
        for asset in card.assets:
            path = directory / (asset.key + "." + asset.extension)
            cases.read_bound(directory, path, asset.sha256, asset.size, asset.size)
            expected.add(path)
        verified.append({"id": card.summary.id, "assets": len(card.assets)})
    actual = {p for p in root.rglob("*") if p.is_file() or p.is_symlink()}
    if expected != actual:
        raise ValueError("Case library contains missing or unlisted files")
    print(json.dumps({"status": "PASS", "catalog_sha256": hashlib.sha256(
        (root / "catalog.json").read_bytes()).hexdigest(), "verified": verified}))


if __name__ == "__main__":
    main()
