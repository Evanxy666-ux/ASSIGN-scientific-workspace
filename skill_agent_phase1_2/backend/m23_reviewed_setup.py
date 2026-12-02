"""Produce a fresh, immutable reviewed grant. Installation of its hash is a separate operator action."""
import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
from pathlib import Path
from . import m23_agent_policy as policy, m23_reviewed_scope as scope

OBJECTIVE = "这个研究有哪些证据支持候选分子的结合预测，目前还缺什么？"


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def load(path):
    raw = Path(path).read_bytes()
    if len(raw) > 32768:
        raise ValueError("GRANT_INPUT_TOO_LARGE")
    return json.loads(raw, object_pairs_hook=scope.unique_pairs), digest(raw)


def prepare(registry, registry_pin, price, release, start, *, main=None, repairs=None):
    if not scope.hex_digest(registry_pin) or not isinstance(release, str) or not re.fullmatch(r"[0-9a-f]{40}", release):
        raise ValueError("INVALID_RELEASE_OR_REGISTRY")
    if registry.get("environment") != "candidate" or registry["origin"] != "http://127.0.0.1:39770":
        raise ValueError("EXPECTED_REVIEWED_39770")
    t = datetime.fromisoformat(start)
    if t.tzinfo is None:
        raise ValueError("TIMEZONE_REQUIRED")
    priced = datetime.fromisoformat(price["verified_at"])
    if priced.tzinfo is None or not timedelta() <= t-priced < timedelta(hours=48):
        raise ValueError("CURRENT_VERIFIED_PRICE_REQUIRED")
    pairs = [("ror1","before"), ("p2y14r","before"), ("p2y14r","after")]
    cases = [{"view":v,"research_id":registry["studies"][s],"dataset_version":registry["views"][v]["dataset_version"]} for s,v in pairs]
    payload = {"version":"assign.m23.reviewed-grant.v2","environment":"candidate",
               "family":scope.FAMILY,"campaign":scope.MAIN,"release_sha":release,"registry_sha256":registry_pin,
               "approved_at":t.isoformat(),"expires_at":(t+timedelta(hours=48)).isoformat(),
               "objectives_sha256":[digest(OBJECTIVE.encode())],"cases":cases,
               "provider":"DeepSeek Official API","model":policy.official.MODEL_ID,"endpoint":policy.official.ENDPOINT,
               "credential_reference":"session-vault","price_evidence_sha256":price["sha256"],"price_verified_at":price["verified_at"],
               "allowed_fields":sorted(policy.FIELDS),"budget":dict(scope.BUDGET),"main_grant_sha256":None,"remediation":[]}
    if main is None:
        if repairs:
            raise ValueError("UNEXPECTED_REMEDIATION")
    else:
        previous,previous_pin=main
        preserved=set(scope.GRANT_FIELDS)-{"release_sha","campaign","approved_at","expires_at","cases","main_grant_sha256","remediation"}
        if (not scope.hex_digest(previous_pin) or previous["campaign"] != scope.MAIN or previous["release_sha"]==release
                or any(previous[k]!=payload[k] for k in preserved) or not repairs):
            raise ValueError("REMEDY_INVALID_PREDECESSOR")
        scope._eligible(previous,registry)
        originals={(item["view"],item["research_id"]) for item in cases}
        allowed=set()
        for row in repairs:
            if (set(row)!={"view","research_id","trigger_view","trigger_research_id","failed_run","defect_sha256","review_sha256"}
                    or not scope.canonical_uuid(row["failed_run"]) or not scope.hex_digest(row["defect_sha256"])
                    or not scope.hex_digest(row["review_sha256"]) or (row["trigger_view"],row["trigger_research_id"]) not in originals):
                raise ValueError("UNREVIEWED_DEFECT_TRIGGER")
            allowed.add((row["view"],row["research_id"]))
        if len(allowed)!=len(repairs) or not allowed<=originals:
            raise ValueError("INVALID_REMEDIATION_TARGETS")
        payload.update(campaign=scope.REMEDY,approved_at=previous["approved_at"],expires_at=previous["expires_at"],
                       main_grant_sha256=previous_pin,cases=[c for c in cases if (c["view"],c["research_id"]) in allowed],remediation=repairs)
        if t>=datetime.fromisoformat(payload["expires_at"]):
            raise ValueError("MAIN_WINDOW_EXPIRED")
    scope._eligible(payload,registry)
    return payload


def main():
    cli=argparse.ArgumentParser(description=__doc__)
    for key in ("registry","registry-pin","price","price-pin","release","out"):
        cli.add_argument("--"+key,required=True)
    cli.add_argument("--main")
    cli.add_argument("--main-pin")
    cli.add_argument("--repairs")
    a=cli.parse_args()
    reg,pin=load(a.registry)
    quote=policy.read_price_evidence(a.price)
    if pin!=a.registry_pin or quote["sha256"]!=a.price_pin:
        cli.error("input pins differ")
    if any([a.main,a.main_pin,a.repairs]) and not all([a.main,a.main_pin,a.repairs]):
        cli.error("remedy requires original grant/pin and reviewed repairs")
    predecessor=load(a.main) if a.main else None
    if predecessor and predecessor[1]!=a.main_pin:
        cli.error("main pin differs")
    value=prepare(reg,pin,quote,a.release,datetime.now(timezone.utc).isoformat(),main=predecessor,
                  repairs=load(a.repairs)[0] if a.repairs else None)
    raw=(json.dumps(value,ensure_ascii=False,indent=2)+"\n").encode()
    with Path(a.out).open("xb") as f:
        f.write(raw)
    print(digest(raw))

if __name__=="__main__":
    main()
