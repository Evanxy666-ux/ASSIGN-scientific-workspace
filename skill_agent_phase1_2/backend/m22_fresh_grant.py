"""Operator-pinned Fresh validation, independent of historical validation reservations."""
from datetime import datetime, timezone
from hashlib import sha1, sha256
import json
from io import BytesIO
from zipfile import ZipFile
import os
from pathlib import Path
import re
from urllib.parse import urlparse
from uuid import UUID

from fastapi import HTTPException

from .cpu_research import ticket
from .cpu_storage import get_blob
from ..scientific.m2_external_handoff import specification
from ..scientific.contracts import digest

CAMPAIGN = "p2y14r-fresh-01"
PIN = "M22_FRESH_DEPLOYMENT"
LEDGER = "M22_FRESH_RESERVATION"
PORTS = {"candidate": (35770, 35771, 35872), "formal": (20770, 20771, 20872),
         "formal-rehearsal": (39270, 39271, 39272)}
LIMITS = {"run": 1, "pose": 1, "molecule": 0, "study": 0, "construct": 1,
          "distance": 1, "plip": 1, "global": 1, "pocket": 1, "pair": 1,
          "threshold": 4, "plip_pair": 0, "snapshot": 1, "report_files": 8,
          "figures": 10, "group": 0, "occupancy": 0, "ligand_rmsd": 0}
METHODS = {"distance", "plip", "global", "pocket", "comparison", "report", "capture"}
IDENTITY = ("campaign", "environment", "research_id", "molecule_id", "full_inchikey", "target",
            "species", "length", "seed", "sequence_sha256", "msa_sha256", "anchor_id")
SHA = re.compile("[0-9a-f]{64}")


def require(ok, reason="FRESH_SCOPE_NOT_AUTHORIZED"):
    if not ok:
        raise HTTPException(403, reason)


REVISION_KEYS = {"number", "change", "original_grant_sha256", "original_package_sha256",
                 "original_specification_sha256", "construct_id"}


SOURCE_SCHEMA = "assign.m22.reviewed-external-source-grant.v1"
SOURCE_KEYS = {"pinset_sha256", "package_sha256", "specification_sha256", "native_sha256",
               "p3_sha256", "reviewer_sha256", "external_research_id", "attempt_id", "release_sha"}


ANALYSIS_SCHEMA = "assign.m22.fresh-grant.v3"
ANALYSIS_PHASE = "ANALYSIS_ONLY"


def _operator_proof(variable, expected):
    path = Path(os.environ.get(variable, ""))
    require(path.is_absolute(), "FRESH_ANALYSIS_EVIDENCE_REQUIRED")
    try:
        with path.open("rb") as f:
            raw = f.read(16385)
        require(len(raw) <= 16384 and sha256(raw).hexdigest() == expected,
                "FRESH_ANALYSIS_EVIDENCE_CHANGED")
        return json.loads(raw)
    except (OSError, ValueError, TypeError) as exc:
        raise HTTPException(403, "FRESH_ANALYSIS_EVIDENCE_INVALID") from exc


def checked_repair_release(g, review, deployed):
    """An operator can attest a scoped candidate repair without replacing an active grant."""
    pin = os.environ.get("ASSIGN_M22_STAGE58_REPAIR_SHA256", "")
    require(SHA.fullmatch(pin), "FRESH_ANALYSIS_U1_RELEASE_BINDING")
    evidence = _operator_proof("ASSIGN_M22_STAGE58_REPAIR_FILE", pin)
    from . import m22_candidate_ui_revision
    schema = evidence.get("schema")
    require(g["environment"] == "candidate" and g["phase"] == ANALYSIS_PHASE
            and schema in {"assign.stage58.same-grant-repair.v1", m22_candidate_ui_revision.SCHEMA}
            and evidence.get("decision") == "APPROVE_SAME_GRANT_CANDIDATE"
            and evidence.get("source_commit") == review["deployed_commit"]
            and evidence.get("release_commit") == deployed
            and evidence.get("grant_sha256") == g["sha256"]
            and evidence.get("u1_review_sha256") == g["analysis_binding"]["ui_review_sha256"]
            and all(SHA.fullmatch(evidence.get(k) or "") for k in
                    ("prestart_audit_sha256", "regression_sha256", "independent_review_sha256")),
            "FRESH_ANALYSIS_REPAIR_RELEASE_BINDING")
    original = _operator_proof("ASSIGN_M22_STAGE58_ORIGINAL_COMPARISON_FILE",
                               review["source_comparison_sha256"])
    protected = original.get("protected_u1_git_blobs")
    require(original.get("deployed_commit") == review["deployed_commit"]
            and original.get("tested_commit") == review["tested_commit"]
            and isinstance(protected, dict) and protected
            and evidence.get("protected_u1_git_blobs") == protected,
            "FRESH_ANALYSIS_REPAIR_UI_CHANGED")
    if schema == m22_candidate_ui_revision.SCHEMA:
        return m22_candidate_ui_revision.verified_files(evidence, protected, g, deployed, _operator_proof, require)
    return protected


def verify_repair_ui_files(root, protected):
    """At startup compare the deployed bytes to the U1 Git blob inventory."""
    for relative, expected in protected.items():
        path = (root / relative).resolve()
        require(path.is_relative_to(root) and path.is_file(), "FRESH_REPAIR_UI_SOURCE_MISSING")
        data = path.read_bytes()
        header = f"blob {len(data)}".encode("ascii") + bytes([0])
        require(sha1(header + data).hexdigest() == expected, "FRESH_REPAIR_UI_SOURCE_CHANGED")


