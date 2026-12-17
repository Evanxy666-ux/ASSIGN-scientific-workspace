"""Approved cloud prediction plans, resumable jobs and existing ASSIGN intake."""
import asyncio
import base64
from datetime import datetime, timezone
import hashlib
from io import BytesIO
import json
import logging
import os
from pathlib import Path, PurePosixPath
import re
from typing import Literal
from uuid import UUID, uuid4
from zipfile import ZipFile

import asyncssh
import psycopg
from fastapi import APIRouter, HTTPException
from pydantic import Field, StrictBool, StrictInt

from ..scientific.contracts import digest
from . import m2_analysis_jobs, m2_packages, m2_prediction_results, m3_msa_vault
from .cpu_storage import get_blob, put_blob
from .db import json_value, serializable
from .m3_cloud_profiles import CloudRoute, lock_profile, profile_by_id, secret_for
from .m3_ssh_client import RunnerTransport, connect
from .models import StrictModel
from .scientific_playbook import Action


ACTIVE_PLANS = ("APPROVED", "MSA_FREEZING", "RUNNING")
ACTIVE_JOBS = ("QUEUED", "UPLOADING", "SUBMITTING_IN_FLIGHT", "SUBMITTED",
               "RUNNING", "COLLECTING", "COMMITTING", "ANALYZING", "RECONCILE")
MAX_BUNDLE = 128 * 1024**2


class PlanInput(StrictModel):
    profile_id: UUID
    construct_id: UUID
    molecule_ids: list[str] = Field(min_length=1, max_length=64)
    seeds: list[StrictInt] = Field(min_length=1, max_length=12)
    protocol: Literal["STANDARD", "D2"] = "STANDARD"
    msa_mode: Literal["FROZEN_REUSE", "STAGE0_FREEZE_EXTERNAL", "SINGLE_SEQUENCE"]
    external_msa_disclosed: bool = False
    max_job_runtime_sec: int = Field(default=2700, ge=60, le=14400)
    max_plan_runtime_sec: int = Field(default=10800, ge=60, le=86400)


class FullLengthRequest(StrictModel):
    source: Literal["FASTA", "UNIPROT"]
    target_accession: str | None = Field(default=None, pattern=r"^[A-Z0-9]{6,10}$")
    construct_role: Literal["PRIMARY_TARGET", "OFF_TARGET"] = "PRIMARY_TARGET"
    gene_symbol: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,32}$")
    fasta: str | None = Field(default=None, max_length=45000)


def full_length_record(study, fasta):
    try:
        raw = fasta.encode("ascii")
    except UnicodeEncodeError:
        reject("ASCII_FASTA_REQUIRED")
    lines = fasta.strip().splitlines()
    accession = study["target_accession"]
    if not lines or not lines[0].startswith(">") or accession not in re.findall(r"[A-Za-z0-9-]+", lines[0][1:]):
        reject("FASTA_ACCESSION_MISMATCH")
    sequence = "".join(line.strip().upper() for line in lines[1:])
    if not re.fullmatch(r"[ACDEFGHIKLMNPQRSTVWY]{1,20000}", sequence) or not study.get("species"):
        reject("FULL_LENGTH_SEQUENCE_OR_SPECIES_REQUIRED")
    return {"accession":accession,"species":study["species"],"sequence":sequence,"type":"full length",
            "canonical_positions":list(range(1,len(sequence)+1)),
            "sequence_sha256":hashlib.sha256(sequence.encode()).hexdigest(),"fasta_sha256":put_blob(raw)}


class WindowRequest(StrictModel):
    source_construct_id: UUID
    start: int = Field(ge=1, strict=True)
    end: int = Field(ge=1, strict=True)


class AlignmentRequest(StrictModel):
    construct_id: UUID
    data_b64: str = Field(min_length=4, max_length=24_000_000)


class Approval(StrictModel):
    plan_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    confirm_external_msa: StrictBool = False


def reject(code, status=422):
    raise HTTPException(status, code)


def utcnow():
    return datetime.now(timezone.utc)


def evidence_targets(conn, rid):
    study, molecules, constructs = m2_packages.available(conn, rid)
    return {
        "target_accession": study["target_accession"],
        "molecules": [{"id": key, "name": row.get("name"), "role": row.get("role"),
                       "edit_origin": row.get("edit_origin"), "identity_hash": row.get("identity_hash")}
                      for key, row in molecules.items()],
        "constructs": [{"id": row["id"], "type": row["type"], "sequence_sha256": row["sequence_sha256"],
                        "positions": row["canonical_positions"], "accession": row["accession"],
                        "construct_role": row.get("construct_role","PRIMARY_TARGET"),
                        "gene_symbol": row.get("gene_symbol")} for row in constructs],
    }


def existing_run(conn, rid, molecule_ids, construct_id, seeds, protocol):
    return [
        {"run_id": row["id"], "molecule_id": row["molecule_id"], "requested_seed": row["requested_seed"],
         "pose_id": row.get("pose_id")}
        for row in m2_prediction_results.results(conn, rid)["runs"]
        if str(row.get("construct_id")) == str(construct_id)
        and str(row.get("molecule_id")) in molecule_ids and row.get("requested_seed") in seeds
        and row.get("pose_id") and row.get("result_binding") in {"VERIFIED_EXECUTION", "M3_CLOUD_TRANSPORT_BOUND_OUTPUT"}
        and row.get("adapter") == "BOLTZ_NATIVE_V1" and protocol == row.get("execution_protocol", "STANDARD")
    ]


def plan_by_id(conn, rid, plan_id, *, lock=False):
    query = "SELECT * FROM m3_cloud_boltz_plan WHERE id=%s AND study_id=%s"
    row = conn.execute(query + (" FOR UPDATE" if lock else ""), (plan_id, rid)).fetchone()
    if row is None:
        reject("M3_PLAN_NOT_FOUND", 404)
    return deadline_view(row)


def d2_pins():
    return json.loads((Path(__file__).parents[1] / "scientific/d2_pins.json").read_bytes())


