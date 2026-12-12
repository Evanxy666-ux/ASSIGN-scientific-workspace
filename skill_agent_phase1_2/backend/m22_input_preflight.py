"""Read-only preview of an original Standard input in the native result import workflow."""
import re
from pathlib import PurePosixPath

from .m2_packages import registered_standard_input
from ..scientific import m2_prediction_package as package
from ..scientific.m2_boltz_yaml import SCHEMA, load_sequences
from ..scientific.m2_uploads import strict_json


def validate_members(files, manifest):
    expected = manifest.get("member_hashes")
    if not isinstance(expected, dict) or set(expected) != set(files) - {"manifest.json", "checksums.sha256"}:
        raise ValueError("PREDICTION_PACKAGE_MEMBER_MISMATCH")
    observed = {name: package.fingerprint(blob) for name, blob in files.items() if name != "checksums.sha256"}
    if any(observed[name] != h for name, h in expected.items()):
        raise ValueError("PREDICTION_PACKAGE_MEMBER_MISMATCH")
    checksums = "".join(f"{h}  {name}\n" for name, h in sorted(observed.items())).encode("utf-8")
    if files.get("checksums.sha256") != checksums:
        raise ValueError("PREDICTION_PACKAGE_CHECKSUM_MISMATCH")


def input_preview(conn, rid, files):
    """Return None for result bundles so existing native parser handles every result member."""
    if len(files) == 1:
        name = next(iter(files))
        if not name.lower().endswith((".yaml", ".yml")):
            return None
        manifest = None
    else:
        if "manifest.json" not in files or "input.yaml" not in files:
            return None
        manifest = strict_json(files["manifest.json"])
        if not isinstance(manifest, dict) or manifest.get("schema") != package.VERSION:
            return None
        if any(re.fullmatch(r"(?:affinity_.+\.json|.+_model_\d+\.(?:cif|json|npz))", PurePosixPath(n).name)
               for n in files):
            return None
        if manifest.get("protocol") != "STANDARD":
            raise ValueError("SELECT_STANDARD_NATIVE_INPUT")
        if manifest.get("research_id") != str(rid):
            raise ValueError("PREDICTION_RESEARCH_SCOPE_MISMATCH")
        name = "input.yaml"
        validate_members(files, manifest)

    fields = load_sequences(files[name])
    sha = package.fingerprint(files[name])
    sequence_hash = package.fingerprint(fields["sequence"].encode())
    spec = registered_standard_input(conn, rid, sha,
                                     manifest_sha256=package.fingerprint(files["manifest.json"]) if manifest else None)
    if spec and (spec["smiles"] != fields["smiles"] or spec["sequence_sha256"] != sequence_hash):
        raise ValueError("REGISTERED_PACKAGE_IDENTITY_CONFLICT")
    if manifest:
        if not spec or manifest["member_hashes"] != spec["member_hashes"]:
            raise ValueError("REGISTERED_PACKAGE_CONTENT_CONFLICT")
        msa = fields["msa"]
        if msa and msa != "empty":
            if msa not in files:
                raise ValueError("PREDICTION_PACKAGE_MSA_MISSING")
            package.validate_msa(files[msa], fields["sequence"])
        for template in fields["templates"]:
            if template["cif"] not in files:
                raise ValueError("PREDICTION_PACKAGE_TEMPLATE_MISSING")
            package.validate_template(files[template["cif"]], template["template_id"], fields["sequence"])
    return {
        "kind": "boltz_native", "input_validation_only": True, "research_id": str(rid), "run_count": 0,
        "schema": SCHEMA, "input_yaml_sha256": sha, "sequence_sha256": sequence_hash,
        "original_member_sha256": {n: package.fingerprint(b) for n, b in files.items()},
        "protein_chain": fields["protein_chain"], "ligand_chain": fields["ligand_chain"],
        "affinity_requested": fields["affinity_requested"],
        "input_binding": "REGISTERED_SPECIFICATION" if spec else "NO_REGISTERED_SPECIFICATION",
        "specification": ({k: spec[k] for k in ("package_id", "package_sha256", "specification_sha256",
                          "molecule_id", "full_inchikey", "role", "construct_id", "requested_seed")} if spec else None),
        "output_evidence": "AWAITING_EXTERNAL_RESULT",
    }