def analysis_evidence(g):
    """Read operator-pinned evidence only. No upload-supplied file paths are followed."""
    binding = g["analysis_binding"]
    prior = _read(os.environ.get("ASSIGN_M22_FRESH_PREVIOUS_FILE", ""),
                  g["previous_grant_sha256"], g["environment"])
    require(prior["phase"] == "REVIEWED_RESULT" and not prior["methods"]
            and all(prior[k] == g[k] for k in (*IDENTITY, "input_revision", "execution",
                                               "result_members_sha256", "result_transfer_sha256")),
            "FRESH_ANALYSIS_PREDECESSOR_MISMATCH")
    def read_proof(variable, digest_key):
        return _operator_proof(variable, binding[digest_key])

    source = read_proof("ASSIGN_M22_STAGE5_PINSET_FILE", "stage5_pinset_sha256")
    user = read_proof("ASSIGN_M22_STAGE58_U1_FILE", "u1_sha256")
    approval = read_proof("ASSIGN_M22_STAGE58_APPROVAL_FILE", "approval_sha256")
    require(approval.get("schema") == "assign.stage58.implementation-window.v1"
            and approval.get("research_id") == g["research_id"] and approval.get("candidate_web") == 35770
            and approval.get("decision") == "IMPLEMENT" and approval.get("window_start") == binding["approved_at"]
            and approval.get("expires_at") == g["expires_at"], "FRESH_ANALYSIS_APPROVAL_WINDOW_MISMATCH")
    hashes = source.get("hashes", {})
    require(source.get("schema") == "assign.stage5.source-and-review-pinset.v1"
            and source.get("status") == "PASS" and source.get("candidate_web") == 35770
            and source.get("execution") == g["execution"]
            and all(source.get(k) == g[k] for k in ("research_id", "molecule_id", "full_inchikey", "seed"))
            and source.get("construct_id") == g["input_revision"]["construct_id"]
            and all(hashes.get(k, {}).get("sha256") == v for k, v in (
                ("native", binding["native_sha256"]), ("p3_scientific_review", binding["p3_sha256"]),
                ("stage5_independent_admission", binding["reviewer_sha256"]), ("grant", prior["sha256"]))),
            "FRESH_ANALYSIS_REVIEW_MISMATCH")
    require(user.get("schema") == "assign.stage58.user-u1.v1" and user.get("decision") == "AUTHOR_VERIFIED"
            and user.get("candidate_web") == 35770 and user.get("research_id") == g["research_id"]
            and user.get("anchor_id") == g["anchor_id"]
            and all(user.get(k) == binding[k] for k in ("run_id", "pose_id", "approved_at"))
            and re.fullmatch(r"[0-9a-f]{40}", user.get("release_sha") or ""),
            "FRESH_ANALYSIS_U1_REQUIRED")
    tested, deployed = user["release_sha"], os.environ.get("ASSIGN_RELEASE_SHA")
    review = read_proof("ASSIGN_M22_STAGE58_UI_REVIEW_FILE", "ui_review_sha256")
    require(re.fullmatch(r"[0-9a-f]{40}", deployed or "")
            and review.get("schema") == "assign.stage58.ui-compatibility.v1" and review.get("status") == "PASS"
            and review.get("u1_sha256") == binding["u1_sha256"] and review.get("candidate_web") == 35770
            and review.get("tested_commit") == tested and re.fullmatch(r"[0-9a-f]{40}", review.get("deployed_commit") or "")
            and review.get("disposition") in {"TESTED_SAME_BUILD", "PROTECTED_UI_BLOBS_IDENTICAL"}
            and (review["disposition"] != "TESTED_SAME_BUILD" or tested == review["deployed_commit"])
            and SHA.fullmatch(review.get("source_comparison_sha256") or ""),
            "FRESH_ANALYSIS_U1_RELEASE_BINDING")
    repair = review["deployed_commit"] != deployed
    protected = checked_repair_release(g, review, deployed) if repair else None
    observed = datetime.fromisoformat(user["accepted_at"])
    require(observed.tzinfo is not None and datetime.fromisoformat(binding["approved_at"]) <= observed
            <= datetime.now(timezone.utc) and observed < datetime.fromisoformat(g["expires_at"]),
            "FRESH_ANALYSIS_U1_TIME_INVALID")
    return protected


def checked_revision(data, expected):
    if data.get("schema") == "assign.m22.fresh-grant.v1":
        return None
    revision = data.get("input_revision")
    require(data.get("schema") in {"assign.m22.fresh-grant.v2", ANALYSIS_SCHEMA} and expected == "candidate"
            and isinstance(revision, dict) and set(revision) == REVISION_KEYS
            and type(revision["number"]) is int and revision["number"] == 1
            and revision["change"] == "STANDARD_STRUCTURE_POTENTIALS_OFF_TO_ON"
            and all(isinstance(revision[k], str) and SHA.fullmatch(revision[k])
                    for k in REVISION_KEYS if k.endswith("sha256"))
            and str(UUID(revision["construct_id"])) == revision["construct_id"], "FRESH_INPUT_REVISION_SCHEMA")
    return revision


