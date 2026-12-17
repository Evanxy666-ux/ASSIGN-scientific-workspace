"""Offline migration of the seven approved terminal runs; no scientific or provider dispatch."""
import argparse
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import parse_qsl, urlsplit
from uuid import UUID

import httpx
import psycopg
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from skill_agent_phase1_2.backend import cny_ledger, extension_migrations
from skill_agent_phase1_2.scientific.contracts import canonical_json

P = "678e058f-19fe-4ab1-aa64-36d41919ccac"
R = "761ff0b8-6a29-4264-975d-6e09e13afef4"
BEFORE = "0393bf48e8657e021af8d94ee25cb71a6eeeb024c2d1183d83c322ef86626c76"
AFTER = "d7a0ae0f8fe334761190981c4fe4a10f133e7fac4a28bf74c2cdfec41e5ccb69"
RECOVERY = "272d0c0bbdd25544438bd5659c76dd5f6c8e7392991c3143acb07d23af4d749e"
B_JOB = "30d6d64c-97b0-49a8-bf4d-9b63ec620bc7"
A_JOB = "45005d58-e386-450c-b92b-b6420d928a6f"
A = "research-agent/reviewed"
B = "contact-agent"
PROJ = "project-agent"
CASES = {
    "0e1bc8e5-6402-4a91-94b9-0e84cad77694": (P,A,"before",BEFORE,"M23_BEFORE",39774,"分析前"),
    "6df04a90-1d28-4b20-816a-f1ec25ec47b0": (P,A,"after",AFTER,"M23_AFTER",39775,"分析后"),
    "07edd3c6-2a15-4155-b25d-77634be4f2cf": (R,A,"before",BEFORE,"M23_BEFORE",39774,"ROR1 分析前多 Seed"),
    "55cb10db-da49-48af-a71b-11d26dec7750": (P,B,"B1",AFTER,"M23_B1",43774,"B1 已有结果复用"),
    "ce0081e0-93f1-49e5-845e-bb74f7e87ca9": (P,B,"B2",BEFORE,"M23_B2_ISOLATED",43775,"B2 隔离执行 · Job 30d6d64c · 未写入正式科研库"),
    "13bd3b80-0a4c-4e61-9823-f1a409e88590": (P,PROJ,"project_recovery",RECOVERY,"M23_PROJECT_RECOVERY_ISOLATED",43777,"隔离登记恢复 · Job 30d6d64c · 未写入正式科研库"),
    "4742a543-9950-4d81-be9c-62f1b224d4d7": (R,PROJ,"project_progress",AFTER,"M23_PROJECT_PROGRESS",43778,"ROR1 项目进度只读核验"),
}
QA = Path("D:/ASSIGN/qa")
A_ROOT = QA / "m23a-reviewed/candidate-39770"
B_ROOT = QA / "m23-ab-delivery/science-43772"
P_ROOT = QA / "m23-project-progress/project_recovery_data"
REGISTRIES = {
    A: (A_ROOT/"archive-registry-blue.json","3b5e4ebf86c6516495499995f727d8dd531b8d3aea463c7e11df33a639dca87b"),
    B: (B_ROOT/"science-registry.json","9ed76542c0290c9bda6947c620b373055f466977aba34281138bf26cf4bb742e"),
    PROJ: (P_ROOT/"PROJECT_SCOPE.json","bcb82b8cc55d9f2d24665dd61472572bedb475c4c94921582e647bf22f520d66"),
}
INDEX = "assign.m23.frozen-seven-runs.v1"
GATEWAY = "http://127.0.0.1:44770"


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def encode(value):
    return canonical_json(value).encode("utf-8")


def digest_id(value):
    return isinstance(value,str) and re.fullmatch("[a-f0-9]{64}",value) is not None


