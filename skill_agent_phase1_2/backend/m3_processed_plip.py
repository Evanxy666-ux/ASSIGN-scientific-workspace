"""Read-only custody verification and local chemical reconstruction for managed M3 poses."""
import json
import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from . import m22_fresh_grant as fresh
from .config import PLATFORM_ROOT, PROJECT, rdkit_command
from .cpu_storage import get_blob, put_blob
from ..scientific.contracts import digest
from ..scientific.m2_plip_qualification import require
from ..scientific.m3_processed_pose import source_binding


def admitted(conn, rid, run, pose):
    if (run.get("result_binding") != "M3_CLOUD_TRANSPORT_BOUND_OUTPUT"
            or pose.get("qualifications", {}).get("plip") != "POSED_SDF_REQUIRED" or fresh.for_study(rid)):
        return None
    source = source_binding(run, pose)
    job = conn.execute(
        """SELECT j.id, j.attempt_id, j.molecule_id, j.seed, j.package_sha256, j.result_bundle_sha256,
                  j.imported_prediction_run_id, p.plan_sha256, p.approved_scope_json
             FROM m3_cloud_boltz_job j JOIN m3_cloud_boltz_plan p ON p.id=j.plan_id AND p.study_id=j.study_id
            WHERE j.id=%s AND j.study_id=%s AND j.job_kind='PREDICTION' AND j.status='COMPLETED'
                  AND p.approved_at IS NOT NULL AND p.protocol='STANDARD'""", (source["job_id"], rid)).fetchone()
    require(job and str(rid) == source["research_id"] and str(job["id"]) == source["job_id"]
            and str(job["attempt_id"]) == source["attempt_id"] and str(job["imported_prediction_run_id"]) == source["run_id"]
            and job["molecule_id"] == source["molecule_id"] and job["seed"] == source["executed_seed"]
            and job["package_sha256"] == source["input_package_sha256"]
            and job["result_bundle_sha256"] == source["result_bundle_sha256"]
            and digest(job["approved_scope_json"]) == job["plan_sha256"] == source["approved_plan_sha256"],
            "M3_COMPLETED_JOB_CUSTODY_REQUIRED")
    scope = job["approved_scope_json"]
    require(scope["study_id"] == source["research_id"] and scope["construct_id"] == source["construct_id"]
            and scope["sequence_sha256"] == source["sequence_sha256"] and scope["protocol"] == "STANDARD"
            and scope["molecules"].get(source["molecule_id"]) == source["identity_hash"]
            and source["executed_seed"] in scope["seeds"], "M3_APPROVED_SCOPE_MISMATCH")
    return source


def effective_pose(run, pose, molecule, source):
    with TemporaryDirectory(prefix="processed-pose-", dir=PLATFORM_ROOT) as folder:
        root = Path(folder)
        (root / "input.json").write_text(json.dumps({"run": run, "pose": pose, "molecule": molecule}), encoding="utf-8")
        (root / "result.zip").write_bytes(get_blob(source["result_bundle_sha256"]))
        (root / "package.zip").write_bytes(get_blob(source["input_package_sha256"]))
        result = subprocess.run(rdkit_command("skill_agent_phase1_2.scientific.m3_processed_pose", str(root)),
                                cwd=PROJECT, capture_output=True, timeout=90, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if result.returncode:
            reason = result.stdout.strip().decode("ascii", errors="replace")
            raise ValueError(reason if re.fullmatch(r"[A-Z][A-Z0-9_]{2,95}", reason) else "M3_PROCESSED_POSE_INVALID")
        raw_proof = (root / "proof.json").read_bytes()
        proof = json.loads(raw_proof)
        ligand = put_blob((root / "ligand.sdf").read_bytes())
        require(proof["source"] == source and proof["original_posed_sdf"] is False
                and proof["mapping"]["posed_sdf_sha256"] == ligand, "M3_DERIVED_LIGAND_PROOF_MISMATCH")
        return {**pose, "artifacts": {**pose["artifacts"], "ligand": ligand},
                "qualifications": {**pose["qualifications"], "plip": "REQUIRES_STRICT_REVIEW"},
                "processed_pose_proof_sha256": put_blob(raw_proof), "affinity_association": "STRUCTURE_STAGE_ONLY"}


def verify_result(pose, source, raw):
    proof = json.loads(get_blob(raw["processed_pose_proof_sha256"]))
    ligand = proof["mapping"]["posed_sdf_sha256"]
    require(proof["source"] == source and source["pose_id"] == pose["id"] and source["research_id"] == pose["research_id"]
            and proof["original_posed_sdf"] is False and proof["coordinate_layer"] == pose["layer"] == "STRUCTURE_STAGE"
            and proof["mapping"]["coordinate_source_sha256"] == proof["members"]["coordinates"]["sha256"]
                == source["coordinate_source_sha256"] == pose["artifacts"]["coordinates"]
            and raw["preflight"]["graph_read"]["sdf_sha256"] == ligand
            and raw["input_hashes"] == {**pose["artifacts"], "ligand": ligand}, "M3_DERIVED_PLIP_RESULT_MISMATCH")
    get_blob(ligand)