def validate(data, expected):
    require(isinstance(data, dict), "FRESH_GRANT_SCHEMA")
    extra = {"CLOSED":{"reconciliation_sha256"}, "REVIEWED_RESULT":{"result_members_sha256","result_transfer_sha256"}}.get(data.get("phase"), set())
    is_analysis = data.get("schema") == ANALYSIS_SCHEMA
    require(is_analysis == (data.get("phase") == ANALYSIS_PHASE), "FRESH_GRANT_SCHEMA")
    if is_analysis:
        extra = {"analysis_binding", "result_members_sha256", "result_transfer_sha256"}
    source = data.get("schema") == SOURCE_SCHEMA
    if source:
        binding = data.get("external_source")
        require(expected in {"formal-rehearsal", "formal"} and data.get("environment") == expected
                and data.get("phase") in {"INPUT_ONLY", "REVIEWED_RESULT", "CLOSED"} and data.get("methods") == []
                and isinstance(binding, dict) and set(binding) == SOURCE_KEYS
                and all(isinstance(binding[k], str) and SHA.fullmatch(binding[k]) for k in SOURCE_KEYS if k.endswith("sha256"))
                and re.fullmatch("[0-9a-f]{40}", binding["release_sha"] or "")
                and str(UUID(binding["external_research_id"])) == binding["external_research_id"]
                and re.fullmatch("[A-Za-z0-9_.:-]{1,160}", binding["attempt_id"] or ""),
                "FRESH_EXTERNAL_SOURCE_SCHEMA")
        extra |= {"external_source"}
    else:
        require(expected != "formal-rehearsal", "FRESH_EXTERNAL_SOURCE_ONLY")
    revision = None if source else checked_revision(data, expected)
    if revision:
        extra = extra | {"input_revision"}
    require(isinstance(data, dict) and set(data) == extra | set(IDENTITY) | {
        "schema", "phase", "expires_at", "methods", "execution", "previous_grant_sha256"}, "FRESH_GRANT_SCHEMA")
    require(data["campaign"] == CAMPAIGN
            and data["environment"] == expected and expected in PORTS, "FRESH_ENVIRONMENT_MISMATCH")
    require(all(isinstance(data[k], str) and SHA.fullmatch(data[k])
                for k in ("sequence_sha256", "msa_sha256")), "FRESH_SCOPE_DIGEST_REQUIRED")
    require(all(str(UUID(data[k])) == data[k] for k in ("research_id","anchor_id")))
    require(isinstance(data["molecule_id"], str) and data["molecule_id"].startswith("screen:")
            and re.fullmatch("[A-Z]{14}-[A-Z]{10}-[A-Z]", data["full_inchikey"])
            and bool(data["target"]) and bool(data["species"]) and type(data["length"]) is int
            and data["length"] > 0 and type(data["seed"]) is int and data["seed"] >= 0)
    methods = data["methods"]
    require(isinstance(methods, list) and len(methods) == len(set(methods)) and set(methods) <= METHODS)
    if data["phase"] == "INPUT_ONLY":
        prev = data["previous_grant_sha256"]
        require(not methods and data["execution"] is None and (prev is None or SHA.fullmatch(prev))
                and (not revision or prev is not None))
    elif data["phase"] == "CLOSED":
        require(not methods and data["execution"] is None and SHA.fullmatch(data["previous_grant_sha256"] or "")
                and SHA.fullmatch(data["reconciliation_sha256"] or ""), "FRESH_CLOSE_RECONCILIATION_REQUIRED")
    else:
        require(data["phase"] in {"REVIEWED_RESULT", ANALYSIS_PHASE} and SHA.fullmatch(data["previous_grant_sha256"] or ""))
        require(all(isinstance(data[k], str) and SHA.fullmatch(data[k]) for k in ("result_members_sha256","result_transfer_sha256")),
                "FRESH_REVIEWED_RESULT_HASHES_REQUIRED")
        proof = data["execution"]
        hash_keys = {"package_sha256", "input_yaml_sha256", "receipt_sha256"}
        if revision or source:
            hash_keys.add("specification_sha256")
        require(isinstance(proof, dict) and set(proof) == hash_keys | {"attempt_id", "run_id"})
        require(all(SHA.fullmatch(proof[k]) for k in hash_keys)
                and all(re.fullmatch("[A-Za-z0-9_.:-]{1,160}", proof[k]) for k in ("attempt_id", "run_id")))
        if source:
            require(all(proof[k] == binding[k] for k in ("package_sha256", "specification_sha256", "attempt_id")),
                    "FRESH_EXTERNAL_EXECUTION_SCOPE")
    expires = datetime.fromisoformat(data["expires_at"])
    require(expires.tzinfo is not None, "FRESH_EXPIRY_REQUIRED")
    if is_analysis:
        b = data["analysis_binding"]
        keys = {"run_id", "pose_id", "approved_at", "stage5_pinset_sha256", "u1_sha256",
                "native_sha256", "p3_sha256", "reviewer_sha256", "approval_sha256", "ui_review_sha256"}
        require(isinstance(b, dict) and set(b) == keys and revision and methods
                and all(isinstance(b[k], str) and SHA.fullmatch(b[k]) for k in keys if k.endswith("sha256"))
                and all(str(UUID(b[k])) == b[k] for k in ("run_id", "pose_id"))
                and b["pose_id"] != data["anchor_id"], "FRESH_ANALYSIS_BINDING_INVALID")
        start = datetime.fromisoformat(b["approved_at"])
        require(start.tzinfo is not None and 0 < (expires - start).total_seconds() <= 48 * 3600,
                "FRESH_ANALYSIS_WINDOW_INVALID")
    return data