def checked_blob(root, name, checksum):
    require(digest_id(checksum),"ARCHIVE_INVALID_DIGEST")
    base = Path(root).resolve(strict=True) / name
    file = base / checksum[:2] / checksum
    require(not any(p.is_symlink() or (hasattr(p,"is_junction") and p.is_junction())
                    for p in (base,file.parent,file)) and file.resolve(strict=True).is_relative_to(base),
            "ARCHIVE_INDIRECT_BLOB")
    raw = file.read_bytes()
    require(sha(raw)==checksum,"ARCHIVE_BLOB_CHANGED")
    return raw


def write_once(file, raw):
    file.parent.mkdir(parents=True,exist_ok=True)
    if file.exists():
        require(file.read_bytes()==raw,"ARCHIVE_IMMUTABLE_COLLISION")
        return
    with file.open("xb") as f:
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())


def put(root,raw):
    checksum=sha(raw)
    if root is None:
        return checksum  # Source audit hashes the current stream without storing any bytes.
    write_once(root/"blobs"/checksum[:2]/checksum,raw)
    return checksum


def one(items, reason):
    require(len(items)==1,reason)
    return items[0]


def registration_healthy(observation):
    if observation.get("action")!="inspect_progress":
        return False
    raw=observation.get("raw") or {}
    facts=raw.get("facts") or {}
    completed=facts.get("completed_science_jobs")
    verified=facts.get("verified_artifact_count")
    return (raw.get("status")=="NORMAL_PROGRESS" and facts.get("recoverable") is False
            and facts.get("interrupted_registration") is False and type(completed) is int and completed>0
            and type(facts.get("registered_completed_jobs")) is int and completed==facts["registered_completed_jobs"]
            and type(verified) is int and verified>0 and facts.get("inflight_science_jobs")==0
            and facts.get("unresolved_science_jobs")==0)


