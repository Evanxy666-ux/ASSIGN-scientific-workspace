"""Regression coverage for the ordinary-study, processed-graph PLIP input path."""
import json
from unittest.mock import Mock

import pytest

from skill_agent_phase1_2.backend import m3_processed_plip as plip
from skill_agent_phase1_2.scientific import m3_processed_pose as chemistry
from skill_agent_phase1_2.scientific.contracts import digest


def test_plain_upload_and_unrelated_qualification_have_no_managed_derivation():
    pose = {"qualifications": {"plip": "POSED_SDF_REQUIRED"}}
    assert plip.admitted(None, "study", {"result_binding": "USER_SUPPLIED"}, pose) is None
    assert plip.admitted(None, "study", {"result_binding": "M3_CLOUD_TRANSPORT_BOUND_OUTPUT"},
                         {"qualifications": {"plip": "REQUIRES_STRICT_REVIEW"}}) is None


def test_completed_job_and_signed_scope_are_required(monkeypatch):
    scope = {"study_id": "study", "construct_id": "construct", "sequence_sha256": "sequence", "protocol": "STANDARD",
             "molecules": {"molecule": "identity"}, "seeds": [17]}
    source = {"research_id": "study", "job_id": "job", "attempt_id": "attempt", "run_id": "run", "molecule_id": "molecule",
              "executed_seed": 17, "input_package_sha256": "input", "result_bundle_sha256": "result",
              "approved_plan_sha256": digest(scope), "construct_id": "construct", "sequence_sha256": "sequence", "identity_hash": "identity"}
    job = {"id": "job", "attempt_id": "attempt", "imported_prediction_run_id": "run", "molecule_id": "molecule",
           "seed": 17, "package_sha256": "input", "result_bundle_sha256": "result", "approved_scope_json": scope,
           "plan_sha256": digest(scope)}
    conn = Mock()
    conn.execute.return_value.fetchone.return_value = job
    monkeypatch.setattr(plip, "source_binding", lambda run, pose: source)
    monkeypatch.setattr(plip.fresh, "for_study", lambda rid: None)
    run = {"result_binding": "M3_CLOUD_TRANSPORT_BOUND_OUTPUT"}
    pose = {"qualifications": {"plip": "POSED_SDF_REQUIRED"}}
    assert plip.admitted(conn, "study", run, pose) == source
    job["attempt_id"] = "other"
    with pytest.raises(ValueError, match="CUSTODY"):
        plip.admitted(conn, "study", run, pose)
    job["attempt_id"] = "attempt"
    scope["seeds"].clear()
    with pytest.raises(ValueError, match="CUSTODY"):
        plip.admitted(conn, "study", run, pose)


def test_derived_result_keeps_all_original_inputs_and_exact_ligand(monkeypatch):
    source = {"pose_id": "pose", "research_id": "study", "coordinate_source_sha256": "cif"}
    pose = {"id": "pose", "research_id": "study", "layer": "STRUCTURE_STAGE", "artifacts": {"coordinates": "cif", "input_yaml": "yaml"}}
    proof = {"source": source, "original_posed_sdf": False, "coordinate_layer": "STRUCTURE_STAGE",
             "mapping": {"coordinate_source_sha256": "cif", "posed_sdf_sha256": "sdf"}, "members": {"coordinates": {"sha256": "cif"}}}
    monkeypatch.setattr(plip, "get_blob", {"proof": json.dumps(proof).encode(), "sdf": b"sdf"}.__getitem__)
    result = {"processed_pose_proof_sha256": "proof", "preflight": {"graph_read": {"sdf_sha256": "sdf"}},
              "input_hashes": {**pose["artifacts"], "ligand": "sdf"}}
    plip.verify_result(pose, source, result)
    for field in ("coordinates", "input_yaml", "ligand"):
        with pytest.raises(ValueError, match="DERIVED_PLIP_RESULT_MISMATCH"):
            plip.verify_result(pose, source, {**result, "input_hashes": {**result["input_hashes"], field: "other"}})
    with pytest.raises(ValueError, match="DERIVED_PLIP_RESULT_MISMATCH"):
        plip.verify_result(pose, {**source, "pose_id": "other"}, result)


def test_data_wrapper_is_never_evaluated():
    import pickle
    with pytest.raises(ValueError, match="UNSUPPORTED_MOLECULE_WRAPPER"):
        chemistry.safe_rdkit_bytes(pickle.dumps({"LIG": 42}, protocol=4), "LIG")
