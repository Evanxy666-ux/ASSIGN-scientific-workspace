"""Strict PLIP admission and bounded child operations for imported selected complexes."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def prepare(pose, molecule, coordinates, sdf):
    from . import m2_contact_methods as methods, geometry_contacts as geometry

    native = pose.get("source_type") == "M2_STANDARD_BOLTZ"
    fmt = "mmcif" if native else "pdb"
    if native:
        require(pose.get("geometry_qualification") == "QUALIFIED" and pose.get("layer") == "STRUCTURE_STAGE"
                and pose.get("qualifications", {}).get("plip") == "REQUIRES_STRICT_REVIEW",
                "PLIP_NATIVE_EVIDENCE_REQUIRED")
    else:
        require(pose.get("source_type") == "M2_HISTORICAL_D2" and pose.get("format") == "pdb" and
                pose.get("layer") == "SELECTED_AFFINITY_SAMPLE_RECONSTRUCTED_COMPLEX",
                "PLIP_SELECTED_AFFINITY_COMPLEX_REQUIRED")
    require(pose.get("scope_type") == "M2_PREDICTION", "PLIP_REGISTERED_IDENTITY_MISMATCH")
    require(molecule.get("id") == pose.get("molecule_id") and molecule.get("full_inchikey") and
            molecule["full_inchikey"] == pose.get("ligand_inchikey") and
            molecule.get("identity_hash") == pose.get("identity_hash") and
            molecule.get("canonical_isomeric_smiles"), "PLIP_REGISTERED_IDENTITY_MISMATCH")
    source = pose["artifacts"]
    require(sha(coordinates) == source["coordinates" if native else "structure"] == pose["coordinates_sha256"] and
            sha(sdf) == source["ligand"], "PLIP_SELECTED_COORDINATE_BINDING_FAILED")
    require(len(coordinates) <= 3_000_000 and len(sdf) <= 1_000_000, "PLIP_INPUT_TOO_LARGE")
    mapping = pose["mapping"]
    sequence = pose["sequence"]
    require(sha(sequence.encode()) == pose["sequence_sha256"] and
            len(sequence) == len(mapping) and
            [s["canonical_position"] for s in mapping] == pose["canonical_positions"] and
            sequence == "".join(s["aa"] for s in mapping), "PLIP_CONSTRUCT_MAPPING_CONFLICT")
    rows = [s for s in mapping if s["auth_seq_id"] is not None]
    require(rows and [s["canonical_position"] for s in rows] == pose["coverage"],
            "PLIP_REGISTERED_COVERAGE_CONFLICT")
    local = {m["canonical_position"]: i for i, m in enumerate(mapping, 1)}
    require(len(local) == len(mapping), "PLIP_AMBIGUOUS_CANONICAL_MAPPING")
    ordered = [local[s["canonical_position"]] for s in rows]
    require(ordered == list(range(ordered[0], ordered[-1] + 1)), "PLIP_DISCONTIGUOUS_RECEPTOR")
    require(all(s["chain"] == pose["protein_chain"] for s in rows), "PLIP_RECEPTOR_CHAIN_MISMATCH")
    observed = list(dict.fromkeys((chain, n, ins) for model, kind, chain, n, ins, res, a
                                  in geometry.atom_rows(coordinates, fmt)
                                  if kind == "ATOM" and chain == pose["protein_chain"] and model == 1))
    require(observed == [(s["chain"],s["auth_seq_id"],s["insertion_code"]) for s in rows],
            "PLIP_COORDINATE_COVERAGE_MISMATCH")
    review = methods.review_geometry(pose,coordinates)
    li = pose["ligand_instance"]
    require(li["model"] == 1 and not li.get("insertion_code"), "PLIP_LIGAND_INSTANCE_UNSUPPORTED")
    # The legacy worker indexes into a complete sequence. Index the genuine construct
    # locally, then convert proven author residue identities back to canonical positions.
    payload = {"structure_format":fmt,"structure_text":coordinates.decode("utf-8"),
               "ligand_sdf":sdf.decode("utf-8"),"ligand_smiles":molecule["canonical_isomeric_smiles"],
               "protein_chain":review["receptor_chain"],"ligand_chain":li["chain"],
               "ligand_resname":li["resname"],"ligand_resseq":li["resseq"],
               "canonical_sequence":sequence,"canonical_start":ordered[0]}
    if native:
        payload["strict_native_graph_read"] = True
    return payload, {i:s for i,s in zip(ordered,rows)}


def resource_preflight(root):
    import shutil
    require(shutil.disk_usage(root).free >= 22*1024**3, "M2_PLIP_WORKSPACE_LOW")
    if os.name == "nt":
        import ctypes
        class Memory(ctypes.Structure):
            _fields_ = [("size",ctypes.c_uint32),("load",ctypes.c_uint32)] + [
                (name,ctypes.c_ulonglong) for name in
                ("total_physical","free_physical","page_total","page_free","virtual_total","virtual_free","extended")]
        info = Memory()
        info.size = ctypes.sizeof(info)
        require(ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(info)), "M2_PLIP_MEMORY_UNKNOWN")
        available = info.free_physical
    else:
        available = os.sysconf("SC_AVPHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    require(available >= 3*1024**3,"M2_PLIP_MEMORY_LOW")
    return available


def command(directory, mode):
    from . import m1_plip
    require(mode in {"qualify","execute"},"M2_PLIP_INVALID_PHASE")
    args = m1_plip._arguments(directory)
    require(args[-2].endswith("m1_plip.py"),"M2_PLIP_WORKER_PATH_INVALID")
    args[-2] = args[-2][:-len("m1_plip.py")] + Path(__file__).name
    return [*args,mode]


def invoke(directory, mode):
    try:
        run = subprocess.run(command(directory,mode),cwd=directory.parent,capture_output=True,
                             timeout=115,check=False,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    except (OSError,subprocess.TimeoutExpired):
        raise ValueError("M2_PLIP_RUNTIME_FAILED_OR_TIMED_OUT") from None
    if run.returncode:
        reason = re.search(rb"PLIP_ERROR ([A-Z][A-Z0-9_]{2,90})",run.stdout[-1024:])
        raise ValueError(reason[1].decode() if reason else "M2_PLIP_RUNTIME_UNAVAILABLE")
    result = directory / ("eligible.json" if mode == "qualify" else "plip-evidence.json")
    require(result.is_file() and 0 < result.stat().st_size <= 8_000_000,"M2_PLIP_RECEIPT_MISSING")
    return json.loads(result.read_bytes())


def child(directory, mode):
    require(mode in {"qualify","execute"} and directory.is_dir(),"M2_PLIP_INVALID_PHASE")
    # Linux/WSL resource limits apply before any numerical or scientific package imports.
    import resource
    ceiling = 2 * 1024**3
    _, current_hard = resource.getrlimit(resource.RLIMIT_AS)
    if current_hard != resource.RLIM_INFINITY:
        ceiling = min(ceiling,current_hard)
    resource.setrlimit(resource.RLIMIT_AS,(ceiling,ceiling))
    resource.setrlimit(resource.RLIMIT_FSIZE,(16*1024**2,16*1024**2))
    resource.setrlimit(resource.RLIMIT_CPU,(100,105))
    os.sched_setaffinity(0,sorted(os.sched_getaffinity(0))[:2])
    for name in ("OPENBLAS_NUM_THREADS","OMP_NUM_THREADS","MKL_NUM_THREADS","NUMEXPR_NUM_THREADS"):
        os.environ[name] = "2"
    sys.path.insert(0,str(Path(__file__).resolve().parent))
    import m1_plip
    import gemmi
    import plip.structure.preparation
    from importlib.metadata import version
    from openbabel import openbabel as ob
    from rdkit import rdBase
    if mode == "execute":
        m1_plip._work(directory)
        return
    raw = (directory/"input.json").read_bytes()
    require(len(raw)<=5_000_000,"PLIP_INPUT_TOO_LARGE")
    import local_plip_worker
    payload = json.loads(raw)
    atoms, residues = m1_plip._pose(payload,directory)
    os.environ["ASSIGN_INSTANCE_DATA_ROOT"] = str(directory)
    graph_review = None
    if payload.get("strict_native_graph_read"):
        graph_request, _ = m1_plip._graph_binding_request(directory, payload, atoms)
        graph_review = local_plip_worker.run(graph_request, input_only=True)
    receipt = {"phase":"STRICT_INPUT_ONLY","request_sha256":sha(raw),"ligand_atoms":len(atoms),
               "residues":len(residues),"plip":version("plip"),"openbabel":ob.OBReleaseVersion(),
               "gemmi":gemmi.__version__,"rdkit":rdBase.rdkitVersion,"interpreter":m1_plip.sha(Path(sys.executable)),
               "worker":m1_plip.sha(Path(m1_plip.__file__)),"address_space_limit":ceiling,
               "cpu_affinity_count":len(os.sched_getaffinity(0))}
    if graph_review is not None:
        receipt["graph_read"] = graph_review
    (directory/"eligible.json").write_text(json.dumps(receipt),encoding="utf-8")


if __name__ == "__main__":
    try:
        child(Path(sys.argv[1]).resolve(),sys.argv[2])
    except Exception as exc:
        code = str(exc)
        print("PLIP_ERROR "+(code if re.fullmatch(r"[A-Z][A-Z0-9_]{2,90}",code) else "M2_PLIP_RUNTIME_OR_INPUT_FAILED"))
        raise SystemExit(1)

