"""Build an operator-pinned, candidate-only grant. Never opens credentials or makes network calls."""
import argparse
from datetime import datetime,timedelta,timezone
import hashlib
import json
from pathlib import Path
import re
from uuid import UUID

from . import m23_agent_policy as policy
from ..providers import deepseek_official as official


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    for name in ("before-db","after-db","before-study","both-study","objective","release","price-evidence","output","run-id","pose-id","anchor-id"):
        p.add_argument("--"+name,required=True)
    p.add_argument("--web",type=int,default=39770);p.add_argument("--api",type=int,default=39771)
    p.add_argument("--pg",type=int,default=39772)
    p.add_argument("--credential-reference",choices=["session-vault",official.CREDENTIAL_REFERENCE],default="session-vault")
    args=p.parse_args(argv)
    if not re.fullmatch("[a-f0-9]{40}",args.release) or args.before_db==args.after_db:
        p.error("Expected a complete candidate build and two different restored DB names.")
    for name in (args.before_db,args.after_db):
        if not re.fullmatch("[a-z0-9_]{1,63}",name) or name==policy.AUDIT_DATABASE:p.error("Invalid isolated DB name.")
    both,before=map(lambda x:str(UUID(x)),(args.both_study,args.before_study))
    if both==before:p.error("Two distinct study IDs required.")
    price_path=Path(args.price_evidence).resolve(strict=True)
    price=policy.read_price_evidence(price_path)
    now=datetime.now(timezone.utc)
    data={"version":"assign.m23.readonly-grant.v1","campaign":policy.CAMPAIGN,"release_sha":args.release,
          "approved_at":now.isoformat(),"expires_at":(now+timedelta(hours=48)).isoformat(),
          "objectives_sha256":[hashlib.sha256(args.objective.strip().encode()).hexdigest()],
          "bindings":{both:{"run_id":str(UUID(args.run_id)),"pose_id":str(UUID(args.pose_id)),
                            "reference_pose_id":str(UUID(args.anchor_id))}},
          "cases":[{"view":"before","research_id":scope} for scope in (before,both)]+[{"view":"after","research_id":both}],
          "views":{view:{"origin":f"http://127.0.0.1:{args.web}","api_host":f"127.0.0.1:{args.api}",
                        "pg_port":args.pg,"database":db} for view,db in (("before",args.before_db),("after",args.after_db))},
          "credential_reference":args.credential_reference,"price_evidence_sha256":price["sha256"],
          "price_verified_at":price["verified_at"],"currency":"CNY","input_microyuan_per_token":9,
          "output_microyuan_per_token":27,"provider":"DeepSeek Official API","model":official.MODEL_ID,
          "endpoint":official.ENDPOINT,"allowed_fields":sorted(policy.FIELDS)}
    raw=json.dumps(data,indent=2,ensure_ascii=False).encode()
    with Path(args.output).open("xb") as dest:dest.write(raw)
    print("ASSIGN_M23_AGENT_GRANT_SHA256="+hashlib.sha256(raw).hexdigest())


if __name__=="__main__":main()
