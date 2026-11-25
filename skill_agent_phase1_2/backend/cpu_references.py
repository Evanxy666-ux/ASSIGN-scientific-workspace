"""Research-owned, restartable literature searches and immutable reference evidence snapshots."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import threading
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from . import cpu_admet, cpu_admet_comparison, research_management
from .config import PLATFORM_ROOT, PROJECT, rdkit_command
from .cpu_derivative_detail import checked_bundle
from .cpu_research import owned, ticket
from .cpu_storage import get_blob, put_blob
from .models import StrictModel
from ..scientific.contracts import digest
from ..scientific.m1_admet import invoke
from ..scientific.public_evidence_transport import Transport, PublicFetchError, atomic, lock, utc
from ..scientific.reference_evidence import discover

SEARCH="CPU_REFERENCE_SEARCH"
EVIDENCE="CPU_REFERENCE_EVIDENCE"
EVENT="CPU_REFERENCE_EVENT"
CANCEL="CPU_REFERENCE_CANCEL"
METHOD="PUBLIC_REFERENCE_EVIDENCE_V1"
_POOL=ThreadPoolExecutor(max_workers=1,thread_name_prefix="public-reference")
_PENDING=set()
_MUTEX=threading.Lock()


class Search(StrictModel):
    version_id: UUID
    objective: Literal["ANTAGONIST","AGONIST","GENERAL"] = "GENERAL"


def cache_path(rid):
    return PLATFORM_ROOT/"public-reference-cache"/str(UUID(str(rid)))


def records(c,rid,kind):
    return [r["metadata"] for r in c.execute(
        "SELECT metadata FROM input_batches WHERE research_id=%s AND kind=%s ORDER BY created_at DESC,id DESC",
        (rid,kind))]


def subjects(c,rid,version):
    version=str(version)
    screen=owned(c,rid,version,"CPU_SCREEN")
    selected=next((r for r in records(c,rid,"CPU_SELECTION") if r["version_id"]==version),None)
    if not selected:
        return []
    p=next((x for x in screen["candidates"] if x["identity_hash"]==selected["identity_hash"]),None)
    if not p:
        raise ValueError("REFERENCE_PARENT_SCOPE_MISMATCH")
    out=[{"name":p["mol_id"],"identity":p["identity"],"role":"PARENT"}]
    children=[r for r in records(c,rid,"CPU_AI_EDIT") if r.get("version_id")==version
              and r.get("parent_identity_hash")==p["identity_hash"]]
    seen={p["identity_hash"]}
    for edit in children:
        saved=checked_bundle(c,rid,edit["generation_id"],edit["proposal_id"])[0]
        child=saved["child"]["identity"]
        if child["identity_hash"] in seen:
            continue
        seen.add(child["identity_hash"])
        out.append({"name":child["full_inchikey"],"identity":child,"role":"DERIVATIVE",
                    "registered_child_id":saved["registered_child_id"],"source_sha256":saved["artifact_hash"]})
        if len(out)==3:
            break
    return out


def latest(c,rid,version):
    rows=c.execute("""SELECT metadata FROM input_batches WHERE research_id=%s AND kind=%s AND metadata->>'version_id'=%s
                      ORDER BY created_at DESC,id DESC LIMIT 1""",(rid,EVIDENCE,str(version))).fetchone()
    if not rows:
        return {}
    sha=rows["metadata"]["artifact_hash"]
    snapshot=json.loads(get_blob(sha))
    if snapshot["research_id"]!=str(rid) or snapshot["version_id"]!=str(version):
        raise HTTPException(409,"REFERENCE_SCOPE_MISMATCH")
    return {**snapshot,"artifact_hash":sha}


def reference_ids(conn,rid,version_id):
    return {r["id"] for r in latest(conn,rid,version_id).get("references",[])}


def report_evidence(conn,rid,version_id):
    doc=latest(conn,rid,version_id)
    if not doc:
        return {}
    refs=[{k:v for k,v in r.items() if k!="svg"} for r in doc["references"]]
    comp=[{k:v for k,v in row.items() if not k.endswith("svg")} for row in doc["comparisons"]]
    return {**doc,"references":refs,"comparisons":comp}


def intent(c,rid,body):
    row=research_management.lookup(c,rid)
    owned(c,rid,body.version_id,"CPU_SCREEN")
    payload={"research_id":str(rid),"version_id":str(body.version_id),"objective":body.objective,
             "target_accession":row["target_accession"],"method":METHOD}
    return ticket(c,rid,SEARCH,digest(payload),payload)[0]


def status(c,rid,job):
    if any(r["job_id"]==job for r in records(c,rid,CANCEL)):
        return {"status":"CANCELLED"}
    for r in records(c,rid,EVENT):
        if r["job_id"]==job:
            return {"status":r["status"],"details":r.get("details","")}
    return {"status":"QUEUED"}


def event(c,rid,jid,state,detail=""):
    c.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",("reference-state/"+str(rid)+"/"+jid,))
    prior=next((r for r in records(c,rid,EVENT) if r["job_id"]==jid),None)
    if prior and prior["status"]==state and prior["details"]==detail:
        return prior
    data={"job_id":jid,"status":state,"details":detail}
    return ticket(c,rid,EVENT,digest([data,prior["id"] if prior else None]),data)[0]


def admissions(root,category,identities,limit):
    """Reserve unique scientific tasks across restarts, versions and screening objectives of this study."""
    path=root/(category+".json")
    with lock(root/"science-claims.lock"):
        prior=json.loads(path.read_text()) if path.exists() else []
        allows=[]
        for key in identities:
            if key not in prior:
                if len(prior)>=limit:
                    continue
                prior.append(key)
            allows.append(key)
        atomic(path,json.dumps(prior).encode())
        return set(allows)


def compute_ref_admet(root,ref):
    ident=ref["identity"]
    key=ident["identity_hash"]
    result=root/("admet-"+key+".json")
    marker=root/("dispatched-"+key)
    with lock(root/"admet.lock"):
        if result.exists():
            raw=result.read_bytes()
        else:
            if marker.exists():
                raise ValueError("PRIOR_INFERENCE_UNSETTLED")
            if not admissions(root,"admet-claims",[key],4):
                raise ValueError("REFERENCE_ADMET_LIMIT")
            contract=invoke(contract=True)
            atomic(marker,utc().encode())
            data=invoke(ident["canonical_isomeric_smiles"],ident["full_inchikey"])
            if not cpu_admet_comparison.same_contract(data.get("provenance",{}),contract):
                raise ValueError("ADMET_RUNTIME_CONTRACT_CHANGED")
            raw=json.dumps(data,sort_keys=True,allow_nan=False).encode()
            atomic(result,raw)
    doc=json.loads(raw)
    molecule={"identity":ident,"mol_id":ref["name"],"identity_hash":key}
    item=cpu_admet.extract(raw,[molecule],molecule)
    if len(item["endpoints"])!=len(cpu_admet.EXPECTED) or item["uninterpreted_endpoint_count"]:
        raise ValueError("ADMET_ENDPOINT_SET_MISMATCH")
    put_blob(raw)
    contract=doc["provenance"]
    item.update(provenance="REAL_COMPUTED",execution_origin="LOCAL_CPU_INFERENCE",source_attestation="LOCAL_TOOL_RECEIPT",
                local_inference=True,contract_sha256=digest({k:contract[k] for k in cpu_admet_comparison.CONTRACT}))
    cpu_admet_comparison.verify_source(item,molecule)
    return item


def calculate(db,job,root):
    rid,v,jid=job["research_id"],job["version_id"],job["id"]
    def cancelled():
        with db.transaction() as c:
            return status(c,rid,jid)["status"]=="CANCELLED"
    root.mkdir(parents=True,exist_ok=True)
    if shutil.disk_usage(root).free<128*1024**2:
        raise ValueError("INSUFFICIENT_LOCAL_STORAGE")
    public=discover(job["target_accession"],job["objective"],Transport(root,cancelled))
    if cancelled():
        raise ValueError("CANCELLED")
    with db.transaction() as c:
        chosen=subjects(c,rid,v)
        existing={}
        for mol in chosen:
            ident=mol["identity"]
            molecule={"identity":ident,"mol_id":mol["name"],"identity_hash":ident["identity_hash"]}
            item=next(cpu_admet_comparison.real_results(c,rid,molecule,v),None)
            if item:
                contract=cpu_admet_comparison.verify_source(item,molecule)
                existing[ident["identity_hash"]]={**item,"contract_sha256":digest({k:contract[k] for k in cpu_admet_comparison.CONTRACT})}
    refs=public["references"]
    allowed=admissions(root,"reference-identities",[r["identity"]["full_inchikey"] for r in refs],8)
    refs=[r for r in refs if r["identity"]["full_inchikey"] in allowed]
    combinations=[a["identity"]["full_inchikey"]+"/"+b["identity"]["identity_hash"] for a in refs for b in chosen]
    if admissions(root,"reference-pairs",combinations,24)!=set(combinations):
        raise ValueError("STUDY_COMPARISON_LIMIT")
    proc=subprocess.run(rdkit_command("skill_agent_phase1_2.scientific.reference_comparison"),
                        input=json.dumps({"subjects":chosen,"references":refs}).encode(),capture_output=True,cwd=PROJECT,timeout=120,
                        creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    if proc.returncode:
        raise ValueError("REFERENCE_CHEMISTRY_FAILED")
    chemistry=json.loads(proc.stdout)
    public["limitations"].extend(chemistry["limitations"])
    refs=chemistry["references"]
    admitted={r["id"] for r in refs}
    public["mechanism_controls"]=[{k:r[k] for k in ("id","name","role","mechanism","source_url","response_sha256","assays")}
                                  | {"qualification":"CHEMICAL_QC_HOLD"} for r in public["references"] if r["id"] not in admitted]
    public["sources"]=list({r["sha256"]:r for r in public["sources"]}.values())
    for ref in refs:
        if cancelled():
            raise ValueError("CANCELLED")
        ref["admet"] = existing.get(ref["identity"]["identity_hash"])
    by_id={r["id"]:r for r in refs}
    for pair in chemistry["comparisons"]:
        result=cpu_admet_comparison.compare(by_id[pair["reference_id"]]["admet"],existing.get(pair["identity_hash"]))
        pair["admet"]=[{**e,"reference":e["parent_value"],"subject":e["child_value"]} for e in result["rows"]]
    sources=public["sources"]
    for s in sources:
        raw=(root/s["sha256"]).read_bytes()
        if hashlib.sha256(raw).hexdigest()!=s["sha256"] or put_blob(raw)!=s["sha256"]:
            raise ValueError("REFERENCE_RESPONSE_HASH_MISMATCH")
    return {**public,"references":refs,"comparisons":chemistry["comparisons"],"comparison_method":chemistry["method"],
            "research_id":rid,"version_id":v,"objective":job["objective"],"method":METHOD,"subjects":chosen,"created_at":utc()}


def register(c,rid,job,doc):
    if doc["research_id"]!=str(rid) or doc["version_id"]!=job["version_id"] or doc["objective"]!=job["objective"]:
        raise ValueError("REFERENCE_SCOPE_MISMATCH")
    if (doc["subjects"]!=subjects(c,rid,job["version_id"])
            or (doc["target"] and doc["target"].get("accession")!=job["target_accession"])):
        raise ValueError("REFERENCE_SUBJECTS_CHANGED")
    for source in doc["sources"]:
        get_blob(source["sha256"])
    for ref in doc["references"]:
        if ref.get("admet"):
            cpu_admet_comparison.verify_source(ref["admet"],{"identity":ref["identity"],
                "identity_hash":ref["identity"]["identity_hash"],"mol_id":ref["name"]})
    raw=json.dumps(doc,sort_keys=True,ensure_ascii=False,allow_nan=False).encode()
    data={"research_id":str(rid),"version_id":job["version_id"],"job_id":job["id"],"artifact_hash":put_blob(raw),
          "reference_count":len(doc["references"]),"paper_count":len(doc["papers"]),"comparison_count":len(doc["comparisons"])}
    c.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",("reference-state/"+str(rid)+"/"+job["id"],))
    if status(c,rid,job["id"])["status"]=="CANCELLED":
        raise ValueError("CANCELLED")
    rec=ticket(c,rid,EVIDENCE,digest([job["id"],data["artifact_hash"]]),data)[0]
    event(c,rid,job["id"],"PARTIAL" if doc["limitations"] else "COMPLETED")
    return rec


def execute(db,rid,jid,root=None):
    try:
        from ..scientific.public_evidence_transport import try_lock
        study_cache=cache_path(rid)
        study_cache.mkdir(parents=True,exist_ok=True)
        with try_lock(study_cache/"job.lock") as claimed:
            if not claimed:
                return
            with db.transaction() as c:
                job=owned(c,rid,jid,SEARCH)
                if status(c,rid,jid)["status"] not in ("QUEUED","RUNNING"):
                    return
                event(c,rid,jid,"RUNNING")
            evidence=calculate(db,job,root or study_cache)
            with db.transaction() as c:
                register(c,rid,job,evidence)
    except Exception as exc:
        code=str(exc) if isinstance(exc,ValueError) else type(exc).__name__
        code=code if code.replace("_","").isalnum() and len(code)<=90 else "REFERENCE_SEARCH_FAILED"
        with db.transaction() as c:
            event(c,rid,jid,"FAILED",code)
    finally:
        with _MUTEX:
            _PENDING.discard((str(rid),str(jid)))


def submit(db,rid,jid):
    key=(str(rid),str(jid))
    with _MUTEX:
        if key not in _PENDING:
            _PENDING.add(key)
            _POOL.submit(execute,db,*key)


def router(db,mutate):
    api=APIRouter(prefix="/api/v1/researches/{rid}/cpu")

    @api.post("/literature/searches")
    async def start(rid:UUID,body:Search,request:Request):
        def create_or_resume(c):
            job=intent(c,rid,body)
            if status(c,rid,job["id"])["status"]=="FAILED":
                event(c,rid,job["id"],"QUEUED","EXPLICIT_RESUME")
            return job
        job=await mutate(request,create_or_resume)
        with db.transaction() as c:
            current=status(c,rid,job["id"])
        if current["status"] in ("QUEUED","RUNNING"):
            submit(db,rid,job["id"])
        return {**job,**current}

    @api.get("/literature/searches")
    def searches(rid:UUID,version_id:UUID|None=None):
        with db.transaction() as c:
            research_management.lookup(c,rid)
            if version_id:
                owned(c,rid,version_id,"CPU_SCREEN")
            jobs=[{**j,**status(c,rid,j["id"])} for j in records(c,rid,SEARCH)
                  if not version_id or j["version_id"]==str(version_id)]
            version=version_id or (jobs[0]["version_id"] if jobs else None)
            doc=latest(c,rid,version) if version else {}
        return {"items":jobs,"literature":doc.get("papers",[]),"sentinels":doc.get("sentinels",[]),
                "queries":doc.get("queries",[]),"limitations":doc.get("limitations",[])}

    @api.post("/literature/searches/{jid}/cancel")
    async def cancel(rid:UUID,jid:UUID,request:Request):
        def write(c):
            owned(c,rid,jid,SEARCH)
            c.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",("reference-state/"+str(rid)+"/"+str(jid),))
            current=status(c,rid,str(jid))
            if current["status"] not in ("QUEUED","RUNNING"):
                return current
            ticket(c,rid,CANCEL,digest(str(jid)),{"job_id":str(jid)})
            return {"status":"CANCELLED"}
        return await mutate(request,write)

    @api.get("/references")
    def references(rid:UUID,version_id:UUID|None=None):
        with db.transaction() as c:
            if version_id is None:
                from .cpu_discoveries import latest_evidence
                research_management.lookup(c,rid)
                doc=latest_evidence(c,rid)
                return {"items":doc.get("references",[]),"limitations":doc.get("limitations",[]),"target":doc.get("target",{})}
            owned(c,rid,version_id,"CPU_SCREEN")
            doc=latest(c,rid,version_id)
        return {"items":doc.get("references",[]),"limitations":doc.get("limitations",[]),"target":doc.get("target",{}),
                "provisional_evidence":doc.get("provisional_evidence",[]),"mechanism_controls":doc.get("mechanism_controls",[])}

    @api.get("/references/{ref_id}/saved-admet")
    def saved_admet(rid:UUID,ref_id:str,discovery:UUID):
        from .cpu_discoveries import JOB, latest_evidence
        with db.transaction() as c:
            owned(c,rid,discovery,JOB)
            doc=latest_evidence(c,rid,discovery)
            match=next((r for r in doc.get("references",[]) if r["id"]==ref_id),None)
            if not match:
                raise HTTPException(404,"REFERENCE_NOT_IN_STUDY")
            ident=match["identity"]
            subject={"identity":ident,"identity_hash":ident["identity_hash"],"mol_id":match["name"]}
            evidence={}
            for version in records(c,rid,EVIDENCE):
                saved=json.loads(get_blob(version["artifact_hash"]))
                if saved.get("research_id")!=str(rid) or saved.get("version_id")!=version.get("version_id"):
                    raise HTTPException(409,"REFERENCE_SCOPE_MISMATCH")
                for ref in saved.get("references",[]):
                    prior=ref.get("identity",{})
                    item=ref.get("admet")
                    if item and all(prior.get(k)==ident[k] for k in ("canonical_isomeric_smiles","full_inchikey","identity_hash")):
                        evidence[item["source_sha256"]]=item
            for item in records(c,rid,cpu_admet.KIND):
                if (item.get("identity_hash")==ident["identity_hash"] and item.get("full_inchikey")==ident["full_inchikey"]
                        and item.get("local_inference") is True):
                    evidence[item["source_sha256"]]=item
            for item in evidence.values():
                cpu_admet_comparison.verify_source(item,subject)
        return {"reference_id":ref_id,"discovery":str(discovery),"items":list(evidence.values())}

    @api.get("/reference-comparisons")
    def comparisons(rid:UUID,version_id:UUID,identity_hash:str|None=None,reference_id:str|None=None):
        with db.transaction() as c:
            owned(c,rid,version_id,"CPU_SCREEN")
            doc=latest(c,rid,version_id)
        items=[r for r in doc.get("comparisons",[]) if (not reference_id or r["reference_id"]==reference_id)
               and (not identity_hash or r["identity_hash"]==identity_hash)]
        return {"items":items,"scope":{"research_id":str(rid),"version_id":str(version_id)},"method":doc.get("comparison_method")}
    return api
