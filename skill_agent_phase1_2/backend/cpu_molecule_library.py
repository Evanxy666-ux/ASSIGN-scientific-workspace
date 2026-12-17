"""Research-owned molecule library, identity evidence and bounded pair comparisons."""
import asyncio
import base64
import binascii
import itertools
import hashlib
import json
import os
import re
import subprocess
from threading import BoundedSemaphore
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import Field

from . import comparison_graphics as graphics
from . import cpu_references, cpu_reference_library, research_management
from .config import PLATFORM_ROOT, PROJECT, rdkit_command
from .cpu_research import MAX_BYTES, MAX_ROWS, Source, owned, source_rows, ticket
from .cpu_storage import get_blob, put_blob
from .models import StrictModel
from ..scientific.contracts import digest
from ..scientific.public_evidence_transport import try_lock

LIBRARY = "CPU_LIBRARY_MOLECULE"
IMPORT = "CPU_LIBRARY_IMPORT"
RECOVERY = "CPU_LIBRARY_RECOVERY"
PAIR = "CPU_LIBRARY_COMPARISON"
MATRIX = "CPU_LIBRARY_MATRIX"
EMPTY_SCORES = {"vina":None,"drugclip":None,"affinity":None,"experimental_activity":None}
METHODS = {"CHIRAL":"MORGAN_R2_2048_CHIRAL_V1","CONNECTIVITY":"MORGAN_R2_2048_CONNECTIVITY_V1"}
PINNED = "2026.03.4"
_CPU_SLOT = BoundedSemaphore(1)


class ImportFile(Source):
    role: Literal["USER_PROVIDED","UNSCREENED","TECHNICAL_TEST","LITERATURE_DERIVED"] = "USER_PROVIDED"
    name_column: str = Field(default="mol_id",min_length=1,max_length=128)
    structure_column: str = Field(default="smiles",min_length=1,max_length=128)


class PairRequest(StrictModel):
    left: str = Field(min_length=1,max_length=200)
    right: str = Field(min_length=1,max_length=200)
    method: Literal["CHIRAL","CONNECTIVITY"] = "CHIRAL"


class Batch(StrictModel):
    left: list[str] = Field(min_length=1,max_length=8)
    right: list[str] = Field(min_length=1,max_length=8)
    method: Literal["CHIRAL","CONNECTIVITY"] = "CHIRAL"


class Recovery(StrictModel):
    namespace: Literal["PUBCHEM_CID","CHEMBL"]
    public_id: str = Field(min_length=1,max_length=30)


def worker(payload, timeout):
    if not _CPU_SLOT.acquire(timeout=min(5,timeout)):
        raise HTTPException(409,"LOCAL_CPU_WORKER_BUSY")
    try:
        return execute_worker(payload, timeout)
    finally:
        _CPU_SLOT.release()


