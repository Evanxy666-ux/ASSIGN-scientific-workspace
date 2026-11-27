"""Versioned Standard Boltz protein/ligand input contract, shared by generation and import."""
import json
import os
from pathlib import Path
import re
import subprocess
from threading import BoundedSemaphore

from .m2_uploads import safe_name

SCHEMA = "assign.boltz-input.v2"
MAX_YAML_BYTES = 1024 * 1024
_DECODER_SLOTS = BoundedSemaphore(2)


def require(test, code):
    if not test:
        raise ValueError(code)


def decode_document(raw):
    require(isinstance(raw, bytes) and 0 < len(raw) <= MAX_YAML_BYTES, "YAML_SIZE_LIMIT")
    # ASSIGN_RDKIT_PYTHON is an operator-supplied worker path already set by the production
    # launcher. The CP311 decoder and its private dependency directory accept no request paths.
    configured = os.environ.get("ASSIGN_RDKIT_PYTHON")
    interpreter = Path(configured or "")
    require(interpreter.is_absolute() and interpreter.is_file(), "BOLTZ_YAML_RUNTIME_UNAVAILABLE")
    site = interpreter.parents[2] / "m22-native-boltz" / "site-packages"
    script = Path(__file__).with_name("m22_safe_yaml_worker.py").resolve()
    # Store-distributed Windows interpreters also resolve system cache paths on startup.
    # Forward OS locations only; database, provider and other application settings stay private.
    os_locations = ("SystemRoot", "SystemDrive", "WINDIR", "ProgramData", "ProgramFiles",
                    "LOCALAPPDATA", "USERPROFILE", "TEMP", "TMP")
    worker_env = {key: os.environ[key] for key in os_locations if key in os.environ}
    if not _DECODER_SLOTS.acquire(timeout=2):
        raise ValueError("BOLTZ_YAML_DECODER_BUSY")
    try:
        process = subprocess.run([str(interpreter), "-I", "-B", str(script), str(site)], env=worker_env,
                                 input=raw, capture_output=True, timeout=10, cwd=site.parent,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError("BOLTZ_YAML_RUNTIME_UNAVAILABLE") from exc
    finally:
        _DECODER_SLOTS.release()
    require(process.returncode in (0, 1) and 0 < len(process.stdout) <= 8 * MAX_YAML_BYTES,
            "BOLTZ_YAML_RUNTIME_UNAVAILABLE")
    try:
        reply = json.loads(process.stdout)
    except (UnicodeError, ValueError) as exc:
        raise ValueError("BOLTZ_YAML_RUNTIME_UNAVAILABLE") from exc
    if process.returncode == 1:
        error = reply.get("error") if isinstance(reply, dict) else None
        raise ValueError(error if isinstance(error, str) and re.fullmatch(r"[A-Z_]{3,80}", error)
                         else "BOLTZ_YAML_RUNTIME_UNAVAILABLE")
    require(isinstance(reply, dict) and reply.get("decoder_version") == 1 and "document" in reply,
            "BOLTZ_YAML_RUNTIME_UNAVAILABLE")
    return reply["document"]


def load_sequences(raw):
    doc = decode_document(raw)
    require(isinstance(doc, dict) and type(doc.get("version")) is int and doc["version"] == 1,
            "BOLTZ_SCHEMA_VERSION_UNSUPPORTED")
    require(not doc.keys() - {"version", "sequences", "properties", "constraints", "templates"},
            "UNSUPPORTED_BOLTZ_INPUT_FIELD")
    entries = doc.get("sequences")
    require(isinstance(entries, list) and len(entries) == 2, "SINGLE_NATIVE_RECEPTOR_LIGAND_REQUIRED")
    chains = {}
    fields = {"protein": {"id", "sequence", "msa"}, "ligand": {"id", "smiles"}}
    for entry in entries:
        require(isinstance(entry, dict) and len(entry) == 1, "SINGLE_NATIVE_RECEPTOR_LIGAND_REQUIRED")
        kind, chain = next(iter(entry.items()))
        require(kind in fields and kind not in chains, "SINGLE_NATIVE_RECEPTOR_LIGAND_REQUIRED")
        require(isinstance(chain, dict) and not chain.keys() - fields[kind], "UNSUPPORTED_YAML_SEQUENCE_FIELD")
        identifier = chain.get("id")
        require(isinstance(identifier, str) and re.fullmatch(r"[A-Za-z0-9_]{1,32}", identifier),
                "BOLTZ_CHAIN_ID_INVALID")
        chains[kind] = chain
    p, ligand = chains["protein"], chains["ligand"]
    sequence, smiles = p.get("sequence"), ligand.get("smiles")
    require(p["id"] != ligand["id"] and isinstance(sequence, str) and re.fullmatch(r"[A-Z]{1,20000}", sequence)
            and isinstance(smiles, str) and 0 < len(smiles) <= 20000 and not any(c.isspace() for c in smiles),
            "BOLTZ_SEQUENCE_OR_BINDER_INVALID")
    properties = doc.get("properties", [])
    require(properties in ([], [{"affinity": {"binder": ligand["id"]}}]), "BOLTZ_SEQUENCE_OR_BINDER_INVALID")
    msa = p.get("msa")
    if msa is not None and msa != "empty":
        safe_name(msa)
    templates = doc.get("templates", [])
    require(isinstance(templates, list) and len(templates) <= 1, "UNSUPPORTED_BOLTZ_TEMPLATE")
    for item in templates:
        require(isinstance(item, dict) and not item.keys() - {"cif", "chain_id", "template_id", "force", "threshold"}
                and item.get("chain_id") == p["id"] and isinstance(item.get("template_id"), str)
                and item["template_id"] and type(item.get("force", False)) is bool, "UNSUPPORTED_BOLTZ_TEMPLATE")
        safe_name(item.get("cif"))
        if "threshold" in item:
            require(type(item["threshold"]) in (float, int) and 0 < item["threshold"] <= 20,
                    "INVALID_BOLTZ_TEMPLATE_THRESHOLD")
    constraints = doc.get("constraints", [])
    require(isinstance(constraints, list) and len(constraints) <= 1, "UNSUPPORTED_BOLTZ_CONSTRAINT")
    for constraint in constraints:
        require(isinstance(constraint, dict) and constraint.keys() == {"pocket"}, "UNSUPPORTED_BOLTZ_CONSTRAINT")
        pocket = constraint["pocket"]
        require(isinstance(pocket, dict) and not pocket.keys() - {"binder", "contacts", "max_distance", "force"}
                and pocket.get("binder") == ligand["id"] and type(pocket.get("force", False)) is bool,
                "INVALID_BOLTZ_POCKET")
        distance = pocket.get("max_distance", 6)
        require(type(distance) in (float, int) and 0 < distance <= 20, "INVALID_BOLTZ_POCKET")
        contacts = pocket.get("contacts")
        require(isinstance(contacts, list) and 0 < len(contacts) <= 500, "INVALID_BOLTZ_POCKET_CONTACT")
        positions = set()
        for contact in contacts:
            require(isinstance(contact, list) and len(contact) == 2 and contact[0] == p["id"]
                    and type(contact[1]) is int and 1 <= contact[1] <= len(sequence)
                    and contact[1] not in positions, "INVALID_BOLTZ_POCKET_CONTACT")
            positions.add(contact[1])
    return {"sequence": sequence, "smiles": smiles, "ligand_chain": ligand["id"], "protein_chain": p["id"],
            "msa": msa, "templates": templates, "constraints": constraints, "affinity_requested": bool(properties)}
