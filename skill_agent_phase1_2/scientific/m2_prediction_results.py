"""Pure, bounded readers for external prediction artifacts. Never load Python objects."""
import ast
import csv
import hashlib
import io
import json
import math
import re
import struct
import zipfile
from pathlib import PurePosixPath
from statistics import median

from .experimental_cif import read_categories
from .selected_pose import select_sample


def require(condition, code):
    if not condition:
        raise ValueError(code)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def json_doc(data):
    from .m2_uploads import strict_json
    return strict_json(data)


def csv_row(raw):
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline=""))
    require(reader.fieldnames and len(set(reader.fieldnames)) == len(reader.fieldnames), "SOURCE_COLUMNS_INVALID")
    row = next(reader, None)
    require(row is not None and next(reader, None) is None, "SINGLE_SOURCE_RECORD_REQUIRED")
    return row


def fasta(data):
    lines = data.decode("ascii").splitlines()
    require(lines and lines[0].startswith(">") and not any(s.startswith(">") for s in lines[1:]), "SINGLE_FASTA_REQUIRED")
    seq = "".join(s.strip() for s in lines[1:])
    require(re.fullmatch("[ACDEFGHIKLMNPQRSTVWYXBZUO]{1,20000}", seq), "PROTEIN_SEQUENCE_INVALID")
    return seq


def number(x):
    require(type(x) in (float, int) and math.isfinite(x), "NONFINITE_OR_INVALID_PREDICTION")
    return x


def affinity(raw, version):
    fields = {}
    for name in ("affinity_pred_value", "affinity_probability_binary"):
        for suffix in ("", "1", "2"):
            key = name + suffix
            if key in raw:
                v = fields[key] = number(raw[key])
                if "probability" in key:
                    require(0 <= v <= 1, "INVALID_BINDER_PROBABILITY")
    out = {"raw": fields, "units": None, "ic50_like_um": None, "ic50_like_nm": None, "pic50_like": None}
    if "affinity_pred_value" in fields and version == "2.2.1":
        y = fields["affinity_pred_value"]
        require(-300 <= y <= 300, "PREDICTED_CONCENTRATION_OUT_OF_RANGE")
        out.update(units="PREDICTED_IC50_LIKE", ic50_like_um=10.0 ** y, ic50_like_nm=10.0 ** (y + 3), pic50_like=6 - y)
    return out


def opaque_item_size(descr):
    """Measure fixed-width records without loading object payloads."""
    if isinstance(descr, str):
        if re.fullmatch(r"[|<>=]O(?:[48])?", descr):
            return None
        match = re.fullmatch(r"[|<>=]([biufcSUV])(\d{1,8})", descr)
        require(match is not None, "UNSUPPORTED_ARRAY_DTYPE")
        kind, length = match.groups()
        return int(length) * (4 if kind == "U" else 1)
    require(isinstance(descr, list) and 0 < len(descr) <= 128, "UNSUPPORTED_ARRAY_DTYPE")
    size = 0
    objects = False
    names = set()
    for field in descr:
        require(isinstance(field, tuple) and len(field) in (2, 3)
                and isinstance(field[0], str) and (not field[0] or field[0] not in names), "UNSUPPORTED_ARRAY_DTYPE")
        names.add(field[0])
        dims = field[2] if len(field) == 3 else ()
        require(isinstance(dims, tuple) and len(dims) <= 7 and all(type(n) is int and 0 < n <= 2_000_000 for n in dims),
                "INVALID_ARRAY_SHAPE")
        width = opaque_item_size(field[1])
        if width is None:
            objects = True
        else:
            size += width * math.prod(dims)
    return None if objects else size


