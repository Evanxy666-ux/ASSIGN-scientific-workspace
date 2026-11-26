"""Versioned, research-owned public evidence discovery, independent of candidate screens."""
import json
import os
import re
import subprocess
import time
from threading import Lock
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field

from . import cpu_reference_library, research_management
from .config import PLATFORM_ROOT, PROJECT, rdkit_command
from .cpu_references import _POOL, records
from .cpu_research import owned, ticket
from .cpu_storage import get_blob, put_blob
from .models import StrictModel
from ..scientific.contracts import digest
from ..scientific.discovery_budget import policy
from ..scientific.reference_evidence import strategy_pin
from ..scientific.public_evidence_transport import try_lock, utc

JOB = "CPU_DISCOVERY_JOB"
EVENT = "CPU_DISCOVERY_STAGE"
SNAPSHOT = "CPU_DISCOVERY_EVIDENCE"
ROLE = "CPU_REFERENCE_ROLE"
METHOD = "PUBLIC_DISCOVERY_V2"
_pending = set()
_mutex = Lock()


class Discovery(StrictModel):
    objective: Literal["ANTAGONIST_INVERSE_AGONIST", "ENZYME_INHIBITION_SELECTIVITY", "ANTAGONIST", "AGONIST", "GENERAL"]
    stages: list[Literal["literature", "references"]] = Field(default_factory=lambda: ["literature", "references"], min_length=1, max_length=2)


class Role(StrictModel):
    objective_version: str | None = Field(default=None,pattern=r"^[0-9a-f]{64}$")
    identity_key: str | None = Field(default=None,pattern=r"^[0-9a-f]{64}$")
    role: Literal["USER_NOMINATED_LEAD", "USER_NOMINATED_REFERENCE"]
    reason: str = Field(min_length=1, max_length=500)


def latest_evidence(c, rid, job_id=None):
    for row in records(c, rid, SNAPSHOT):
        if job_id is None or row["job_id"] == str(job_id):
            doc = json.loads(get_blob(row["artifact_hash"]))
            if doc["research_id"] != str(rid) or doc["job_id"] != row["job_id"]:
                raise HTTPException(409, "DISCOVERY_SNAPSHOT_SCOPE")
            return {**doc, "artifact_hash": row["artifact_hash"]}
    return {}


def state(c, rid, jid):
    row = c.execute("""SELECT metadata FROM input_batches WHERE research_id=%s AND kind=%s
        AND metadata->>'job_id'=%s ORDER BY created_at DESC,id DESC LIMIT 1""", (rid, EVENT, str(jid))).fetchone()
    return row["metadata"] if row else {"status": "QUEUED", "stage": "target"}


def event(c, rid, jid, status, stage, detail=None):
    c.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("discovery/"+str(jid),))
    prev = state(c, rid, jid)
    if prev["status"] == "CANCELLED" and status != "QUEUED":
        return prev
    item = {"job_id": str(jid), "status": status, "stage": stage, "detail": detail, "at": utc()}
    return ticket(c, rid, EVENT, digest(item), item)[0]


