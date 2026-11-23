"""Frozen D2 source and scientific protocol checks. Never imports legacy mains."""
import json
import ast
import math
import shlex
import struct
import zipfile
from pathlib import Path
from .construct_planner import load_policy
from .contracts import ScientificProtocolSpec, ScientificError, digest, file_hash, is_sha256


def _numeric_npz(path, names):
    """Read bounded numeric NPY arrays without NumPy or pickle. No extraction."""
    result = {}
    with zipfile.ZipFile(path) as archive:
        for name in names:
            member = archive.getinfo(name + ".npy")
            if member.file_size > 64 * 1024 * 1024:
                raise ScientificError("INPUT_SCHEMA_ERROR", "Numeric trace member exceeds audit limit")
            data = archive.read(member)
            if data[:6] != b"\x93NUMPY" or data[6:8] not in (b"\x01\x00", b"\x02\x00"):
                raise ScientificError("INPUT_SCHEMA_ERROR", "Unsupported numeric NPY format")
            length_size = 2 if data[6] == 1 else 4
            offset = 8 + length_size
            size = int.from_bytes(data[8:offset], "little")
            header = ast.literal_eval(data[offset:offset+size].decode("latin1"))
            formats = {"<f4": "f", "<f8": "d", "<i8": "q", "<i4": "i", "<u8": "Q", "<u4": "I", "|u1": "B", "|b1": "?"}
            if header.get("fortran_order") or header.get("descr") not in formats:
                raise ScientificError("INPUT_SCHEMA_ERROR", "Only C-order numeric trace arrays are accepted; no pickle")
            shape = header["shape"]
            if any(type(v) is not int or v < 0 for v in shape):
                raise ScientificError("INPUT_SCHEMA_ERROR", "Invalid numeric trace shape")
            fmt = "<" + formats[header["descr"]]
            payload = data[offset+size:]
            if len(payload) != math.prod(shape) * struct.calcsize(fmt):
                raise ScientificError("INPUT_SCHEMA_ERROR", "Numeric trace byte/shape mismatch")
            result[name] = {"shape": shape, "values": tuple(v[0] for v in struct.iter_unpack(fmt, payload))}
    return result