def read_arrays(raw, remaining, retain=(), *, allow_opaque=False):
    """Check NPY headers, exact numeric storage, finiteness and cumulative expanded size."""
    out = {}
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        infos = archive.infolist()
        require(0 < len(infos) <= 96, "ARRAY_COUNT_LIMIT")
        require(sum(i.file_size for i in infos) <= remaining[0], "ARRAY_EXPANSION_LIMIT")
        for i in infos:
            require(re.fullmatch(r"[A-Za-z0-9_]+\.npy", i.filename) and i.filename[:-4] not in out and 0 < i.file_size <= 128*1024**2, "INVALID_NPZ_MEMBER")
            remaining[0] -= i.file_size
            data = archive.read(i)
            require(data[:6] == b"\x93NUMPY" and data[6:8] in (b"\x01\0", b"\x02\0", b"\x03\0"), "INVALID_NPY_MAGIC")
            n = 2 if data[6] == 1 else 4
            header_len = int.from_bytes(data[8:8+n], "little")
            require(0 < header_len <= 4096, "ARRAY_HEADER_LIMIT")
            start = 8+n+header_len
            h = ast.literal_eval(data[8+n:start].decode("ascii"))
            require(isinstance(h, dict) and set(h) == {"descr", "fortran_order", "shape"} and h["fortran_order"] is False, "UNSUPPORTED_ARRAY_HEADER")
            shape = h["shape"]
            require(isinstance(shape, tuple) and len(shape) <= 7 and all(type(k) is int and (0 if allow_opaque else 1) <= k <= 2000000 for k in shape), "INVALID_ARRAY_SHAPE")
            dtype = h["descr"]
            if allow_opaque and (isinstance(dtype, list) or isinstance(dtype, str) and re.fullmatch(r"[|<>=]O(?:[48])?", dtype)):
                width = opaque_item_size(dtype)
                require(start <= len(data) and (start < len(data) if width is None else
                        start + math.prod(shape) * width == len(data)), "ARRAY_LENGTH_MISMATCH")
                out[i.filename[:-4]] = (shape, "RAW_ONLY", None)
                continue
            require(isinstance(dtype, str) and re.fullmatch(r"[<|]([iu][1248]|f[248]|b1)", dtype), "NON_NUMERIC_OR_UNSUPPORTED_ARRAY")
            size = int(dtype[-1])
            require(start + math.prod(shape)*size == len(data), "ARRAY_LENGTH_MISMATCH")
            body = memoryview(data)[start:]
            if dtype[1] == "f":
                fmt = {2:"e", 4:"f", 8:"d"}[size]
                require(all(math.isfinite(v[0]) for v in struct.iter_unpack("<"+fmt, body)), "NONFINITE_ARRAY")
            # Retain coordinates only. Other arrays have been validated and remain in the immutable asset.
            out[i.filename[:-4]] = (shape, dtype, body if i.filename == "coords.npy" or i.filename[:-4] in retain else None)
    return out


def sequence_fields(raw):
    """Read the version-1 block-form Boltz protein/ligand sequences without executing YAML."""
    from .m2_boltz_yaml import load_sequences
    return load_sequences(raw)


def summarizes(runs):
    groups = {}
    for r in runs:
        groups.setdefault((r.get("full_inchikey"), r.get("sequence_sha256"), r["comparison_protocol"]), []).append(r)
    totals = []
    for (key, sequence, protocol), rows in groups.items():
        values = {}
        for r in rows:
            if r.get("seed") is not None and r["affinity"].get("ic50_like_nm") is not None:
                values.setdefault(r["seed"], []).append(r["affinity"]["ic50_like_nm"])
        unique = {s:v[0] for s,v in values.items() if len(v)==1}
        data = list(unique.values())
        totals.append({"full_inchikey":key,"sequence_sha256":sequence,"comparison_protocol":protocol,
                       "valid_seed_count":len(data),"seeds":sorted(unique),"ambiguous_seeds":sorted(set(values)-set(unique)),
                       "default_structure_seed":17,"median_ic50_like_nm":median(data) if data else None,
                       "minimum_ic50_like_nm":min(data) if data else None,"maximum_ic50_like_nm":max(data) if data else None,
                       "missing_registered_seeds":[r["seed"] for r in rows if r.get("seed") is not None and r["affinity"].get("ic50_like_nm") is None]})
    return totals


def finite_confidence(value):
    if isinstance(value, dict):
        return {k:finite_confidence(v) for k,v in value.items()}
    if isinstance(value, list):
        return [finite_confidence(v) for v in value]
    return number(value)