class FrozenReader:
    def __init__(self,client,store,aid):
        self.client,self.store,self.aid=client,store,aid
        self.rid,self.rail,self.view,self.version,self.scope,self.port,self.badge=CASES[aid]
        self.origin=f"http://127.0.0.1:{self.port}"
        self.cpu=f"/api/v1/researches/{self.rid}/cpu"
        self.bp=self.cpu+"/binding-predictions"
        self.url=f"{self.cpu}/{self.rail}/runs/{aid}"
        self.cached={}
        path,pin=REGISTRIES[self.rail]
        raw=path.read_bytes()
        require(sha(raw)==pin,"ARCHIVE_REGISTRY_CHANGED")
        reg=json.loads(raw)
        item=reg["studies"][self.rid] if self.rail==PROJ else reg["views"][self.view]
        require(item["dataset_version"]==self.version and
                item.get("reader_origin",f"http://127.0.0.1:{item.get('port')}")==self.origin,
                "ARCHIVE_READER_SCOPE_CHANGED")
        self.artifacts=Path(item["artifact_root"]) if "artifact_root" in item else A_ROOT/(self.view+"-artifacts")

    def get(self,path):
        require(path.startswith(self.cpu+"/") and ".." not in path and "%" not in path and chr(92) not in path,
                "ARCHIVE_READER_PATH")
        if path not in self.cached:
            reply=self.client.get(self.origin+path)
            require(reply.status_code==200 and reply.headers.get("x-assign-dataset-version")==self.version,
                    "ARCHIVE_FROZEN_READER_BINDING_FAILED")
            self.cached[path]=reply.content
        return self.cached[path]

    def raw(self,checksum):
        return checked_blob(self.artifacts,"cpu-artifacts",checksum)

    def destination(self,item):
        href=item["href"]
        require(isinstance(href,str) and href.startswith(self.url+"/sources/") and
                re.fullmatch("[A-Za-z0-9/]+",href[len(self.url+"/sources/"):]),"ARCHIVE_LEGACY_SCOPE")
        r=self.client.get(GATEWAY+href)
        require(r.status_code==303,"ARCHIVE_ORIGINAL_SOURCE_VERIFICATION_FAILED")
        dest=urlsplit(r.headers["location"])
        require(dest.scheme=="http" and dest.netloc==f"127.0.0.1:{self.port}" and not dest.fragment
                and not any(x in dest.path for x in ("..","%",chr(92))),"ARCHIVE_REDIRECT_SCOPE_MISMATCH")
        params=parse_qsl(dest.query,keep_blank_values=True)
        q=dict(params)
        require(len(q)==len(params) and (dest.path.startswith(self.cpu+"/") or
                (dest.path=="/binding-predictions" and q.get("study")==self.rid)),"ARCHIVE_STUDY_MISMATCH")
        return dest.path,q

    def pair(self,path,q):
        pair_base=self.bp+"/analysis-jobs/results/pair/"
        inventory=json.loads(self.get(self.bp+"/analysis-jobs"))
        if path.startswith(pair_base):
            ident=path[len(pair_base):]
            tickets=[r for r in inventory["pairs"] if r["id"]==ident]
        else:
            tickets=[r for r in inventory["pairs"] if r["job_id"]==q["bpContactJob"] and
                     r["method"]==q["bpMethod"] and r["threshold"]==float(q["bpThreshold"]) and
                     set((r["left_pose"],r["right_pose"]))==set(q["bpPair"].split("|"))]
        t=one(tickets,"ARCHIVE_PAIR_TICKET_NOT_UNIQUE")
        raw=self.get(pair_base+t["id"])
        d=json.loads(raw)
        require(sha(raw)==t["artifact_hash"] and d["research_id"]==self.rid and d["method"]==t["method"]
                and d["threshold"]==t["threshold"] and d["left"]["pose_id"]==t["left_pose"]
                and d["right"]["pose_id"]==t["right_pose"],"ARCHIVE_PAIR_BINDING_FAILED")
        ct={"pair_sha256":sha(raw),"ticket":{**t,"left_pose_id":t["left_pose"],"right_pose_id":t["right_pose"]}}
        return t["id"],raw,ct

    def source(self,original,number):
        path,q=self.destination(original)
        eid=original.get("id") or "source-"+str(number)
        item={"id":eid,"label":original.get("label") or original.get("name") or eid,
              "legacy_href":original["href"],"source_scope":self.scope,"dataset_version":self.version,
              "object_id":eid,"object_kind":original.get("domain") or original.get("kind") or "evidence",
              "content_type":"application/json"}
        if "text" in original:
            item["text"]=original["text"]
        if "source_sha256" in original:
            require(digest_id(original["source_sha256"]),"ARCHIVE_ORIGINAL_FACT_DIGEST")
            # The legacy resolver checks equality of the entire original fact with a fresh
            # projection of the pinned dataset before it will issue the 303 checked above.
            item.update(source_sha256=original["source_sha256"],source_verification="ORIGINAL_FACT_REPROJECTED_EQUAL")
        attachments=[]
        def asset(label,object_id,checksum,media,kind):
            attachments.append({**{k:item[k] for k in ("source_scope","dataset_version")},
                "id":eid+"-"+str(len(attachments)+1),"label":label,"object_id":str(object_id),"object_kind":kind,
                "sha256":put(self.store,self.raw(checksum)),"content_type":media})
        if "/results/pair/" in path or (q.get("bpMethod")=="HEAVY_ATOM_DISTANCE" and q.get("bpThreshold")):
            item["object_id"],raw,item["comparison"]=self.pair(path,q)
            item["object_kind"]="contact_pair"
        elif path.startswith(self.cpu+"/"):
            raw=self.get(path)
            item["object_id"]=path.split("/")[-1]
            if path.endswith("/interaction-xml"):
                item.update(content_type="application/xml",object_kind="interaction_xml",object_id=path.split("/")[-2])
            elif path.endswith("/analyses"):
                item["object_id"]=path.split("/")[-2]
        elif q.get("bpFrame"):
            fid=str(UUID(q["bpFrame"]))
            frame=one([f for f in json.loads(self.get(self.bp+"/alignments"))["frames"] if f["id"]==fid],
                      "ARCHIVE_ALIGNMENT_NOT_FOUND")
            require(frame["research_id"]==self.rid,"ARCHIVE_ALIGNMENT_SCOPE")
            raw=self.raw(frame["metrics_sha256"])
            item.update(object_id=fid,object_kind="alignment_metrics")
            for pid,checksum in frame["coordinates"].items():
                asset(frame["mode"]+" · "+pid,pid,checksum,"chemical/x-cif","alignment_coordinate")
        elif q.get("bpSnapshot"):
            sid=str(UUID(q["bpSnapshot"]))
            row=one([s for s in json.loads(self.get(self.bp+"/outputs"))["snapshots"] if s["id"]==sid],
                    "ARCHIVE_REPORT_NOT_FOUND")
            raw=self.raw(row["snapshot_sha256"])
            require(json.loads(raw)["research_id"]==self.rid,"ARCHIVE_SNAPSHOT_SCOPE")
            item.update(object_id=sid,object_kind="scientific_snapshot")
            for lang,kinds in row["reports"].items():
                for kind,files in kinds.items():
                    for fmt,checksum in files.items():
                        if fmt in {"pdf","html"}:
                            asset(f"{lang} · {kind} · {fmt}",sid,checksum,
                                  "application/pdf" if fmt=="pdf" else "text/html","report_export")
        elif q.get("bpPose"):
            pid=str(UUID(q["bpPose"]))
            runs=json.loads(self.get(self.bp+"/workspace"))["predictions"]["runs"]
            matches=[(r,pose) for r in runs for pose in r["poses"] if pose.get("pose_id")==pid]
            run,pose=one(matches,"ARCHIVE_ORIGINAL_POSE_NOT_UNIQUE")
            require(run["research_id"]==self.rid and ("bpSeed" not in q or str(run.get("seed"))==q["bpSeed"]),
                    "ARCHIVE_POSE_BINDING")
            raw=self.raw(pose["coordinates_sha256"])
            item.update(object_id=pid,object_kind="original_coordinates",content_type="chemical/x-cif")
            # Retain the actual selected Run card as a separate readable source.
            attachments.append({"id":eid+"-run","label":str(run.get("ligand_name"))+" · Seed "+str(run.get("seed")),
                                "source_scope":self.scope,"dataset_version":self.version,"content_type":"application/json",
                                "object_id":run["id"],"object_kind":"prediction_run","sha256":put(self.store,encode(run))})
        elif self.rail==A:
            # A negative observation and cohort summaries have no standalone binary.
            # Freeze the exact fact from the validated historical run, without drawing on a later database.
            raw=encode(original)
            item["object_id"]=q.get("bpMolecule") or eid
        elif q.get("bpTab")=="overview":
            raw=encode(json.loads(self.get(self.bp+"/workspace"))["predictions"])
            item.update(object_id=self.rid,object_kind="prediction_inventory")
        elif q.get("bpTab")=="tasks":
            raw=self.get(self.bp+"/analysis-jobs")
            item.update(object_id=self.rid,object_kind="job_inventory")
        else:
            raise ValueError("ARCHIVE_UNSUPPORTED_SOURCE_TYPE")
        checksum=put(self.store,raw)
        if original.get("sha256"):
            require(original["sha256"]==checksum,"ARCHIVE_ORIGINAL_BYTES_CHANGED")
        item["sha256"]=checksum
        return [item,*attachments]

    def capture(self):
        response=self.client.get(GATEWAY+self.url)
        response.raise_for_status()
        s=response.json()
        require(s["id"]==self.aid and (s.get("study") or s.get("research_id"))==self.rid
                and (s.get("version") or s.get("dataset_version"))==self.version
                and s["status"]=="COMPLETE" and (self.rail==PROJ or (s.get("view") or s.get("case_id"))==self.view),
                "ARCHIVE_HISTORICAL_RUN_BINDING")
        observed=[]
        selected=[]
        preload={}
        if self.rail==A:
            by_id={e["id"]:e for e in s["evidence"]}
            claimed=set()
            for rec in s["receipts"]:
                if rec["origin"]=="preload":
                    preload={"inventory":s.get("inventory"),"receipt":rec}
                    continue
                ids=list(dict.fromkeys(rec["evidence_ids"]))
                branch=[by_id[e] for e in ids if e not in claimed]
                observed.append((rec["tool"],rec.get("summary"),branch))
                claimed.update(ids)
            require(claimed==set(by_id),"ARCHIVE_OBSERVATION_RECEIPTS_INCOMPLETE")
            selected=[{"tool":d["action"],"reason":d.get("summary"),"arguments":d.get("reads"),
                       "invocation_id":d.get("invocation_id")} for d in s["decisions"]]
            def claim(original):
                if isinstance(original,str):
                    return {"text":original,"refs":[]}
                refs=original.get("evidence_ids",[])
                require(set(refs)<=claimed,"ARCHIVE_CLAIM_CROSS_RUN_REFERENCE")
                return {"text":original["text"],"refs":refs}
            judgment={k:[claim(x) for x in s[k]] for k in ("claims","limitations")}
        else:
            selected=[{"tool":d["action"],"reason":d.get("why") or d.get("reason"),"invocation_id":d.get("invocation_id"),
                       "observation_id":d.get("observation_id")} for d in s["decisions"]]
            if self.rail==PROJ:
                for o in s["observations"]:
                    data=o.get("raw") or {}
                    require(data or o.get("operation_ack") is True,"ARCHIVE_UNKNOWN_OBSERVATION_SHAPE")
                    observed.append((o["action"],data.get("status"),data.get("evidence",[])))
            else:
                obs=s["observation"]
                observed.append(("historical_observation",obs["scientific_state"],s["sources"]))
            con=s["conclusion"]
            text=con.get("finding") or con.get("summary")
            require(isinstance(text,str) and text,"ARCHIVE_HISTORICAL_FINAL_MISSING")
            judgment={"claims":[{"text":text,"refs":[]}],"limitations":[con["limit"]] if con.get("limit") else [],
                      "next_step":con.get("next_step"),"original":con}
        evidence=[]
        count=0
        observations=[]
        for oi,(tool,summary,items) in enumerate(observed):
            packed=[]
            for obj in items:
                objects=self.source(obj,count)
                count+=1
                for item in objects:
                    item["href"]=f"{self.cpu}/assistant/runs/{self.aid}/sources/{oi}/{len(packed)}"
                    if "comparison" in item:
                        item.update(kind="contact_pair",threshold=item["comparison"]["ticket"]["threshold"])
                    if self.rail!=A and item.get("legacy_href"):
                        if self.rail==B and "comparison" in item:
                            original=s["observation"]
                            result=original.get("threshold_4") or {}
                            ticket=item["comparison"]["ticket"]
                            if (s["conclusion"].get("observation_id")==original.get("observation_id")
                                    and ticket["id"]==result.get("result_id")
                                    and ticket["artifact_hash"]==result.get("artifact_sha256")
                                    and not judgment["claims"][0]["refs"]):
                                judgment["claims"][0]["refs"].append(item["id"])
                    packed.append(item)
                    evidence.append(item)
            if self.rail==PROJ:
                o=s["observations"][oi]
                key="observation-"+o["ref"]
                original={"id":key,"label":o["ref"]+" · "+o["action"],"object_kind":"original_observation",
                          "object_id":(o.get("raw") or {}).get("observation_id") or o["ref"],"source_scope":self.scope,"dataset_version":self.version,
                          "content_type":"application/json","sha256":put(self.store,encode(o)),
                          "href":f"{self.cpu}/assistant/runs/{self.aid}/sources/{oi}/{len(packed)}"}
                packed.append(original)
                evidence.append(original)
                if o["ref"] in s["conclusion"]["basis"]:
                    judgment["claims"][0]["refs"].append(key)
            observation={"tool":tool,"summary":summary if isinstance(summary,str) else None,"evidence":packed}
            if self.rail==PROJ and registration_healthy(s["observations"][oi]):
                observation["registration_status"]="VERIFIED_HEALTHY"
            observations.append(observation)
        require(evidence and selected and judgment["claims"],"ARCHIVE_REQUIRED_RUN_COMPONENT_MISSING")
        # Keep the exact original terminal receipt alongside the normalized presentation.
        effects=0
        if self.rail==B:
            effects=s["observation"]["resources"]["new_cpu_start"]
        elif self.rail==PROJ:
            effects=sum(o.get("operation_ack") is True and o.get("action")=="recover_registration"
                        for o in s["observations"])
        require(effects==int(self.view in {"B2","project_recovery"}),"ARCHIVE_HISTORICAL_ACTION_COUNT")
        raw_sha=put(self.store,response.content)
        return {"id":self.aid,"study_id":self.rid,"objective":s["objective"],"status":s["status"],
                "allow_local_action":False,"side_effects_used":effects,
                "auth_mode":"archived-read-only","dataset_version":self.version,"provenance_source":self.scope,
                "provenance_badge":f"M2.3 历史归档 · {self.badge}（{self.version[:8]}）","is_archived_m23":True,
                "checkpoint":s["checkpoint"],"legacy_kind":self.rail,"legacy_source_id":self.aid,
                "platform_preload_json":preload,"model_selected_tools_json":selected,
                "actual_observations_json":observations,"final_judgment_json":judgment,
                "action_audit_json":{"original_response_sha256":raw_sha,"source_scope":self.scope,"scientific_replay":False,"source_time_kind":"terminal update; historical creation time unavailable",
                                     "historical_observation":s.get("observation"),"historical_decisions":s["decisions"],
                                     "historical_calls":s.get("requests",s.get("invocations",s.get("calls",[])))},
                "evidence_json":evidence,"updated_at":s["updated_at"]}


