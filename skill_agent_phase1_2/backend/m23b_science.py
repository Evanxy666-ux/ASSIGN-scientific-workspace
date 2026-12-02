"""Scoped B science client. Only a verified model decision can start the one CPU job."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import HTTPException

from . import m23_ab_scope

CASES = {"B1": ("assign_b1_after", 43774), "B2": ("assign_b2_before", 43775),
         "B3": ("assign_b3_before", 43776)}
RID = "678e058f-19fe-4ab1-aa64-36d41919ccac"
RUN = "7d5499c1-0f71-4f1d-99b8-7f620d7c7282"
NATIVE = "e78a0b5b-9cf6-47e9-baa8-a38600d4d1bf"
REFERENCE = "d39e6a24-06c0-45af-8548-9a6284527dd7"
OBJECTIVE = "核对这两个构象在 4.0 Å 下的受体接触重叠，说明依据和限制。"
METHOD = "HEAVY_ATOM_DISTANCE"
VERSION = {"B1":"d7a0ae0f8fe334761190981c4fe4a10f133e7fac4a28bf74c2cdfec41e5ccb69",
           "B2":"0393bf48e8657e021af8d94ee25cb71a6eeeb024c2d1183d83c322ef86626c76",
           "B3":"0393bf48e8657e021af8d94ee25cb71a6eeeb024c2d1183d83c322ef86626c76"}

def require(ok, reason, status=409):
    if not ok:
        raise HTTPException(status, reason)


def registry(case):
    require(case in CASES, "B_CASE_NOT_AVAILABLE",404)
    path = Path(os.environ["ASSIGN_M23B_REGISTRY_FILE"])
    raw = path.read_bytes()
    pin = hashlib.sha256(raw).hexdigest()
    require(pin == os.environ["ASSIGN_M23B_REGISTRY_SHA256"], "B_REGISTRY_CHANGED")
    spec = json.loads(raw)
    view = spec["views"][case]
    bind = spec["binding"]
    dbname, port = CASES[case]
    require(spec["schema"] == "assign.m23b.science-registry.v1" and spec["port"] == 43772
            and spec["service_origin"] == "http://127.0.0.1:43770" and view["database"] == dbname
            and view["dataset_version"] == VERSION[case]
            and view["reader_origin"] == f"http://127.0.0.1:{port}"
            and bind["research_id"] == RID and bind["run_id"] == RUN and bind["native_pose_id"] == NATIVE
            and bind["reference_pose_id"] == REFERENCE and bind["method"] == METHOD and bind["question"] == OBJECTIVE
            and [bind[k] for k in ("cpu_limit","unique_pair_limit","threshold_limit","recovery_limit")] == [1,1,4,0]
            and bind["thresholds"] == [3.5,4,4.5,5], "B_SCOPE_INVALID")
    return spec, view, pin


def _request(settings, case, command, payload):
    spec, view, _ = registry(case)
    addr = urlsplit(settings.dsn)
    require(settings.origin == spec["service_origin"] and settings.api_host == "127.0.0.1:43771"
            and addr.hostname == "127.0.0.1" and addr.port == 43772
            and addr.path in {"/"+v[0] for v in CASES.values()}, "B_PRIMARY_SCOPE_REQUIRED", 403)
    variable = "ASSIGN_M23B_B2_WRITE_DSN" if command == "submit" else f"ASSIGN_M23B_{case}_READ_DSN"
    dsn = os.environ[variable]
    address = urlsplit(dsn)
    role = "assign_b2_science_writer" if command == "submit" else "assign_reviewed_reader"
    require(address.hostname=="127.0.0.1" and address.port==43772 and address.path=="/"+view["database"]
            and address.username==role and not address.query and not address.fragment,
            "B_SCIENCE_CONNECTION_SCOPE",403)
    if command == "submit":
        require(case=="B2", "B_CASE_READ_ONLY",403)
    keep = {"SYSTEMROOT","WINDIR","COMSPEC","TEMP","TMP","USERPROFILE","APPDATA","LOCALAPPDATA","PATH"}
    env = {k: os.environ[k] for k in keep if k in os.environ}
    env.update(ASSIGN_INSTANCE_MODE="local-review",ASSIGN_INSTANCE_DATA_ROOT=view["artifact_root"],
               ASSIGN_M23B_REGISTRY_FILE=os.environ["ASSIGN_M23B_REGISTRY_FILE"],
               ASSIGN_M23B_REGISTRY_SHA256=os.environ["ASSIGN_M23B_REGISTRY_SHA256"],
               ASSIGN_DATABASE_URL=dsn,ASSIGN_PLATFORM_ORIGIN=view["reader_origin"],
               ASSIGN_LOOPBACK_API_PORT=str(CASES[case][1]), ASSIGN_M2_VALIDATION_PROFILE="product",
               ASSIGN_PROCESS_ROLE="worker" if command=="submit" else "api", PYTHONDONTWRITEBYTECODE="1")
    root = Path(__file__).resolve().parents[2]
    try:
        proc = subprocess.run([sys.executable,"-B","-X","utf8","-m",
            "skill_agent_phase1_2.backend.m23b_science_worker",case,command],input=json.dumps(payload).encode(),
            cwd=root,env=env,capture_output=True,timeout=360 if command=="submit" else 45,
            creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    except subprocess.TimeoutExpired:
        raise HTTPException(409,"B_SCIENCE_STATE_REQUIRES_RECONCILIATION") from None
    try:
        out=json.loads(proc.stdout)
    except (ValueError,UnicodeError):
        raise HTTPException(409,"B_SCIENCE_WORKER_REQUIRES_RECONCILIATION") from None
    require(proc.returncode==0 and out.get("case_id")==case, out.get("error","B_SCIENCE_WORKER_FAILED"))
    return out


def _grant(settings, case):
    g, pin = m23_ab_scope.authorized(settings, "B", RID, case)
    _, _, scope_pin=registry(case)
    require(g["inputs"]["scope_b_sha256"]==scope_pin, "B_SCOPE_GRANT_DRIFT",403)
    cases = [x for x in g["cases"] if x["track"]=="B" and g["studies"].get(x["study"])==RID and x["view"]==case]
    require(g["mode"]=="candidate" and len(cases)==1 and cases[0]["dataset_version"]==VERSION[case]
            and cases[0]["objective_sha256"]==hashlib.sha256(OBJECTIVE.encode()).hexdigest(),
            "B_SCOPE_GRANT_OBJECTIVE_DRIFT",403)
    return {"grant_sha256":pin, "expires_at":g["expires_at"]}


def _active_authority(settings, case_id):
    # Archived runs are opened from their existing checkpoint. A new Agent observation
    # always records its own current grant, including seats with no CPU execution.
    return _grant(settings, case_id) if os.environ.get("ASSIGN_M23_AB_GRANT_FILE") else {}


def inspect(settings, case_id):
    return _request(settings, case_id, "inspect", _active_authority(settings, case_id))


def submit(settings, case_id, *, agent_run_id, decision_id, observation_id):
    require(case_id=="B2", "B_CASE_READ_ONLY",403)
    authority = _grant(settings, case_id)
    require(str(UUID(str(agent_run_id)))==str(agent_run_id) and str(UUID(str(decision_id)))==str(decision_id),
            "B_SCIENCE_DECISION_RECEIPT_REQUIRED",403)
    from .m23b_agent import verify_decision
    verify_decision(settings, case_id=case_id, agent_run_id=agent_run_id, decision_id=decision_id,
                    observation_id=observation_id, action="REQUEST_ONE_NATIVE_DISTANCE")
    try:
        return _request(settings,case_id,"submit",{**authority,"agent_run_id":str(agent_run_id),
                        "decision_id":str(decision_id),"observation_id":observation_id})
    except HTTPException as exc:
        if exc.detail not in {"B_SCIENCE_STATE_REQUIRES_RECONCILIATION",
                              "B_SCIENCE_WORKER_REQUIRES_RECONCILIATION",
                              "B_SCIENCE_EXECUTION_REQUIRES_RECONCILIATION"}:
            raise
        recovered = _request(settings,case_id,"inspect",{})
        claim = recovered["evidence"].get("b_claim") or {}
        if (recovered.get("task_id") and claim.get("agent_run")==str(agent_run_id)
                and claim.get("decision")==str(decision_id) and claim.get("observation_id")==observation_id):
            return recovered
        raise


def status(settings, case_id, *, task_id):
    return _request(settings,case_id,"status",{**_active_authority(settings, case_id), "task_id":str(UUID(str(task_id)))})


def read(settings, case_id, *, task_id):
    return _request(settings,case_id,"read",{**_active_authority(settings, case_id), "task_id":str(UUID(str(task_id)))})


def _historical_grant(case_id, run):
    # Archived grants attest the scope of a saved Run. They never authorize a new action.
    pin = run.get("grant_sha")
    require(isinstance(pin, str) and len(pin) == 64, "B_ARCHIVED_GRANT_REQUIRED", 403)
    entries = json.loads(os.environ.get("ASSIGN_M23B_HISTORY_GRANTS", "{}"))
    if pin == os.environ.get("ASSIGN_M23_AB_GRANT_SHA256"):
        entries[pin] = {"grant":os.environ["ASSIGN_M23_AB_GRANT_FILE"],
                        "approval":os.environ["ASSIGN_M23_AB_OPERATOR_APPROVAL_FILE"],
                        "approval_sha256":os.environ["ASSIGN_M23_AB_OPERATOR_APPROVAL_SHA256"]}
    binding = entries.get(pin)
    require(isinstance(binding, dict), "B_ARCHIVED_GRANT_REQUIRED", 403)
    grant_raw = Path(binding["grant"]).read_bytes()
    approval_raw = Path(binding["approval"]).read_bytes()
    require(hashlib.sha256(grant_raw).hexdigest() == pin and hashlib.sha256(approval_raw).hexdigest() == binding["approval_sha256"],
            "B_ARCHIVED_APPROVAL_CHANGED", 403)
    grant, approval = json.loads(grant_raw), json.loads(approval_raw)
    _, view, registry_pin = registry(case_id)
    expected = hashlib.sha256(OBJECTIVE.encode()).hexdigest()
    matches = [seat for seat in grant["cases"] if seat["track"] == "B" and seat["view"] == case_id and
               grant["studies"].get(seat["study"]) == RID and seat["dataset_version"] == view["dataset_version"] and
               seat["objective_sha256"] == expected]
    require(approval.get("grant_sha256") == pin and approval.get("decision") == "APPROVED" and
            approval.get("campaign") == grant["campaign"] and approval.get("mode") == grant.get("mode") == "candidate" and
            grant["inputs"]["scope_b_sha256"] == registry_pin and
            run["study"] == RID and run["case_id"] == case_id and run["objective"] == OBJECTIVE and
            run["dataset_version"] == view["dataset_version"] and len(matches) == 1,
            "B_ARCHIVED_GRANT_SCOPE_CHANGED", 403)


def historical_source(settings, run):
    """Revalidate just the immutable sources recorded for this Run, using a reader connection."""
    case = run["case_id"]
    _historical_grant(case, run)
    prior = run["observation"]
    task = prior.get("task_id")
    if task and prior.get("threshold_4"):
        current = _request(settings, case, "read", {"task_id": task})
    else:
        current = _request(settings, case, "inspect", {})
    for k in ("research_id", "run_id", "native_pose_id", "reference_pose_id", "dataset_version", "case_id", "objects"):
        require(prior[k] == current[k], "B_ARCHIVED_OBJECT_CHANGED", 409)
    old, fresh = prior["evidence"], current["evidence"]
    for k in ("native_input_sha256", "experimental_result_id", "experimental_result_sha256"):
        require(old.get(k) and old[k] == fresh.get(k), "B_ARCHIVED_EVIDENCE_CHANGED", 409)
    for k in ("native_result_id", "native_result_sha256", "start_event_id", "terminal_id"):
        require(old.get(k) is None or old[k] == fresh.get(k), "B_ARCHIVED_EVIDENCE_CHANGED", 409)
    require((not task or task == current["task_id"]) and
            all(row in fresh["threshold_records"] for row in old["threshold_records"]) and
            (not prior.get("threshold_4") or prior["threshold_4"] == current.get("threshold_4")),
            "B_ARCHIVED_COMPARISON_CHANGED", 409)
    return current
