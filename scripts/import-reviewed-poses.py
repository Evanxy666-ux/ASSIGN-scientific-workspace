"""Import an independently reviewed local pose package using the active instance configuration."""
import argparse
import hashlib
import json
from pathlib import Path
import sys
from uuid import UUID

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from skill_agent_phase1_2.backend.config import Settings
from skill_agent_phase1_2.backend.cpu_pose_evidence import import_reviewed
from skill_agent_phase1_2.backend.db import Database


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--research", type=UUID, required=True)
    args = parser.parse_args()
    raw = args.manifest.read_bytes()
    if hashlib.sha256(raw).hexdigest() != args.sha256 or json.loads(raw)["research_id"] != str(args.research):
        parser.error("Manifest hash or research scope differs from the reviewed package")
    db = Database(Settings.environment())
    with db.transaction() as conn:
        ids = import_reviewed(conn,args.manifest,args.sha256)
    print(json.dumps({"manifest_sha256":args.sha256,"research_id":str(args.research),"record_ids":ids}))


if __name__ == "__main__":
    main()