def ready_overlay(profile):
    info = (profile.get("last_probe_json") or {}).get("d2_overlay") or {}
    pins = d2_pins()
    if (info.get("status") != "D2_READY" or info.get("verified_files") != 9
            or info.get("source_sha256") != pins["sources"]
            or info.get("asset_sha256") != {k:v[1] for k,v in pins["files"].items()}):
        reject("M3_D2_SYNC_AND_VERIFY_9_ORIGINALS_FIRST", 409)
    return info


def deadline_view(row):
    # ext_0002 has a legacy 12 h column constraint. Only the signed scope may
    # authorize an extension, including after a restart. Older workers fail early.
    scope = row["approved_scope_json"]
    if digest(scope) == row["plan_sha256"]:
        row["max_plan_runtime_sec"] = scope["max_plan_runtime_sec"]
    return row


def verify_d2_receipt(files, job, plan):
    try:
        qc = json.loads(files["evidence/stereo_qc.json"])
        remap = json.loads(files["evidence/D2_REMAP_PROVENANCE.json"])
        binding = json.loads(files["evidence/D2_JOB_EVIDENCE_MANIFEST.json"])
        proof = remap["binding"]
        with ZipFile(BytesIO(get_blob(job["package_sha256"]))) as z:
            manifest = json.loads(z.read("manifest.json"))
        valid = (qc["status"] in ("PASS", "FAIL")
                 and qc["job_id"] == remap["job_id"] == proof["job_id"] == remote_job_id(job)
                 and qc["seed"] == job["seed"] and str(job["seed"]) == remap["seed"] == proof["seed"]
                 and qc["msa_sha256"] == proof["input_hashes"]["raw_msa_sha256"] == plan["frozen_msa_sha256"]
                 and qc["asset_sha256"] == plan["approved_scope_json"]["d2_overlay"]["asset_sha256"]
                 and qc["identity"] == manifest["molecule"]["full_inchikey"]
                 and qc["input_sha256"] == manifest["member_hashes"]["input.yaml"]
                 and proof["input_hashes"]["protein_sequence_sha256"] == manifest["construct"]["sequence_sha256"]
                 and remap["status"] == "PASS" and binding["binding"] == proof
                 and remap["ONE_TO_ONE"] == remap["affinity_real_atom_count"] > 0
                 and not (remap["UNRESOLVED"] or remap["AMBIGUOUS"])
                 and binding["remap_provenance_sha256"] == hashlib.sha256(files["evidence/D2_REMAP_PROVENANCE.json"]).hexdigest()
                 and binding["affinity_trace_manifest_sha256"] == hashlib.sha256(files["evidence/affinity_trace_manifest.json"]).hexdigest()
                 and [hashlib.sha256(v).hexdigest() for k,v in files.items() if k.endswith("_model_0.cif")] == [qc["pose_sha256"]]
                 and [hashlib.sha256(v).hexdigest() for k,v in files.items() if k.endswith("/affinity_input.json")] == [binding["output_affinity_json_sha256"]])
    except (ValueError, KeyError, TypeError):
        valid = False
    if not valid:
        raise ValueError("M3_D2_RESULT_BINDING_INVALID")
    return {"stereo": qc["status"], "remap_sha256": binding["remap_provenance_sha256"],
            "qc_sha256": put_blob(files["evidence/stereo_qc.json"]),
            "assets": qc["asset_sha256"], "remap_blob": put_blob(files["evidence/D2_REMAP_PROVENANCE.json"])}


