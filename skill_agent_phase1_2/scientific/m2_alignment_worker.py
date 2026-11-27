"""Bounded, CPU-only subprocess for one registered shared coordinate frame."""
import json
import sys
from pathlib import Path

from .geometry_worker import limit_memory


def main():
    from .m2_alignment import analysis, prepared
    limit_memory()
    folder = Path(sys.argv[1])
    job = json.loads((folder / "job.json").read_bytes())
    structures, ligands = {}, {}
    for key, contract in job["members"].items():
        structures[key] = prepared((folder / (key + ".src")).read_bytes(), contract)
        if job["spatial"]:
            ligands[key] = (folder / (key + ".sdf")).read_bytes()
    result, coordinates = analysis(structures, job["anchor_id"], job["mode"], job["region_source"],
                                   job["spatial"], job["edges"], ligands)
    for key, raw in coordinates.items():
        if len(raw) > 16 * 1024**2:
            raise ValueError("TRANSFORMED_COORDINATE_LIMIT")
        (folder / (key + ".cif")).write_bytes(raw)
    raw=json.dumps(result,allow_nan=False,separators=(",",":")).encode()
    if len(raw)>16 * 1024**2:
        raise ValueError("ALIGNMENT_RESULT_SIZE_LIMIT")
    (folder/"result.json").write_bytes(raw)


if __name__ == "__main__":
    try:
        main()
    except (MemoryError, ValueError, KeyError, IndexError, OSError) as exc:
        reason=str(exc)
        print(reason if reason.isascii() and reason.isupper() and reason.replace("_","").isalnum() else "ALIGNMENT_INPUT_OR_RESOURCE_LIMIT",file=sys.stderr)
        sys.exit(1)

