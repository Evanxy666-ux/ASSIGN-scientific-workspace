"""Research-owned discovery and explicit import of real public PDB coordinate instances."""
from hashlib import sha256
import json
import re
import subprocess
import threading
from urllib.parse import urlencode
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field

from .config import PLATFORM_ROOT, PROJECT, rdkit_command
from .cpu_pose_evidence import POSE
from .cpu_references import _POOL as POOL
from .cpu_research import owned, ticket
from .cpu_storage import put_blob
from .models import StrictModel
from .research_management import lookup
from ..scientific import public_structure_discovery as pdb
from ..scientific.contracts import digest
from ..scientific.public_evidence_transport import try_lock

TASK="CPU_PUBLIC_STRUCTURE_TASK"; EVENT="CPU_PUBLIC_STRUCTURE_EVENT"; ENTRY="CPU_PUBLIC_ENTRY"

PENDING=set()
MUTEX=threading.Lock()


class Search(StrictModel):
    update: bool=False


class Import(StrictModel):
    ccd: str=Field(pattern=r"^[A-Z0-9]{1,5}$")
    chain: str=Field(min_length=1,max_length=10,pattern=r"^[A-Za-z0-9]+$")


def records(c,rid,kind):
    return [r["metadata"] for r in c.execute(
        "SELECT metadata FROM input_batches WHERE research_id=%s AND kind=%s ORDER BY created_at,id",
        (rid,kind)).fetchall()]


def references(c,rid):
    from .cpu_discoveries import latest_evidence
    doc=latest_evidence(c,rid) or {}
    return doc.get("references",[])


def associations(ref,poses):
    ident=ref.get("identity") or {}
    key=ident.get("full_inchikey"); smiles=ident.get("canonical_isomeric_smiles")
    out=[]
    for pose in poses:
        if pose["accession"]!=ref.get("target",{}).get("accession"):continue
        if pose["species"].casefold()!=(ref.get("target",{}).get("species") or "").casefold():continue
        verified=pose.get("ligand_identity") or {}; bound=verified.get("full_inchikey") or pose.get("ccd_inchikey")
        if not key or not bound or bound[:14]!=key[:14]:continue
        status="CANDIDATE_MATCH"
        if verified.get("status")=="QUALIFIED":
            status="EXACT_MATCH" if bound==key and smiles and smiles==verified.get("canonical_isomeric_smiles") else "CONFLICT"
        out.append({"pose_id":pose["id"],"entry":pose["pdb_entry"],"instance":pose["instance"],
            "status":status,"reference_id":ref["id"],"reference_inchikey":key,
            "ligand_inchikey":bound,"artifacts":pose["artifacts"]})
    return out


def report_evidence(c,rid):
    poses=[p for p in records(c,rid,POSE) if p.get("import_method")==pdb.METHOD]
    candidates=records(c,rid,ENTRY)
    by_entry={}
    for row in candidates: by_entry[row["entry"]]=row
    events=records(c,rid,EVENT)
    by_task={e["task_id"]:e for e in events}
    tasks=[{**j,"last_event":by_task.get(j["id"])} for j in records(c,rid,TASK)]
    for task in tasks:
        last=task.get("last_event") or {}
        if task["id"] in PENDING and last.get("status")=="FAILED":
            task["last_event"]={**last,"status":"RUNNING"}
        elif last.get("status","QUEUED") in {"RUNNING","QUEUED"} and task["id"] not in PENDING:
            task["last_event"]={**last,"status":"INTERRUPTED"}
    return {"items":list(by_entry.values()),"poses":poses,"tasks":tasks,
            "associations":[a for r in references(c,rid) for a in associations(r,poses)]}


def attest(c,rid,task_id,state,**extra):
    receipt={"task_id":task_id,"status":state,**extra}
    return ticket(c,rid,EVENT,digest(receipt),receipt)[0]