def _read(path, pinned, environment):
    p = Path(path)
    require(p.is_absolute() and SHA.fullmatch(pinned or ""), "FRESH_GRANT_PIN_REQUIRED")
    try:
        with p.open("rb") as stream:
            raw = stream.read(16385)
        require(len(raw) <= 16384 and sha256(raw).hexdigest() == pinned, "FRESH_GRANT_DIGEST_MISMATCH")
        data = validate(json.loads(raw), environment)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise HTTPException(403, "FRESH_GRANT_INVALID") from exc
    return {**data, "sha256": pinned}


def active(*, check_time=True):
    path = os.environ.get("ASSIGN_M22_FRESH_GRANT_FILE")
    pinned = os.environ.get("ASSIGN_M22_FRESH_GRANT_SHA256")
    if path is None and pinned is None:
        return None
    require(path and pinned, "FRESH_GRANT_PIN_REQUIRED")
    g = _read(path, pinned, os.environ.get("ASSIGN_M22_ACCEPTANCE"))
    require(os.environ.get("ASSIGN_M2_VALIDATION_PROFILE") == g["environment"]
            and os.environ.get("ASSIGN_DISCOVERY_RECOVER_ON_START") == "0", "FRESH_VALIDATION_PROFILE_REQUIRED")
    if g.get("external_source"):
        require(os.environ.get("ASSIGN_RELEASE_SHA") == g["external_source"]["release_sha"],
                "FRESH_EXTERNAL_RELEASE_BINDING")
    if g["phase"] == ANALYSIS_PHASE:
        try:
            protected = analysis_evidence(g)
            if protected:
                g["_repair_ui_blobs"] = protected
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise HTTPException(403, "FRESH_ANALYSIS_EVIDENCE_INVALID") from exc
        if check_time:
            require(datetime.fromisoformat(g["analysis_binding"]["approved_at"]) <= datetime.now(timezone.utc),
                    "FRESH_ANALYSIS_WINDOW_INVALID")
    if check_time:
        require(datetime.now(timezone.utc) < datetime.fromisoformat(g["expires_at"]), "FRESH_AUTHORIZATION_EXPIRED")
    return g


def activate(db):
    """A bound database cannot be silently reopened under product or a larger QA grant."""
    g = active(check_time=False)
    db_port = urlparse(db.settings.dsn).port
    if not g and db_port not in {p[2] for p in PORTS.values()}:
        return
    with db.transaction() as c:
        c.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("fresh-deployment",))
        rows = c.execute("SELECT metadata FROM input_batches WHERE kind=%s ORDER BY created_at,id", (PIN,)).fetchall()
        if not g:
            require(not rows or rows[-1]["metadata"]["phase"] == "CLOSED", "FRESH_PINNED_DEPLOYMENT_REQUIRED")
            return
        web, api, port = PORTS[g["environment"]]
        require(c.execute("SELECT inet_server_port() AS port").fetchone()["port"] == db_port == port
                and urlparse(db.settings.origin).port == web and db.settings.api_host == f"127.0.0.1:{api}",
                "FRESH_ENVIRONMENT_MISMATCH")
        current = rows[-1]["metadata"] if rows else None
        if g.get("_repair_ui_blobs"):
            require(current and current["phase"] == ANALYSIS_PHASE and current["grant_sha256"] == g["sha256"],
                    "FRESH_REPAIR_EXISTING_DEPLOYMENT_REQUIRED")
            verify_repair_ui_files(Path(__file__).resolve().parents[2], g["_repair_ui_blobs"])
        if current and current["grant_sha256"] == g["sha256"]:
            return
        scope = digest({k:g[k] for k in IDENTITY})
        revision = g.get("input_revision")
        if not current:
            require(not revision and g["phase"] == "INPUT_ONLY" and g["previous_grant_sha256"] is None, "FRESH_INPUT_GRANT_REQUIRED_FIRST")
        else:
            require(current.get("external_source") == g.get("external_source"), "FRESH_EXTERNAL_SOURCE_CHANGED")
            previous = current["phase"]
            require(current["grant_sha256"] == g["previous_grant_sha256"] and current["scope"] == scope
                    and previous != "CLOSED", "FRESH_GRANT_REPLACEMENT_DENIED")
            renewal = previous == g["phase"] == "INPUT_ONLY" and datetime.now(timezone.utc) >= datetime.fromisoformat(current["expires_at"])
            introducing = bool(revision and not current.get("input_revision"))
            if introducing:
                require(previous == g["phase"] == "INPUT_ONLY"
                        and datetime.fromisoformat(g["expires_at"]) == datetime.fromisoformat(current["expires_at"]),
                        "FRESH_REVISION_MUST_PRESERVE_INPUT_WINDOW")
                original_package(c, g)
            else:
                require(current.get("input_revision") == revision, "FRESH_INPUT_REVISION_CHANGED")
            if revision and renewal and not introducing:
                require(0 < (datetime.fromisoformat(g["expires_at"]) - datetime.now(timezone.utc)).total_seconds() <= 86400,
                        "FRESH_REVISION_RENEWAL_WINDOW")
            require(introducing or renewal or (previous == "INPUT_ONLY" and g["phase"] == "REVIEWED_RESULT") or (
                    previous == "REVIEWED_RESULT" and g["phase"] == ANALYSIS_PHASE) or g["phase"] == "CLOSED",
                    "FRESH_GRANT_REPLACEMENT_DENIED")
        if g["phase"] == ANALYSIS_PHASE:
            bound_pose(c, g)
        if g["phase"] == "CLOSED":
            verify_close(c, g)
        if g["phase"] == "REVIEWED_RESULT":
            pin = package_pin(c, g, revised=bool(revision))
            require(pin and pin["package_sha256"] == g["execution"]["package_sha256"]
                    and (not (revision or g.get("external_source")) or pin["specification_sha256"] == g["execution"]["specification_sha256"]),
                    "FRESH_EXECUTION_ORIGINAL_PACKAGE_REQUIRED")
        active()
        ticket(c, g["research_id"], PIN, g["sha256"], {"grant_sha256":g["sha256"], "scope":scope,
               "environment":g["environment"], "phase":g["phase"], "campaign":CAMPAIGN,
               "expires_at":g["expires_at"], "previous_grant_sha256":g["previous_grant_sha256"],
               "reconciliation_sha256":g.get("reconciliation_sha256"), "input_revision":revision,
               "external_source":g.get("external_source")})