def file_ref(files, name):
    require(isinstance(name,str) and name in files, "IMPORT_FILE_NOT_PRESENT")
    return files[name]



def native_device_and_chemistry(files, context, evidence):
    """Verify optional fields of an existing reviewed v2 receipt, without granting trust to assertions."""
    if evidence.get("status") != "INDEPENDENTLY_REVIEWED":
        return
    receipt = json_doc(files[context["runtime_receipt_member"]])
    chemical = receipt.get("pose_chemistry_sha256")
    if chemical is not None:
        require(isinstance(chemical, dict) and 0 < len(chemical) <= 128 and all(
                re.fullmatch(r"0|[1-9][0-9]{0,2}", k) and int(k) < 128 and isinstance(v, str)
                and re.fullmatch("[0-9a-f]{64}",v) for k,v in chemical.items()), "NATIVE_CHEM_REVIEWED_MAP_INVALID")
        evidence["pose_chemistry_sha256"] = chemical
    device = receipt.get("execution_device")
    witness = receipt.get("device_evidence")
    if device is None and witness is None:
        return
    require(device in ("CPU", "GPU") and isinstance(witness, dict), "NATIVE_DEVICE_EVIDENCE_REQUIRED")
    member = witness.get("member")
    require(isinstance(member,str) and member in files and 0 < len(files[member]) <= 128*1024
            and sha(files[member]) == witness.get("sha256") and member != context["runtime_receipt_member"],
            "NATIVE_DEVICE_EVIDENCE_REQUIRED")
    observed = json_doc(files[member])
    require(isinstance(observed,dict) and observed.get("schema") == "assign.native-device-witness.v1"
            and observed.get("execution_device") == device and observed.get("run_id") == evidence["run_id"]
            and observed.get("attempt_id") == evidence["attempt_id"]
            and observed.get("input_yaml_sha256") == evidence["input_yaml_sha256"]
            and observed.get("output_hashes") == evidence["output_hashes"], "NATIVE_DEVICE_WITNESS_SCOPE_MISMATCH")
    # An allocation or a self-declared device name cannot establish where inference actually ran.
    log = observed.get("process_log_member")
    require(observed.get("observation") == "MODEL_EXECUTION_DEVICE" and isinstance(log, str)
            and log not in {member,context["runtime_receipt_member"]} and log in files
            and 0 < len(files[log]) <= 2*1024*1024 and observed.get("process_log_sha256") == sha(files[log])
            and type(observed.get("pid")) is int and observed["pid"] > 0,
            "NATIVE_DEVICE_PROCESS_EVIDENCE_REQUIRED")
    if "standard_observation_version" in observed:
        from .m22_standard_witness_validation import verify_standard_observations
        completion_member = observed.get("completion_member")
        require(observed["standard_observation_version"] == 2 and device == "GPU"
                and isinstance(completion_member, str) and completion_member in files
                and completion_member not in {member, log, receipt["trace_member"], context["runtime_receipt_member"]}
                and 0 < len(files[completion_member]) <= 16000
                and sha(files[completion_member]) == observed.get("completion_sha256"),
                "STANDARD_COMPLETION_EVIDENCE_REQUIRED")
        verify_standard_observations(receipt, json_doc(files[receipt["trace_member"]]), observed,
                                     json_doc(files[log]), json_doc(files[completion_member]))
        evidence["standard_witness_verified"] = True
    evidence.update(execution_device=device, device_evidence_sha256=witness["sha256"],
                    device_process_log_sha256=observed["process_log_sha256"])


