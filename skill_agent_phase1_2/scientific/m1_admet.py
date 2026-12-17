"""Offline ADMET-AI inference for already-qualified identities, with one model load per batch."""
import base64
import csv
import hashlib
from importlib import metadata
import json
import math
import os
from pathlib import Path
import re
import socket
import subprocess
import sys


def argv():
    script = Path(__file__).resolve()
    native = os.getenv("ASSIGN_ADMET_PYTHON")
    if native:
        exe = Path(native)
        if exe.is_absolute() and exe.is_file():
            return [str(exe), "-I", "-B", str(script)]
        raise ValueError("ADMET_RUNTIME_NOT_CONFIGURED")
    distro = os.getenv("ASSIGN_ADMET_WSL_DISTRO", "")
    exe = os.getenv("ASSIGN_ADMET_WSL_PYTHON", "")
    if (os.name != "nt" or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}",distro)
            or not re.fullmatch(r"/(?:[A-Za-z0-9_+-]+/)*python[0-9.]*",exe)):
        raise ValueError("ADMET_RUNTIME_NOT_CONFIGURED")
    mounted = "/mnt/" + script.drive[0].lower() + script.as_posix()[2:]
    return [str(Path(os.environ["SystemRoot"])/"System32"/"wsl.exe"), "-d", distro, "--cd", "/",
            "--exec", "/usr/bin/timeout", "-k", "5", "100", exe, "-I", "-B", mounted]


def invoke(smiles=None, key=None, *, contract=False):
    request = {"smiles": smiles, "key": key}
    if contract:
        request["contract"] = True
    return run_worker(request)


def invoke_batch(items):
    if not isinstance(items, list) or not 1 <= len(items) <= 20:
        raise ValueError("ADMET_BATCH_SIZE")
    return run_worker({"items": items})