def verify_close(c, g):
    """Operator-reviewed evidence is independent of request uploads and scientific results."""
    require(os.environ.get("ASSIGN_RELEASE_QUIESCENT") == "1", "FRESH_CLOSE_QUIESCENCE_REQUIRED")
    require(c.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0)) AS idle",
                      ("m2:local-science",)).fetchone()["idle"], "FRESH_CLOSE_ACTIVE_LOCAL_SCIENCE")
    path = Path(os.environ.get("ASSIGN_M22_FRESH_CLOSE_RECEIPT_FILE", ""))
    require(path.is_absolute(), "FRESH_CLOSE_RECEIPT_REQUIRED")
    try:
        with path.open("rb") as stream:
            raw = stream.read(16385)
        require(len(raw) <= 16384 and sha256(raw).hexdigest() == g["reconciliation_sha256"], "FRESH_CLOSE_RECEIPT_DIGEST")
        r = json.loads(raw)
        require(r["schema"] == "assign.m22.fresh-close.v1" and r["decision"] == "RETURN_TO_PRODUCT"
                and all(r[k] == g[k] for k in ("campaign","environment","research_id","previous_grant_sha256"))
                and all(r[k] == [] for k in ("active_local", "claimed", "unknown_external", "unsettled_cost"))
                and all(isinstance(r[k], str) and SHA.fullmatch(r[k]) for k in
                        ("task_watermark_sha256", "outbound_watermark_sha256", "data_reconciliation_sha256"))
                and isinstance(r["operator_review_id"], str) and 0 < len(r["operator_review_id"]) <= 160,
                "FRESH_CLOSE_RECONCILIATION_REQUIRED")
    except (KeyError, OSError, TypeError, ValueError) as exc:
        raise HTTPException(403, "FRESH_CLOSE_RECONCILIATION_REQUIRED") from exc


def verify_deployment_pin(c, g):
    c.execute("SELECT pg_advisory_xact_lock_shared(hashtextextended(%s,0))", ("fresh-deployment",))
    row = c.execute("SELECT metadata FROM input_batches WHERE kind=%s ORDER BY created_at DESC,id DESC LIMIT 1",
                    (PIN,)).fetchone()
    require(row and row["metadata"]["grant_sha256"] == g["sha256"], "FRESH_DEPLOYMENT_PIN_CHANGED")


def multi_study():
    return os.environ.get("ASSIGN_MULTI_STUDY") == "1" and os.environ.get("ASSIGN_ENFORCE_M2_BENCHMARK_QUOTA") != "1"


def for_study(rid):
    if multi_study():
        pinned = active(check_time=False)
        if not pinned or str(rid) != pinned["research_id"]:
            return None
    return active()


def for_path(path):
    if not multi_study():
        return active()
    match = re.match(r"^/api/v1/researches/([a-fA-F0-9-]{36})(?:/|$)", path)
    return for_study(match.group(1)) if match else None


def current(c, rid, *, result=False):
    g = for_study(rid)
    if g:
        require(g["phase"] != "CLOSED" and str(rid) == g["research_id"] and (not result or g["phase"] in {"REVIEWED_RESULT", ANALYSIS_PHASE}))
        verify_deployment_pin(c, g)
    return g


def idempotency_endpoint(method, path):
    # A cached preview/commit from another grant may never regain execution rights on replay.
    endpoint = method + ":" + path
    g = for_path(path)
    return endpoint + "@fresh/" + g["sha256"] if g else endpoint


