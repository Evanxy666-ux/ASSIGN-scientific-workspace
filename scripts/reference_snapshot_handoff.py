"""Local operator handoff of one verified reference evidence snapshot and its consumed study budget.

prepare runs against the source instance. apply requires a separately verified handoff
SHA-256 and the destination's standard environment. No network or scientific inference is used.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
from uuid import UUID

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from skill_agent_phase1_2.backend import cpu_references as refs
from skill_agent_phase1_2.backend.config import Settings
from skill_agent_phase1_2.backend.db import Database
from skill_agent_phase1_2.backend.cpu_storage import get_blob,put_blob
from skill_agent_phase1_2.scientific.public_evidence_transport import atomic,lock,try_lock,CAPS

SHA=re.compile(r"[0-9a-f]{64}")
FILES=re.compile(r"[0-9a-f]{64}|(?:admet-[0-9a-f]{64}|requests|reference-identities|reference-pairs|admet-claims)\.json|dispatched-[0-9a-f]{64}")


def hash_(raw):
    return hashlib.sha256(raw).hexdigest()


def checked(path):
    if any(p.is_symlink() or getattr(p.lstat(),"st_file_attributes",0)&stat.FILE_ATTRIBUTE_REPARSE_POINT
           for p in [path,*path.parents] if p.exists()):
        raise ValueError("INDIRECT_ARCHIVE_PATH")
    return path


def copy_exact(dest,raw):
    checked(dest)
    if dest.exists():
        if dest.read_bytes()!=raw:
            raise ValueError("EXISTING_HANDOFF_OR_LEDGER_DIFFERS")
    else:
        atomic(dest,raw)


def prepare(db,rid,version,folder,cache):
    folder.mkdir(parents=True,exist_ok=True)
    rawdir=folder/"objects"
    rawdir.mkdir(exist_ok=True)
    with db.transaction() as c:
        doc=refs.latest(c,rid,version)
    if not doc:
        raise ValueError("NO_REGISTERED_REFERENCE_SNAPSHOT")
    evidence=doc.pop("artifact_hash")
    hashes={evidence,*(s["sha256"] for s in doc["sources"]),
            *(r["admet"]["source_sha256"] for r in doc["references"] if r.get("admet"))}
    for h in hashes:
        copy_exact(rawdir/h,get_blob(h))
    mapping={}
    with lock(cache/"requests.lock"):
        for file in sorted(cache.iterdir()):
            if not FILES.fullmatch(file.name):
                continue
            raw=checked(file).read_bytes()
            h=hash_(raw)
            if SHA.fullmatch(file.name) and file.name!=h:
                raise ValueError("RAW_RECEIPT_HASH_MISMATCH")
            copy_exact(rawdir/h,raw)
            mapping[file.name]=h
    packet={"schema":"ASSIGN_REFERENCE_HANDOFF_V1","research_id":str(rid),"version_id":str(version),
            "evidence":evidence,"artifact_objects":sorted(hashes),"cache_files":mapping}
    raw=json.dumps(packet,sort_keys=True).encode()
    copy_exact(folder/"handoff.json",raw)
    return hash_(raw)


def apply(db,folder,expected):
    raw=checked(folder/"handoff.json").read_bytes()
    if hash_(raw)!=expected:
        raise ValueError("HANDOFF_SHA_MISMATCH")
    packet=json.loads(raw)
    if packet.get("schema")!="ASSIGN_REFERENCE_HANDOFF_V1":
        raise ValueError("INVALID_HANDOFF_SCHEMA")
    def object_(h):
        if not SHA.fullmatch(h):
            raise ValueError("INVALID_HANDOFF_HASH")
        data=checked(folder/"objects"/h).read_bytes()
        if hash_(data)!=h:
            raise ValueError("HANDOFF_OBJECT_HASH_MISMATCH")
        return data
    rid,version=UUID(packet["research_id"]),UUID(packet["version_id"])
    doc=json.loads(object_(packet["evidence"]))
    if (doc["research_id"],doc["version_id"])!=(str(rid),str(version)):
        raise ValueError("HANDOFF_SCOPE_MISMATCH")
    mapping=packet["cache_files"]
    if not all(FILES.fullmatch(k) and SHA.fullmatch(v) for k,v in mapping.items()):
        raise ValueError("INVALID_CACHE_ENTRY")
    ledger=json.loads(object_(mapping["requests.json"]))
    if any(sum(x["source"]==s for x in ledger)>cap for s,cap in CAPS.items()) or any(e["source"] not in CAPS for e in ledger):
        raise ValueError("REQUEST_LIMIT_VIOLATION")
    for key,limit in (("reference-identities",8),("reference-pairs",24),("admet-claims",4)):
        reserved=json.loads(object_(mapping[key+".json"])) if key+".json" in mapping else []
        if len(set(reserved))!=len(reserved) or len(reserved)>limit:
            raise ValueError("SCIENCE_LIMIT_VIOLATION")
    for row in ledger:
        if row["status"]==200 and mapping.get(row["sha256"])!=row["sha256"]:
            raise ValueError("REQUEST_EVIDENCE_MISSING")
    dest=refs.cache_path(rid)
    checked(dest).mkdir(parents=True,exist_ok=True)
    with try_lock(dest/"job.lock") as active:
        if not active:
            raise ValueError("STUDY_JOB_ACTIVE")
        with db.transaction() as c:
            if doc["subjects"]!=refs.subjects(c,rid,version):
                raise ValueError("REFERENCE_SUBJECTS_CHANGED")
        with lock(dest/"requests.lock"):
            existing={p.name for p in dest.iterdir() if FILES.fullmatch(p.name)}
            if existing-set(mapping):
                raise ValueError("DESTINATION_HAS_NEWER_BUDGET")
            for name in existing:
                if hash_(checked(dest/name).read_bytes())!=mapping[name]:
                    raise ValueError("DESTINATION_LEDGER_CONFLICT")
            for name,h in mapping.items():
                copy_exact(dest/name,object_(h))
        for h in packet["artifact_objects"]:
            put_blob(object_(h))
        with db.transaction() as c:
            job=refs.intent(c,rid,refs.Search(version_id=version,objective=doc["objective"]))
            result=refs.register(c,rid,job,doc)
            if result["artifact_hash"]!=packet["evidence"]:
                raise ValueError("PROMOTED_SNAPSHOT_DIFFERS")
            return result


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    sub=cli.add_subparsers(dest="action",required=True)
    prep=sub.add_parser("prepare")
    prep.add_argument("research",type=UUID)
    prep.add_argument("version",type=UUID)
    prep.add_argument("folder",type=Path)
    prep.add_argument("--cache",type=Path)
    use=sub.add_parser("apply")
    use.add_argument("folder",type=Path)
    use.add_argument("--sha256",required=True)
    args=cli.parse_args()
    db=Database(Settings.environment())
    if args.action=="prepare":
        print(prepare(db,args.research,args.version,checked(args.folder.resolve()),args.cache or refs.cache_path(args.research)))
    else:
        print(json.dumps(apply(db,checked(args.folder.resolve()),args.sha256)))
