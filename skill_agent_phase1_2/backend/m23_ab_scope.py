"""Authority shared by the read-only research Agent and the bounded local contact Agent."""
from datetime import datetime, timedelta, timezone
import hashlib
import os
import re
from urllib.parse import urlsplit

from . import m23_delivery_authority as delivery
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

def validate_successor(grant, selected):
    predecessor, parent_pin = scope.read_pinned("ASSIGN_M23_AB_PARENT_GRANT")
    scope.require(scope.hex_digest(parent_pin) and parent_pin == grant["parent_grant_sha256"]
                  and predecessor["campaign"] == name(predecessor["revision"])
                  and predecessor["revision"] < grant["revision"], "AB_WRONG_PREDECESSOR")
    changeable = {"campaign", "revision", "parent_grant_sha256", "repairs", "cases", "track_sites"}
    for key in FIELDS - changeable:
        scope.require(predecessor.get(key) == grant[key], "AB_SUCCESSOR_CHANGED_ORIGINAL_CONTRACT")
    scopes = {(c["track"], c["study"], c["view"]): c for c in predecessor["cases"]}
    for case in grant["cases"]:
        key = case["track"], case["study"], case["view"]
        scope.require(scopes.get(key) == case, "AB_SUCCESSOR_CHANGED_CASE")
    for track, site in grant["track_sites"].items():
        prior = predecessor["track_sites"][track]
        if any(k[0] == track for k in selected):
            scope.require(site["release_sha"] != prior["release_sha"]
                          and all(site[k] == prior[k] for k in ("origin", "api_host", "science_pg_port")),
                          "AB_SUCCESSOR_BUILD_REQUIRED")
        else:
            scope.require(site == prior, "AB_UNRELATED_SITE_CHANGED")
    keys = {"track", "study", "view", "prior_run_id", "trigger_run_id", "reason", "prior_state", "prior_grant_sha256",
            "prior_release_sha", "prior_campaign", "defect_sha256", "review_sha256", "impact_sha256"}
    repairs = grant["repairs"]
    scope.require(isinstance(repairs,list) and len(repairs) == len(selected), "AB_REPAIR_REVIEW_REQUIRED")
    cited = set()
    for repair in repairs:
        scope.require(isinstance(repair,dict) and set(repair) == keys, "AB_REPAIR_REVIEW_REQUIRED")
        key = repair["track"], repair["study"], repair["view"]
        scope.require(key in selected and key not in cited, "AB_REPAIR_REVIEW_REQUIRED")
        cited.add(key)
        scope.require(all(scope.canonical_uuid(repair[k]) for k in ("prior_run_id","trigger_run_id"))
                      and all(scope.hex_digest(repair[k]) for k in ("defect_sha256","review_sha256","impact_sha256"))
                      and repair["prior_campaign"] == predecessor["campaign"] and repair["prior_grant_sha256"] == parent_pin
                      and repair["prior_release_sha"] == predecessor["track_sites"][key[0]]["release_sha"],
                      "AB_REPAIR_REVIEW_REQUIRED")
        prior = repair["prior_run_id"]
        trigger = repair["trigger_run_id"]
        state = repair["prior_state"]
        if repair["reason"] == "defect_repair":
            scope.require(prior == trigger and state in {"BLOCKED","FAILED"}, "AB_GENUINE_FAILED_TRIGGER_REQUIRED")
        elif repair["reason"] == "reviewed_finding_defect":
            scope.require(key == ("B","p2y14r","B1") and prior == trigger and state == "COMPLETE",
                          "AB_SCIENCE_REVIEW_SEAT_MISMATCH")
            review, review_pin = scope.read_pinned("ASSIGN_M23_AB_FINDING_REVIEW")
            expected = {
                "decision": "REJECTED_METHODOLOGICAL_CLAIM", "prior_run_id": prior,
                "prior_grant_sha256": parent_pin, "prior_release_sha":repair["prior_release_sha"],
                "prior_campaign":repair["prior_campaign"], "research_id":grant["studies"][key[1]],
                "view":key[2], "track":key[0], "defect_sha256":repair["defect_sha256"],
                "extra_scientific_starts":0,
            }
            scope.require(review_pin == repair["review_sha256"] and isinstance(review,dict)
                          and all(review.get(field) == value for field,value in expected.items())
                          and scope.hex_digest(review.get("source_receipt_sha256")), "AB_INDEPENDENT_SCIENCE_REVIEW_REQUIRED")
        else:
            scope.require(repair["reason"] == "affected_acceptance" and prior != trigger and
                          state in {"COMPLETE","BLOCKED"}, "AB_AFFECTED_PRIOR_REQUIRED")


