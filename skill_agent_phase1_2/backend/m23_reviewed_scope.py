"""Pinned, local-only permissions for archived evidence and separately activated research runs."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from urllib.parse import parse_qsl, urlencode, unquote, urlsplit, urlunsplit
from uuid import UUID

from fastapi import HTTPException

from . import m23_agent_policy as policy
from .db import Database

FAMILY = "assign.m23a.reviewed.v2"
MAIN = "assign.m23a.reviewed.main.v2"
REMEDY = "assign.m23a.reviewed.remedy.v2"
BUDGET = {"family_runs": 6, "family_invocations": 30, "family_tokens": 210000,
          "family_micro_cny": 2430000, "batch_cases": 3, "batch_invocations": 15,
          "per_case_calls": 5, "per_case_tools": 4, "preloads": 1,
          "input_tokens": 6000, "output_tokens": 1000, "concurrency": 1, "paid_retries": 0}
VIEWS = {"before", "after"}
PORTS = {"engineering": 40770, "candidate": 39770}
API_PG = {"engineering": (40771, 40772), "candidate": (39773, 40872)}
ARCHIVE_FIELDS = {"version", "environment", "origin", "api_host", "pg_port", "audit_database",
                  "studies", "views", "artifacts_root", "bindings", "legacy_manifest_sha256"}
DATA_FIELDS = {"dataset_version", "row_manifest_sha256", "artifact_manifest_sha256", "database", "reader_origin"}
GRANT_FIELDS = {"version", "family", "campaign", "release_sha", "registry_sha256", "approved_at",
                "expires_at", "objectives_sha256", "cases", "price_evidence_sha256", "price_verified_at",
                "provider", "model", "endpoint", "credential_reference", "allowed_fields", "budget",
                "main_grant_sha256", "remediation", "environment"}

INCREMENT = "assign.m23a.increment.a.v3"
INCREMENT_FAMILY = "assign.m23a.increment.v3"
INCREMENT_BUDGET = {
    "batch_cases": 3, "batch_invocations": 15, "batch_tokens": 105000, "batch_micro_cny": 1215000,
    "per_case_calls": 5, "per_case_tools": 4, "preloads": 1, "concurrency": 1, "paid_retries": 0,
    "input_tokens": 6000, "output_tokens": 1000,
}
INCREMENT_FIELDS = (GRANT_FIELDS - {"main_grant_sha256", "remediation"}) | {"predecessors"}


def require(value, name, status=403):
    if not value:
        raise HTTPException(status, name)


def unique_pairs(pairs):
    result = {}
    for name, value in pairs:
        require(name not in result, "REVIEWED_DUPLICATE_CONTRACT_FIELD")
        result[name] = value
    return result


def hex_digest(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def canonical_uuid(value):
    try:
        return isinstance(value, str) and str(UUID(value)) == value
    except (TypeError, ValueError):
        return False


def indirect(path):
    return path.is_symlink() or bool(getattr(path.lstat(), "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))


def read_pinned(name):
    pin = os.environ.get(name + "_SHA256", "")
    raw_path = os.environ.get(name + "_FILE", "")
    path = Path(raw_path)
    require(raw_path and path.is_absolute() and hex_digest(pin), "REVIEWED_CONTRACT_REQUIRED")
    try:
        require(not indirect(path), "REVIEWED_INDIRECT_CONTRACT_PATH")
        with path.open("rb") as stream:
            raw = stream.read(32769)
        require(len(raw) <= 32768 and hashlib.sha256(raw).hexdigest() == pin,
                "REVIEWED_CONTRACT_PIN_MISMATCH")
        obj = json.loads(raw, object_pairs_hook=unique_pairs)
        require(isinstance(obj, dict), "REVIEWED_INVALID_CONTRACT")
        return obj, pin
    except (OSError, ValueError, TypeError):
        raise HTTPException(403, "REVIEWED_UNREADABLE_CONTRACT") from None


def _registry(settings):
    reg, pin = read_pinned("ASSIGN_M23_REVIEWED_ARCHIVE")
    require(set(reg) == ARCHIVE_FIELDS and reg["version"] == "assign.m23.reviewed-archive.v2",
            "REVIEWED_ARCHIVE_SCHEMA")
    require(hex_digest(reg["legacy_manifest_sha256"]), "REVIEWED_LEGACY_MANIFEST_DIGEST")
    profile = reg["environment"]
    require(isinstance(profile, str) and profile in PORTS, "REVIEWED_ENVIRONMENT_REQUIRED")
    port = PORTS[profile]
    api_port, pg_port = API_PG[profile]
    addr = urlsplit(settings.dsn)
    require(settings.instance_mode == "local-review" and reg["origin"] == settings.origin == f"http://127.0.0.1:{port}"
            and reg["api_host"] == settings.api_host == f"127.0.0.1:{api_port}"
            and reg["pg_port"] == pg_port == addr.port and addr.hostname == "127.0.0.1"
            and addr.scheme in {"postgresql", "postgres"} and not addr.query and not addr.fragment
            and reg["audit_database"] == policy.AUDIT_DATABASE, "REVIEWED_ENVIRONMENT_MISMATCH")
    studies = reg["studies"]
    require(isinstance(studies, dict) and set(studies) == {"ror1", "p2y14r"}
            and all(canonical_uuid(s) for s in studies.values()) and len(set(studies.values())) == 2,
            "REVIEWED_STUDIES_INVALID")
    require(isinstance(reg["bindings"],dict) and set(reg["bindings"]) == {studies["p2y14r"]}, "REVIEWED_FOCUS_REQUIRED")
    focus = reg["bindings"][studies["p2y14r"]]
    require(isinstance(focus, dict) and set(focus) == {"run_id", "pose_id", "reference_pose_id"}
            and all(canonical_uuid(s) for s in focus.values()) and len(set(focus.values())) == 3,
            "REVIEWED_FOCUS_MISMATCH")
    require(isinstance(reg["views"], dict) and set(reg["views"]) == VIEWS and
            isinstance(reg["artifacts_root"],str) and Path(reg["artifacts_root"]).is_absolute(), "REVIEWED_ARCHIVE_VIEWS")
    for view, offset in (("before",4),("after",5)):
        v = reg["views"][view]
        require(isinstance(v, dict) and set(v) == DATA_FIELDS and
                all(hex_digest(v[k]) for k in ("dataset_version", "row_manifest_sha256","artifact_manifest_sha256"))
                and v["database"] == "assign_reviewed_" + view
                and v["reader_origin"] == f"http://127.0.0.1:{port + offset}", "REVIEWED_DATASET_UNQUALIFIED")
    require(reg["views"]["before"]["dataset_version"] != reg["views"]["after"]["dataset_version"]
            and addr.path == "/" + reg["views"]["after"]["database"], "REVIEWED_PRIMARY_DATASET_MISMATCH")
    return reg, pin


def _study_view(rid, view, reg):
    rid = str(rid)
    require(isinstance(view, str) and view in VIEWS and canonical_uuid(rid), "REVIEWED_ARCHIVE_NOT_FOUND", 404)
    allow = {reg["studies"]["p2y14r"]} if view == "after" else set(reg["studies"].values())
    require(rid in allow, "REVIEWED_STUDY_NOT_AUTHORIZED", 404)
    return reg["views"][view]


def archive_scope(settings, rid, view):
    reg, _ = _registry(settings)
    obj = _study_view(rid, view, reg)
    return {"view": view, "dataset_version": obj["dataset_version"],
            "label": "分析前" if view == "before" else "分析后",
            "binding": reg["bindings"].get(str(rid))}


def _eligible(g, reg):
    all_cases = {("before", reg["studies"]["ror1"]), ("before", reg["studies"]["p2y14r"]),
                 ("after", reg["studies"]["p2y14r"])}
    claims = g["cases"]
    require(isinstance(claims, list) and 1 <= len(claims) <= 3, "REVIEWED_CASES_INVALID")
    for c in claims:
        require(isinstance(c, dict) and set(c) == {"research_id","view","dataset_version"} and
                isinstance(c["view"], str) and c["view"] in VIEWS and canonical_uuid(c["research_id"])
                and c["dataset_version"] == reg["views"][c["view"]]["dataset_version"], "REVIEWED_CASE_VERSION_MISMATCH")
    eligible = {(c["view"],c["research_id"]) for c in claims}
    require(len(eligible) == len(claims) and eligible <= all_cases, "REVIEWED_CASES_INVALID")
    if g["campaign"] == MAIN:
        require(eligible == all_cases and g["main_grant_sha256"] is None and g["remediation"] == [],
                "REVIEWED_MAIN_SCOPE_INVALID")
    return eligible


def increment_only(settings):
    return (settings.origin == "http://127.0.0.1:39770"
            or bool(os.environ.get("ASSIGN_M23_INCREMENT_GRANT_FILE")))


def _increment_grant(reg, reg_pin, rid, view):
    g, pin = read_pinned("ASSIGN_M23_INCREMENT_GRANT")
    require(set(g) == INCREMENT_FIELDS and g["version"] == "assign.m23.increment-grant.v3"
            and g["family"] == INCREMENT_FAMILY and g["campaign"] == INCREMENT
            and g["environment"] == reg["environment"] and g["registry_sha256"] == reg_pin
            and g["budget"] == INCREMENT_BUDGET, "INCREMENT_CONTRACT_INVALID")
    approval, _ = read_pinned("ASSIGN_M23_INCREMENT_OPERATOR_APPROVAL")
    require(approval == {"version": "assign.m23.increment-approval.v1", "decision": "APPROVED",
                         "campaign": INCREMENT, "environment": reg["environment"], "grant_sha256": pin,
                         "release_sha": g["release_sha"]}, "INCREMENT_SEPARATE_APPROVAL_REQUIRED")
    main, main_pin = read_pinned("ASSIGN_M23_REVIEWED_MAIN")
    remedy, remedy_pin = read_pinned("ASSIGN_M23_INCREMENT_PREVIOUS_REMEDY")
    require(g["predecessors"] == {MAIN: main_pin, REMEDY: remedy_pin} and main_pin != remedy_pin
            and main.get("campaign") == MAIN and remedy.get("campaign") == REMEDY
            and remedy.get("main_grant_sha256") == main_pin, "INCREMENT_PREDECESSOR_PIN_MISMATCH")
    for prior in (main, remedy):
        require(set(prior) == GRANT_FIELDS and prior["version"] == "assign.m23.reviewed-grant.v2"
                and prior["family"] == FAMILY and prior["environment"] == reg["environment"]
                and prior["registry_sha256"] == reg_pin and prior["release_sha"] != g["release_sha"]
                and prior["objectives_sha256"] == g["objectives_sha256"], "INCREMENT_PREDECESSOR_SCOPE_MISMATCH")
    require(g["release_sha"] == os.environ.get("ASSIGN_RELEASE_SHA")
            and isinstance(g["release_sha"], str) and re.fullmatch(r"[0-9a-f]{40}",g["release_sha"]),
            "INCREMENT_BUILD_MISMATCH")
    require(g["provider"] == "DeepSeek Official API" and g["model"] == policy.official.MODEL_ID
            and g["endpoint"] == policy.official.ENDPOINT and g["credential_reference"] == "session-vault"
            and g["allowed_fields"] == sorted(policy.FIELDS)
            and isinstance(g["objectives_sha256"],list) and len(g["objectives_sha256"]) == 1
            and hex_digest(g["objectives_sha256"][0]), "INCREMENT_PROVIDER_OR_OBJECTIVE_MISMATCH")
    eligible = _eligible(g, reg)
    require(len(eligible) == 3 and (view,str(rid)) in eligible and eligible == _eligible(main,reg),
            "INCREMENT_ALL_THREE_FROZEN_CASES_REQUIRED")
    if reg["environment"] == "engineering":
        require(getattr(policy.call_provider, "_assign_offline_no_egress", False),
                "REVIEWED_ENGINEERING_PROVIDER_REQUIRED")
    qpath = os.environ.get("ASSIGN_M23_REVIEWED_PRICE_FILE", "")
    require(Path(qpath).is_absolute(), "REVIEWED_PRICE_EVIDENCE_REQUIRED")
    try:
        quote = policy.read_price_evidence(qpath)
        start, end, priced = (datetime.fromisoformat(g[k]) for k in ("approved_at","expires_at","price_verified_at"))
        now = datetime.now(timezone.utc)
        require(all(t.tzinfo is not None for t in (start,end,priced)) and start <= now < end
                and timedelta() < end-start <= timedelta(hours=48) and priced <= start
                and now-priced < timedelta(hours=48) and quote["verified_at"] == g["price_verified_at"]
                and quote["sha256"] == g["price_evidence_sha256"], "INCREMENT_PRICE_OR_WINDOW_INVALID")
    except (OSError, KeyError, TypeError, ValueError):
        raise HTTPException(403,"INCREMENT_PRICE_OR_WINDOW_INVALID") from None
    return g, pin


def current_grant(settings, rid, view):
    from . import m23_ab_scope as shared
    if shared.active():
        grant,pin=shared.authorized(settings,"A",rid,view)
        return {**grant,"release_sha":grant["track_sites"]["A"]["release_sha"],
                "objectives_sha256":[grant["objective_sha256"]]},pin
    reg, reg_pin = _registry(settings)
    _study_view(rid, view, reg)
    # This build accepts the v2 execution path only for the original offline harness.
    if reg["environment"] == "candidate" or increment_only(settings):
        return _increment_grant(reg, reg_pin, rid, view)
    g, pin = read_pinned("ASSIGN_M23_REVIEWED_ACTIVE")
    require(set(g) == GRANT_FIELDS and g["version"] == "assign.m23.reviewed-grant.v2" and g["family"] == FAMILY
            and g["campaign"] in (MAIN, REMEDY) and g["environment"] == reg["environment"]
            and g["registry_sha256"] == reg_pin and g["budget"] == BUDGET, "REVIEWED_EXECUTION_CONTRACT_INVALID")
    sha = os.environ.get("ASSIGN_RELEASE_SHA", "")
    require(re.fullmatch(r"[0-9a-f]{40}", sha) and sha == g["release_sha"], "REVIEWED_BUILD_MISMATCH")
    if reg["environment"] == "engineering":
        require(getattr(policy.call_provider, "_assign_offline_no_egress", False), "REVIEWED_ENGINEERING_PROVIDER_REQUIRED")
    require(isinstance(g["objectives_sha256"], list) and len(g["objectives_sha256"]) == 1
            and hex_digest(g["objectives_sha256"][0]) and g["provider"] == "DeepSeek Official API"
            and g["model"] == policy.official.MODEL_ID and g["endpoint"] == policy.official.ENDPOINT
            and g["credential_reference"] == "session-vault" and isinstance(g["allowed_fields"], list)
            and sorted(g["allowed_fields"]) == sorted(policy.FIELDS), "REVIEWED_PROVIDER_SCOPE_INVALID")
    quote_path = os.environ.get("ASSIGN_M23_REVIEWED_PRICE_FILE", "")
    require(Path(quote_path).is_absolute(), "REVIEWED_PRICE_EVIDENCE_REQUIRED")
    try:
        quote = policy.read_price_evidence(quote_path)
        start = datetime.fromisoformat(g["approved_at"])
        end = datetime.fromisoformat(g["expires_at"])
        priced = datetime.fromisoformat(g["price_verified_at"])
        now = datetime.now(timezone.utc)
        require(quote["sha256"] == g["price_evidence_sha256"] and quote["verified_at"] == g["price_verified_at"]
                and start.tzinfo is not None and end.tzinfo is not None and priced.tzinfo is not None
                and start <= now < end and timedelta() < end-start <= timedelta(hours=48)
                and timedelta() <= now-priced <= timedelta(hours=48), "REVIEWED_GRANT_EXPIRED_OR_PRICE_STALE")
    except (OSError, ValueError, TypeError, KeyError):
        raise HTTPException(403, "REVIEWED_GRANT_TIME_OR_PRICE_INVALID") from None
    eligible = _eligible(g,reg)
    require((view,str(rid)) in eligible, "REVIEWED_EXECUTION_CASE_NOT_AUTHORIZED")
    if g["campaign"] == REMEDY:
        main, main_pin = read_pinned("ASSIGN_M23_REVIEWED_MAIN")
        require(main_pin == g["main_grant_sha256"] and main["campaign"] == MAIN and main["release_sha"] != sha,
                "REVIEWED_REMEDY_PREDECESSOR_MISMATCH")
        for key in GRANT_FIELDS - {"campaign", "release_sha", "cases", "main_grant_sha256", "remediation"}:
            require(main[key] == g[key], "REVIEWED_REMEDY_EXTENDS_ORIGINAL_AUTHORIZATION")
        require(isinstance(g["remediation"],list) and len(g["remediation"]) == len(eligible), "REVIEWED_REMEDY_EVIDENCE_REQUIRED")
        repaired = set()
        for item in g["remediation"]:
            require(isinstance(item,dict) and set(item) == {"view","research_id","failed_run","trigger_view","trigger_research_id","defect_sha256","review_sha256"}
                    and canonical_uuid(item["failed_run"]) and hex_digest(item["defect_sha256"]) and hex_digest(item["review_sha256"])
                    and (item["view"],item["research_id"]) in eligible
                    and (item["trigger_view"],item["trigger_research_id"]) in _eligible(main,reg), "REVIEWED_REMEDY_EVIDENCE_REQUIRED")
            repaired.add((item["view"],item["research_id"]))
        require(repaired == eligible, "REVIEWED_REMEDY_CASE_MISMATCH")
    return g, pin


def _read_blob(root, checksum):
    require(hex_digest(checksum), "REVIEWED_INVALID_ARTIFACT_DIGEST", 409)
    p = root / "cpu-artifacts" / checksum[:2] / checksum
    try:
        require(all(not indirect(x) for x in (root, p.parent.parent, p.parent, p)), "REVIEWED_INDIRECT_ARTIFACT", 409)
        raw = p.read_bytes()
    except FileNotFoundError:
        raise HTTPException(409, "REVIEWED_ARTIFACT_MISSING") from None
    require(hashlib.sha256(raw).hexdigest() == checksum, "REVIEWED_ARTIFACT_HASH_MISMATCH", 409)
    return raw


def read_science(db, rid, view, tool, *, legacy=False, evidence_id=None):
    reg,_ = _registry(db.settings)
    spec = _study_view(rid,view,reg)
    address = urlsplit(db.settings.dsn)
    dsn = urlunsplit((address.scheme,address.netloc,"/"+spec["database"],"",""))
    reader = Database(replace(db.settings,dsn=dsn))
    artifact_root = Path(reg["artifacts_root"])/(view+"-artifacts")
    if legacy:
        from . import m23_agent_evidence as projection
    else:
        from . import m23_reviewed_evidence as projection
    return projection.read_tool(reader,rid,tool,reg["bindings"].get(str(rid)),
                                blob_loader=lambda digest: _read_blob(artifact_root,digest),
                                **({"evidence_id": evidence_id} if evidence_id and not legacy else {}))


def source_destination(settings, rid, view, href):
    reg,_ = _registry(settings)
    spec = _study_view(rid,view,reg)
    require(isinstance(href,str) and len(href) <= 4096 and href.startswith("/") and not href.startswith("//"),
            "REVIEWED_INVALID_SOURCE",409)
    u = urlsplit(href)
    decoded = unquote(u.path)
    require(not u.scheme and not u.netloc and not u.fragment and decoded == u.path
            and "\\" not in href and ".." not in decoded.split("/") and all(ord(c)>=32 for c in href),
            "REVIEWED_INVALID_SOURCE",409)
    query = parse_qsl(u.query,keep_blank_values=True)
    require(len(dict(query)) == len(query), "REVIEWED_INVALID_SOURCE",409)
    if u.path=="/binding-predictions":
        require(dict(query).get("study") == str(rid) and all(k=="study" or re.fullmatch(r"bp[A-Z][A-Za-z0-9]*",k) for k,v in query),"REVIEWED_SOURCE_STUDY_MISMATCH",409)
    else:
        prefix=f"/api/v1/researches/{rid}/cpu/"
        require(u.path.startswith(prefix) and re.fullmatch(r"[a-zA-Z0-9/_\-.]+",u.path[len(prefix):])
                and all(k in {"revision","download"} for k,v in query),"REVIEWED_SOURCE_STUDY_MISMATCH",409)
    return spec["reader_origin"]+u.path+("?" + urlencode(query) if query else "")

def _archived_object(folder, checksum):
    require(hex_digest(checksum), "REVIEWED_ARCHIVE_OBJECT_DIGEST", 409)
    path = folder / (checksum+".json")
    try:
        require(not indirect(folder) and not indirect(path), "REVIEWED_INDIRECT_ARCHIVE_OBJECT", 409)
        with path.open("rb") as f:
            raw = f.read(4*1024*1024+1)
        require(len(raw)<=4*1024*1024 and hashlib.sha256(raw).hexdigest()==checksum,
                "REVIEWED_ARCHIVE_OBJECT_CHANGED",409)
        obj=json.loads(raw,object_pairs_hook=unique_pairs)
        require(isinstance(obj,dict),"REVIEWED_INVALID_ARCHIVE_OBJECT",409)
        return obj
    except (OSError,TypeError,ValueError):
        raise HTTPException(409,"REVIEWED_ARCHIVE_OBJECT_UNAVAILABLE") from None


def archived_runs(settings,rid):
    reg,_=_registry(settings)
    require(str(rid) in set(reg["studies"].values()),"REVIEWED_STUDY_NOT_AUTHORIZED",404)
    folder=Path(reg["artifacts_root"])/"legacy-originals"
    manifest=_archived_object(folder,reg["legacy_manifest_sha256"])
    require(manifest.get("version")=="assign.m23.legacy-terminal-index.v1" and isinstance(manifest.get("cases"),list)
            and len(manifest["cases"])==3,"REVIEWED_LEGACY_INDEX_INVALID",409)
    results=[]
    for case in manifest["cases"]:
        if case["study"]!=str(rid):
            continue
        ds=_study_view(rid,case["view"],reg)
        require(ds["dataset_version"]==case["dataset_version"],"REVIEWED_LEGACY_DATASET_MISMATCH",409)
        terminal=_archived_object(folder,case["terminal_sha256"])
        chrome=_archived_object(folder,case["chrome_sha256"])
        authority=_archived_object(folder,terminal.get("grant_sha"))
        account=terminal["accounting"]; aid=account["id"]
        require(canonical_uuid(aid) and terminal["run"]==aid==case["run"] and terminal["research"]==str(rid)
                and terminal["release_sha"]==authority["release_sha"]==chrome["revision"]
                and terminal["grant_sha"]==chrome["grant_sha256"] and terminal["view"]==chrome["view"]==case["view"]
                and terminal["status"]=="RECORDED_NONCOMPLETE_RUN" and account["status"]=="BLOCKED"
                and authority["campaign"]=="assign.m23a.three-case.v1" and not terminal["assertions"],
                "REVIEWED_LEGACY_TERMINAL_MISMATCH",409)
        section=next((s for s in chrome["studies"] if s["research"]==str(rid) and
                      dict(parse_qsl(urlsplit(s["run_url"]).query)).get("agentRun")==aid),None)
        objective=manifest["objective"];objective_hash=hashlib.sha256(objective.encode()).hexdigest()
        require(section and not section["cited_conclusions"] and not section["ui_source_labels"] and
                objective_hash in authority["objectives_sha256"],"REVIEWED_LEGACY_PROVENANCE_MISMATCH",409)
        invocations=account.get("actual_invocations",[])
        receipts=[{"tool":kind,"evidence_ids":[],"summary":"历史 Chrome 回执已记录此工具",
                   "coverage":"HISTORICAL_RECEIPT"} for kind in section["operation_types"]]
        notes=["历史档案保留该次运行实际状态。没有已签收的最终科研结论。"]
        if receipts or account["decision_count"]:
            kinds = "、".join(item["tool"] for item in receipts)
            notes.append(f"历史回执记录了 {account['decision_count']} 次已接受决策" +
                         (f"，其中可定位的工具记录为 {kinds}。" if kinds else "。"))
        if not invocations and account["claimed_call_count"]:
            notes.append("当时网页没有披露逐次 Token 和费用，历史回执中的数值为未知。")
        results.append({"id":aid,"research_id":str(rid),"objective":objective,"objective_version":1,
                        "view":case["view"],"dataset_version":ds["dataset_version"],
                        "campaign":authority["campaign"],"status":account["status"],"reason":account["reason"],
                        "checkpoint":account["checkpoint"],"updated_at":terminal["utc"],"legacy":True,
                        "observed_at":terminal["utc"],"update_time_kind":"terminal receipt observation",
                        "source_release_sha":terminal["release_sha"],"source_grant_sha256":terminal["grant_sha"],
                        "archive_receipt_sha256":case["terminal_sha256"],"call_count":account["claimed_call_count"],
                        "accepted_decision_count":account["decision_count"],"plan":[],"receipts":receipts,"evidence":[],
                        "claims":[],"limitations":[{"text":text,"evidence_ids":[]} for text in notes],"rejected_claims":[],"decisions":[],"invocations":invocations})
    require(len({r["id"] for r in results})==len(results),"REVIEWED_LEGACY_DUPLICATE",409)
    return results


def archived_run(settings,rid,run_id):
    result=next((r for r in archived_runs(settings,rid) if r["id"]==str(run_id)),None)
    require(result is not None,"REVIEWED_ARCHIVE_RUN_NOT_FOUND",404)
    return result