def create_plan(conn, rid, body, assistant_run_id=None):
    if (len(set(body.molecule_ids)) != len(body.molecule_ids)
            or len(set(body.seeds)) != len(body.seeds)
            or len(body.molecule_ids) * len(body.seeds) > 200
            or any(type(seed) is not int or not 0 <= seed < 2**31 for seed in body.seeds)
            or body.max_job_runtime_sec > body.max_plan_runtime_sec):
        reject("M3_PLAN_SCOPE_INVALID")
    study, registered, constructs = m2_packages.available(conn, rid)
    construct = next((row for row in constructs if str(row["id"]) == str(body.construct_id)), None)
    if construct is None or any(molecule not in registered for molecule in body.molecule_ids):
        reject("M3_REGISTERED_INPUT_REQUIRED")
    found = existing_run(conn, rid, body.molecule_ids, body.construct_id, body.seeds, body.protocol)
    if {(item["molecule_id"], item["requested_seed"]) for item in found} == {
            (molecule, seed) for molecule in body.molecule_ids for seed in body.seeds}:
        return {"status": "REUSED", "results": found}
    if found and body.protocol == "D2":
        reject("M3_PARTIAL_OVERLAP_SELECT_UNRUN_SEEDS", 409)
    lock_profile(conn, body.profile_id)
    profile = profile_by_id(conn, body.profile_id)
    if not profile["host_key_fingerprint"] or (profile["last_probe_json"] or {}).get("status") != "READY":
        reject("M3_CONFIRMED_CLOUD_HOST_REQUIRED", 409)
    role = construct.get("construct_role", "PRIMARY_TARGET")
    if (construct["accession"] != study["target_accession"]) != (role == "OFF_TARGET"):
        reject("M3_CONSTRUCT_ROLE_CONFLICT")
    if role == "OFF_TARGET" and (body.protocol != "D2" or not 120 <= len(construct["sequence"]) <= 750):
        reject("M3_OFF_TARGET_D2_WINDOW_REQUIRED")
    if body.protocol == "D2":
        ready_overlay(profile)
        from .cpu_research import chemistry
        pairs = {registered[m]["full_inchikey"]:registered[m]["smiles"] for m in body.molecule_ids}
        if len(pairs) != len(body.molecule_ids):
            reject("DUPLICATE_D2_LIGAND", 409)
        chemistry({"op":"preflight_d2","items":pairs})
        if body.msa_mode == "SINGLE_SEQUENCE":
            reject("M3_D2_FROZEN_MSA_REQUIRED")
    locked = m3_msa_vault.frozen_record(conn, rid, construct["accession"], construct["sequence"])
    if locked and body.protocol == "D2" and (locked[0]["format"] != "csv" or b"\r" in locked[1]
            or len(locked[1].splitlines()) > 8193):
        reject("M3_D2_CSV_8192_REQUIRED")
    if body.msa_mode == "FROZEN_REUSE" and locked is None:
        reject("M3_FROZEN_MSA_REQUIRED", 409)
    msa_hash = locked[0]["msa_sha256"] if locked and body.msa_mode != "SINGLE_SEQUENCE" else None
    msa_mode = "FROZEN_REUSE" if msa_hash else body.msa_mode
    positions = [n for n in construct["canonical_positions"] if n is not None]
    if not positions:
        reject("M3_CANONICAL_MAPPING_REQUIRED")
    scope = {
        "study_id": str(rid), "profile_id": str(body.profile_id),
        "profile_revision": profile["profile_revision"], "host_key_fingerprint": profile["host_key_fingerprint"],
        "protocol": body.protocol, "construct_id": str(body.construct_id),
        "target_accession": construct["accession"], "sequence_sha256": construct["sequence_sha256"],
        "construct_role": role, "primary_accession": study["target_accession"],
        "gpu_count": max(1,min(4,int(profile["last_probe_json"].get("gpu_count") or 1))),
        "d2_overlay": ready_overlay(profile) if body.protocol == "D2" else None,
        "mapping_sha256": digest(construct["canonical_positions"]),
        "canonical_start": min(positions), "canonical_end": max(positions), "length": len(construct["sequence"]),
        "molecules": {m: registered[m]["identity_hash"] for m in body.molecule_ids},
        "seeds": sorted(body.seeds), "msa_mode": msa_mode,
        "initial_msa_sha256": msa_hash,
        "external_msa_recipient": "https://api.colabfold.com" if msa_mode == "STAGE0_FREEZE_EXTERNAL" else None,
        "max_job_runtime_sec": body.max_job_runtime_sec, "max_plan_runtime_sec": body.max_plan_runtime_sec,
        "model_cost": {"currency": "CNY", "prediction_dispatch_micro_cny": 0, "ledger_limit_cny": 100},
        "gpu_task_cap": len(body.seeds) * len(body.molecule_ids), "cloud_instance_user_shutdown_required": True,
    }
    row = conn.execute(
        """INSERT INTO m3_cloud_boltz_plan
           (id,study_id,assistant_run_id,server_profile_id,protocol,construct_id,construct_window_json,
            molecule_ids_json,seeds_json,msa_mode,frozen_msa_sha256,external_msa_disclosed,
            max_job_runtime_sec,max_plan_runtime_sec,approved_scope_json,status,plan_sha256)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'PROPOSED',%s) RETURNING *""",
        (uuid4(), rid, assistant_run_id, body.profile_id, body.protocol, body.construct_id,
         json_value({k: scope[k] for k in ("target_accession", "sequence_sha256", "mapping_sha256",
                                             "canonical_start", "canonical_end", "length", "construct_role")}),
         json_value(body.molecule_ids), json_value(scope["seeds"]), msa_mode, msa_hash,
         False, body.max_job_runtime_sec, min(body.max_plan_runtime_sec, 43200),
         json_value(scope), digest(scope)),
    ).fetchone()
    return serializable(deadline_view(row))


def verify_scope(conn, plan):
    scope = plan["approved_scope_json"]
    profile = profile_by_id(conn, plan["server_profile_id"])
    study, registered, constructs = m2_packages.available(conn, plan["study_id"])
    construct = next((row for row in constructs if str(row["id"]) == str(plan["construct_id"])), None)
    if (
        digest(scope) != plan["plan_sha256"]
        or str(plan["study_id"]) != scope["study_id"] or str(plan["server_profile_id"]) != scope["profile_id"]
        or plan["max_job_runtime_sec"] != scope["max_job_runtime_sec"] or plan["msa_mode"] != scope["msa_mode"]
        or plan["max_plan_runtime_sec"] != scope["max_plan_runtime_sec"]
        or len(plan["molecule_ids_json"]) != len(scope["molecules"])
        or scope["profile_revision"] != profile["profile_revision"]
        or scope["host_key_fingerprint"] != profile["host_key_fingerprint"]
        or not construct or construct["sequence_sha256"] != scope["sequence_sha256"]
        or digest(construct["canonical_positions"]) != scope["mapping_sha256"]
        or construct["accession"] != scope["target_accession"]
        or study["target_accession"] != scope.get("primary_accession", scope["target_accession"])
        or construct.get("construct_role","PRIMARY_TARGET") != scope.get("construct_role","PRIMARY_TARGET")
        or plan["protocol"] != scope["protocol"] or str(plan["construct_id"]) != scope["construct_id"]
        or plan["seeds_json"] != scope["seeds"] or set(plan["molecule_ids_json"]) != set(scope["molecules"])
        or (scope.get("initial_msa_sha256") and scope["initial_msa_sha256"] != plan["frozen_msa_sha256"])
        or (plan["protocol"] == "D2" and ready_overlay(profile) != scope["d2_overlay"])
        or any(registered.get(key, {}).get("identity_hash") != value for key, value in scope["molecules"].items())
    ):
        reject("M3_APPROVED_SCOPE_CHANGED", 409)
    return profile, construct


def job_row(conn, plan, kind, molecule, seed, profile):
    job_id, attempt = uuid4(), uuid4()
    remote_dir = profile["remote_work_dir"].rstrip("/") + "/assign_m3/jobs/" + str(job_id)
    conn.execute(
        """INSERT INTO m3_cloud_boltz_job
           (id,plan_id,study_id,server_profile_id,job_kind,molecule_id,seed,attempt_id,idempotency_token,remote_job_dir,status)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'QUEUED') ON CONFLICT (plan_id,job_kind,molecule_id,seed) DO NOTHING""",
        (job_id, plan["id"], plan["study_id"], plan["server_profile_id"], kind, molecule, seed, attempt,
         digest([str(job_id), str(attempt)]), remote_dir),
    )


def enqueue_predictions(conn, plan, profile):
    if plan["msa_mode"] != "SINGLE_SEQUENCE" and not plan["frozen_msa_sha256"]:
        raise ValueError("M3_FROZEN_MSA_REQUIRED")
    for molecule in plan["molecule_ids_json"]:
        for seed in plan["seeds_json"]:
            job_row(conn, plan, "PREDICTION", molecule, seed, profile)
    conn.execute("UPDATE m3_cloud_boltz_plan SET status='RUNNING',updated_at=now() WHERE id=%s", (plan["id"],))