def authorized(settings, track, rid, view):
    """Check the active grant/approval pair and the current track's own immutable site binding."""
    scope.require(track in {*SITES,"P"},"AB_TRACK_INVALID")
    g,pin=scope.read_pinned("ASSIGN_M23_AB_GRANT")
    approval,_=scope.read_pinned("ASSIGN_M23_AB_OPERATOR_APPROVAL")
    is_delivery = g.get("version") == delivery.VERSION
    sites = {track: SITES["B" if track == "P" else track]} if is_delivery else SITES
    limits = {track: delivery.PROJECT_LIMIT if track == "P" else LIMITS[track]} if is_delivery else LIMITS
    scope.require(track in sites and (not is_delivery or track in {"A","P"}), "AB_TRACK_INVALID")
    fields = FIELDS | ({"parent_grant_sha256", "independent_unknown_holds"} if type(g.get("revision")) is int and g["revision"] > 1 else set())
    scope.require(set(g)==fields and g["version"] in {"assign.m23.ab-grant.v4",delivery.VERSION} and g["family"]==FAMILY
                  and g["campaign"]==name(g["revision"]) and g["mode"] in {"candidate","engineering"},
                  "AB_GRANT_SCHEMA")
    scope.require(approval=={"version":"assign.m23.ab-activation.v4","decision":"APPROVED",
                            "family":FAMILY,"campaign":g["campaign"],"grant_sha256":pin,"mode":g["mode"]},
                  "AB_OPERATOR_PIN_REQUIRED")
    scope.require(g["currency"]=="CNY" and type(g["family_micro_cny"]) is int
                  and g["family_micro_cny"]==CEILING_MICRO and type(g["max_concurrency"]) is int
                  and g["max_concurrency"]==1 and g["limits"]==limits, "AB_EXACT_FAMILY_BUDGET_REQUIRED")
    scope.require(g["provider"]=="DeepSeek Official API" and g["model"]==policy.official.MODEL_ID
                  and g["endpoint"]==policy.official.ENDPOINT and g["credential_reference"]=="session-vault",
                  "AB_PROVIDER_MISMATCH")
    input_keys = {"archive_a_sha256","scope_b_sha256"} | ({"scope_p_sha256"} if is_delivery and track == "P" else set())
    scope.require(set(g["inputs"])==input_keys and
                  all(scope.hex_digest(x) for x in g["inputs"].values()),"AB_INPUT_BINDING_REQUIRED")
    scope.require(set(g["historical"])=={"outside_v1_micro","reviewed_floor_micro","receipt_sha256","main_grant_sha256","remedy_grant_sha256"}
                  and g["historical"]["outside_v1_micro"]==171666 and g["historical"]["reviewed_floor_micro"]==127656
                  and all(scope.hex_digest(g["historical"][k]) for k in ("receipt_sha256","main_grant_sha256","remedy_grant_sha256")),
                  "AB_HISTORY_WATERMARK_MISMATCH")
    scope.require(isinstance(g["track_sites"],dict) and set(g["track_sites"])==set(sites),"AB_SITE_SET")
    for key, expected in sites.items():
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
        scope.require(k in (delivery.A_VIEWS | delivery.PROJECT_VIEWS if is_delivery else FIXED_SEATS) and k not in selected and scope.hex_digest(case["objective_sha256"]),"AB_CASE_BINDING")
        selected.add(k)
        source_view="after" if case["view"] in ("after","B1") else "before"
        scope.require(scope.hex_digest(case["dataset_version"]) and (case["track"]=="P" or case["dataset_version"]==versions[source_view]),"AB_CASE_SOURCE_VERSION")
        if case["track"]=="A":
            scope.require(case["objective_sha256"]==hashlib.sha256(TARGET.encode()).hexdigest(),"AB_OBJECTIVE_MISMATCH")
    scope.require(isinstance(g["objective_sha256"],str) and g["objective_sha256"]==hashlib.sha256(TARGET.encode()).hexdigest(),
                  "AB_OBJECTIVE_MISMATCH")
    if is_delivery:
        delivery.validate(g, selected, track)
    elif g["revision"]==1:
        scope.require(selected==FIXED_SEATS and g["repairs"]==[],"AB_INITIAL_CASE_SET")
    else:
        validate_successor(g, selected)
        from .m23_ab_holds import validate_holds
        validate_holds(g, selected)
    own=next((c for c in cases if c["track"]==track and studies[c["study"]]==str(rid) and c["view"]==view),None)
    scope.require(own,"AB_CASE_NOT_AUTHORIZED")
    if track=="A":
        reg,regpin=scope._registry(settings)
        scope.require(regpin==g["inputs"]["archive_a_sha256"] and reg["studies"]==studies
                      and {k:v["dataset_version"] for k,v in reg["views"].items()}==versions,"AB_A_ARCHIVE_MISMATCH")
    elif track=="B":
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