def ligand_identity(data,descriptor,atoms):
    arguments={"sdf":data.decode(),"descriptor":descriptor,"atoms":[{"element":a["type_symbol"],
        "alt":a.get("label_alt_id",""),"xyz":pdb.xyz(a)} for a in atoms]}
    try:
        process=subprocess.run(rdkit_command("skill_agent_phase1_2.scientific.public_structure_identity"),
            input=json.dumps(arguments).encode(),capture_output=True,timeout=30,cwd=PROJECT,
            creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        if process.returncode:raise ValueError("RDKIT_INSTANCE_CHECK_UNAVAILABLE")
        return json.loads(process.stdout)
    except (OSError,ValueError,subprocess.TimeoutExpired):
        return {"status":"HOLD","reason":"RDKIT_INSTANCE_CHECK_UNAVAILABLE"}


def import_pose(transport,entry,ccd,chain):
    code=entry["entry"]
    if not pdb.ENTRY.fullmatch(code) or not pdb.CCD.fullmatch(ccd):raise ValueError("INVALID_PUBLIC_STRUCTURE")
    if not any(l["ccd"]==ccd for l in entry["ligands"]):raise ValueError("LIGAND_NOT_IN_DISCOVERED_ENTRY")
    from ..scientific import public_structure_pdbe as pdbe
    archived_by_pdbe=entry.get("discovery_source")=="UNIPROT_PDBE"
    if archived_by_pdbe:
        raw,coordinate_receipt=transport.read("rcsb",f"{pdbe.PDBE}/entry-files/download/{code.lower()}.cif")
        if len(raw)>16*1024**2:raise ValueError("EXISTING_VIEWER_COORDINATE_SIZE_LIMIT")
    else:
        compressed,coordinate_receipt=transport.read("rcsb",f"https://files.rcsb.org/download/{code}.cif.gz")
        raw=pdb.source_bytes(compressed)
    target,target_receipt=transport.json("uniprot","https://rest.uniprot.org/uniprotkb/"+entry["accession"]+".json")
    sequence=(target.get("sequence") or {}).get("value","")
    if (target.get("primaryAccession")!=entry["accession"] or (target.get("organism") or {}).get("scientificName","").casefold()!=entry["species"].casefold()
            or not re.fullmatch(r"[A-Z]{1,20000}",sequence)):
        raise ValueError("UNIPROT_SEQUENCE_OR_SPECIES_MISMATCH")
    scope=pdb.scope(raw,entry,ccd,chain,sequence)
    if not scope["coverage"] or max(scope["mapped_scope"])>len(sequence):
        raise ValueError("TARGET_SEQUENCE_RANGE_MISMATCH")
    ligand_chain,number,icode,label_chain=scope["instance"]
    artifacts={"coordinates":put_blob(raw),"structure":put_blob(scope["preview"])}
    audit={k:scope[k] for k in ("sequence_segments","construct_sequence_sha256","mapped_scope","coverage",
            "unobserved_mapped_positions","reported_missing_atoms","reported_missing_residues","sequence_discrepancies","sequence_substitutions")}
    artifacts["receptor_review"]=put_blob(json.dumps(audit,sort_keys=True).encode())
    receipts=[coordinate_receipt,target_receipt]; ccd_key=None
    ccd_state="NOT_AVAILABLE"
    instance_state="NOT_REQUESTED"
    try:
        if archived_by_pdbe:
            dic,cr=transport.read("rcsb",f"{pdbe.PDBE}/api/pdb/compound/summary/{ccd}")
        else:
            dic,cr=transport.read("rcsb",f"https://files.rcsb.org/ligands/download/{ccd}.cif")
        receipts.append(cr);artifacts["ccd"]=put_blob(dic)
        ccd_state="RECEIVED"
        descriptor=pdbe.ccd_descriptor(json.loads(dic),ccd) if archived_by_pdbe else pdb.ccd_descriptors(dic,ccd)
        ccd_key=descriptor["full_inchikey"]
        ccd_state="VERIFIED_DESCRIPTOR_SOURCE"
        artifacts["ccd_descriptor"]=put_blob(json.dumps(descriptor,sort_keys=True).encode())
        if icode:raise ValueError("INSERTION_CODE_INSTANCE_REQUIRES_REVIEW")
        query=urlencode({"auth_asym_id":ligand_chain,"auth_seq_id":number,"encoding":"sdf"})
        ligand_service=(f"{pdbe.PDBE}/coordinates/files/{code.lower()}" if archived_by_pdbe
                        else f"https://models.rcsb.org/v1/{code.lower()}")
        instance_state="SOURCE_UNAVAILABLE"
        sdf,sr=transport.read("rcsb",ligand_service+"/ligand?"+query)
        receipts.append(sr);artifacts["instance_sdf"]=put_blob(sdf)
        instance_state="RECEIVED"
        ident=ligand_identity(sdf,descriptor,scope["ligand"])
        if ident["status"]=="QUALIFIED":instance_state="VERIFIED_INSTANCE"
        if ident["status"]=="QUALIFIED":artifacts["ligand"]=artifacts["instance_sdf"]
    except ValueError as exc:
        if str(exc)=="CANCELLED":raise
        ident={"status":"HOLD","reason":str(exc)[:160]}
    inst={"auth_chain":ligand_chain,"auth_seq_id":number,"insertion_code":icode,"label_chain":label_chain,"ccd":ccd,
          "model":1,"altlocs":sorted({a.get("label_alt_id","") for a in scope["ligand"]})}
    return {"accession":entry["accession"],"species":entry["species"],"pdb_entry":code,"source_type":"EXPERIMENTAL_COMPLEX",
        "provenance":"PUBLIC_EXPERIMENTAL_COORDINATES","scientific_status":"OBSERVED_COORDINATES","import_method":pdb.METHOD,
        "source_url":entry["source_url"],"receptor_chain":chain,"construct":next(r["construct"] for r in entry["receptors"] if chain in r["chains"]),
        "source_metadata_id":entry["id"],"experimental_method":entry["experimental_method"],"resolution":entry["resolution"],
        "instance":inst,"ligand_name":ccd,"label":f"{code} · {ccd} {ligand_chain}{number}{icode}",
        "coverage":scope["coverage"],"mapped_scope":scope["mapped_scope"],"mapping_segments":scope["sequence_segments"],
        "sequence_sha256":sha256(sequence.encode()).hexdigest(),"construct_sequence_sha256":scope["construct_sequence_sha256"],
        "nearest_observed_heavy_atoms_angstrom":scope["nearest"],"eligible_instances_in_region":scope["alternative_instances"],
        "ligand_review_version":"ASSIGN_PUBLIC_CCD_INSTANCE_V2","ccd_inchikey":ccd_key,"ligand_identity":ident,"ligand_inchikey":ident.get("full_inchikey"),
        "contacts":[],"contact_status":"NOT_COMPUTED","receptor_context":"Observed accession-mapped region of the deposited construct",
        "version_id":None,"identity_hash":None,"artifacts":artifacts,"receipts":receipts,
        "limitations":[ident["reason"]] if ident.get("reason") else [],
        "qualifications":{"display":"QUALIFIED","ccd_descriptor":ccd_state,"instance_sdf":instance_state,"ligand_identity":ident["status"],"PLIP_CHEMICAL":"REQUIRES_METHOD_REVIEW",
            "HEAVY_ATOM_DISTANCE":"REQUIRES_METHOD_REVIEW","contact_comparison":"NO_QUALIFIED_ANALYSIS"}}


def execute(db,rid,task):
    from ..scientific.public_evidence_transport import DiscoveryTransport
    ident=task["id"]
    root=PLATFORM_ROOT/"m18-public-cache";root.mkdir(parents=True,exist_ok=True)
    with try_lock(root/("structure-"+ident+".lock")) as claimed:
        if not claimed:
            with MUTEX:PENDING.discard(ident)
            return
        def cancelled():
            with db.transaction() as c:
                return any(event["task_id"]==ident and event["status"]=="CANCELLED" for event in records(c,rid,EVENT))
        def writable(c):
            c.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",("structure-state/"+ident,))
            return not any(e["task_id"]==ident and e["status"]=="CANCELLED" for e in records(c,rid,EVENT))
        try:
            with db.transaction() as c:
                prior=[v for v in records(c,rid,EVENT) if v["task_id"]==ident]
                if any(e["status"] in {"COMPLETED","CANCELLED"} for e in prior):return
                attest(c,rid,ident,"RUNNING")
                refs=references(c,rid)
                item=owned(c,rid,UUID(task["entry_id"]),ENTRY) if "entry_id" in task else None
            t=DiscoveryTransport(root,cancelled=cancelled,journey=str(rid),run_id=ident,phase="recovery" if task.get("resuming") else "update" if task.get("update") else "initial")
            if item is None:
                found=pdb.discover(t,task["accession"],task["species"],refs)
                with db.transaction() as c:
                    if not writable(c):return
                    for row in found["items"]:
                        meta={**row,"method":pdb.METHOD,"source_task_id":ident}
                        ticket(c,rid,ENTRY,digest(meta),meta)
                    attest(c,rid,ident,"COMPLETED",items=len(found["items"]),coverage=found["coverage"],
                           receipts=found["receipts"],limitations=found["limitations"])
            else:
                pose=import_pose(t,item,task["ccd"],task["chain"])
                with db.transaction() as c:
                    if not writable(c):return
                    pose["research_id"]=str(rid)
                    p=ticket(c,rid,POSE,digest([pdb.METHOD,pose["artifacts"],pose["instance"],pose["receptor_chain"]]),pose)[0]
                    attest(c,rid,ident,"COMPLETED",pose_id=p["id"])
        except Exception as exc:
            if isinstance(exc,HTTPException):
                reason=str(exc.detail)
            elif isinstance(exc,ValueError):
                reason=str(exc)
            else:reason=type(exc).__name__
            with db.transaction() as c:
                if writable(c):attest(c,rid,ident,"FAILED",reason=reason[:200])
        finally:
            with MUTEX:PENDING.discard(ident)


def start(db,rid,task):
    with MUTEX:
        if task["id"] not in PENDING:
            PENDING.add(task["id"]);POOL.submit(execute,db,rid,task)
    return task


def router(db,mutate):
    api=APIRouter(prefix="/api/v1/researches/{rid}/cpu")
    @api.get("/public-structures")
    def index(rid:UUID):
        with db.transaction() as c:
            lookup(c,rid)
            return report_evidence(c,rid)

    @api.post("/public-structures")
    async def search(rid:UUID,body:Search,request:Request):
        def reserve(c):
            row=lookup(c,rid,lock=True)
            meta={"accession":row["target_accession"],"species":row.get("species") or "",
                  "objective_revision":row.get("revision"),"operation":"SEARCH","update":body.update}
            if not meta["species"]:raise HTTPException(422,"RESEARCH_SPECIES_REQUIRED")
            key=digest([pdb.METHOD,meta,request.headers["idempotency-key"] if body.update else None])
            previous=[t for t in records(c,rid,TASK) if t.get("request_key")==key]
            cancelled_ids={e["task_id"] for e in records(c,rid,EVENT) if e["status"]=="CANCELLED"}
            generation=sum(t["id"] in cancelled_ids for t in previous)
            return ticket(c,rid,TASK,digest([key,generation]),{**meta,"request_key":key})[0]
        return start(db,rid,await mutate(request,reserve))

    @api.post("/public-structures/{entry_id}/imports")
    async def import_entry(rid:UUID,entry_id:UUID,body:Import,request:Request):
        def reserve(c):
            entry=owned(c,rid,entry_id,ENTRY)
            study=lookup(c,rid)
            if entry["accession"]!=study["target_accession"] or entry["species"].casefold()!=study["species"].casefold():
                raise HTTPException(409,"RESEARCH_TARGET_CHANGED")
            if not any(l["ccd"]==body.ccd for l in entry["ligands"]) or not any(body.chain in r["chains"] for r in entry["receptors"]):
                raise HTTPException(422,"UNDISCOVERED_COMPLEX_INSTANCE")
            meta={"entry_id":str(entry_id),"entry":entry["entry"],"ccd":body.ccd,"chain":body.chain,"operation":"IMPORT",
                  "ligand_review_version":"ASSIGN_PUBLIC_CCD_INSTANCE_V2"}
            c.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",("structure-import-budget/"+str(rid),))
            reserved={r["entry"] for r in records(c,rid,TASK) if r["operation"]=="IMPORT"}
            if entry["entry"] not in reserved and len(reserved)>=2:raise HTTPException(409,"RESEARCH_COORDINATE_BUDGET")
            key=digest([pdb.METHOD,meta])
            cancelled_ids={e["task_id"] for e in records(c,rid,EVENT) if e["status"]=="CANCELLED"}
            generation=sum(t.get("request_key")==key and t["id"] in cancelled_ids for t in records(c,rid,TASK))
            return ticket(c,rid,TASK,digest([key,generation]),{**meta,"request_key":key})[0]
        return start(db,rid,await mutate(request,reserve))

    @api.post("/public-structures/tasks/{jid}/cancel")
    async def cancel(rid:UUID,jid:UUID,request:Request):
        def stop(c):
            owned(c,rid,jid,TASK)
            c.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",("structure-state/"+str(jid),))
            prior=[r for r in records(c,rid,EVENT) if r["task_id"]==str(jid)]
            if prior and prior[-1]["status"] in {"COMPLETED","FAILED","CANCELLED"}:return prior[-1]
            return attest(c,rid,str(jid),"CANCELLED")
        return await mutate(request,stop)

    @api.post("/public-structures/tasks/{jid}/resume")
    async def resume(rid:UUID,jid:UUID,request:Request):
        def claim(c):
            task=owned(c,rid,jid,TASK)
            if any(e["task_id"]==str(jid) and e["status"]=="CANCELLED" for e in records(c,rid,EVENT)):
                raise HTTPException(409,"CANCELLED_TASK_REQUIRES_NEW_SEARCH")
            return {**task, "resuming": True}
        return start(db,rid,await mutate(request,claim))

    @api.get("/references/{ref_id}/structures")
    def linked(rid:UUID,ref_id:str):
        with db.transaction() as c:
            lookup(c,rid)
            ref=next((r for r in references(c,rid) if r["id"]==ref_id),None)
            if ref is None:raise HTTPException(404,"RESEARCH_REFERENCE_NOT_FOUND")
            result=associations(ref,[p for p in records(c,rid,POSE) if p.get("import_method")==pdb.METHOD])
            return {"items":result,"status":"AVAILABLE" if result else "NO_VERIFIED_MATCH"}
    return api