def approve_plan(conn, rid, plan_id, sha, *, confirm_external_msa=False):
    plan = plan_by_id(conn, rid, plan_id, lock=True)
    if sha != plan["plan_sha256"]:
        reject("M3_APPROVAL_SCOPE_MISMATCH", 409)
    if plan["status"] != "PROPOSED":
        return serializable(plan)
    lock_profile(conn, plan["server_profile_id"])
    profile, _ = verify_scope(conn, plan)
    if (profile.get("last_probe_json") or {}).get("status") != "READY":
        reject("M3_CONFIRMED_CLOUD_HOST_REQUIRED", 409)
    if plan.get("protocol") == "D2":
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("d2/"+str(rid),))
        if existing_run(conn,rid,plan["molecule_ids_json"],plan["construct_id"],plan["seeds_json"],"D2"):
            reject("M3_EXISTING_RESULT_REVIEW_REQUIRED",409)
        if conn.execute("""SELECT 1 FROM m3_cloud_boltz_plan WHERE study_id=%s
                           AND protocol='D2' AND status=ANY(%s)""",(rid,list(ACTIVE_PLANS))).fetchone():
            reject("M3_D2_PLAN_ALREADY_RUNNING",409)
    external = plan["msa_mode"] == "STAGE0_FREEZE_EXTERNAL" and not plan["frozen_msa_sha256"]
    if external and (not confirm_external_msa
                     or plan["approved_scope_json"].get("external_msa_recipient") != "https://api.colabfold.com"):
        reject("M3_EXTERNAL_MSA_DISCLOSURE_REQUIRED", 409)
    busy = conn.execute(
        "SELECT 1 FROM m3_cloud_boltz_plan WHERE server_profile_id=%s AND status=ANY(%s)",
        (profile["id"], list(ACTIVE_PLANS)),
    ).fetchone()
    if busy:
        reject("M3_CLOUD_SERVER_BUSY", 409)
    conn.execute("""UPDATE m3_cloud_boltz_plan SET approved_at=now(),status='APPROVED',
                    external_msa_disclosed=%s WHERE id=%s""", (external, plan["id"]))
    if external:
        job_row(conn, plan, "MSA_FREEZE", "", 0, profile)
        conn.execute("UPDATE m3_cloud_boltz_plan SET status='MSA_FREEZING' WHERE id=%s", (plan["id"],))
    else:
        enqueue_predictions(conn, plan, profile)
    return serializable(plan_by_id(conn, rid, plan_id))


def retry_plan(conn, rid, plan_id):
    plan = plan_by_id(conn, rid, plan_id, lock=True)
    if (plan["cancel_requested_at"] or not plan["approved_at"]
            or plan["status"] not in (*ACTIVE_PLANS, "FAILED", "PARTIAL")):
        reject("M3_NO_RETRYABLE_TASKS", 409)
    lock_profile(conn, plan["server_profile_id"])
    profile, _ = verify_scope(conn, plan)
    if (profile.get("last_probe_json") or {}).get("status") != "READY":
        reject("M3_CONFIRMED_CLOUD_HOST_REQUIRED", 409)
    if conn.execute("""SELECT 1 FROM m3_cloud_boltz_plan WHERE server_profile_id=%s
                       AND id<>%s AND status=ANY(%s)""",
                    (profile["id"], plan_id, list(ACTIVE_PLANS))).fetchone():
        reject("M3_CLOUD_SERVER_BUSY", 409)
    failed = conn.execute("""SELECT id,job_kind,status FROM m3_cloud_boltz_job WHERE plan_id=%s
                             AND status IN ('FAILED','RECONCILE') ORDER BY id FOR UPDATE""",
                          (plan_id,)).fetchall()
    if not failed:
        reject("M3_NO_RETRYABLE_TASKS", 409)
    for job in failed:
        if job["status"] == "RECONCILE":
            # A lost response may belong to an already paid, completed remote run.
            conn.execute("""UPDATE m3_cloud_boltz_job SET status='COLLECTING',
                            error_code=NULL,updated_at=now() WHERE id=%s""", (job["id"],))
            continue
        attempt = uuid4()
        remote_dir = profile["remote_work_dir"].rstrip("/") + "/assign_m3/jobs/" + str(uuid4())
        conn.execute("""UPDATE m3_cloud_boltz_job SET status='QUEUED',error_code=NULL,
                        remote_pid=NULL,remote_boot_id=NULL,attempt_id=%s,idempotency_token=%s,
                        remote_job_dir=%s,updated_at=now() WHERE id=%s""",
                     (attempt, digest([str(job["id"]), str(attempt)]), remote_dir, job["id"]))
    state = "MSA_FREEZING" if any(job["job_kind"] == "MSA_FREEZE" for job in failed) else "RUNNING"
    conn.execute("""UPDATE m3_cloud_boltz_plan SET status=%s,approved_at=now(),updated_at=now()
                    WHERE id=%s""", (state, plan_id))
    return serializable(plan_by_id(conn, rid, plan_id))


def cancel_plan(conn, rid, plan_id):
    plan = plan_by_id(conn, rid, plan_id, lock=True)
    if plan["status"] == "PROPOSED":
        conn.execute("""UPDATE m3_cloud_boltz_plan SET status='CANCELLED',
                        cancel_requested_at=now(),updated_at=now() WHERE id=%s""", (plan_id,))
    elif plan["status"] in ACTIVE_PLANS:
        conn.execute("""UPDATE m3_cloud_boltz_plan SET cancel_requested_at=COALESCE(cancel_requested_at,now()),
                        updated_at=now() WHERE id=%s""", (plan_id,))
        conn.execute("""UPDATE m3_cloud_boltz_job SET status='CANCELLED',error_code='M3_USER_CANCELLED',
                        updated_at=now() WHERE plan_id=%s AND status='QUEUED'""", (plan_id,))
        finish_plan(conn, plan_id)
    return serializable(plan_by_id(conn, rid, plan_id))