def audit_historical_trace_arrays(directory, mapping, *, qc_path=None):
    """Recheck actual feature atom identities and selected coordinates offline.

    The source CIF supplies residue/atom identity only. Its coordinates are never
    used for the selected pose. This does not recompute stereo or Boltz outputs.
    """
    from .residue_mapping import one_letter, validate_mapping
    directory = Path(directory)
    validate_mapping(mapping)
    report = audit_historical_trace(directory, qc_path=qc_path)
    qc = json.loads(_qc_file(directory,qc_path).read_text(encoding='utf8'))
    names = ("ref_atom_name_chars", "ref_element", "atom_pad_mask", "atom_to_token", "affinity_token_mask", "token_pad_mask", "asym_id", "residue_index", "mol_type")
    arrays = _numeric_npz(directory / "mapping_features.npz", names)
    coordinates = _numeric_npz(directory / "selected_affinity_sample.npz", ("coords",))["coords"]
    values = lambda name: arrays[name]["values"]
    pad, token_pad = values("atom_pad_mask"), values("token_pad_mask")
    real = sum(v == 1 for v in pad)
    real_tokens = sum(v == 1 for v in token_pad)
    if tuple(pad) != (1.0,)*real + (0.0,)*(len(pad)-real) or tuple(token_pad) != (1.0,)*real_tokens + (0.0,)*(len(token_pad)-real_tokens):
        raise ScientificError("D2_CONSTRAINT_FAILURE", "Trace padding is not contiguous binary real/padding")
    if coordinates["shape"] != (1, 1, len(pad), 3) or any(not math.isfinite(v) for v in coordinates["values"][:real*3]):
        raise ScientificError("STRUCTURE_QC_FAILURE", "Selected coordinates shape or finiteness invalid")
    expected_shapes = {"ref_atom_name_chars": (1, len(pad), 4, 64), "ref_element": (1, len(pad), 128), "atom_to_token": (1, len(pad), len(token_pad))}
    if any(arrays[name]["shape"] != shape for name, shape in expected_shapes.items()):
        raise ScientificError("D2_CONSTRAINT_FAILURE", "Trace identity feature shapes differ from frozen encoding")
    cif_files = list(directory.glob("*_model_0.cif"))
    if len(cif_files) != 1:
        raise ScientificError("RESIDUE_MAPPING_FAILURE", "Historical structure identity file is ambiguous")
    headers, source = [], {}
    for line in cif_files[0].read_text().splitlines():
        if line.startswith("_atom_site."):
            headers.append(line.strip().split(".", 1)[1])
        elif line.startswith(("ATOM ", "HETATM ")):
            fields = shlex.split(line)
            if len(fields) != len(headers):
                raise ScientificError("INPUT_SCHEMA_ERROR", "Unexpected historical atom-site row")
            atom = dict(zip(headers, fields))
            key = (atom["auth_asym_id"], int(atom["auth_seq_id"]), atom["label_atom_id"])
            if key in source or atom["pdbx_PDB_ins_code"] not in {".", "?"} or atom["pdbx_PDB_model_num"] != "1":
                raise ScientificError("RESIDUE_MAPPING_FAILURE", "Historical atom identity is not unique single-model/no-insertion")
            source[key] = atom
    by_input = {r["construct_position"]: r for r in mapping.rows}
    element_numbers = {"H": 1, "C": 6, "N": 7, "O": 8, "F": 9, "P": 15, "S": 16, "CL": 17, "BR": 35, "I": 53}
    def one_hot(values_, name):
        if any(v not in (0, 1) for v in values_) or sum(values_) != 1:
            raise ScientificError("D2_CONSTRAINT_FAILURE", "Non-one-hot identity encoding", feature=name)
        return values_.index(1)
    decoded_names, protein_coverage, ligand_indices = [], set(), []
    for index in range(real):
        name_values = values("ref_atom_name_chars")[index*256:(index+1)*256]
        name = "".join(chr(one_hot(name_values[j*64:(j+1)*64], "atom_name")+32) for j in range(4)).rstrip()
        decoded_names.append(name)
        element = one_hot(values("ref_element")[index*128:(index+1)*128], "element")
        token = one_hot(values("atom_to_token")[index*len(token_pad):(index+1)*len(token_pad)], "atom_to_token")
        if token >= real_tokens:
            raise ScientificError("D2_CONSTRAINT_FAILURE", "Atom points to padding token")
        asym, local, mol_type = values("asym_id")[token], values("residue_index")[token]+1, values("mol_type")[token]
        if asym == 0 and mol_type == 0 and values("affinity_token_mask")[token] == 0:
            chain = "A"
            if local not in by_input:
                raise ScientificError("RESIDUE_MAPPING_FAILURE", "Trace protein token outside construct")
            protein_coverage.add(by_input[local]["canonical_position"])
        elif asym == 1 and values("affinity_token_mask")[token] == 1:
            chain = "B"
            ligand_indices.append(index)
        else:
            raise ScientificError("RESIDUE_MAPPING_FAILURE", "Historical trace chain/mol-type identity unexpected")
        atom = source.get((chain, local, name))
        if atom is None or element_numbers.get(atom["type_symbol"].upper()) != element:
            raise ScientificError("D2_CONSTRAINT_FAILURE", "Trace atom does not roundtrip to structure identity", atom=index)
        if chain == "A" and one_letter(atom["label_comp_id"]) != by_input[local]["aa"]:
            raise ScientificError("RESIDUE_MAPPING_FAILURE", "Actual trace protein amino acid differs from canonical construct")
    expected_indices = qc["input_to_trace_atom_indices"]
    if ligand_indices != expected_indices or [decoded_names[i] for i in expected_indices] != qc["input_to_atom_names"]:
        raise ScientificError("STEREO_MISMATCH", "Actual selected ligand atom order differs from frozen QC mapping")
    return {"mode": "HISTORICAL_READ_ONLY_REGRESSION", "status": "PASS", "actual_trace_atom_identity": "PASS", "real_atoms": real, "real_tokens": real_tokens,
            "ligand_atoms": len(ligand_indices), "protein_coverage_count": len(protein_coverage), "protein_coverage_canonical": sorted(protein_coverage),
            "missing_anchors": [a["canonical"] for a in load_policy()["anchors"] if a["canonical"] not in protein_coverage],
            "selected_coordinates_finite": True, "selected_coordinate_sha256": report["selected_coordinate_hash"],
            "source_identity_cif_sha256": file_hash(cif_files[0]), "geometry_scope": "FINITE_COORDINATES_ONLY", "stereo_recomputed": False,
            "new_prediction_performed": False, "coordinates_spliced": False}