def execute_worker(payload, timeout):
    try:
        proc = subprocess.run(rdkit_command("skill_agent_phase1_2.scientific.molecule_library"),
            cwd=PROJECT, input=json.dumps(payload).encode(), capture_output=True, timeout=timeout,
            env={**os.environ,"OPENBLAS_NUM_THREADS":"1","OMP_NUM_THREADS":"2","MKL_NUM_THREADS":"1"},
            creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        result = json.loads(proc.stdout)
    except (ValueError, OSError, subprocess.TimeoutExpired):
        raise HTTPException(409,"LIBRARY_CHEMISTRY_UNAVAILABLE_OR_LIMIT") from None
    if proc.returncode:
        raise HTTPException(422,result.get("error","LIBRARY_CHEMISTRY_FAILED"))
    return result


def blob(payload):
    return put_blob(json.dumps(payload,sort_keys=True,ensure_ascii=False,allow_nan=False).encode())


def records(c,rid,kind):
    return cpu_references.records(c,rid,kind)


def find(c,rid,kind,key):
    row = c.execute("SELECT metadata FROM input_batches WHERE research_id=%s AND kind=%s AND content_sha256=%s ORDER BY created_at LIMIT 1",
                    (rid,kind,key)).fetchone()
    return row["metadata"] if row else None


def save_report_data(c,rid,kind,key,data):
    return ticket(c,rid,kind,key,{"research_id":str(rid),"artifact_hash":blob(data)})[0]


def unpack(record):
    data = json.loads(get_blob(record["artifact_hash"]))
    return {**data,**record}


def report_evidence(c,rid):
    research_management.lookup(c,rid)
    return {"library_identities":[{k:v for k,v in unpack(record).items() if k!="svg"} for record in records(c,rid,LIBRARY)],
            "molecule_imports":[unpack(v) for v in records(c,rid,IMPORT)],
            "identity_recoveries":[unpack(v) for v in records(c,rid,RECOVERY)],
            "molecular_comparisons":[unpack(v) for v in records(c,rid,PAIR)],
            "comparison_batches":[unpack(v) for v in records(c,rid,MATRIX)]}


def public_identity(namespace,external_id):
    value = str(external_id or "")
    if namespace == "PUBCHEM_CID" and re.fullmatch(r"[1-9]\d{0,11}",value):
        return {"namespace":namespace,"public_id":value}
    if namespace == "CHEMBL" and re.fullmatch(r"CHEMBL[1-9]\d{0,10}",value):
        return {"namespace":namespace,"public_id":value}
    return None


def add_import(db,rid,body,raw,key):
    with db.transaction() as c:
        existing=find(c,rid,IMPORT,key)
        if existing:
            return unpack(existing)
    source_sha=put_blob(raw)
    if body.kind == "SDF":
        rows=worker({"op":"sdf","encoded":body.content_base64},60)["rows"]
        name_col,smiles_col="mol_id","smiles"
    else:
        headers,rows=source_rows(body.kind,raw)
        name_col,smiles_col=(body.name_column,body.structure_column) if body.kind=="CSV" else ("mol_id","smiles")
        if name_col==smiles_col or name_col not in headers or smiles_col not in headers:
            raise HTTPException(422,"COLUMN_MAPPING_REQUIRED")
    if not 0<len(rows)<=MAX_ROWS:
        raise HTTPException(422,"INPUT_ROW_LIMIT")
    profiles=worker({"op":"inspect","smiles":list(dict.fromkeys(str(r.get(smiles_col) or "").strip() for r in rows))},120)["profiles"]
    summary=[]
    with db.transaction() as c:
        seen=set()
        for ordinal,row in enumerate(rows,1):
            name=str(row.get(name_col) or "").strip()
            smiles=str(row.get(smiles_col) or "").strip()
            data=profiles[smiles]
            error=row.get("__assign_error__") or row.get("error") or (None if name and len(name)<=160 else "INVALID_MOLECULE_NAME") or data.get("error")
            source={"source_sha256":source_sha,"filename":body.filename,"ordinal":ordinal,
                    "source_role":body.role,"original_name":name,"original_smiles":smiles}
            record={"ordinal":ordinal,"name":name,"grade":"E" if error else data["grade"],"error":error}
            if not error:
                identity=data["identity"]
                # A declared source namespace and identifier must exist in the original upload.
                authority=public_identity(row.get("source_namespace"),row.get("public_id") or name)
                payload={**source,"authority":authority,**data,"scores":dict(EMPTY_SCORES),
                         "screening_version":None,"provenance":"USER_INPUT_LOCAL_QC"}
                item=save_report_data(c,rid,LIBRARY,digest([source,data["grade"],identity["identity_hash"],body.role]),payload)
                record.update(molecule_id=item["id"],identity_hash=identity["identity_hash"],
                              alias_within_import=identity["identity_hash"] in seen)
                seen.add(identity["identity_hash"])
            summary.append(record)
        data={"filename":body.filename,"source_sha256":source_sha,"role":body.role,"mode":"UNSCORED",
              "screening_version":None,"rows":summary,"total":len(rows),"represented_identities":len(seen)}
        return unpack(save_report_data(c,rid,IMPORT,key,data))


def catalog(c,rid):
    research_management.lookup(c,rid)
    result={}
    def add(id_,name,role,grade,smiles,ident,source,**extra):
        result[id_]={"id":id_,"name":name,"role":role,"grade":grade,"smiles":smiles,"full_inchikey":ident.get("full_inchikey"),
                     "identity_hash":ident.get("identity_hash"),"source":source,**extra}
    curated = set()
    for row in records(c,rid,"CPU_PUBLIC_REFERENCE"):
        ident = row["identity"]
        curated.add(row["id"])
        add(row["id"],row["name"],"REFERENCE","A",ident["canonical_isomeric_smiles"],ident,
            row["source_sha256"],reference_id=row["public_id"],source_url=row["source_url"])
    for row in records(c,rid,LIBRARY):
        item=unpack(row)
        add(row["id"],item["original_name"],item["source_role"],item["grade"],item["identity"]["canonical_isomeric_smiles"],
            item["identity"],row["artifact_hash"],authority=item.get("authority"),scores=item["scores"])
    parents={(v["version_id"],v["identity_hash"]) for v in records(c,rid,"CPU_SELECTION")}
    for screen in records(c,rid,"CPU_SCREEN"):
        for item in screen["candidates"]:
            ident=item["identity"]
            key=f"screen:{screen['id']}:{ident['identity_hash']}"
            role="PARENT" if (screen["id"],ident["identity_hash"]) in parents else "CANDIDATE"
            add(key,item["mol_id"],role,"A",ident["canonical_isomeric_smiles"],ident,item["artifact_hash"],version_id=screen["id"])
        raw_rows=[]
        if any(r.get("error")=="UNDEFINED_STEREO" for r in screen["rows"]):
            source=owned(c,rid,screen["source_id"],"CPU_SOURCE")
            if source["kind"]=="CSV" and "source_namespace" in source["headers"]:
                if source["sha256"]!=screen["input_hash"]:
                    raise HTTPException(409,"SCREEN_SOURCE_MISMATCH")
                _,raw_rows=source_rows("CSV",get_blob(source["sha256"]))
        for row in screen["rows"]:
            if row.get("error")=="UNDEFINED_STEREO":
                authority=None
                if raw_rows:
                    raw=raw_rows[row["ordinal"]-1]
                    if str(raw.get(screen["columns"]["mol_id"]) or "").strip()!=row["mol_id"] or str(raw.get(screen["columns"]["smiles"]) or "").strip()!=row["smiles"]:
                        raise HTTPException(409,"SCREEN_SOURCE_ROW_MISMATCH")
                    authority=public_identity(raw.get("source_namespace"),raw.get("public_id") or row["mol_id"])
                key=f"row:{screen['id']}:{row['ordinal']}"
                add(key,row["mol_id"],"SCREEN_INPUT","B",row["smiles"],{},screen["input_hash"],
                    version_id=screen["id"],ordinal=row["ordinal"],authority=authority,scores={"vina":row.get("vina"),"drugclip":row.get("drugclip")})
    edits = c.execute("""SELECT kind,metadata FROM input_batches WHERE research_id=%s
                         AND kind IN ('CPU_EDIT','CPU_AI_EDIT') ORDER BY created_at,id""", (rid,)).fetchall()
    ancestry, counts = {}, {}
    for event in edits:
        edit = event["metadata"]
        child = edit.get("registered_child_id")
        parent = result.get(f"screen:{edit.get('version_id')}:{edit.get('parent_identity_hash') or edit.get('identity_hash')}")
        if not child or child in ancestry or not parent:
            continue
        ai = event["kind"] == "CPU_AI_EDIT"
        code = "SC" if ai else "R"
        family = (parent["name"], code)
        counts[family] = counts.get(family, 0) + 1
        ancestry[child] = dict(display_name=f"{parent['name']}-{code}{counts[family]}",
            parent_mol_id=parent["name"], parent_id=parent["id"], parent_identity_hash=parent["identity_hash"],
            version_id=parent["version_id"], edit_origin="AI_PROPOSAL" if ai else "LOCAL_RULE",
            edit_summary=edit.get("rule") or edit.get("edit_summary") or edit.get("operation") or (json.dumps(edit["operations"],ensure_ascii=False,sort_keys=True) if edit.get("operations") else None) or (f"RDKit atom {edit['atom_index']}: {edit['element_change']}" if "atom_index" in edit and "element_change" in edit else edit.get("proposal_id")),
            edit_artifact_sha256=edit.get("artifact_hash"))
    for row in records(c,rid,"CPU_DERIVATIVE"):
        ident = row["identity"]
        lineage = ancestry.get(row["id"], {})
        add(row["id"],lineage.get("display_name",ident["full_inchikey"]),"DERIVATIVE","A",
            ident["canonical_isomeric_smiles"],ident,lineage.get("edit_artifact_sha256") or row["identity_hash"],**lineage)
    # Historical source-specific IDs remain valid for frozen figures and reports.
    docs = cpu_reference_library.source_documents(c,rid)
    for doc in docs:
        for item in doc.get("references",[]):
            ident=item.get("identity") or {}
            if not ident.get("canonical_isomeric_smiles") or not ident.get("full_inchikey"):
                continue
            source=item.get("response_sha256") or doc["artifact_hash"]
            id_=cpu_reference_library.catalog_id(item,doc["artifact_hash"])
            if doc.get("historical") and id_ in result:
                result[id_]["historical_reference"] = True
                continue
            add(id_,item.get("name") or item["id"],"REFERENCE","A",ident["canonical_isomeric_smiles"],ident,
                source,reference_id=item["id"],reference_identity=cpu_reference_library.identity_key(item))
    active=cpu_reference_library.project(docs,None,"all")["references"]
    active_ids=curated | {r["catalog_id"] for r in active}
    admitted_ids=curated | {a["catalog_id"] for r in active for a in r["assertions"]}
    for item in result.values():
        item["historical_alias"]=item["role"]=="REFERENCE" and item["id"] not in active_ids
        eligible=item["grade"] in {"A","B","C"} and (item["role"]!="REFERENCE" or item["id"] in admitted_ids)
        item["comparison_methods"]=(["CONNECTIVITY"] if item["grade"]=="B" else list(METHODS)) if eligible else []
        item["selection_key"]=digest([item["grade"]=="B",item.get("identity_hash") or item.get("version_id"),item.get("full_inchikey"),item["smiles"]])
    return result


def safe_result(item):
    return {k:v for k,v in item.items() if k not in {"smiles","authority"}} | {"recovery_source":item.get("authority")}


def pair_key(a,b,method):
    endpoints=sorted((a,b),key=lambda item:item["id"])
    return digest([METHODS[method],PINNED,[(item["id"],item["source"],item["smiles"]) for item in endpoints]])


def figure_subject(item):
    return {k:item.get(k) for k in ("id","smiles","source","name","role","grade","full_inchikey","identity_hash")}


def orient(result,left,right):
    if result["left_id"]==left and result["right_id"]==right:
        return {**result,"plot_reversed":bool(result.get("plot_reversed",False))}
    if result["left_id"]!=right or result["right_id"]!=left:
        raise HTTPException(409,"COMPARISON_SCOPE_MISMATCH")
    props=[]
    for p in result.get("properties",[]):
        delta=p["delta"]
        if isinstance(delta,(int,float)):
            delta=-delta
        elif delta!="0":
            delta=", ".join(f"{-int(n):+d} {e}" for n,e in (v.split(" ",1) for v in delta.split(", ")))
        props.append({**p,"left":p["right"],"right":p["left"],"delta":delta})
    return {**result,"left_id":left,"right_id":right,"plot_reversed":not result.get("plot_reversed",False),
            "left_source":result.get("right_source"),"right_source":result.get("left_source"),
            "left_scaffold":result.get("right_scaffold"),
            "right_scaffold":result.get("left_scaffold"),"properties":props}


def qualified_selection(c, rid, body):
    items=catalog(c,rid)
    endpoints=set(body.left+body.right)
    if not endpoints.issubset(items):
        raise HTTPException(404,"RESEARCH_MOLECULE_NOT_FOUND")
    for axis in (body.left,body.right):
        if len({items[i]["selection_key"] for i in axis}) != len(axis):
            raise HTTPException(422,"DUPLICATE_BATCH_SELECTION")
    restricted=sorted(i for i in endpoints if body.method not in items[i]["comparison_methods"])
    if restricted:
        raise HTTPException(422,{"code":"MOLECULE_METHOD_RESTRICTED","method":body.method,"restricted_ids":restricted})
    return items


def compare_batch(db,rid,body,batch):
    pairs=list(itertools.product(body.left,body.right))
    with db.transaction() as c:
        items=qualified_selection(c,rid,body)
        selected=set(body.left+body.right)
        pending={}
        resolved={}
        keys={}
        for left,right in pairs:
            key=pair_key(items[left],items[right],body.method)
            keys[left,right]=key
            stored=find(c,rid,PAIR,key)
            if stored:
                resolved[key]=unpack(stored)
            elif key not in pending:
                pending[key]=sorted((left,right))
        from .cpu_discoveries import SNAPSHOT
        evidence_round=next(iter(records(c,rid,SNAPSHOT)),{}).get("id","initial")
        previous=records(c,rid,"CPU_LIBRARY_ROUND_PAIR")
        used={v["pair_key"] for v in previous if v["round"]==evidence_round}
        if len(used.union(pending))>96:
            raise HTTPException(409,"COMPARISON_ROUND_LIMIT")
        for key in pending:
            ticket(c,rid,"CPU_LIBRARY_ROUND_PAIR",digest([evidence_round,key]),{"round":evidence_round,"pair_key":key})
    if pending:
        output=worker({"op":"compare","method":METHODS[body.method],"molecules":{i:items[i] for i in selected},
                       "pairs":[[k,*pair] for k,pair in pending.items()]},300 if batch else 30)
        if output["rdkit_version"] not in (PINNED,"2026.3.4"):
            raise HTTPException(409,"RDKIT_VERSION_DRIFT")
        with db.transaction() as c:
            for key,(left,right) in pending.items():
                item=output["results"][key]
                data={**item,"left_id":left,"right_id":right,"left_source":items[left]["source"],"right_source":items[right]["source"],
                      "method":METHODS[body.method],"rdkit_version":output["rdkit_version"],"input_key":key,
                      "subjects":{i:figure_subject(items[i]) for i in (left,right)},
                      "status":"RESTRICTED" if item.get("error") else "COMPUTED"}
                resolved[key]=unpack(save_report_data(c,rid,PAIR,key,data))
    rows=[orient(resolved[keys[left,right]],left,right) | {"cache_hit":keys[left,right] not in pending}
          for left,right in pairs]
    result={"left":body.left,"right":body.right,"method":METHODS[body.method],"rows":rows}
    if batch:
        with db.transaction() as c:
            frozen=result | {"rows":[{k:v for k,v in r.items() if k!="cache_hit"} for r in rows]}
            receipt=save_report_data(c,rid,MATRIX,digest(frozen),frozen)
            result.update(id=receipt["id"],artifact_hash=receipt["artifact_hash"])
    return result


def authority_fetch(namespace, public_id, transport):
    if not public_identity(namespace, public_id):
        raise HTTPException(422,"INVALID_PUBLIC_IDENTIFIER")
    if namespace=="PUBCHEM_CID":
        url=f"https://pubchem.ncbi.nlm.nih.gov/rest/pug/compound/cid/{public_id}/property/SMILES,InChIKey/JSON"
        doc,receipt=transport.json("pubchem",url)
        rows=doc.get("PropertyTable",{}).get("Properties",[])
        if len(rows)!=1 or str(rows[0].get("CID"))!=public_id:
            raise HTTPException(409,"AUTHORITY_RECORD_UNRESOLVED")
        smiles=rows[0].get("SMILES") or rows[0].get("IsomericSMILES")
        key=rows[0].get("InChIKey")
    else:
        url=f"https://www.ebi.ac.uk/chembl/api/data/molecule/{public_id}.json"
        doc,receipt=transport.json("chembl",url)
        if doc.get("molecule_chembl_id")!=public_id:
            raise HTTPException(409,"AUTHORITY_RECORD_UNRESOLVED")
        fields=doc.get("molecule_structures") or {}
        smiles,key=fields.get("canonical_smiles"),fields.get("standard_inchi_key")
    if not smiles or not key or not receipt.get("sha256"):
        raise HTTPException(409,"AUTHORITY_IDENTITY_INCOMPLETE")
    return smiles,key,{"url":url,"receipt":receipt}


def recover_item(db,rid,id_,body,job):
    from ..scientific.public_evidence_transport import DiscoveryTransport,PublicFetchError
    with db.transaction() as c:
        item=catalog(c,rid).get(id_)
        if not item:
            raise HTTPException(404,"RESEARCH_MOLECULE_NOT_FOUND")
        if item["grade"]!="B":
            raise HTTPException(422,"RECOVERY_REQUIRES_UNRESOLVED_STEREO")
        if body.model_dump()!=item.get("authority"):
            raise HTTPException(422,"ORIGINAL_PUBLIC_NAMESPACE_NOT_VERIFIED")
        key=digest([item["id"],item["source"],body.model_dump()])
        previous=find(c,rid,RECOVERY,key)
        if previous:
            return unpack(previous)
    root=PLATFORM_ROOT/"m18-public-cache"
    root.mkdir(parents=True,exist_ok=True)
    limit_key=digest([str(rid),key])
    if limit_key not in cpu_references.admissions(root,"molecular-recoveries",[limit_key],8):
        raise HTTPException(409,"IDENTITY_RECOVERY_BUDGET_EXHAUSTED")
    transport=DiscoveryTransport(root,cancelled=lambda:False,journey=str(rid),run_id=job,phase="initial",purpose="identity")
    try:
        smiles,authority_key,origin=authority_fetch(body.namespace,body.public_id,transport)
    except PublicFetchError as exc:
        error = str(exc)
        if "BUDGET" in error:
            raise HTTPException(409,"AUTHORITY_REQUEST_BUDGET_EXHAUSTED") from None
        raise HTTPException(503,"AUTHORITY_SOURCE_UNAVAILABLE") from None
    if put_blob((transport.root/origin["receipt"]["sha256"]).read_bytes()) != origin["receipt"]["sha256"]:
        raise HTTPException(409,"AUTHORITY_SOURCE_HASH_MISMATCH")
    result=worker({"op":"recover","original":item["smiles"],"authority":smiles,"key":authority_key},30)
    with db.transaction() as c:
        data={**result,**origin,"authority":body.model_dump(),"scores":dict(EMPTY_SCORES),"original_name":item["name"],
              "source_role":"RECOVERED_IDENTITY","source_molecule":id_,"source_sha256":item["source"],"screening_version":None}
        new=save_report_data(c,rid,LIBRARY,digest([key,origin["receipt"]["sha256"]]),data)
        return unpack(save_report_data(c,rid,RECOVERY,key,{"molecule_id":new["id"],"original_molecule":id_,
                "score_link_status":result["score_link_status"],"assay_link_status":result["assay_link_status"],
                "scores":dict(EMPTY_SCORES),"authority":body.model_dump(),**origin}))


def figure_inputs(c,rid,record,matrix=False,reverse=False,version=graphics.VERSION):
    if reverse and matrix:
        raise HTTPException(422,"MATRIX_DIRECTION_FROZEN")
    if reverse:
        record=orient(record,record["right_id"],record["left_id"])
    rows=record["rows"] if matrix else [record]
    legacy=None
    subjects={}
    for row in rows:
        ids=[row["left_id"],row["right_id"]]
        endpoints=row.get("subjects")
        if not endpoints:
            if legacy is None:
                legacy=catalog(c,rid)
            if not all(i in legacy for i in ids):
                raise HTTPException(409,"HISTORICAL_COMPARISON_INPUT_UNAVAILABLE")
            endpoints={i:figure_subject(legacy[i]) for i in ids}
            # A historical selection may have changed. Only the screened role is provable.
            for i in ids:
                if i.startswith("screen:"):
                    endpoints[i]["role"]="SCREENED_MOLECULE"
        mode=next((m for m,v in METHODS.items() if v==row["method"]),None)
        if mode is None or pair_key(endpoints[ids[0]],endpoints[ids[1]],mode)!=row["input_key"]:
            raise HTTPException(409,"FROZEN_COMPARISON_INPUT_MISMATCH")
        for i in ids:
            subject=endpoints[i]
            previous=subjects.get(i)
            if previous is not None and previous!=subject:
                # A pre-RC pair only establishes a screened identity. Newer pairs may
                # also register that exact identity as a candidate or selected parent.
                roles={previous["role"],subject["role"]}
                if (not i.startswith("screen:") or not roles<={"SCREENED_MOLECULE","CANDIDATE","PARENT"}
                        or (previous | {"role":subject["role"]})!=subject):
                    raise HTTPException(409,"FROZEN_MOLECULE_CONFLICT")
                subject=subject | {"role":"SCREENED_MOLECULE"}
            subjects[i]=subject
    return graphics.spec_for(rid,record,subjects,matrix,version),subjects


def comparison_svg(spec,subjects,view):
    drawings=[]
    if view in ("structures","scaffolds") and spec["kind"]=="pair":
        if graphics.state(spec["cells"][0])!="COMPUTED":
            raise HTTPException(409,"COMPARISON_NOT_COMPUTED")
        smiles=([subjects[spec[side][0]]["smiles"] for side in ("left","right")] if view=="structures"
                else [spec["left_scaffold"],spec["right_scaffold"]])
        receipt=worker({"op":"depictions","structures":smiles},30)
        if receipt["rdkit_version"]!=spec["cells"][0]["rdkit_version"]:
            raise HTTPException(409,"RDKIT_VERSION_DRIFT")
        drawings=receipt["drawings"]
    return graphics.render_svg(spec,view,drawings)


async def operation(db,mutate,request,rid,action,callback,preflight=None):
    def intent(c):
        research_management.lookup(c,rid)
        if preflight is not None:
            preflight(c)
        return ticket(c,rid,"CPU_LIBRARY_REQUEST",digest([action,request.headers["idempotency-key"]]),{"action":action})[0]
    request_row=await mutate(request,intent)
    def run():
        directory=PLATFORM_ROOT/"molecule-library"
        directory.mkdir(parents=True,exist_ok=True)
        with try_lock(directory/"worker.lock") as acquired:
            if not acquired:
                raise HTTPException(409,"LOCAL_CPU_WORKER_BUSY")
            key=digest(request_row["id"])
            with db.transaction() as c:
                previous=find(c,rid,"CPU_LIBRARY_RECEIPT",key)
                if previous:
                    return json.loads(get_blob(previous["artifact_hash"]))
            result=callback(request_row["id"])
            with db.transaction() as c:
                save_report_data(c,rid,"CPU_LIBRARY_RECEIPT",key,result)
            return result
    return await asyncio.to_thread(run)


def router(db,mutate):
    api=APIRouter(prefix="/api/v1/researches/{rid}/cpu")

    @api.get("/molecule-imports")
    def imports(rid:UUID):
        with db.transaction() as c:
            research_management.lookup(c,rid)
            return {"items":[unpack(v) for v in records(c,rid,IMPORT)]}

    @api.get("/molecule-imports/{iid}")
    def one_import(rid:UUID,iid:UUID):
        with db.transaction() as c:
            return unpack(owned(c,rid,iid,IMPORT))

    @api.get("/public-reference")
    def reference(rid:UUID):
        with db.transaction() as c:
            study=research_management.lookup(c,rid)
            if study["target_accession"] != "Q15391":
                return None
            rows=records(c,rid,"CPU_PUBLIC_REFERENCE")
            return {"name":"PPTN","public_id":"PubChem:42611190","registered":bool(rows),
                    "id":rows[0]["id"] if rows else None,
                    "full_inchikey":rows[0]["identity"]["full_inchikey"] if rows else None}

    @api.post("/public-reference")
    def register_reference(rid:UUID):
        # Source: IUPHAR/BPS Guide to Pharmacology, ligand 5802. Identity only.
        with db.transaction() as c:
            study=research_management.lookup(c,rid)
            if study["target_accession"] != "Q15391" or (study.get("species") or "").casefold()!="homo sapiens":
                raise HTTPException(409,"REFERENCE_TARGET_MISMATCH")
            smiles="OC(=O)c1cc2cc(ccc2c(c1)c1ccc(cc1)C1CCNCC1)c1ccc(cc1)C(F)(F)F"
            profile=worker({"op":"inspect","smiles":[smiles]},30)["profiles"][smiles]
            if profile.get("grade")!="A" or profile["identity"]["full_inchikey"]!="FOECKIWHCOYYFL-UHFFFAOYSA-N":
                raise HTTPException(409,"REFERENCE_IDENTITY_MISMATCH")
            evidence=dict(name="PPTN",public_id="PubChem:42611190",original_smiles=smiles,
                source_url="https://www.guidetopharmacology.org/GRAC/LigandDisplayForward?ligandId=5802",
                scope="LITERATURE_COMPARATOR_ONLY",identity=profile["identity"])
            source=put_blob(json.dumps(evidence,ensure_ascii=False,sort_keys=True).encode())
            row,_=ticket(c,rid,"CPU_PUBLIC_REFERENCE",source,dict(**evidence,source_sha256=source))
            return {"id":row["id"],"name":row["name"],"full_inchikey":row["identity"]["full_inchikey"]}

    @api.post("/molecule-imports")
    async def upload(rid:UUID,body:ImportFile,request:Request):
        try:
            raw=base64.b64decode(body.content_base64,validate=True)
        except (ValueError,binascii.Error):
            raise HTTPException(422,"INVALID_BASE64") from None
        if not 0<len(raw)<=MAX_BYTES:
            raise HTTPException(422,"SOURCE_SIZE_LIMIT")
        key=digest({**body.model_dump(exclude={"content_base64"}),"sha256":hashlib.sha256(raw).hexdigest()})
        return await operation(db,mutate,request,rid,"IMPORT",lambda _:add_import(db,rid,body,raw,key))

    @api.get("/molecules")
    def molecules(rid:UUID):
        with db.transaction() as c:
            return {"items":[safe_result(item) for item in catalog(c,rid).values()]}

    @api.get("/molecules/{mid}")
    def molecule(rid:UUID,mid:str):
        with db.transaction() as c:
            item=catalog(c,rid).get(mid)
            if not item:
                raise HTTPException(404,"RESEARCH_MOLECULE_NOT_FOUND")
            if item["role"] in ("USER_PROVIDED","UNSCREENED","TECHNICAL_TEST","LITERATURE_DERIVED","RECOVERED_IDENTITY"):
                return {**safe_result(item),**json.loads(get_blob(item["source"]))}
        data=worker({"op":"inspect","smiles":[item["smiles"]]},30)["profiles"][item["smiles"]]
        return {**safe_result(item),**data}

    @api.post("/molecules/{mid}/identity-recoveries")
    async def recovery(rid:UUID,mid:str,body:Recovery,request:Request):
        return await operation(db,mutate,request,rid,"RECOVERY/"+mid,lambda job:recover_item(db,rid,mid,body,job))

    @api.get("/molecular-comparisons")
    def comparisons(rid:UUID):
        with db.transaction() as c:
            research_management.lookup(c,rid)
            return {"items":[unpack(v) for v in records(c,rid,PAIR)],"batches":[unpack(v) for v in records(c,rid,MATRIX)]}

    @api.get("/molecular-comparisons/{kind}/{record_id}/figures/{view}.{fmt}")
    def figure(rid:UUID,kind:Literal["pairs","batches"],record_id:UUID,
               view:Literal["structures","scaffolds","properties","differences","heatmap"],
               fmt:Literal["svg","png","csv","json"],reverse:bool=False,download:bool=False,
               figure_version:Literal["1","2"]="1"):
        is_matrix=kind=="batches"
        if view not in (("heatmap",) if is_matrix else graphics.PAIR_VIEWS):
            raise HTTPException(422,"CHART_VIEW_UNAVAILABLE")
        with db.transaction() as c:
            row=unpack(owned(c,rid,record_id,MATRIX if is_matrix else PAIR))
            version=graphics.VERSION if figure_version=="2" else graphics.LEGACY_VERSION
            spec,subjects=figure_inputs(c,rid,row,is_matrix,reverse,version)
        import time
        started=time.monotonic()
        if fmt=="csv":
            raw=graphics.csv_bytes(spec)
        elif fmt=="json":
            raw=json.dumps(spec,ensure_ascii=False,sort_keys=True,allow_nan=False).encode()
        else:
            raw=comparison_svg(spec,subjects,view)
            if fmt=="png":
                remaining=30-(time.monotonic()-started)
                if remaining<=0: raise HTTPException(409,"FIGURE_RENDER_TIMEOUT")
                raw=graphics.render_png(raw,remaining)
        sha=hashlib.sha256(raw).hexdigest()
        types={"svg":"image/svg+xml","png":"image/png","csv":"text/csv","json":"application/json"}
        disposition="attachment" if download else "inline"
        filename=f"assign-{view}-{spec['snapshot_sha256'][:12]}.{fmt}"
        return Response(raw,media_type=types[fmt],headers={
            "Content-Disposition":f'{disposition}; filename="{filename}"',
            "X-Content-SHA256":sha,"X-Snapshot-SHA256":spec["snapshot_sha256"],
            "Cache-Control":"private, no-store","Content-Security-Policy":"default-src 'none'; style-src 'unsafe-inline'; sandbox"})

    @api.post("/molecular-comparisons")
    async def compare(rid:UUID,body:PairRequest,request:Request):
        batch=Batch(left=[body.left],right=[body.right],method=body.method)
        return await operation(db,mutate,request,rid,"PAIR",lambda _:compare_batch(db,rid,batch,False),
                               preflight=lambda c:qualified_selection(c,rid,batch))

    @api.post("/molecular-comparisons/batches")
    async def batches(rid:UUID,body:Batch,request:Request):
        return await operation(db,mutate,request,rid,"BATCH",lambda _:compare_batch(db,rid,body,True),
                               preflight=lambda c:qualified_selection(c,rid,body))
    return api