def input_files(conn, job, plan, construct):
    request = {"kind": job["job_kind"], "attempt_id": str(job["attempt_id"]), "protocol": plan["protocol"],
               "seed": job["seed"], "frozen_msa_sha256": plan["frozen_msa_sha256"],
               "msa_mode": plan["msa_mode"], "external_msa_disclosed": plan["external_msa_disclosed"]}
    if job["job_kind"] == "MSA_FREEZE":
        members = {"sequence.txt": construct["sequence"].encode("ascii")}
    else:
        if job["package_sha256"]:
            package = get_blob(job["package_sha256"])
        else:
            frozen = plan["frozen_msa_sha256"]
            if not frozen and plan["msa_mode"] != "SINGLE_SEQUENCE":
                raise ValueError("M3_FROZEN_MSA_REQUIRED")
            msa = get_blob(frozen) if frozen else None
            if frozen and hashlib.sha256(msa).hexdigest() != frozen:
                raise ValueError("M3_FROZEN_MSA_DRIFT")
            options = m2_packages.Package(
                molecule_id=job["molecule_id"], construct_id=plan["construct_id"], seed=job["seed"],
                **({"potentials":True,"mw_correction":True,"affinity_samples":5} if plan["protocol"]=="D2" else {}),
            )
            registered = m2_packages.compile_registered(conn, job["study_id"], options, msa_bytes=msa)
            job["package_sha256"] = registered["package_sha256"]
            conn.execute("UPDATE m3_cloud_boltz_job SET package_id=%s,package_sha256=%s WHERE id=%s",
                         (registered["id"], registered["package_sha256"], job["id"]))
            package = get_blob(registered["package_sha256"])
        with ZipFile(BytesIO(package)) as archive:
            members = {name: archive.read(name) for name in archive.namelist()}
    request["gpu_count"] = plan["approved_scope_json"].get("gpu_count", 1)
    if plan["protocol"] == "D2" and job["job_kind"] == "PREDICTION":
        profile = profile_by_id(conn, plan["server_profile_id"])
        runtime = (Path(__file__).parents[1] / "scientific/m3_d2_runtime.py").read_bytes()
        members["d2_runtime.py"] = runtime
        request.update(runtime_sha256=hashlib.sha256(runtime).hexdigest(), pins=d2_pins(),
                       overlay=profile.get("remote_d2_overlay_dir") or
                       profile["remote_work_dir"].rstrip("/") + "/assign_m3/d2_overlay")
    members["request.json"] = json.dumps(request, sort_keys=True).encode("utf-8")
    return members


def remote_job_id(job):
    if not job.get("remote_job_dir"):
        return str(job["id"])
    name = PurePosixPath(job["remote_job_dir"]).name
    if str(UUID(name)) != name:
        raise ValueError("M3_INVALID_REMOTE_JOB_DIRECTORY")
    return name


def safe_error(error, fallback):
    detail = error.detail if isinstance(error, HTTPException) else str(error)
    return detail if isinstance(detail, str) and re.fullmatch(r"[A-Z0-9_]{3,90}", detail) else fallback


def unpack(raw, job):
    with ZipFile(BytesIO(raw)) as archive:
        names = archive.namelist()
        if len(set(names)) != len(names) or sum(item.file_size for item in archive.infolist()) > MAX_BUNDLE:
            raise ValueError("M3_RESULT_ARCHIVE_INVALID")
        manifest = json.loads(archive.read("m3-result-manifest.json"))
        if manifest["attempt_id"] != str(job["attempt_id"]) or manifest["job_id"] != remote_job_id(job):
            raise ValueError("M3_RESULT_ATTEMPT_MISMATCH")
        if "boltz_version" in manifest or "executed_seed" in manifest:
            if (job.get("job_kind") != "PREDICTION" or manifest.get("boltz_version") != "2.2.1"
                    or type(manifest.get("executed_seed")) is not int or manifest["executed_seed"] != job["seed"]):
                raise ValueError("M3_RESULT_EXECUTION_MISMATCH")
        checksums = manifest["members"]
        if set(names) != set(checksums) | {"m3-result-manifest.json"}:
            raise ValueError("M3_RESULT_MEMBER_LIST_MISMATCH")
        result = {}
        for name, expected in checksums.items():
            path = PurePosixPath(name)
            if path.is_absolute() or ".." in path.parts or "\\" in name:
                raise ValueError("M3_RESULT_MEMBER_PATH_INVALID")
            result[name] = archive.read(name)
            if hashlib.sha256(result[name]).hexdigest() != expected:
                raise ValueError("M3_RESULT_MEMBER_DIGEST_MISMATCH")
        return result


def set_job(conn, job_id, state, *, error=None):
    conn.execute("UPDATE m3_cloud_boltz_job SET status=%s,error_code=%s,updated_at=now() WHERE id=%s",
                 (state, error, job_id))


def finish_plan(conn, plan_id):
    rows = conn.execute("SELECT status FROM m3_cloud_boltz_job WHERE plan_id=%s", (plan_id,)).fetchall()
    states = [row["status"] for row in rows]
    if not states or any(state in ACTIVE_JOBS for state in states):
        return
    plan = conn.execute("SELECT cancel_requested_at FROM m3_cloud_boltz_plan WHERE id=%s", (plan_id,)).fetchone()
    if plan["cancel_requested_at"]:
        count = conn.execute("""SELECT count(*) AS n FROM m3_cloud_boltz_job
                                WHERE plan_id=%s AND status='COMPLETED' AND job_kind='PREDICTION'""", (plan_id,)).fetchone()["n"]
        status = "PARTIAL" if count else "CANCELLED"
    else:
        status = "COMPLETED" if all(state == "COMPLETED" for state in states) else (
            "PARTIAL" if "COMPLETED" in states else "FAILED"
        )
    conn.execute("UPDATE m3_cloud_boltz_plan SET status=%s,updated_at=now() WHERE id=%s", (status, plan_id))


