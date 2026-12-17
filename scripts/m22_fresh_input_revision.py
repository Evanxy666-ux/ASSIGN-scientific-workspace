"""Create a candidate INPUT_ONLY revision from the already reviewed Off package receipt."""
import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
from uuid import UUID


def build(previous, pinned, receipt):
    if sha256(previous).hexdigest() != pinned:
        raise ValueError("PREDECESSOR_GRANT_DIGEST_MISMATCH")
    grant = json.loads(previous)
    candidate = receipt["candidate"]
    construct = receipt["construct"]
    if (grant["schema"] != "assign.m22.fresh-grant.v1" or grant["environment"] != "candidate"
            or grant["phase"] != "INPUT_ONLY" or grant["methods"] or grant["execution"] is not None
            or grant["research_id"] != candidate["research_id"]
            or grant["molecule_id"] != receipt["molecular_identity"]["object_id"]
            or grant["sequence_sha256"] != construct["sequence_sha256"]
            or grant["msa_sha256"] != receipt["msa"]["sha256"]
            or receipt["prediction_config"]["potentials"] is not False
            or not receipt["all_manifest_members_verified"]
            or candidate["preview_fields"]["input_validation_only"] is not True
            or candidate["preview_fields"]["run_count"] != 0
            or datetime.fromisoformat(grant["expires_at"]) <= datetime.now(timezone.utc)):
        raise ValueError("VALID_ORIGINAL_INPUT_ONLY_GRANT_AND_PREVIEW_REQUIRED")
    return {**grant, "schema": "assign.m22.fresh-grant.v2", "previous_grant_sha256": pinned,
            "input_revision": {"number": 1, "change": "STANDARD_STRUCTURE_POTENTIALS_OFF_TO_ON",
                               "original_grant_sha256": candidate["input_only_grant_sha256"],
                               "original_package_sha256": receipt["input_zip"]["sha256"],
                               "original_specification_sha256": candidate["specification_sha256"],
                               "construct_id": str(UUID(construct["id"]))}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--previous", required=True, type=Path)
    parser.add_argument("--previous-sha256", required=True)
    parser.add_argument("--web-verification", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    grant = build(args.previous.read_bytes(), args.previous_sha256,
                  json.loads(args.web_verification.read_bytes()))
    raw = (json.dumps(grant, indent=2, sort_keys=True) + "\n").encode("utf-8")
    with args.output.open("xb") as stream:
        stream.write(raw)
    print(sha256(raw).hexdigest())


if __name__ == "__main__":
    main()