def http_write(path, method):
    g = for_path(path)
    if not g:
        return
    prefix = f"/api/v1/researches/{g['research_id']}/cpu/"
    require(g["phase"] != "CLOSED" and method == "POST" and path.startswith(prefix), "FRESH_ROUTE_NOT_AUTHORIZED")
    resource = path[len(prefix):]
    if g["phase"] == ANALYSIS_PHASE:
        if resource == "context":
            return
        allowed = {"alignments": {"global", "pocket"}, "outputs": {"report"}}
        name = resource.removeprefix("binding-predictions/")
        if resource == "binding-predictions/" + name:
            if re.fullmatch(r"analysis-jobs(?:/[0-9a-f-]{36}/(?:resume|cancel))?", name):
                allowed[name] = {"distance", "plip"}
            elif re.fullmatch(r"outputs/[0-9a-f-]{36}/render-recovery", name):
                allowed[name] = {"report"}
            elif re.fullmatch(r"alignments/[0-9a-f-]{36}/figures", name):
                allowed[name] = {"capture"}
            require(bool(allowed.get(name, set()).intersection(g["methods"])), "FRESH_ROUTE_NOT_AUTHORIZED")
            return
        require(False, "FRESH_ROUTE_NOT_AUTHORIZED")
    # Context selection is UI state. Granting it never grants another research or capability.
    if g.get("external_source"):
        if resource == "context":
            return
        if resource == "binding-predictions/reviewed-source":
            require(g["phase"] == "INPUT_ONLY", "FRESH_EXTERNAL_SOURCE_OPERATION_ONLY")
            return
        allowed = re.fullmatch(r"binding-predictions/(?:uploads(?:/[0-9a-f-]{36}/(?:parts|cancel))?|imports/[0-9a-f-]{36}/(?:validate|commit))", resource)
        require(g["phase"] == "REVIEWED_RESULT" and allowed, "FRESH_EXTERNAL_SOURCE_OPERATION_ONLY")
        return
    if resource in ("context", "binding-predictions/packages"):
        return
    if re.fullmatch(r"binding-predictions/(?:uploads(?:/[0-9a-f-]{36}/(?:parts|cancel))?|imports/[0-9a-f-]{36}/validate)", resource):
        return
    if re.fullmatch(r"binding-predictions/alignments/[0-9a-f-]{36}/figures", resource):
        require(g["phase"] == "REVIEWED_RESULT" and "capture" in g["methods"], "FRESH_METHOD_NOT_AUTHORIZED")
        return
    require(g["phase"] == "REVIEWED_RESULT" and re.fullmatch(
        r"binding-predictions/(?:imports/[0-9a-f-]{36}/commit|analysis-jobs(?:/[0-9a-f-]{36}/(?:resume|cancel))?|"
        r"alignments|outputs)", resource), "FRESH_ROUTE_NOT_AUTHORIZED")


def input_package(c, rid, molecule, construct, body, msa):
    g = current(c, rid)
    if not g:
        return
    require(g["phase"] != ANALYSIS_PHASE, "FRESH_ANALYSIS_ONLY")
    require(molecule["id"] == g["molecule_id"] and molecule["full_inchikey"] == g["full_inchikey"]
            and molecule.get("role") == "PARENT" and construct["accession"] == g["target"]
            and construct["species"].casefold() == g["species"].casefold() and construct["type"] == "full length"
            and construct["sequence_sha256"] == g["sequence_sha256"]
            and construct["canonical_positions"] == list(range(1, g["length"]+1))
            and bool(msa) and sha256(msa).hexdigest() == g["msa_sha256"], "FRESH_INPUT_IDENTITY_OR_MSA_MISMATCH")
    revision = g.get("input_revision")
    if revision:
        require(str(body.construct_id) == revision["construct_id"] == construct.get("id")
                and body.custom_construct is None, "FRESH_REVISION_ORIGINAL_CONSTRUCT_REQUIRED")
    require(body.protocol == "STANDARD" and body.guidance == "UNCONSTRAINED" and body.seed == g["seed"]
            and (body.recycling, body.sampling, body.samples, body.affinity_sampling, body.affinity_samples)
            == (3, 200, 1, 200, 3) and body.potentials is bool(revision)
            and not any((body.mw_correction, body.force,
            body.template_data, body.template_chain, body.processed_msa_data, body.canonical_contacts)),
            "FRESH_INPUT_PROTOCOL_MISMATCH")
    return g


PACKAGE = "M22_FRESH_APPROVED_INPUT"


def pin_key(g, revised):
    key = [g["campaign"], g["environment"], g["research_id"]]
    return digest(key + ["input-revision-1"] if revised else key)


def package_pin(c, g, *, revised):
    row = c.execute("SELECT metadata FROM input_batches WHERE research_id=%s AND kind=%s AND content_sha256=%s",
                    (g["research_id"], PACKAGE, pin_key(g, revised))).fetchone()
    return row["metadata"] if row else None


def original_package(c, g):
    revision = g["input_revision"]
    pin = package_pin(c, g, revised=False)
    require(pin and pin["package_sha256"] == revision["original_package_sha256"]
            and pin["grant_sha256"] == revision["original_grant_sha256"], "FRESH_REVISION_ORIGINAL_PIN_REQUIRED")
    row = c.execute("SELECT metadata FROM input_batches WHERE research_id=%s AND kind=%s AND content_sha256=%s",
                    (g["research_id"], "M2_PREDICTION_PACKAGE", pin["package_sha256"])).fetchone()
    require(row and row["metadata"]["construct_id"] == revision["construct_id"]
            and row["metadata"]["molecule_id"] == g["molecule_id"], "FRESH_REVISION_ORIGINAL_CONSTRUCT_REQUIRED")
    with ZipFile(BytesIO(get_blob(pin["package_sha256"]))) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        config = json.loads(archive.read("prediction_config.json"))
    require(manifest["protocol"] == "STANDARD" and manifest["research_id"] == g["research_id"]
            and config["potentials"] is False
            and digest(specification(manifest)) == revision["original_specification_sha256"],
            "FRESH_REVISION_ORIGINAL_SPECIFICATION_REQUIRED")
    return manifest, config


def input_members(manifest):
    return {name: value for name, value in manifest["member_hashes"].items()
            if name not in ("prediction_config.json", "run_manifest.json", "run_instructions.md")}