def persist_result(conn, job, plan, construct, profile, raw):
    files = unpack(raw, job)
    if job["job_kind"] == "MSA_FREEZE":
        alignment = m3_msa_vault.freeze(conn, job["study_id"], plan["approved_scope_json"]["target_accession"],
                                        construct["sequence"], files["window.csv"], "STAGE0_FREEZE_EXTERNAL")
        plan["frozen_msa_sha256"] = alignment["msa_sha256"]
        conn.execute("UPDATE m3_cloud_boltz_plan SET frozen_msa_sha256=%s WHERE id=%s",
                     (alignment["msa_sha256"], plan["id"]))
        current = plan_by_id(conn, job["study_id"], plan["id"], lock=True)
        if not current["cancel_requested_at"]:
            enqueue_predictions(conn, plan, profile)
        return
    audit = verify_d2_receipt(files, job, plan) if plan["protocol"] == "D2" else None
    # Keep the whole result ZIP as an immutable artifact. The native intake
    # handles just its prediction files and the unchanged registered inputs.
    files = {name: value for name, value in files.items()
             if "predictions" in PurePosixPath(name).parts}
    if not files:
        raise ValueError("M3_NATIVE_PREDICTIONS_MISSING")
    with ZipFile(BytesIO(get_blob(job["package_sha256"]))) as archive:
        for name in ("manifest.json", "input.yaml", "prediction_config.json", "residue-mapping.json"):
            files[name] = archive.read(name)
    files["prediction-import.json"] = json.dumps({"kind": "boltz_native",
                "accession": plan["approved_scope_json"]["target_accession"],
        "species": construct["species"], "registered_package_sha256": job["package_sha256"]}).encode()
    from . import m22_fresh_grant as fresh
    grant = fresh.current(conn, job["study_id"], result=True)
    fresh.result_members(grant, files)
    preview = m2_prediction_results.validate(conn, job["study_id"], files, "boltz_native", managed_pre_affinity=True)
    fresh.reviewed_summary(conn, job["study_id"], grant, preview)
    if audit:
        preview["runs"][0]["d2_audit"] = audit
    outcome = m2_prediction_results.commit(conn, job["study_id"], files, "boltz_native", preview,
                                           cloud_job_id=job["id"])
    if len(outcome["run_ids"]) != 1:
        raise ValueError("M3_RESULT_RUN_COUNT_MISMATCH")
    from . import m22_native_analysis
    try:
        with conn.transaction():
            pose_id = outcome["runs"][0].get("pose_id")
            selection = m22_native_analysis.select(conn, job["study_id"], outcome["run_ids"],
                                                   pose_ids=[pose_id] if pose_id else None,
                                                   requested=["HEAVY_ATOM_DISTANCE"])
    except HTTPException:
        selection = {}
    conn.execute("UPDATE m3_cloud_boltz_job SET imported_prediction_run_id=%s,analysis_job_id=%s WHERE id=%s",
                 (outcome["run_ids"][0], selection.get("id"), job["id"]))
    return selection.get("id")


