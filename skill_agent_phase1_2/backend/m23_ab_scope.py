"""Authority shared by the read-only research Agent and the bounded local contact Agent."""
from datetime import datetime, timedelta, timezone
import hashlib
import os
import re
from urllib.parse import urlsplit

from . import m23_agent_policy as policy
from . import m23_reviewed_scope as scope

FAMILY = "assign.m23.ab.shared.v4"
BASELINE_MICRO = 299322
CEILING_MICRO = 100_000_000
SITES = {"A": (39770,39773,40872), "B": (43770,43771,43772)}
LIMITS = {"A":{"max_calls":8,"input_bound":16384,"output_bound":2200},
          "B":{"max_calls":8,"input_bound":6000,"output_bound":1000}}
FIXED_SEATS = {("A","ror1","before"),("A","p2y14r","before"),("A","p2y14r","after"),
               ("B","p2y14r","B1"),("B","p2y14r","B2"),("B","p2y14r","B3")}
TARGET = "这个研究有哪些证据支持候选分子的结合预测，目前还缺什么？"
FIELDS = {"version","family","mode","campaign","revision","track_sites","studies","dataset_versions","cases",
          "objective_sha256","approved_at","expires_at","currency","family_micro_cny","max_concurrency",
          "limits","historical","provider","endpoint","model","credential_reference","price_verified_at",
          "price_evidence_sha256","inputs","repairs"}
KINDS = {"A":{"read_sources","submit_findings","request_review"},"B":{"contact_step","contact_conclusion"}}

def name(revision):
    scope.require(type(revision) is int and revision>=1, "AB_REVISION_INVALID")
    return FAMILY + "." + str(revision)

def _iso(text):
    try:
        value = datetime.fromisoformat(text)
        scope.require(value.tzinfo is not None,"AB_TIMEZONE_REQUIRED")
        return value
    except (ValueError,TypeError):
        scope.require(False,"AB_TIME_INVALID")