def parse_native(files, context, budget, *, research_id=None, reviewed_receipts=(), managed_pre_affinity=False):
    docs = context.get("source_records", {})
    job = context.get("job_id")
    yaml_names = [k for k in files if k.lower().endswith((".yaml",".yml"))]
    require(len(yaml_names) <= 1, "SELECT_ONE_NATIVE_JOB")
    yaml = sequence_fields(files[yaml_names[0]]) if yaml_names else None
    if not job and yaml_names:
        job = PurePosixPath(yaml_names[0]).stem
    names = [PurePosixPath(k).name for k in files]
    if not job:
        candidates = {s[9:-5] for s in names if s.startswith("affinity_") and s.endswith(".json")}
        candidates.update(m[1] for s in names if (m:=re.fullmatch(r"(.+)_model_\d+\.cif", s)))
        require(len(candidates)==1, "NATIVE_JOB_SELECTION_REQUIRED")
        job = candidates.pop()
    require(isinstance(job,str) and 0 < len(job)<=220 and "/" not in job and "\\" not in job, "INVALID_NATIVE_JOB")
    accession, species = context.get("accession"), context.get("species")
    sequence = yaml["sequence"] if yaml else None
    seq_hash = sha(sequence.encode()) if sequence else None
    key = None
    requested_version = None
    version = None
    start = None
    if docs:
        record = {k:csv_row(file_ref(files,v["member"])) for k,v in docs.items()}
        j,p,s = (record[k] for k in ("job","pair","sequence"))
        require(yaml and j["job_id"] == job and j["pair_id"] == p["pair_id"] and j["uniprot_accession"]==p["uniprot_accession"]==s["uniprot_accession"]==accession, "NATIVE_SOURCE_SCOPE_MISMATCH")
        full = fasta(file_ref(files,context["full_sequence"]))
        start,end=int(j["fragment_start"]),int(j["fragment_end"])
        require(1<=start<=end<=len(full) and full[start-1:end]==sequence and sha(full.encode())==p["protein_sequence_sha256"]==s["sequence_sha256"],"NATIVE_CONSTRUCT_IDENTITY_MISMATCH")
        require(j["input_yaml_sha256"]==sha(files[yaml_names[0]]) and seq_hash==j["fragment_sequence_sha256"] and p["ligand_smiles"]==yaml["smiles"] and s["organism"]==species, "NATIVE_INPUT_SCOPE_MISMATCH")
        key,requested_version=p["ligand_inchikey"],j["requested_boltz_version"]
    models, scores, arrays = {},{},{}
    raw_only = {}
    raw_affinity={}
    hashes={}
    for name,blob in files.items():
        base=PurePosixPath(name).name
        if base=="affinity_"+job+".json":
            require("affinity" not in hashes,"DUPLICATE_NATIVE_OUTPUT")
            raw_affinity=json_doc(blob); hashes["affinity"]=sha(blob)
        elif (match:=re.fullmatch(r"(confidence_|plddt_|pae_|pde_)?"+re.escape(job)+r"_model_(\d+)\.(json|npz|cif)",base)):
            label=match[1][:-1] if match[1] else "coordinates"
            idx=int(match[2])
            expected={"coordinates":"cif","confidence":"json","pae":"npz","pde":"npz","plddt":"npz"}
            require(idx < 128 and match[3]==expected[label] and f"{label}_{idx}" not in hashes,"NATIVE_MODEL_LAYOUT_INVALID")
            hashes[f"{label}_{idx}"]=sha(blob)
            if label=="coordinates":
                atoms=read_categories(blob,{"atom_site"}).get("atom_site",[])
                require(bool(atoms) and all(all(math.isfinite(float(a["cartn_"+c])) for c in "xyz") for a in atoms),"INVALID_NATIVE_COORDINATES")
                models[idx]={"sample_index":idx,"coordinates_sha256":sha(blob),"atom_count":len(atoms)}
                if yaml:
                    from .m22_native_geometry import capture
                    try:
                        models[idx]["coordinate_binding"] = capture(atoms, yaml)
                    except (TypeError, KeyError, ValueError) as exc:
                        code = str(exc)
                        models[idx]["coordinate_binding"] = {"restriction": code if re.fullmatch("[A-Z0-9_]{1,96}", code)
                                                             else "NATIVE_MAPPING_EVIDENCE_INCOMPLETE"}
                    from .m1_plip import AA
                    receptor={}
                    for atom in atoms:
                        if atom.get("label_asym_id")==yaml["protein_chain"] and atom.get("group_pdb")=="ATOM":
                            pos=int(atom["label_seq_id"]);aa=AA.get(atom["label_comp_id"])
                            require(0<pos<=len(sequence) and aa==sequence[pos-1],"NATIVE_COORDINATE_SEQUENCE_MISMATCH")
                            receptor[pos]=aa
                    require(receptor and any(a.get("label_asym_id")==yaml["ligand_chain"] and a.get("group_pdb")=="HETATM" for a in atoms),"NATIVE_BINDER_INSTANCE_MISMATCH")
            elif label=="confidence":
                scores[idx]=finite_confidence(json_doc(blob))
            else:
                a=read_arrays(blob,budget)
                arrays[f"{label}_{idx}"]={k:{"shape":list(z[0]),"dtype":z[1]} for k,z in a.items()}
        elif base=="pre_affinity_"+job+".npz":
            require("pre_affinity" not in hashes, "DUPLICATE_NATIVE_OUTPUT")
            managed = managed_pre_affinity and PurePosixPath(name).parts[-3:] == ("predictions", job, base)
            metadata = read_arrays(blob, budget, allow_opaque=managed)
            hashes["pre_affinity"] = sha(blob)
            if any(dtype == "RAW_ONLY" for _, dtype, _ in metadata.values()):
                raw_only[name] = {"sha256": hashes["pre_affinity"], "bytes": len(blob),
                                  "qualification": "RAW_ONLY", "reason": "NON_NUMERIC_OR_UNSUPPORTED_ARRAY"}
        elif base.endswith((".cif",".npz")) or (base.startswith(("affinity_","confidence_")) and base.endswith(".json")):
            raise ValueError("UNBOUND_NATIVE_RESULT_MEMBER")
    from .m22_native_geometry import bound_sdfs
    bound_sdfs(files, context, models)
    require(models or raw_affinity or scores,"NATIVE_RESULT_REQUIRED")
    if yaml_names:hashes["input_yaml"]=sha(files[yaml_names[0]])
    from .m22_native_provenance import read_evidence
    evidence = read_evidence(files, context, job, hashes, research_id=research_id, reviewed=reviewed_receipts)
    native_device_and_chemistry(files, context, evidence)
    version = evidence["verified_model_version"]
    if evidence.get("receipt_sha256"):
        hashes["runtime_receipt"] = evidence["receipt_sha256"]
    return [{"external_job_id":job,"catalog_alias":job,"adapter":"BOLTZ_NATIVE_V1","accession":accession,"species":species,
             "model_version":version,"requested_model_version":requested_version,"version_evidence":"SOURCE_RUNTIME_RECEIPT" if version else "SOURCE_REQUESTED" if docs else "UNKNOWN",
             "canonical_start": start,"sequence_sha256":seq_hash,"sequence":sequence,"full_inchikey":key,
             "smiles":yaml["smiles"] if yaml else None,"seed":evidence["verified_result_seed"],"selected_index":None,
             "requested_seed":evidence["requested_seed"],"executed_seed":evidence["executed_seed"],
             "verified_result_seed":evidence["verified_result_seed"],"execution_evidence":evidence,
             "affinity":affinity(raw_affinity,version),"confidence":{str(k):v for k,v in scores.items()},"confidence_scope":"STRUCTURE_STAGE_SAMPLE","array_schema":arrays,
             "poses":[dict(v,layer="STRUCTURE_STAGE",affinity_association="RUN_ONLY") for _,v in sorted(models.items())],
             **({"raw_only_attachments": raw_only} if raw_only else {}),
             "artifacts":hashes,"provenance":"ORIGINAL_INPUT_VERIFIED" if yaml and docs else "PARTIAL_RUN_PROVENANCE",
             "comparison_protocol":sha(json.dumps(["NATIVE",job,version,seq_hash],sort_keys=True).encode()),
             "limitations":([] if evidence.get("execution_device") == "GPU" else ["GPU_EXECUTION_NOT_TESTED"])
                          + ["AFFINITY_POSE_BINDING_NOT_ESTABLISHED"]}]