def freeze(root):
    if (root/"index.json").exists():
        raw=(root/"index.json").read_bytes()
        validate(root,json.loads(raw))
        require((root/"index.sha256").read_text("ascii").strip()==sha(raw),"ARCHIVE_INDEX_SEAL")
        return {"status":"VERIFIED_EXISTING","rows":len(CASES),"index_sha256":sha(raw)}
    root.mkdir(parents=True,exist_ok=True)
    require(not root.is_symlink() and (not hasattr(root,"is_junction") or not root.is_junction()),
            "ARCHIVE_INDIRECT_DESTINATION")
    rows=[]
    with httpx.Client(timeout=30,trust_env=False,follow_redirects=False) as client:
        for aid in CASES:
            rows.append(FrozenReader(client,root,aid).capture())
    index={"schema":INDEX,"records":rows}
    validate(root,index)
    raw=encode(index)
    write_once(root/"index.json",raw)
    write_once(root/"index.sha256",sha(raw).encode("ascii"))
    return {"status":"FROZEN","rows":len(rows),"index_sha256":sha(raw)}


def validate(root,index):
    require(index.get("schema")==INDEX and len(index["records"])==len(CASES)
            and {r["id"] for r in index["records"]}==set(CASES),"ARCHIVE_DECISION_SET")
    for row in index["records"]:
        aid=row["id"]
        rid,rail,view,version,scope,_,_=CASES[aid]
        require(row["study_id"]==rid and row["dataset_version"]==version and row["provenance_source"]==scope
                and row["is_archived_m23"] is True and row["legacy_source_id"]==aid
                and row["status"]=="COMPLETE" and row["legacy_kind"]==rail,"ARCHIVE_SCOPE_MISMATCH")
        archived=json.loads(checked_blob(root,"blobs",row["action_audit_json"]["original_response_sha256"]))
        require(archived["id"]==aid and archived["status"]=="COMPLETE" and
                (archived.get("study") or archived.get("research_id"))==rid and
                (archived.get("version") or archived.get("dataset_version"))==version and
                archived["objective"]==row["objective"] and archived["checkpoint"]==row["checkpoint"]
                and archived["updated_at"]==row["updated_at"],"ARCHIVE_ORIGINAL_RUN_CHANGED")
        seen=[]
        current=set()
        for n,obs in enumerate(row["actual_observations_json"]):
            for j,item in enumerate(obs["evidence"]):
                require(item["dataset_version"]==version and item["source_scope"]==scope and item["object_id"]
                        and item["object_kind"] and item["href"]==f"/api/v1/researches/{rid}/cpu/assistant/runs/{aid}/sources/{n}/{j}",
                        "ARCHIVE_SOURCE_ITEM_SCOPE_MISMATCH")
                if item.get("legacy_href"):
                    require(item["legacy_href"].startswith(f"/api/v1/researches/{rid}/cpu/{rail}/runs/{aid}/sources/"),
                            "ARCHIVE_SOURCE_ITEM_LEGACY_SCOPE")
                raw=checked_blob(root,"blobs",item["sha256"])
                if "comparison" in item:
                    t=item["comparison"]["ticket"]
                    require(t["artifact_hash"]==item["comparison"]["pair_sha256"]==sha(raw),"ARCHIVE_PAIR_CONTENT_MISMATCH")
                    d=json.loads(raw)
                    require(d["research_id"]==rid and d["threshold"]==t["threshold"] and
                            d["left"]["pose_id"]==t["left_pose_id"] and d["right"]["pose_id"]==t["right_pose_id"],
                            "ARCHIVE_PAIR_CONTENT_SCOPE")
                    current.add((t["job_id"],t["threshold"]))
                seen.append(item)
        require(seen==row["evidence_json"] and seen and len({item["id"] for item in seen})==len(seen),
                "ARCHIVE_SOURCE_INDEX_MISMATCH")
        if rid==P and scope in ("M23_AFTER","M23_B1","M23_B2_ISOLATED","M23_PROJECT_RECOVERY_ISOLATED"):
            expected=B_JOB if scope in ("M23_B2_ISOLATED","M23_PROJECT_RECOVERY_ISOLATED") else A_JOB
            require((expected,4.0) in current and all(job==expected for job,_ in current),
                    "ARCHIVE_AUTHORITATIVE_JOB_MISSING")
        if scope=="M23_BEFORE" and rid==P:
            require(not current,"ARCHIVE_BEFORE_CONTAINS_LATER_PAIR")
    return index