class CloudWorker:
    def __init__(self, db):
        self.db = db

    async def run(self):
        while True:
            try:
                await self.step()
            except asyncio.CancelledError:
                raise
            except Exception:
                logging.getLogger(__name__).warning("M3_WORKER_STEP_FAILED")
            await asyncio.sleep(3)

    async def step(self):
        cutover = os.environ.get("ASSIGN_CUTOVER_LOCK")
        if cutover and Path(cutover).is_file():
            from scripts.assign_supervisor import file_lock
            with file_lock(Path(cutover)) as idle:
                if not idle:
                    return
        with self.db.transaction() as conn:
            job = conn.execute(
                """SELECT j.* FROM m3_cloud_boltz_job j JOIN m3_cloud_boltz_plan p ON p.id=j.plan_id
                   WHERE j.status=ANY(%s) AND p.status=ANY(%s) AND p.approved_at IS NOT NULL
                     AND (j.status <> 'QUEUED' OR j.id IN (
                         SELECT q.id FROM m3_cloud_boltz_job q
                         WHERE q.plan_id=j.plan_id AND q.status=ANY(%s)
                         ORDER BY (q.status='QUEUED'),q.created_at,q.id
                         LIMIT LEAST(4,GREATEST(1,(p.approved_scope_json->>'gpu_count')::int))))
                   ORDER BY j.updated_at,j.created_at LIMIT 1 FOR UPDATE OF j SKIP LOCKED""",
                (list(ACTIVE_JOBS), list(ACTIVE_PLANS), list(ACTIVE_JOBS)),
            ).fetchone()
            if not job:
                return
            plan = plan_by_id(conn, job["study_id"], job["plan_id"])
            try:
                profile, construct = verify_scope(conn, plan)
            except HTTPException as error:
                set_job(conn, job["id"], "FAILED", error=str(error.detail))
                finish_plan(conn, plan["id"])
                return
            remaining = int(plan["max_plan_runtime_sec"] - (utcnow() - plan["approved_at"]).total_seconds())
            stopping = bool(plan["cancel_requested_at"])
            if (stopping or remaining <= 0) and job["status"] in {"QUEUED", "UPLOADING"}:
                code = "M3_USER_CANCELLED" if stopping else "M3_PLAN_RUNTIME_LIMIT"
                set_job(conn, job["id"], "CANCELLED", error=code)
                finish_plan(conn, plan["id"])
                return
            payload = None
            if job["status"] in {"QUEUED", "UPLOADING"}:
                try:
                    with conn.transaction():
                        payload = input_files(conn, job, plan, construct)
                except psycopg.OperationalError:
                    raise
                except Exception as error:
                    code = safe_error(error, "M3_INPUT_PACKAGE_COMPILE_FAILED")
                    set_job(conn, job["id"], "FAILED", error=code)
                    finish_plan(conn, plan["id"])
                    logging.getLogger(__name__).warning("Cloud input failed for %s: %s", job["id"], code)
                    return
                conn.execute("UPDATE m3_cloud_boltz_job SET status='UPLOADING' WHERE id=%s", (job["id"],))
            conn.execute("UPDATE m3_cloud_boltz_job SET updated_at=now() WHERE id=%s", (job["id"],))

        analysis_job_id = None
        try:
            async with connect(profile, secret_for(profile)) as session:
                transport = RunnerTransport(session, profile)
                remote_id = remote_job_id(job)
                if payload:
                    await transport.upload(remote_id, payload)
                    with self.db.transaction() as conn:
                        set_job(conn, job["id"], "SUBMITTING_IN_FLIGHT")
                remote = await transport.command("status", remote_id)
                remaining = int(plan["max_plan_runtime_sec"] - (utcnow() - plan["approved_at"]).total_seconds())
                if remote["status"] == "NOT_SUBMITTED" and remaining > 0 and not stopping:
                    # Serialize the final launch against a concurrent cancellation.
                    with self.db.transaction() as conn:
                        locked = plan_by_id(conn, job["study_id"], plan["id"], lock=True)
                        current = conn.execute("SELECT attempt_id,status FROM m3_cloud_boltz_job WHERE id=%s FOR UPDATE", (job["id"],)).fetchone()
                        if current["attempt_id"] != job["attempt_id"] or current["status"] not in ACTIVE_JOBS:
                            return
                        stopping = bool(locked["cancel_requested_at"])
                        if not stopping:
                            if not payload and job["status"] != "SUBMITTING_IN_FLIGHT":
                                set_job(conn, job["id"], "RECONCILE", error="M3_REMOTE_JOB_MISSING_AFTER_SUBMIT")
                                return
                            remote = await transport.command("submit", remote_id, attempt_id=job["attempt_id"],
                                                             timeout=min(remaining, plan["max_job_runtime_sec"]))
                if (stopping or remaining <= 0) and remote["status"] not in {"COMPLETED", "CANCELLED", "FAILED", "NOT_SUBMITTED"}:
                    remote = await transport.command("cancel", remote_id)
                if remote.get("attempt_id") not in (None, str(job["attempt_id"])):
                    raise ValueError("M3_REMOTE_ATTEMPT_CONFLICT")
                if type(remote.get("gpu_index")) is int and 0 <= remote["gpu_index"] < 4:
                    info = {k:remote[k] for k in ("gpu_index", "retry_reason", "retry_from_gpu") if k in remote}
                    with self.db.transaction() as conn:
                        conn.execute("UPDATE m3_cloud_boltz_plan SET post_analysis_json=post_analysis_json || %s WHERE id=%s",
                                     (json_value({str(job["id"]):info}),plan["id"]))
                state = remote["status"]
                if state not in {"SUBMITTING_IN_FLIGHT", "SUBMITTED", "RUNNING", "COMPLETED", "FAILED", "CANCELLED", "NOT_SUBMITTED"}:
                    raise ValueError("M3_REMOTE_STATE_INVALID")
                if state == "COMPLETED":
                    with self.db.transaction() as conn:
                        current = conn.execute("""UPDATE m3_cloud_boltz_job SET status='COLLECTING',
                            error_code=NULL,updated_at=now() WHERE id=%s AND attempt_id=%s AND status=ANY(%s)
                            RETURNING id""", (job["id"], job["attempt_id"], list(ACTIVE_JOBS))).fetchone()
                        if not current:
                            return
                    packed = await transport.command("pack", remote_id)
                    raw = await transport.result(remote_id, packed)
                    with self.db.transaction() as conn:
                        state_row = conn.execute("SELECT * FROM m3_cloud_boltz_job WHERE id=%s FOR UPDATE", (job["id"],)).fetchone()
                        if state_row["attempt_id"] == job["attempt_id"] and state_row["status"] in ACTIVE_JOBS:
                            artifact = put_blob(raw)
                            conn.execute("""UPDATE m3_cloud_boltz_job SET status='COMMITTING',result_bundle_sha256=%s
                                           WHERE id=%s""", (artifact, job["id"]))
                            analysis_job_id = persist_result(conn, state_row, plan, construct, profile, raw)
                            conn.execute("""UPDATE m3_cloud_boltz_job SET status='COMPLETED',
                                           error_code=NULL,updated_at=now() WHERE id=%s""", (job["id"],))
                            finish_plan(conn, plan["id"])
                else:
                    state = "CANCELLED" if state == "NOT_SUBMITTED" else state
                    with self.db.transaction() as conn:
                        conn.execute(
                            """UPDATE m3_cloud_boltz_job SET status=%s,remote_pid=%s,remote_boot_id=%s,
                             error_code=%s,updated_at=now() WHERE id=%s AND attempt_id=%s AND status=ANY(%s)""",
                            (state, remote.get("pid"), remote.get("host_boot_id"),
                             remote.get("error_code") or ("M3_USER_CANCELLED" if stopping and state == "CANCELLED" else None), job["id"], job["attempt_id"], list(ACTIVE_JOBS)),
                        )
                        finish_plan(conn, plan["id"])
        except (OSError, asyncssh.Error):
            with self.db.transaction() as conn:
                conn.execute("""UPDATE m3_cloud_boltz_job SET error_code='M3_SSH_TRANSIENT_RETRY',updated_at=now()
                                WHERE id=%s AND attempt_id=%s AND status=ANY(%s)""",
                             (job["id"], job["attempt_id"], list(ACTIVE_JOBS)))
        except Exception as error:
            code = safe_error(error, "M3_JOB_RECONCILE_REQUIRED")
            with self.db.transaction() as conn:
                conn.execute("""UPDATE m3_cloud_boltz_job SET status='RECONCILE',error_code=%s,updated_at=now()
                                WHERE id=%s AND attempt_id=%s AND status=ANY(%s)""",
                             (code, job["id"], job["attempt_id"], list(ACTIVE_JOBS)))


        if analysis_job_id:
            try:
                await asyncio.to_thread(m2_analysis_jobs.run, self.db, job["study_id"], UUID(str(analysis_job_id)))
            except Exception:
                # A local analysis can be retried independently of an already registered cloud prediction.
                logging.getLogger(__name__).warning("M3 post-import local analysis failed for %s", analysis_job_id)