def frozen_protocol(weights=None):
    p = load_policy()["protocol"]
    return ScientificProtocolSpec(p["protocol_id"], {**p["model"], "weights": weights or {}}, p["source_hashes"], p["structure"], p["affinity"], p["msa"], p["templates"], p["constraints"], p["selection"])


def validate_protocol(actual, expected=None):
    actual = actual.to_dict() if hasattr(actual, "to_dict") else actual
    expected = expected or frozen_protocol(actual.get("model", {}).get("weights")).to_dict()
    def differences(a, b, path=""):
        result = []
        if isinstance(b, dict):
            if not isinstance(a, dict):
                return [path]
            result.extend(f"{path}.{k}".strip(".") for k in a.keys() - b.keys())
            for k, v in b.items():
                result.extend(differences(a.get(k), v, f"{path}.{k}".strip(".")))
        elif a != b:
            result.append(path)
        return result
    changed = differences(actual, expected)
    if changed:
        raise ScientificError("PROTOCOL_MISMATCH", "Actual scientific parameters differ from approved protocol", fields=changed)
    return {"status": "PASS", "protocol_sha256": digest(actual)}


def verify_source_files(source_files, expected_hashes):
    if set(source_files) != set(expected_hashes):
        raise ScientificError("PROTOCOL_MISMATCH", "Incomplete D2 source manifest")
    checked = []
    for name, path in source_files.items():
        actual = file_hash(path)
        if actual != expected_hashes[name]:
            raise ScientificError("PROTOCOL_MISMATCH", "D2 source hash drift", source=name)
        checked.append({"source": name, "sha256": actual})
    return {"status": "PASS", "sources": checked, "legacy_module_imported": False}


def verify_trace_binding(trace, expected_binding, payload_root=None, *, require_all_payloads=True):
    binding = trace.get("d2_binding", {})
    if binding != expected_binding:
        raise ScientificError("PROTOCOL_MISMATCH", "Trace scientific identity binding differs from expected")
    if trace.get("job_id") != binding.get("job_id") or str(trace.get("cli", {}).get("seed")) != str(binding.get("seed")):
        raise ScientificError("PROTOCOL_MISMATCH", "Trace job/seed inconsistent")
    if binding.get("source_hashes") != load_policy()["protocol"]["source_hashes"]:
        raise ScientificError("PROTOCOL_MISMATCH", "Trace D2 core is not frozen version")
    if any(not is_sha256(h) for h in binding.get("input_hashes", {}).values()):
        raise ScientificError("PROTOCOL_MISMATCH", "Trace input hashes invalid")
    available, missing = [], []
    if payload_root is not None:
        root = Path(payload_root).resolve()
        for name, item in trace.get("payloads", {}).items():
            path = (root / name).resolve()
            if not path.is_relative_to(root):
                raise ScientificError("PROTOCOL_MISMATCH", "Trace payload path escaped evidence directory")
            if not path.is_file():
                missing.append(name)
                continue
            if file_hash(path) != item["sha256"] or path.stat().st_size != item["size_bytes"]:
                raise ScientificError("PROTOCOL_MISMATCH", "Trace payload hash/size mismatch", payload=name)
            available.append(name)
    if require_all_payloads and (payload_root is None or missing or not trace.get("payloads")):
        raise ScientificError("AFFINITY_OUTPUT_INVALID", "Trace payload evidence incomplete", missing=missing)
    return {"status": "PASS" if not missing and payload_root is not None else "PARTIAL", "binding": "PASS", "verified_payloads": available, "missing_payloads": missing,
            "scientific_status": "NOT_EVALUATED", "scope": "IDENTITY_AND_BYTES_ONLY"}