def authorized(settings, track, rid, view):
    """Check the active grant/approval pair and the current track's own immutable site binding."""
    scope.require(track in SITES,"AB_TRACK_INVALID")
    g,pin=scope.read_pinned("ASSIGN_M23_AB_GRANT")
    approval,_=scope.read_pinned("ASSIGN_M23_AB_OPERATOR_APPROVAL")
    scope.require(set(g)==FIELDS and g["version"]=="assign.m23.ab-grant.v4" and g["family"]==FAMILY
                  and g["campaign"]==name(g["revision"]) and g["mode"] in {"candidate","engineering"},
                  "AB_GRANT_SCHEMA")
    scope.require(approval=={"version":"assign.m23.ab-activation.v4","decision":"APPROVED",
                            "family":FAMILY,"campaign":g["campaign"],"grant_sha256":pin,"mode":g["mode"]},
                  "AB_OPERATOR_PIN_REQUIRED")
    scope.require(g["currency"]=="CNY" and type(g["family_micro_cny"]) is int
                  and g["family_micro_cny"]==CEILING_MICRO and type(g["max_concurrency"]) is int
                  and g["max_concurrency"]==1 and g["limits"]==LIMITS, "AB_EXACT_FAMILY_BUDGET_REQUIRED")
    scope.require(g["provider"]=="DeepSeek Official API" and g["model"]==policy.official.MODEL_ID
                  and g["endpoint"]==policy.official.ENDPOINT and g["credential_reference"]=="session-vault",
                  "AB_PROVIDER_MISMATCH")
    scope.require(set(g["inputs"])=={"archive_a_sha256","scope_b_sha256"} and
                  all(scope.hex_digest(x) for x in g["inputs"].values()),"AB_INPUT_BINDING_REQUIRED")
    scope.require(set(g["historical"])=={"outside_v1_micro","reviewed_floor_micro","receipt_sha256","main_grant_sha256","remedy_grant_sha256"}
                  and g["historical"]["outside_v1_micro"]==171666 and g["historical"]["reviewed_floor_micro"]==127656
                  and all(scope.hex_digest(g["historical"][k]) for k in ("receipt_sha256","main_grant_sha256","remedy_grant_sha256")),
                  "AB_HISTORY_WATERMARK_MISMATCH")
    scope.require(isinstance(g["track_sites"],dict) and set(g["track_sites"])==set(SITES),"AB_SITE_SET")
    for key, expected in SITES.items():
        site = g["track_sites"][key]
        scope.require(isinstance(site,dict) and set(site)=={"origin","api_host","science_pg_port","release_sha","web_build_id"}
                      and isinstance(site["release_sha"],str) and re.fullmatch("[0-9a-f]{40}",site["release_sha"])
                      and isinstance(site["web_build_id"],str) and re.fullmatch("[A-Za-z0-9_-]{1,120}",site["web_build_id"]),
                      "AB_BUILD_BINDING")
        if g["mode"]=="candidate":
            w,api,pg=expected
            scope.require(site["origin"]==f"http://127.0.0.1:{w}" and site["api_host"]==f"127.0.0.1:{api}"
                          and site["science_pg_port"]==pg,"AB_SITE_BINDING")
    site=g["track_sites"][track]; addr=urlsplit(settings.dsn)
    scope.require(settings.instance_mode=="local-review" and settings.origin==site["origin"] and settings.api_host==site["api_host"]
                  and addr.scheme in {"postgres","postgresql"} and addr.hostname=="127.0.0.1" and addr.port==site["science_pg_port"]
                  and not addr.query and not addr.fragment and site["release_sha"]==os.environ.get("ASSIGN_RELEASE_SHA")
                  and site["web_build_id"]==os.environ.get("ASSIGN_M23_AB_WEB_BUILD_ID"),"AB_LOCAL_SITE_MISMATCH")
    if g["mode"]=="engineering":
        scope.require(getattr(policy.call_provider,"_assign_offline_no_egress",False)
                      and site["origin"] not in ("http://127.0.0.1:39770","http://127.0.0.1:43770"),"AB_ENGINEERING_NO_EGRESS_REQUIRED")
    studies=g["studies"]; versions=g["dataset_versions"]
    scope.require(isinstance(studies,dict) and set(studies)=={"ror1","p2y14r"}
                  and len(set(studies.values()))==2 and all(scope.canonical_uuid(v) for v in studies.values())
                  and set(versions)=={"before","after"} and len(set(versions.values()))==2
                  and all(scope.hex_digest(x) for x in versions.values()),"AB_FROZEN_SOURCES")
    cases=g["cases"]; scope.require(isinstance(cases,list) and 1<=len(cases)<=6,"AB_CASE_SET")
    selected=set()
    for case in cases:
        scope.require(isinstance(case,dict) and set(case)=={"track","study","view","dataset_version","objective_sha256"},
                      "AB_CASE_BINDING")
        k=(case["track"],case["study"],case["view"])
        scope.require(k in FIXED_SEATS and k not in selected and scope.hex_digest(case["objective_sha256"]),"AB_CASE_BINDING")
        selected.add(k)
        source_view="after" if case["view"] in ("after","B1") else "before"
        scope.require(case["dataset_version"]==versions[source_view],"AB_CASE_SOURCE_VERSION")
        if case["track"]=="A":
            scope.require(case["objective_sha256"]==hashlib.sha256(TARGET.encode()).hexdigest(),"AB_OBJECTIVE_MISMATCH")
    scope.require(isinstance(g["objective_sha256"],str) and g["objective_sha256"]==hashlib.sha256(TARGET.encode()).hexdigest(),
                  "AB_OBJECTIVE_MISMATCH")
    if g["revision"]==1:
        scope.require(selected==FIXED_SEATS and g["repairs"]==[],"AB_INITIAL_CASE_SET")
    else:
        repairs=g["repairs"]
        scope.require(isinstance(repairs,list) and 1<=len(repairs)<=len(selected), "AB_REPAIR_REVIEW_REQUIRED")
        cited=set()
        for r in repairs:
            scope.require(isinstance(r,dict) and set(r)=={"track","study","view","prior_run_id","defect_sha256","review_sha256"}
                          and scope.canonical_uuid(r["prior_run_id"]) and scope.hex_digest(r["defect_sha256"])
                          and scope.hex_digest(r["review_sha256"]), "AB_REPAIR_REVIEW_REQUIRED")
            cited.add((r["track"],r["study"],r["view"]))
        scope.require(cited<=selected and len(cited)==len(repairs),"AB_REPAIR_REVIEW_REQUIRED")
    own=next((c for c in cases if c["track"]==track and studies[c["study"]]==str(rid) and c["view"]==view),None)
    scope.require(own,"AB_CASE_NOT_AUTHORIZED")
    if track=="A":
        reg,regpin=scope._registry(settings)
        scope.require(regpin==g["inputs"]["archive_a_sha256"] and reg["studies"]==studies
                      and {k:v["dataset_version"] for k,v in reg["views"].items()}==versions,"AB_A_ARCHIVE_MISMATCH")
    else:
        scope.require(g["inputs"]["scope_b_sha256"]==os.environ.get("ASSIGN_M23_B_SCOPE_SHA256"),"AB_B_SCIENCE_SCOPE_MISMATCH")
    quote=policy.read_price_evidence(os.environ.get("ASSIGN_M23_REVIEWED_PRICE_FILE",""))
    start,end,priced=(_iso(g[k]) for k in ("approved_at","expires_at","price_verified_at"))
    now=datetime.now(timezone.utc)
    price_pin=g["price_evidence_sha256"]
    if os.environ.get("ASSIGN_M23_AB_PRICE_REFRESH_FILE"):
        refresh,_=scope.read_pinned("ASSIGN_M23_AB_PRICE_REFRESH")
        scope.require(set(refresh)=={"version","grant_sha256","quote_sha256","verified_at","model","currency"}
                      and refresh["version"]=="assign.m23.ab-price-refresh.v1" and refresh["grant_sha256"]==pin
                      and refresh["model"]==g["model"] and refresh["currency"]=="CNY","AB_PRICE_REFRESH_MISMATCH")
        price_pin=refresh["quote_sha256"]
        priced=_iso(refresh["verified_at"])
    scope.require(start<=now<end
                  and priced<=now and now-priced<timedelta(hours=48) and quote["sha256"]==price_pin
                  and _iso(quote["verified_at"])==priced,"AB_APPROVAL_EXPIRED_OR_PRICE_STALE")
    return g,pin

def active():
    return bool(os.environ.get("ASSIGN_M23_AB_GRANT_FILE"))