def router(db):
    api = APIRouter(prefix="/api/v1/researches/{rid}/cpu/m3", route_class=CloudRoute)

    @api.post("/constructs/full-length")
    def full_length(rid: UUID, body: FullLengthRequest):
        from .config import PLATFORM_ROOT
        from .research_management import lookup
        from .cpu_discoveries import latest_evidence
        with db.transaction() as conn:
            study=lookup(conn,rid)
            discovery=latest_evidence(conn,rid) if body.source=="UNIPROT" else {}
        accession = body.target_accession or study["target_accession"]
        if (accession != study["target_accession"]) != (body.construct_role == "OFF_TARGET"):
            reject("M3_CONSTRUCT_ROLE_CONFLICT")
        if body.source == "UNIPROT" and body.construct_role == "OFF_TARGET":
            from .scientific_playbook import protein, register_source
            target = protein(accession)
            with db.transaction() as conn:
                return register_source(conn, study, target, body.construct_role)
        fasta=body.fasta
        if body.source=="UNIPROT":
            if fasta is not None or not re.fullmatch(r"[A-Z0-9]{6,10}",study["target_accession"]):
                reject("UNIPROT_CANONICAL_ACCESSION_REQUIRED")
            accession=study["target_accession"]
            registered=discovery.get("target") or {}
            source=registered.get("source_sha256") or ""
            if registered.get("accession")!=accession or not re.fullmatch("[a-f0-9]{64}",source):
                reject("REGISTER_UNIPROT_DISCOVERY_OR_UPLOAD_FASTA")
            root=PLATFORM_ROOT/"m18-public-cache"/hashlib.sha256(str(rid).encode()).hexdigest()
            try:raw=(root/source).read_bytes()
            except FileNotFoundError:reject("REGISTER_UNIPROT_DISCOVERY_OR_UPLOAD_FASTA")
            if hashlib.sha256(raw).hexdigest()!=source:reject("UNIPROT_SOURCE_DIGEST_MISMATCH")
            target=json.loads(raw)
            if target.get("primaryAccession")!=accession or target.get("organism",{}).get("scientificName","").casefold()!=(study.get("species") or "").casefold():
                reject("UNIPROT_SEQUENCE_OR_SPECIES_MISMATCH")
            fasta=">"+accession+"\n"+target["sequence"]["value"]+"\n"
        if not fasta:
            reject("TARGET_FASTA_REQUIRED")
        record=full_length_record({**study,"target_accession":accession},fasta)
        record.update(construct_role=body.construct_role,gene_symbol=body.gene_symbol)
        with db.transaction() as conn:
            saved,_=m2_packages.ticket(conn,rid,m2_packages.history.CONSTRUCT,digest(record),record)
            return {k:saved[k] for k in ("id","accession","type","sequence_sha256","fasta_sha256")}

    @api.post("/windows")
    def window(rid: UUID, body: WindowRequest):
        from .m3_construct_window import register_window
        with db.transaction() as conn:
            study, _, registered = m2_packages.available(conn, rid)
            source = next((row for row in registered if str(row["id"]) == str(body.source_construct_id)), None)
            if not source or source["type"] != "full length" or source["canonical_positions"] != list(range(1, len(source["sequence"]) + 1)):
                reject("M3_REGISTERED_CANONICAL_SOURCE_REQUIRED")
            return register_window(conn, study, source, body.start, body.end)[1]

    @api.post("/msa")
    def alignment(rid: UUID, body: AlignmentRequest):
        with db.transaction() as conn:
            study, _, registered = m2_packages.available(conn, rid)
            source = next((row for row in registered if str(row["id"]) == str(body.construct_id)), None)
            if not source:
                reject("M3_REGISTERED_INPUT_REQUIRED")
            raw = base64.b64decode(body.data_b64, validate=True)
            return m3_msa_vault.freeze(conn, rid, source["accession"], source["sequence"], raw, "USER_UPLOADED")


    @api.post("/tools/{tool}")
    def assistant_action(rid:UUID,tool:str,body:Action):
        from .scientific_playbook import dispatch
        with db.transaction() as conn:
            return dispatch(conn,rid,tool,body)

    @api.get("/consensus")
    def consensus(rid: UUID):
        from .seed_consensus import load_groups
        with db.transaction() as conn:
            return {"groups":load_groups(conn,rid)}

    @api.get("/options")
    def options(rid: UUID):
        with db.transaction() as conn:
            return evidence_targets(conn, rid)

    @api.get("/plans")
    def plans(rid: UUID):
        with db.transaction() as conn:
            rows = conn.execute("SELECT * FROM m3_cloud_boltz_plan WHERE study_id=%s ORDER BY created_at DESC LIMIT 50",
                                (rid,)).fetchall()
            return serializable([deadline_view(r) for r in rows])

    @api.post("/plans")
    def create(rid: UUID, body: PlanInput):
        with db.transaction() as conn:
            return create_plan(conn, rid, body)

    @api.get("/plans/{plan_id}")
    def detail(rid: UUID, plan_id: UUID):
        with db.transaction() as conn:
            row = plan_by_id(conn, rid, plan_id)
            jobs = conn.execute("SELECT * FROM m3_cloud_boltz_job WHERE plan_id=%s ORDER BY created_at", (plan_id,)).fetchall()
            for job in jobs:
                job.update((row.get("post_analysis_json") or {}).get(str(job["id"]),{}))
                job.pop("idempotency_token",None)
                job.pop("remote_job_dir",None)
                if job["analysis_job_id"]:
                    event = m2_analysis_jobs.latest_event(conn, rid, {"id": job["analysis_job_id"]},
                                                          (m2_analysis_jobs.END, m2_analysis_jobs.STOP))
                    metadata = event.get("metadata", {})
                    status = metadata.get("status", "PENDING")
                    if event.get("kind") == m2_analysis_jobs.STOP:
                        status = "CANCELLED"
                    if status == "COMPLETED" and not any(
                            stage.get("method") == "HEAVY_ATOM_DISTANCE" and stage.get("result")
                            for stage in metadata.get("stages", [])):
                        status = "PARTIAL"
                    job["analysis_status"] = status
            return serializable({**row, "jobs": jobs})

    @api.post("/plans/{plan_id}/approve")
    def approve(rid: UUID, plan_id: UUID, body: Approval):
        with db.transaction() as conn:
            return approve_plan(conn, rid, plan_id, body.plan_sha256,
                                confirm_external_msa=body.confirm_external_msa)

    @api.post("/plans/{plan_id}/retry")
    def retry(rid: UUID, plan_id: UUID):
        with db.transaction() as conn:
            return retry_plan(conn, rid, plan_id)

    @api.post("/plans/{plan_id}/cancel")
    def cancel(rid: UUID, plan_id: UUID):
        with db.transaction() as conn:
            return cancel_plan(conn, rid, plan_id)

    return api
