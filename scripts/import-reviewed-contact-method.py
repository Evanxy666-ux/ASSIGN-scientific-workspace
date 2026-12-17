"""Register a pinned, independently reviewed method input for one local study."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys
from uuid import UUID

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from skill_agent_phase1_2.backend.config import Settings
from skill_agent_phase1_2.backend.cpu_contact_analyses import qualify
from skill_agent_phase1_2.backend.db import Database


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest",type=Path,required=True)
    parser.add_argument("--sha256",required=True)
    parser.add_argument("--research",type=UUID,required=True)
    parser.add_argument("--check-only",action="store_true",help="Verify pinned inputs without writing or claiming a job")
    args=parser.parse_args()
    raw=args.manifest.read_bytes()
    if sha256(raw).hexdigest()!=args.sha256 or json.loads(raw)["research_id"]!=str(args.research):
        parser.error("Manifest hash or study mismatch")
    with Database(Settings.environment()).transaction() as conn:
        if args.check_only:
            conn.execute("SET TRANSACTION READ ONLY")
        record=qualify(conn,raw,args.sha256,check_only=args.check_only)
    print(json.dumps({k:record.get(k) for k in ("id","pose_id","method","status","manifest_sha256")}))


if __name__=="__main__":
    main()