def _qc_file(directory,qc_path):
    directory=Path(directory).resolve()
    path=Path(qc_path).resolve() if qc_path is not None else directory/'JOB_QC.json'
    if path.parent!=directory:raise ScientificError('PROTOCOL_MISMATCH','Historical QC must belong to the bound trace directory')
    return path


def audit_historical_trace(directory, *, qc_path=None):
    """Read-only regression audit, explicitly not a new scientific calculation."""
    directory = Path(directory)
    trace = json.loads((directory / "affinity_trace_manifest.json").read_text())
    qc = json.loads(_qc_file(directory,qc_path).read_text(encoding='utf8'))
    remap = json.loads((directory / "D2_REMAP_PROVENANCE.json").read_text())
    binding = qc["d2_job_evidence"]["binding"]
    report = verify_trace_binding(trace, binding, directory, require_all_payloads=False)
    if file_hash(directory / "affinity_trace_manifest.json") != qc["trace_manifest_sha256"]:
        raise ScientificError("PROTOCOL_MISMATCH", "Historical QC references a different trace")
    if remap["binding"] != binding or file_hash(directory / "D2_REMAP_PROVENANCE.json") != qc["d2_job_evidence"]["remap_provenance_sha256"]:
        raise ScientificError("D2_CONSTRAINT_FAILURE", "Historical remap evidence identity mismatch")
    for name, item in remap["constraints"].items():
        if item["status"] not in {"PASS", "NOT_APPLICABLE"} or not item["identity_match"] or not item["cardinality_preserved"]:
            raise ScientificError("D2_CONSTRAINT_FAILURE", "Historical remap failed", field=name)
    if remap["non_index_feature_hash_before"] != remap["non_index_feature_hash_after"] or remap["observer_rng_calls"] != 0:
        raise ScientificError("PROTOCOL_MISMATCH", "Historical observer changed features/RNG")
    samples = qc["all_samples"]
    best = max(range(len(samples)), key=lambda i: samples[i]["iptm"])
    if qc["selected_index"] != best or sum(bool(s["selected"]) for s in samples) != 1 or not samples[best]["selected"]:
        raise ScientificError("AFFINITY_OUTPUT_INVALID", "Historical selected sample disagrees with iPTM")
    if file_hash(directory / "authority.sdf") != binding["input_hashes"]["sdf_hash"]:
        raise ScientificError("STEREO_MISMATCH", "Historical authority SDF mismatch")
    return {**report, "mode": "HISTORICAL_READ_ONLY_REGRESSION", "new_prediction_performed": False,
            "selected_index": best, "historical_qc_status": qc["qc_status"], "qc_recomputed": False,
            "geometry_scope": qc["structure_scope"], "selected_coordinate_hash": trace["payloads"]["selected_affinity_sample.npz"]["sha256"],
            "head_coordinate_hashes": [trace["payloads"][f"head{i}_input.npz"]["sha256"] for i in (1, 2)],
            "remap_constraints": remap["constraints"], "input_to_trace_atom_count": len(qc["input_to_trace_atom_indices"])}