def reference_qc(refs):
    valid, limits, rejected = [], [], {}
    for i in range(0, min(len(refs), 24), 8):
        p = subprocess.run(rdkit_command("skill_agent_phase1_2.scientific.reference_comparison"),
                           input=json.dumps({"subjects": [], "references": refs[i:i+8]}).encode(),
                           capture_output=True, cwd=PROJECT, timeout=120,
                           creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        if p.returncode:
            raise ValueError("REFERENCE_CHEMISTRY_UNAVAILABLE")
        doc = json.loads(p.stdout)
        valid.extend(doc["references"])
        limits.extend(doc["limitations"])
        for row in doc.get("rejected", []):
            rejected[row["id"]] = row["reason"]
        # The frozen M1.7/M1.8 worker only returned a diagnostic string.
        for line in doc["limitations"]:
            match = re.fullmatch(r"(CHEMBL[0-9]+): chemical identity QC \(([A-Z_]+)\)", line)
            if match:
                rejected.setdefault(match[1], match[2])
    identities = {}
    for ref in valid:
        key = ref["identity"]["identity_hash"]
        if key in identities:
            identities[key].setdefault("alternate_public_ids", []).append(ref["id"])
        else:
            identities[key] = ref
    unresolved, conflicts = [], []
    for ref in refs:
        reason = rejected.get(ref["id"])
        if not reason:
            continue
        pending = {**ref, "qualification_reason": reason, "computable": False,
                   "identity_grade": "B" if reason == "UNDEFINED_STEREO" else None}
        if reason in {"REFERENCE_IDENTITY_MISMATCH", "FROZEN_IDENTITY_MISMATCH"}:
            conflicts.append({**pending, "identity_status": "CONFLICTING_IDENTITY"})
        else:
            unresolved.append({**pending, "identity_status": "AWAITING_IDENTITY"})
    return list(identities.values())[:12], limits, unresolved, conflicts


def execute(db, rid, jid):
    from ..scientific.reference_evidence import discover, evidence_changes
    from ..scientific.public_evidence_transport import DiscoveryTransport
    root = PLATFORM_ROOT / "m18-public-cache"
    root.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + 1800
    def cancelled():
        with db.transaction() as c:
            return state(c, rid, jid)["status"] == "CANCELLED" or time.monotonic() >= deadline
    def progress(stage, *detail, **fields):
        with db.transaction() as c:
            event(c, rid, jid, "RUNNING", str(stage), fields or list(detail))
    try:
        with try_lock(root/(jid+".lock")) as claimed:
            if not claimed:
                return
            with db.transaction() as c:
                job = owned(c, rid, jid, JOB)
                if state(c,rid,jid)["status"] in {"CANCELLED","COMPLETED","FAILED"}:
                    return
                is_recovery = any(e["job_id"]==jid and e["stage"]=="explicit_resume" for e in records(c,rid,EVENT))
                event(c, rid, jid, "RUNNING", "target")
                previous = latest_evidence(c, rid, job["previous"]) if job.get("previous") else {}
            pin = strategy_pin(job["objective"], job["stages"])
            if job.get("strategy_pin") and job["strategy_pin"] != pin:
                raise ValueError("DISCOVERY_STRATEGY_CHANGED_NEW_TASK_REQUIRED")
            phase = ("recovery" if job.get("operation") == "RECOVER_REFERENCES" else
                     "update" if previous else "initial")
            transport = DiscoveryTransport(root, cancelled=cancelled, journey=rid, run_id=jid, phase=phase,
                                           budget_mode=job.get("budget_mode", "formal_validation"),
                                           revalidate_sources=job.get("workflow_contract") == "DISCOVERY_RC1")
            if is_recovery:
                progress("RESUMED_ORIGINAL_GRANT", {"phase":phase})
            doc = discover(job["target_accession"], job["objective"], transport, species=job["species"],
                           stages=tuple(job["stages"]), progress=progress)
            if job.get("operation")=="RECOVER_REFERENCES":
                for field in ("papers","paper_inventory","literature_selection","screened_count"):
                    if field in previous:
                        doc[field] = previous[field]
                doc["sources"] = list({r["sha256"]: r for r in [*previous.get("sources",[]),*doc.get("sources",[])] if r.get("sha256")}.values())
                doc["queries"] = previous.get("queries",[]) + doc.get("queries",[])
                doc["literature_snapshot_reused"] = previous.get("artifact_hash")
                if "literature" in previous.get("outcomes",{}):
                    doc["outcomes"]["literature"] = previous["outcomes"]["literature"]
            if cancelled():
                raise ValueError("DISCOVERY_CANCELLED_OR_TIMEOUT")
            progress("chemical_identity")
            doc["references"], limits, pending, conflicts = reference_qc(doc.get("references", []))
            doc.setdefault("pending_references", []).extend(pending)
            doc["conflicting_evidence"] = conflicts + [
                ref for ref in doc["references"] if ref.get("mechanism_status") == "CONFLICTING_EVIDENCE"]
            doc["budget_mode"] = transport.binding["mode"]
            doc["fetch_summary"] = {
                "physical_responses":sum(r.get("physical_dispatch") is True for r in doc["sources"]
                                         if r.get("run_id") == jid),
                "cached_responses":sum(r.get("cache_hit") is True and not r.get("physical_dispatch")
                                       for r in doc["sources"])}

            doc.setdefault("limitations", []).extend(limits)
            for ref in doc["references"]:
                ref["identity_status"]="QUALIFIED"
            doc.setdefault("funnel",{}).update(chemical_identity_qualified=len(doc["references"]),
                registered_references=len(doc["references"]),
                pending_identity_references=len(doc["pending_references"]),
                conflicting_evidence=len(doc["conflicting_evidence"]),
                mechanism_qualified_after_chemistry=sum(r.get("target_mechanism_match") is True for r in doc["references"]))
            outcomes = doc.setdefault("outcomes", {})
            if "references" not in job["stages"]:
                qualification = "NOT_APPLICABLE"
            elif doc["references"]:
                qualification = "QUALIFIED_REFERENCES_AVAILABLE"
            elif any(err["code"] == "REQUEST_BUDGET_EXHAUSTED" for err in doc.get("source_errors", [])):
                qualification = "PARTIAL_COVERAGE_BUDGET_EXHAUSTED"
            elif outcomes.get("references") in {"BUDGET_EXHAUSTED", "PARTIAL_COVERAGE_BUDGET_EXHAUSTED"}:
                qualification = "PARTIAL_COVERAGE_BUDGET_EXHAUSTED"
            elif outcomes.get("references") == "SOURCE_UNAVAILABLE" or (
                outcomes.get("target") == "TARGET_NOT_VERIFIED" and doc.get("source_errors")
            ):
                qualification = "WAITING_EXTERNAL"
            elif outcomes.get("target") != "VERIFIED":
                qualification = outcomes.get("target", "TARGET_NOT_VERIFIED")
            elif doc["pending_references"] or limits:
                qualification = "IDENTITY_QUALIFICATION_FAILED"
            else:
                qualification = "NO_ELIGIBLE_REFERENCES"
            doc["qualification_outcome"] = outcomes["references"] = qualification
            for s in doc.get("sources", []):
                sha = s.get("sha256")
                if sha and put_blob((transport.root/sha).read_bytes()) != sha:
                    raise ValueError("PUBLIC_SOURCE_HASH_MISMATCH")
            doc["discovery_strategy"] = doc.get("method")
            doc.update(research_id=rid, job_id=jid, objective=job["objective"], objective_version=job["objective_version"],
                       method=METHOD, created_at=utc(), previous_snapshot=previous.get("artifact_hash"),
                       changes=evidence_changes(previous, doc))
            sha = put_blob(json.dumps(doc,sort_keys=True,ensure_ascii=False,allow_nan=False).encode())
            with db.transaction() as c:
                c.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("discovery/"+jid,))
                if state(c,rid,jid)["status"]=="CANCELLED":
                    return
                ticket(c, rid, SNAPSHOT, digest([jid,sha]), {"job_id":jid,"artifact_hash":sha})
                event(c,rid,jid,"COMPLETED","registered",{"papers":len(doc.get("papers",[])),"references":len(doc["references"])})
    except Exception as exc:
        code = str(exc) if isinstance(exc,ValueError) and str(exc).isupper() and len(str(exc))<90 else type(exc).__name__
        with db.transaction() as c:
            event(c,rid,jid,"FAILED","discovery",code)
    finally:
        with _mutex:
            _pending.discard(jid)