def install(root,database,dsn_env,receipt):
    raw=(root/"index.json").read_bytes()
    checksum=sha(raw)
    require((root/"index.sha256").read_text("ascii").strip()==checksum,"ARCHIVE_INDEX_SEAL")
    index=validate(root,json.loads(raw))
    announced=conninfo_to_dict(os.environ[dsn_env])
    require(announced.get("host")=="127.0.0.1" and announced.get("dbname")==database
            and not announced.get("hostaddr") and not announced.get("service"),"ARCHIVE_TARGET_MISMATCH")
    result={"index_sha256":checksum,"database":database,"records":[]}
    prior=None
    if receipt.exists():
        prior=json.loads(receipt.read_bytes())
        expected={(r["id"],r["provenance_source"],r["action_audit_json"]["original_response_sha256"]) for r in index["records"]}
        require(prior.get("index_sha256")==checksum and prior.get("database")==database and
                len(prior.get("records",[]))==len(CASES) and
                {(r.get("id"),r.get("source_scope"),r.get("source_receipt")) for r in prior["records"]}==expected and
                all(r.get("status") in {"INSERTED","IDENTICAL"} for r in prior["records"]),
                "ARCHIVE_RECEIPT_TARGET_CONFLICT")
    with psycopg.connect(os.environ[dsn_env],row_factory=dict_row) as c:
        identity=c.execute("SELECT current_database() AS db,inet_server_port() AS port").fetchone()
        require(identity["db"]==database and str(identity["port"])==announced.get("port"),"ARCHIVE_TARGET_IDENTITY_MISMATCH")
        c.execute("SELECT pg_advisory_xact_lock(hashtextextended('ASSIGN seven historical final runs',0))")
        extension_migrations.verify_or_apply(c,verify_only=True)
        result["budget"]=cny_ledger.summary(c)
        # A mutable index can never supply SQL identifiers.
        cols=("id","study_id","objective","status","auth_mode","dataset_version","provenance_source","provenance_badge",
              "is_archived_m23","checkpoint","legacy_kind","legacy_source_id","allow_local_action","side_effects_used","platform_preload_json",
              "model_selected_tools_json","actual_observations_json","final_judgment_json",
              "action_audit_json","evidence_json","updated_at")
        for row in index["records"]:
            args=[Jsonb(row[k]) if k.endswith("_json") else row[k] for k in cols]
            created=c.execute("INSERT INTO assistant_run ("+",".join(cols)+") VALUES ("+
                              ",".join(["%s"]*len(cols))+") ON CONFLICT (id) DO NOTHING RETURNING id",args).fetchone()
            saved=c.execute("SELECT "+",".join(cols)+" FROM assistant_run WHERE id=%s",(row["id"],)).fetchone()
            for k in cols:
                if k in {"id","study_id"}:
                    same=str(saved[k])==row[k]
                elif k=="updated_at":
                    same=saved[k]==datetime.fromisoformat(row[k])
                else:
                    same=saved[k]==row[k]
                require(same,"ARCHIVE_EXISTING_RUN_DIFFERS_"+k)
            result["records"].append({"id":row["id"],"status":"INSERTED" if created else "IDENTICAL",
                                      "source_scope":row["provenance_source"],"source_receipt":
                                      row["action_audit_json"]["original_response_sha256"]})
    # A repeat install can emit an independent receipt even if the first caller lost its response.
    if prior is None:
        write_once(receipt,encode(result))
    return {"status":"VERIFIED","records":len(result["records"]),"index_sha256":checksum,"receipt_sha256":sha(receipt.read_bytes())}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    subs=parser.add_subparsers(dest="operation",required=True)
    subs.add_parser("check-source")
    f=subs.add_parser("freeze")
    f.add_argument("--out",type=Path,required=True)
    i=subs.add_parser("install")
    i.add_argument("--store",type=Path,required=True)
    i.add_argument("--database",required=True)
    i.add_argument("--dsn-env",required=True)
    i.add_argument("--receipt",required=True,type=Path)
    args=parser.parse_args()
    if args.operation=="check-source":
        # No DB connection, write callback, archive index, or blob retention. Emit only counts, digests and errors.
        reports=[]
        with httpx.Client(timeout=30,trust_env=False,follow_redirects=False) as client:
            for aid in CASES:
                try:
                    row=FrozenReader(client,None,aid).capture()
                    comparisons=[v["comparison"]["ticket"] for v in row["evidence_json"] if "comparison" in v]
                    reports.append({"id":aid,"status":"VERIFIED","source_scope":row["provenance_source"],
                                    "dataset_version":row["dataset_version"],"linked_objects":len(row["evidence_json"]),
                                    "verified_healthy_observations":sum(o.get("registration_status")=="VERIFIED_HEALTHY" for o in row["actual_observations_json"]),
                                    "four_angstrom_jobs":sorted({t["job_id"] for t in comparisons if t["threshold"]==4}),
                                    "terminal_sha256":row["action_audit_json"]["original_response_sha256"]})
                except Exception as exc:
                    reports.append({"id":aid,"status":"BLOCKED","reason":str(exc) if isinstance(exc,ValueError)
                                    else (f"MISSING_FIELD:{exc.args[0]}" if isinstance(exc,KeyError) else type(exc).__name__)})
        result={"status":"VERIFIED" if all(r["status"]=="VERIFIED" for r in reports) else "BLOCKED",
                "records":reports,"data_written":False}
    elif args.operation=="freeze":
        result=freeze(args.out)
    else:
        result=install(args.store,args.database,args.dsn_env,args.receipt)
    print(json.dumps(result,ensure_ascii=True))


if __name__=="__main__":
    main()