def record_package(c, rid, package_sha, *, manifest=None, config=None, registered_construct_id=None):
    g = current(c, rid)
    if not g:
        return
    require(g["phase"] != ANALYSIS_PHASE, "FRESH_ANALYSIS_ONLY")
    revision = g.get("input_revision")
    payload = {"package_sha256": package_sha, "grant_sha256": g["sha256"]}
    if revision:
        old, old_config = original_package(c, g)
        require(manifest and config == {**old_config, "potentials": True}
                and manifest.get("specification_version") == 2
                and all(manifest[k] == old[k] for k in ("research_id", "molecule", "protocol", "guidance", "seed"))
                and manifest["construct"] == old["construct"] and registered_construct_id == revision["construct_id"]
                and input_members(old) == input_members(manifest), "FRESH_REVISION_ONLY_POTENTIALS_ALLOWED")
        payload.update(specification_sha256=digest(specification(manifest)), input_revision=revision)
    record, _ = ticket(c, rid, PACKAGE, pin_key(g, bool(revision)), payload)
    require(record["package_sha256"] == package_sha, "FRESH_ORIGINAL_PACKAGE_ALREADY_PINNED")


def original_zip(c, rid, g, files):
    require(g["phase"] != ANALYSIS_PHASE, "FRESH_ANALYSIS_ONLY")
    if len(files) != 1 or not files[0]["name"].lower().endswith(".zip"):
        return False
    # Both pins remain eligible for input-only inspection. Admission of a scientific
    # result uses only the active pin, reviewed transfer, and execution receipt.
    pins = [package_pin(c, g, revised=False)]
    if g.get("input_revision"):
        pins.append(package_pin(c, g, revised=True))
    return any(pin and files[0]["sha256"] == pin["package_sha256"] for pin in pins)


def upload(c, rid, kind, files):
    g = current(c, rid)
    if not g:
        return
    require(g["phase"] != ANALYSIS_PHASE, "FRESH_ANALYSIS_ONLY")
    require(kind == "boltz_native", "FRESH_NATIVE_ONLY")
    if original_zip(c, rid, g, files):
        return
    require(g["phase"] == "REVIEWED_RESULT", "FRESH_ORIGINAL_ZIP_REQUIRED")
    if g.get("external_source"):
        require(len(files) == 1 and files[0]["sha256"] == g["external_source"]["native_sha256"],
                "FRESH_EXTERNAL_NATIVE_ZIP_REQUIRED")
    inventory = {f["name"]:{"size":f["size"],"sha256":f["sha256"]} for f in files}
    require(len(inventory) == len(files) and digest(inventory) == g["result_transfer_sha256"],
            "FRESH_RESULT_TRANSFER_NOT_REVIEWED")


def result_members(g, files):
    if g:
        require(g["phase"] == "REVIEWED_RESULT" and
                digest({name:sha256(raw).hexdigest() for name,raw in files.items()}) == g["result_members_sha256"],
                "FRESH_RESULT_MEMBERS_NOT_REVIEWED")


def reviewed_summary(c, rid, g, summary):
    if g:
        require(summary.get("research_id") == str(rid) and summary.get("kind") == "boltz_native"
                and summary.get("run_count") == 1 and len(summary.get("runs",[])) == 1
                and digest(summary.get("source_hashes",{})) == g["result_members_sha256"],
                "FRESH_SINGLE_REVIEWED_NATIVE_RESULT_REQUIRED")
        method_scope(c, g, rid, "native_registration", summary["runs"][0])


def verified_run(g, r):
    proof = g["execution"]
    evidence = r.get("execution_evidence") or {}
    spec = r.get("registered_specification") or {}
    if g.get("external_source") and (not proof or evidence.get("standard_witness_verified") is not True
            or spec.get("specification_sha256") != g["external_source"]["specification_sha256"]
            or any((p.get("native_chemistry") or {}).get("evidence_version") != 2 for p in r.get("poses", []))):
        return False
    if g.get("input_revision"):
        if (not proof or r.get("construct_id") != g["input_revision"]["construct_id"]
                or evidence.get("standard_witness_verified") is not True
                or spec.get("specification_sha256") != proof["specification_sha256"]
                or any(p.get("native_chemistry") and p["native_chemistry"].get("evidence_version") != 2
                       for p in r.get("poses", []))):
            return False
    return bool(proof and r.get("adapter") == "BOLTZ_NATIVE_V1" and r.get("research_id") == g["research_id"]
                and r.get("result_binding") == "VERIFIED_EXECUTION" and r.get("molecule_id") == g["molecule_id"]
                and r.get("full_inchikey") == g["full_inchikey"] and r.get("role") == "PARENT"
                and r.get("accession") == g["target"] and r.get("species","").casefold() == g["species"].casefold()
                and r.get("sequence_sha256") == g["sequence_sha256"]
                and r.get("canonical_positions") == list(range(1, g["length"]+1))
                and r.get("construct_id") and r["construct_id"] == spec.get("construct_id")
                and spec.get("molecule_id") == g["molecule_id"] and spec.get("package_sha256") == proof["package_sha256"]
                and evidence.get("status") == "INDEPENDENTLY_REVIEWED"
                and all(evidence.get(k) == v for k, v in proof.items())
                and r.get("seed") == spec.get("requested_seed") == evidence.get("executed_seed")
                == evidence.get("verified_result_seed") == g["seed"] and len(r.get("poses", [])) == 1)