def submit(db, rid, jid):
    with _mutex:
        if jid not in _pending:
            _pending.add(jid)
            _POOL.submit(execute, db, str(rid), jid)


def resume(db):
    with db.transaction() as c:
        jobs = c.execute("SELECT id,research_id FROM input_batches WHERE kind=%s", (JOB,)).fetchall()
        active = [(str(j["research_id"]),str(j["id"])) for j in jobs
                  if state(c,j["research_id"],j["id"])["status"] in {"QUEUED","RUNNING","INTERRUPTED"}]
    for rid,jid in active:
        submit(db,rid,jid)


def nomination_reference(view,source_id,identity):
    hits=[r for r in view["references"] if (r["id"]==source_id or
          any(a["source_id"]==source_id for a in r["assertions"]))
          and (identity is None or r["identity_key"]==identity)]
    if not hits:
        raise HTTPException(404,"REFERENCE_NOT_IN_OBJECTIVE")
    if len(hits)!=1:
        raise HTTPException(409,"REFERENCE_IDENTITY_AMBIGUOUS")
    return hits[0]


def router(db, mutate):
    api = APIRouter(prefix="/api/v1/researches/{rid}/cpu")

    def start(c, rid, objective, stages, previous=None, operation="DISCOVER"):
        study = research_management.lookup(c,rid)
        objective_version = cpu_reference_library.objective_version(study,objective)
        item = {"research_id":str(rid),"target_accession":study["target_accession"],"species":study.get("species"),
                "objective":objective,"objective_version":objective_version,"stages":sorted(set(stages)),
                "previous":previous,"method":METHOD,"strategy_pin":strategy_pin(objective, stages),
                "workflow_contract":"DISCOVERY_RC1", "budget_mode":policy(PLATFORM_ROOT / "m18-public-cache")["mode"]}
        if operation!="DISCOVER":
            item["operation"]=operation
        return ticket(c,rid,JOB,digest(item),item)[0]

    @api.post("/evidence/discoveries")
    async def create(rid:UUID, body:Discovery, request:Request):
        job = await mutate(request,lambda c:start(c,rid,body.objective,body.stages))
        submit(db,rid,job["id"])
        return job

    @api.get("/evidence/discoveries")
    def listing(rid:UUID):
        with db.transaction() as c:
            study=research_management.lookup(c,rid)
            jobs=[{**j, "execution":state(c,rid,j["id"])} for j in records(c,rid,JOB)]
            return {"items":jobs,"latest":latest_evidence(c,rid),"study_objective":study.get("objective"),
                    "nominations":records(c,rid,ROLE)}

    @api.get("/evidence/reference-library")
    def reference_library(rid:UUID,scope:Literal["current","all","latest","snapshot"]="current",
                          objective_version:str|None=None,intent:str|None=None,snapshot_id:UUID|None=None):
        with db.transaction() as c:
            return cpu_reference_library.library_view(c,rid,scope=scope,objective=objective_version,
                                                       intent=intent,snapshot_id=snapshot_id)

    @api.get("/evidence/discoveries/{jid}")
    def detail(rid:UUID,jid:UUID):
        with db.transaction() as c:
            job=owned(c,rid,jid,JOB)
            return {**job,"execution":state(c,rid,jid),"evidence":latest_evidence(c,rid,jid),
                    "events":[e for e in records(c,rid,EVENT) if e["job_id"]==str(jid)]}

    @api.post("/evidence/discoveries/{jid}/cancel")
    async def cancel(rid:UUID,jid:UUID,request:Request):
        def apply(c):
            owned(c,rid,jid,JOB)
            c.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("discovery/"+str(jid),))
            old=state(c,rid,jid)
            return event(c,rid,jid,"CANCELLED","user") if old["status"] in {"QUEUED","RUNNING"} else old
        return await mutate(request,apply)

    @api.post("/evidence/discoveries/{jid}/resume")
    async def retry(rid:UUID,jid:UUID,request:Request):
        def revive(c):
            job = owned(c,rid,jid,JOB)
            c.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("discovery/"+str(jid),))
            prior = state(c,rid,jid)["status"]
            if prior not in {"CANCELLED","INTERRUPTED","FAILED","QUEUED","RUNNING"}:
                raise HTTPException(409,"USE_VERSIONED_EVIDENCE_UPDATE")
            if prior not in {"QUEUED","RUNNING"}:
                event(c,rid,jid,"QUEUED","explicit_resume")
            return job
        job = await mutate(request,revive)
        submit(db,rid,job["id"])
        return job

    @api.post("/evidence/discoveries/{jid}/updates")
    async def update(rid:UUID,jid:UUID,request:Request):
        def apply(c):
            prior=owned(c,rid,jid,JOB)
            if not latest_evidence(c,rid,jid):
                raise HTTPException(409,"COMPLETED_EVIDENCE_REQUIRED")
            return start(c,rid,prior["objective"],prior["stages"],str(jid))
        job=await mutate(request,apply)
        submit(db,rid,job["id"])
        return job

    @api.post("/evidence/discoveries/{jid}/recover-references")
    async def recover_references(rid:UUID,jid:UUID,request:Request):
        def apply(c):
            parent=owned(c,rid,jid,JOB)
            evidence=latest_evidence(c,rid,jid)
            if not evidence or evidence.get("references") or parent.get("operation")=="RECOVER_REFERENCES":
                raise HTTPException(409,"NO_INCOMPLETE_REFERENCE_STAGE")
            return start(c,rid,parent["objective"],["references"],str(jid),"RECOVER_REFERENCES")
        job=await mutate(request,apply)
        submit(db,rid,job["id"])
        return job

    @api.post("/references/{ref_id}/roles")
    async def nominate(rid:UUID,ref_id:str,body:Role,request:Request):
        def apply(c):
            research_management.lookup(c,rid)
            view=cpu_reference_library.library_view(c,rid,objective=body.objective_version)
            ref=nomination_reference(view,ref_id,body.identity_key)
            item={"reference_id":ref_id,"role":body.role,"reason":body.reason,"source_snapshot":ref["source_snapshot"],
                  "identity_key":ref["identity_key"],"objective_version":view["objective_version"],
                  "reference_view_hash":view["view_hash"]}
            return ticket(c,rid,ROLE,digest(item),item)[0]
        return await mutate(request,apply)

    return api