def run_worker(request):
    try:
        result = subprocess.run(argv(), input=json.dumps(request).encode(),
                                capture_output=True, timeout=110, check=False,
                                creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError("ADMET_RUNTIME_TIMEOUT_OR_UNAVAILABLE") from None
    records=[line[10:] for line in result.stdout.splitlines() if line.startswith(b"ADMET_JSON")]
    if not records or len(records[-1]) > 500000:
        raise ValueError("ADMET_RUNTIME_FAILED")
    data=json.loads(records[-1])
    if result.returncode or "error" in data:
        raise ValueError(data.get("error","ADMET_RUNTIME_FAILED"))
    return data


def checked_file(dist, entry):
    path = Path(dist.locate_file(entry)).resolve()
    with path.open("rb") as f:
        checksum = hashlib.file_digest(f,"sha256").digest()
    expected = base64.urlsafe_b64encode(checksum).rstrip(b"=").decode()
    if not entry.hash or entry.hash.mode!="sha256" or entry.hash.value!=expected:
        raise ValueError("ADMET_INSTALLED_ASSET_DIGEST_MISMATCH")
    return path,checksum.hex()


def execute(request):
    os.environ.update(CUDA_VISIBLE_DEVICES="",OMP_NUM_THREADS="2",MKL_NUM_THREADS="2",
                      HF_HUB_OFFLINE="1",WANDB_MODE="disabled",MPLBACKEND="Agg")
    def offline(*args, **kwargs):
        raise ValueError("ADMET_EXTERNAL_CONNECTION_FORBIDDEN")
    socket.socket.connect = socket.socket.connect_ex = socket.create_connection = offline
    packages=("admet-ai","chemprop","torch","rdkit","lightning","numpy","pandas")
    versions={name:metadata.version(name) for name in packages}
    dist=metadata.distribution("admet-ai")
    if dist.version!="2.0.1" or "+cpu" not in versions["torch"]:
        raise ValueError("ADMET_CPU_RUNTIME_VERSION_MISMATCH")
    files={str(f):f for f in dist.files or []}
    model_files=["admet_ai/resources/models/admet_"+group+"/model_"+str(i)+".pt"
                 for group in ("classification","regression") for i in range(5)]
    model_root=Path(dist.locate_file("admet_ai/resources/models")).resolve()
    if {f.resolve() for f in model_root.rglob("*.pt")}!={Path(dist.locate_file(f)).resolve() for f in model_files}:
        raise ValueError("ADMET_CHECKPOINT_SET_MISMATCH")
    if "items" not in request and request.get("smiles") is None and not request.get("contract"):
        return {"version":dist.version,"checkpoint_count":len(model_files),"device":"cpu"}
    weights=[checked_file(dist,files[name])[1] for name in model_files]
    table, table_hash=checked_file(dist,files["admet_ai/resources/data/admet.csv"])
    with table.open(encoding="utf8",newline="") as f:
        endpoints={r["id"]:r for r in csv.DictReader(f)}
    from rdkit import Chem
    import torch
    from admet_ai import ADMETModel
    if torch.cuda.is_available() or torch.version.cuda is not None:
        raise ValueError("ADMET_CPU_REQUIRED")
    torch.set_num_threads(2)
    provenance = {"device":"cpu","versions":versions,"checkpoint_hashes":weights,"endpoint_metadata_sha256":table_hash,
                  "method_sha256":hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                  "parameters":{"num_workers":0,"torch_threads":2,"include_physchem":False,"drugbank_reference":False}}
    if request.get("contract"):
        return provenance
    batch = "items" in request
    items = request["items"] if batch else [request]
    if not isinstance(items, list) or not 1 <= len(items) <= 20:
        raise ValueError("ADMET_BATCH_SIZE")
    for item in items:
        if not isinstance(item, dict) or set(item) != {"smiles", "key"} or not isinstance(item["smiles"], str):
            raise ValueError("ADMET_SELECTED_IDENTITY_MISSING")
        molecule = Chem.MolFromSmiles(item["smiles"])
        if molecule is None or Chem.MolToInchiKey(molecule) != item["key"]:
            raise ValueError("ADMET_SELECTED_IDENTITY_MISSING")
    model = ADMETModel(models_dir=model_root, drugbank_path=None, num_workers=0, include_physchem=False)
    smiles = [item["smiles"] for item in items]
    valid, accepted = model._filter_valid_molecules(smiles)
    verify_model_inputs(items, accepted, (Chem.MolToInchiKey(mol) for mol in valid))
    if batch:
        values = model.predict(smiles)
        if values.index.tolist() != smiles:
            raise ValueError("ADMET_MODEL_INPUT_IDENTITY_CHANGED")
        outputs = values.to_dict(orient="records")
    else:
        outputs = [model.predict(smiles[0])]
    results = [prediction_document(model, item, output, endpoints, provenance)
               for item, output in zip(items, outputs, strict=True)]
    return {"results": results, "provenance": provenance} if batch else results[0]


def verify_model_inputs(items, accepted_smiles, accepted_keys):
    if list(accepted_smiles) != [item["smiles"] for item in items] or list(accepted_keys) != [item["key"] for item in items]:
        raise ValueError("ADMET_MODEL_INPUT_IDENTITY_CHANGED")


def prediction_document(model, request, values, endpoints, provenance):
    smiles = request["smiles"]
    if len(values)!=41 or set(values)!={x for group in model.task_lists for x in group}:
        raise ValueError("ADMET_ENDPOINT_SET_MISMATCH")
    outputs={}
    for name,v in values.items():
        ref=endpoints[name]
        v=float(v)
        finite=math.isfinite(v)
        status="NONFINITE_OUTPUT" if not finite else ("RANGE_VALID" if float(ref["minimum"])<=v<=float(ref["maximum"]) else "INVALID_OUTPUT_RANGE")
        outputs[name]={"endpoint_id":name,"task_type":ref["task_type"],"units":ref["units"],
                       "raw_value":v if finite else str(v),"status":status,"experimental_measurement":False}
    return {"model":"ADMET-AI 2.0.1","experimental_measurements":False,"new_local_model_inference":True,
            "execution_provenance":"REAL_COMPUTED","input_sha256":hashlib.sha256(json.dumps(request,sort_keys=True).encode()).hexdigest(),
            "provenance":provenance,
            "records":[{"canonical_isomeric_smiles":smiles,"full_inchikey":request["key"],"endpoints":outputs}]}


if __name__=="__main__":
    try:
        payload = sys.stdin.buffer.read(250001)
        if len(payload) > 250000:
            raise ValueError("ADMET_INPUT_TOO_LARGE")
        output = execute(json.loads(payload))
    except Exception as failure:
        reason=str(failure)
        print("ADMET_JSON"+json.dumps({"error":reason if re.fullmatch(r"ADMET_[A-Z_]+",reason) else "ADMET_LOCAL_INFERENCE_FAILED"}))
        sys.exit(1)
    print("ADMET_JSON"+json.dumps(output,allow_nan=False))