def bound_pose(c, g):
    rows = c.execute("SELECT metadata FROM input_batches WHERE research_id=%s AND kind='M2_PREDICTION_RUN' "
                     "AND metadata->'execution_evidence'->>'receipt_sha256'=%s",
                     (g["research_id"],g["execution"]["receipt_sha256"])).fetchall()
    matches = [r["metadata"] for r in rows if verified_run(g, r["metadata"])]
    require(len(matches) == 1 and matches[0]["poses"][0].get("pose_id"), "FRESH_VERIFIED_REGISTERED_RUN_REQUIRED")
    pair = (matches[0]["id"], matches[0]["poses"][0]["pose_id"])
    if g["phase"] == ANALYSIS_PHASE:
        require(pair == (g["analysis_binding"]["run_id"], g["analysis_binding"]["pose_id"]),
                "FRESH_ANALYSIS_REGISTERED_POSE_MISMATCH")
    return pair


def method_scope(c, g, rid, operation, context):
    require(g and g["phase"] in {"REVIEWED_RESULT", ANALYSIS_PHASE} and str(rid) == g["research_id"])
    if operation == "native_registration":
        require(g["phase"] == "REVIEWED_RESULT" and verified_run(g, context), "FRESH_APPROVED_ATTEMPT_REQUIRED")
        return
    run_id, pose_id = bound_pose(c, g)
    scope = {pose_id, g["anchor_id"]}
    method = context.get("method")
    if operation == "contact-analysis":
        require(method in {"distance","plip"} and context.get("pose_id") == pose_id)
        if method == "plip":
            proof = context.get("chemistry") or {}
            require(proof.get("status") == "REVIEWED_INPUT_GRAPH_AND_POSE_BINDING" and context.get("ligand_sha256")
                    and proof.get("posed_sdf_sha256") == context["ligand_sha256"]
                    and proof.get("runtime_receipt_sha256") == g["execution"]["receipt_sha256"],
                    "FRESH_REVIEWED_NATIVE_CHEMISTRY_REQUIRED")
    elif operation == "contact-comparison":
        require(method == "comparison" and context.get("threshold") in (3.5, 4.0, 4.5, 5.0)
                and set(context.get("poses", [])) == scope)
    elif operation == "alignment":
        require(method in {"global","pocket"} and set(context.get("poses", [])) == scope
                and context.get("anchor") == g["anchor_id"] and not context.get("spatial", True)
                and context.get("region") == (g["anchor_id"] if method == "pocket" else None))
    elif operation == "capture":
        frame = context["frame"]
        mode = frame.get("mode")
        require(method == "capture" and context.get("view") in {"whole","pocket"}
                and frame.get("research_id") == str(rid) and frame.get("id") == context.get("frame_id")
                and frame.get("status") == "COMPLETED" and frame.get("scope") == "ANCHOR_BASED_SHARED_FRAME"
                and mode in {"GLOBAL","POCKET"} and frame.get("anchor_id") == g["anchor_id"]
                and frame.get("region_source") == (g["anchor_id"] if mode == "POCKET" else None)
                and frame.get("coordinates") == context.get("coordinates") and set(frame["coordinates"]) == scope,
                "FRESH_CAPTURE_FRAME_MISMATCH")
        charge = paid_action(c, g, "alignment", frame["key"])
        require(charge and charge["units"] == {mode.lower():1}, "FRESH_FRAME_NOT_FROM_APPROVED_ATTEMPT")
    elif operation == "report":
        require(method == "report" and context.get("runs") == [run_id] and context.get("references") == [g["anchor_id"]]
                and context.get("frames") and all(set(frame) == scope for frame in context["frames"]))
    else:
        require(False)
    require(method in g["methods"], "FRESH_METHOD_NOT_AUTHORIZED")


def paid_action(c, g, operation, key):
    action_id = digest([g["environment"],g["research_id"],operation,key])
    row = c.execute("SELECT metadata FROM input_batches WHERE research_id=%s AND kind=%s AND content_sha256=%s",
                    (g["research_id"], LEDGER, action_id)).fetchone()
    if row and row["metadata"].get("attempt_id") == g["execution"]["attempt_id"]:
        return row["metadata"]
    return None


def prepaid_captures(c, g, captures):
    """A report references each previously saved capture without charging it a second time."""
    keys = {row["fresh_capture_key"] for row in captures.values() if row.get("fresh_capture_key")}
    return sum(bool(receipt and receipt["units"] == {"figures":1})
               for receipt in (paid_action(c, g, "capture", key) for key in keys))


def check_units(operation, amounts, context, pair):
    """An action cannot declare fewer units or a different kind of computation."""
    if operation == "native_registration":
        require(amounts == {"run":1, "pose":1})
    elif operation == "capture":
        require(amounts == {"figures":1})
    elif operation == "report":
        require(set(amounts) == {"snapshot","report_files","figures"} and amounts["snapshot"] == 1
                and amounts["report_files"] == 8)
    elif operation == "contact-comparison":
        require(amounts == {"threshold":1} and pair and set(pair) == set(context["poses"]))
    else:
        require(amounts == {context["method"]:1})
    require(operation == "contact-comparison" or pair is None)


def select_job(c, rid, run_ids, pose_ids, reference, methods):
    g = current(c, rid, result=True)
    if g:
        run_id, pose_id = bound_pose(c, g)
        require(list(run_ids) == [run_id] and list(pose_ids) == [pose_id]
                and reference in (None, g["anchor_id"]))
        if g["phase"] == ANALYSIS_PHASE and "HEAVY_ATOM_DISTANCE" in methods:
            require(reference == g["anchor_id"], "FRESH_DISTANCE_REFERENCE_REQUIRED")
        names = {"HEAVY_ATOM_DISTANCE":"distance", "PLIP_CHEMICAL":"plip"}
        require(methods and all(names.get(m) in g["methods"] for m in methods))
