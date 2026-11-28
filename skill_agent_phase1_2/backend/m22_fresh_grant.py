"""Operator-pinned Fresh validation, independent of historical validation reservations."""
from datetime import datetime, timezone
from hashlib import sha256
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
PORTS = {"candidate": (35770, 35771, 35872), "formal": (20770, 20771, 20872)}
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


def checked_revision(data, expected):
    if data.get("schema") == "assign.m22.fresh-grant.v1":
        return None
    revision = data.get("input_revision")
    require(data.get("schema") == "assign.m22.fresh-grant.v2" and expected == "candidate"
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
    revision = checked_revision(data, expected)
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
        require(data["phase"] == "REVIEWED_RESULT" and SHA.fullmatch(data["previous_grant_sha256"] or ""))
        require(all(isinstance(data[k], str) and SHA.fullmatch(data[k]) for k in ("result_members_sha256","result_transfer_sha256")),
                "FRESH_REVIEWED_RESULT_HASHES_REQUIRED")
        proof = data["execution"]
        hash_keys = {"package_sha256", "input_yaml_sha256", "receipt_sha256"}
        if revision:
            hash_keys.add("specification_sha256")
        require(isinstance(proof, dict) and set(proof) == hash_keys | {"attempt_id", "run_id"})
        require(all(SHA.fullmatch(proof[k]) for k in hash_keys)
                and all(re.fullmatch("[A-Za-z0-9_.:-]{1,160}", proof[k]) for k in ("attempt_id", "run_id")))
    expires = datetime.fromisoformat(data["expires_at"])
    require(expires.tzinfo is not None, "FRESH_EXPIRY_REQUIRED")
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
        if current and current["grant_sha256"] == g["sha256"]:
            return
        scope = digest({k:g[k] for k in IDENTITY})
        revision = g.get("input_revision")
        if not current:
            require(not revision and g["phase"] == "INPUT_ONLY" and g["previous_grant_sha256"] is None, "FRESH_INPUT_GRANT_REQUIRED_FIRST")
        else:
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
            require(introducing or renewal or (previous == "INPUT_ONLY" and g["phase"] == "REVIEWED_RESULT") or g["phase"] == "CLOSED",
                    "FRESH_GRANT_REPLACEMENT_DENIED")
        if g["phase"] == "CLOSED":
            verify_close(c, g)
        if g["phase"] == "REVIEWED_RESULT":
            pin = package_pin(c, g, revised=bool(revision))
            require(pin and pin["package_sha256"] == g["execution"]["package_sha256"]
                    and (not revision or pin["specification_sha256"] == g["execution"]["specification_sha256"]),
                    "FRESH_EXECUTION_ORIGINAL_PACKAGE_REQUIRED")
        active()
        ticket(c, g["research_id"], PIN, g["sha256"], {"grant_sha256":g["sha256"], "scope":scope,
               "environment":g["environment"], "phase":g["phase"], "campaign":CAMPAIGN,
               "expires_at":g["expires_at"], "previous_grant_sha256":g["previous_grant_sha256"],
               "reconciliation_sha256":g.get("reconciliation_sha256"), "input_revision":revision})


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


def current(c, rid, *, result=False):
    g = active()
    if g:
        c.execute("SELECT pg_advisory_xact_lock_shared(hashtextextended(%s,0))", ("fresh-deployment",))
        require(g["phase"] != "CLOSED" and str(rid) == g["research_id"] and (not result or g["phase"] == "REVIEWED_RESULT"))
        row = c.execute("SELECT metadata FROM input_batches WHERE kind=%s ORDER BY created_at DESC,id DESC LIMIT 1",
                        (PIN,)).fetchone()
        require(row and row["metadata"]["grant_sha256"] == g["sha256"], "FRESH_DEPLOYMENT_PIN_CHANGED")
    return g


def idempotency_endpoint(method, path):
    # A cached preview/commit from another grant may never regain execution rights on replay.
    endpoint = method + ":" + path
    g = active()
    return endpoint + "@fresh/" + g["sha256"] if g else endpoint


def http_write(path, method):
    g = active()
    if not g:
        return
    prefix = f"/api/v1/researches/{g['research_id']}/cpu/"
    require(g["phase"] != "CLOSED" and method == "POST" and path.startswith(prefix), "FRESH_ROUTE_NOT_AUTHORIZED")
    resource = path[len(prefix):]
    # Context selection is UI state. Granting it never grants another research or capability.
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
    require(kind == "boltz_native", "FRESH_NATIVE_ONLY")
    if original_zip(c, rid, g, files):
        return
    require(g["phase"] == "REVIEWED_RESULT", "FRESH_ORIGINAL_ZIP_REQUIRED")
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
    return matches[0]["id"], matches[0]["poses"][0]["pose_id"]


def method_scope(c, g, rid, operation, context):
    require(g and g["phase"] == "REVIEWED_RESULT" and str(rid) == g["research_id"])
    if operation == "native_registration":
        require(verified_run(g, context), "FRESH_APPROVED_ATTEMPT_REQUIRED")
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
        names = {"HEAVY_ATOM_DISTANCE":"distance", "PLIP_CHEMICAL":"plip"}
        require(methods and all(names.get(m) in g["methods"] for m in methods))
