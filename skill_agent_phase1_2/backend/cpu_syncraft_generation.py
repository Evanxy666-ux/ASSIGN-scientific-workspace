"""Research-scoped, append-only SynCraft generations using the existing CPU record registry."""
import re
import os
from datetime import datetime, timezone
from uuid import UUID, uuid4, uuid5

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field

from . import cny_ledger
from . import cpu_research as research
from .cpu_storage import put_blob
from .db import json_value
from .models import StrictModel
from .security import COOKIE
from ..providers import deepseek_byok as provider
from ..scientific.contracts import canonical_json, digest

INTENT = "CPU_AI_GENERATION"
CLAIM = "CPU_AI_DISPATCH"
REPLY = "CPU_AI_RESPONSE"
FINAL = "CPU_AI_FINAL"


class Generate(StrictModel):
    version_id: UUID
    identity_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    objective: str = Field(min_length=1,max_length=1000)
    model: provider.Model = provider.DEFAULT_MODEL
    candidate_count: int = Field(default=1,ge=1,le=3,strict=True)
    previous_generation_id: UUID | None = None


def stage(conn,rid,gid,kind):
    record=conn.execute("""SELECT metadata FROM input_batches WHERE research_id=%s AND kind=%s
                          AND content_sha256=%s LIMIT 1""",(rid,kind,digest(gid))).fetchone()
    return record["metadata"] if record else None


def record(conn,rid,gid,kind,data):
    return research.ticket(conn,rid,kind,digest(gid),data)


def dispatch_owner():
    if os.name!="nt":
        return None
    from ..runtime_windows import process_identity
    owner=process_identity(os.getpid())
    if not owner:
        raise HTTPException(503,"SYNCRAFT_DISPATCH_OWNER_UNAVAILABLE")
    return {"pid":owner["pid"],"created":owner["created"]}


def owner_provably_exited(saved):
    """A failed or denied identity probe alone cannot fence another live worker."""
    if os.name!="nt" or not isinstance(saved,dict) or any(
            type(saved.get(k)) is not int or saved[k]<=0 for k in ("pid","created")):
        return False
    import ctypes
    from ctypes import wintypes
    from ..runtime_windows import process_identity
    try:
        current=process_identity(saved["pid"])
    except (OSError,RuntimeError):
        return False
    if current:
        return current["created"]!=saved["created"]
    kernel=ctypes.WinDLL("kernel32",use_last_error=True)
    kernel.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD]
    kernel.OpenProcess.restype=wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes=[wintypes.HANDLE,wintypes.DWORD]
    kernel.CloseHandle.argtypes=[wintypes.HANDLE]
    handle=kernel.OpenProcess(0x00100000,False,saved["pid"])  # SYNCHRONIZE
    if not handle:
        return ctypes.get_last_error()==87  # ERROR_INVALID_PARAMETER: no such process ID
    try:
        return kernel.WaitForSingleObject(handle,0)==0
    finally:
        kernel.CloseHandle(handle)


def reconcile_orphaned_dispatches(db):
    with db.transaction() as conn:
        rows=conn.execute("""SELECT id,study_id,run_or_generation_id FROM cny_provider_call
            WHERE purpose='SYNCRAFT_AI_EDIT' AND state='DISPATCHED'""").fetchall()
        sealed=0
        for row in rows:
            claim=stage(conn,row["study_id"],str(row["run_or_generation_id"]),CLAIM)
            if claim and owner_provably_exited(claim.get("dispatch_owner")):
                outcome=cny_ledger.settle(conn,row["id"],reason="SYNCRAFT_OWNER_EXITED_AFTER_DISPATCH")
                sealed+=int(outcome["state"]=="UNKNOWN")
        return sealed


def lookup_status(conn,rid,intent,instance):
    gid=intent["id"]
    result={k:intent[k] for k in ("id","version_id","identity_hash","objective","model","candidate_count",
                                 "previous_generation_id","created_at","scope_sha256")}
    result.update(status="PREPARED",proposals=[],usage=None)
    final=stage(conn,rid,gid,FINAL)
    if final:
        result.update({k:v for k,v in final.items() if k!="id"})
    else:
        claim=stage(conn,rid,gid,CLAIM)
        if claim:
            if stage(conn,rid,gid,REPLY):
                result.update(status="PROCESSING",reason="BYOK_LOCAL_QC_PENDING")
            elif claim["instance"]==instance and (datetime.now(timezone.utc) - datetime.fromisoformat(claim["started_at"])).total_seconds() < 150:
                result.update(status="DISPATCHING")
            else:
                result.update(status="UNKNOWN",reason="BYOK_EXTERNAL_STATUS_UNKNOWN")
        elif intent.get("instance") != instance or (datetime.now(timezone.utc)-datetime.fromisoformat(intent["created_at"])).total_seconds()>150:
            result.update(status="FAILED",reason="BYOK_INTERRUPTED_BEFORE_SEND")
    return result


def resolve_intent(conn,rid,body,op_key,endpoint,vault,sid,instance):
    data=body.model_dump(mode="json")
    body_hash=digest(data)
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",(f"{endpoint}/{op_key}",))
    existing=conn.execute("SELECT body_sha256,response FROM idempotency_keys WHERE key=%s AND endpoint=%s",
                          (op_key,endpoint)).fetchone()
    if existing:
        if existing["body_sha256"]!=body_hash:
            raise HTTPException(409,"IDEMPOTENCY_BODY_CONFLICT")
        return research.owned(conn,rid,existing["response"]["generation_id"],INTENT)
    parent=research.current_candidate(conn,rid,body)
    if body.previous_generation_id:
        prev=research.owned(conn,rid,body.previous_generation_id,INTENT)
        if prev["version_id"]!=data["version_id"] or prev["identity_hash"]!=body.identity_hash:
            raise HTTPException(409,"BYOK_PREVIOUS_SCOPE_MISMATCH")
        if lookup_status(conn,rid,prev,instance)["status"] not in {"UNKNOWN","FAILED","COMPLETED"}:
            raise HTTPException(409,"BYOK_GENERATION_IN_PROGRESS")
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",(f"{rid}/{INTENT}/{body_hash}",))
    existing=conn.execute("""SELECT metadata FROM input_batches WHERE research_id=%s AND kind=%s
                            AND content_sha256=%s LIMIT 1""",(rid,INTENT,body_hash)).fetchone()
    if existing:
        intent=existing["metadata"]
    else:
        if not vault.status(sid)["configured"]:
            raise HTTPException(409,"BYOK_KEY_REQUIRED")
        intent,_=research.ticket(conn,rid,INTENT,body_hash,{**data,"scope_sha256":body_hash,
                     "instance":instance,"parent_selection":"USER_SELECTED_AT_GENERATE","parent_source_sha256":parent["input_hash"],"created_at":datetime.now(timezone.utc).isoformat()})
    conn.execute("INSERT INTO idempotency_keys(endpoint,key,body_sha256,response,status_code) VALUES(%s,%s,%s,%s,200)",
                 (endpoint,op_key,body_hash,json_value({"generation_id":intent["id"]})))
    return intent


def reason_code(exc):
    detail = exc.detail if isinstance(exc,HTTPException) else str(exc)
    return detail if isinstance(detail,str) and re.fullmatch(r"[A-Z_][A-Z0-9_]{2,90}",detail) else "BYOK_CHEMICAL_QC_FAILED"


def finish_candidates(db,rid,intent,parent,claim,reply):
    gid=intent["id"]
    proposals=[]
    for index,proposal in enumerate(reply["proposals"],1):
        proposal_id=str(uuid5(UUID(gid),str(index)))
        item={"proposal_id":proposal_id,"ordinal":index,"proposal_sha256":digest(proposal)}
        if "schema_rejection" in proposal:
            proposals.append({**item,"proposal_sha256":proposal["proposal_sha256"],"status":"REJECTED",
                              "reason":proposal["schema_rejection"]})
            continue
        try:
            receipt=research.chemistry({"op":"byok_edit","smiles":parent["smiles"],
                        "objective":intent["objective"],"expected_map_sha256":claim["map_sha256"],"proposal":proposal})
            if receipt["parent_identity_hash"]!=intent["identity_hash"] or receipt["map_sha256"]!=claim["map_sha256"] or receipt["status"]!="PASS":
                raise ValueError("BYOK_RECONSTRUCTION_BINDING_MISMATCH")
        except (ValueError,HTTPException) as exc:
            if isinstance(exc,HTTPException) and exc.status_code!=422:
                raise
            proposals.append({**item,"status":"REJECTED","reason":reason_code(exc)})
            continue
        child=receipt["child"]["identity"]
        data={**receipt,"origin":"AI_PROPOSAL","execution_method":"LOCAL_RDKIT_RECONSTRUCTION",
              "model":intent["model"],"requested_model":reply["requested_model"],"response_model":reply["response_model"],
              "provider":"DeepSeek","proposal_provenance":reply["proposal_provenance"],"generation_id":gid,"proposal_id":proposal_id,
              "source_hash":intent["parent_source_sha256"],"version_id":intent["version_id"],
              "identity_hash":intent["identity_hash"],"proposal_sha256":item["proposal_sha256"],
              "input_sha256":claim["input_sha256"],"output_sha256":reply["output_sha256"],
              "provenance":"REAL_COMPUTED","predicted_ic50_like_nm":None,"binder_probability":None}
        artifact_hash=put_blob(canonical_json(data).encode())
        with db.transaction() as conn:
            conn.execute("INSERT INTO chemical_entities(identity_hash,full_inchikey,identity) VALUES(%s,%s,%s) ON CONFLICT DO NOTHING",
                         (child["identity_hash"],child["full_inchikey"],json_value(child)))
            registry,new_identity=research.ticket(conn,rid,"CPU_DERIVATIVE",child["identity_hash"],
                                       {"identity":child,"identity_hash":child["identity_hash"]})
            saved,_=research.ticket(conn,rid,"CPU_AI_EDIT",digest(proposal_id),
                                    {**data,"registered_child_id":registry["id"],"artifact_hash":artifact_hash,
                                     "registration_status":"ACCEPTED" if new_identity else "DUPLICATE"})
        proposals.append({**item,"status":saved["registration_status"],"derivative_id":registry["id"],"receipt":saved})
    with db.transaction() as conn:
        record(conn,rid,gid,FINAL,{"status":"COMPLETED","proposals":proposals,"usage":reply["usage"],
               "proposal_provenance":reply["proposal_provenance"],"requested_model":reply["requested_model"],
               "response_model":reply["response_model"],"input_sha256":claim["input_sha256"],"output_sha256":reply["output_sha256"]})


def router(db,vault):
    api=APIRouter(prefix="/api/v1/researches/{rid}/cpu/syncraft/generations")
    instance=str(uuid4())

    @api.get("")
    def history(rid:UUID,version_id:UUID|None=None):
        with db.transaction() as conn:
            research.research_management.lookup(conn,rid)
            if version_id:
                research.owned(conn,rid,version_id,"CPU_SCREEN")
            rows=conn.execute("""SELECT metadata FROM input_batches WHERE research_id=%s AND kind=%s
                AND (%s::text IS NULL OR metadata->>'version_id'=%s) ORDER BY created_at DESC,id DESC""",
                (rid,INTENT,str(version_id) if version_id else None,str(version_id) if version_id else None)).fetchall()
            return {"items":[lookup_status(conn,rid,row["metadata"],instance) for row in rows]}

    @api.get("/{gid}")
    def get(rid:UUID,gid:UUID):
        with db.transaction() as conn:
            return lookup_status(conn,rid,research.owned(conn,rid,gid,INTENT),instance)

    @api.post("/{gid}/resume-local")
    def resume_local(rid:UUID,gid:UUID):
        with db.transaction() as conn:
            intent=research.owned(conn,rid,gid,INTENT)
            current=lookup_status(conn,rid,intent,instance)
            if current["status"]=="COMPLETED":
                return current
            if current["status"]!="PROCESSING":
                raise HTTPException(409,"BYOK_NO_SAVED_RESPONSE")
            scope=Generate.model_validate({k:intent[k] for k in Generate.model_fields})
            parent=research.current_candidate(conn,rid,scope)
            claim=stage(conn,rid,str(gid),CLAIM)
            reply=stage(conn,rid,str(gid),REPLY)
        finish_candidates(db,rid,intent,parent,claim,reply)
        return get(rid,gid)

    @api.post("")
    def generate(rid:UUID,body:Generate,request:Request):
        return send(rid,body,request.cookies.get(COOKIE),request.headers.get("idempotency-key",""),request.url.path)

    def send(rid,body,sid,key,endpoint):
        if not re.fullmatch(r"[A-Za-z0-9_-]{8,120}",key):
            raise HTTPException(422,"IDEMPOTENCY_KEY_REQUIRED")
        if re.search(r"\bsk-[A-Za-z0-9_-]{12,}",body.objective):
            raise HTTPException(422,"BYOK_OBJECTIVE_CONTAINS_CREDENTIAL")
        with db.transaction() as conn:
            intent=resolve_intent(conn,rid,body,key,endpoint,vault,sid,instance)
            gid=intent["id"]
            current=lookup_status(conn,rid,intent,instance)
            if current["status"] not in {"PREPARED","PROCESSING"}:
                return current
            parent=research.current_candidate(conn,rid,body)
            reply=stage(conn,rid,gid,REPLY)
            claim=stage(conn,rid,gid,CLAIM)
        if not reply:
            try:
                binding=research.chemistry({"op":"byok_parent","smiles":parent["smiles"]})
                if binding["parent_identity_hash"]!=body.identity_hash or parent["input_hash"]!=intent["parent_source_sha256"]:
                    raise HTTPException(409,"BYOK_PARENT_IDENTITY_DRIFT")
            except HTTPException as invalid:
                with db.transaction() as conn:
                    record(conn,rid,gid,FINAL,{"status":"FAILED","reason":reason_code(invalid),"external_submission":False})
                return get(rid,UUID(gid))
            wire=provider.request_body(binding,body.objective,body.model,body.candidate_count)
            secret=vault.acquire(sid)
            with db.transaction() as conn:
                claim,first=record(conn,rid,gid,CLAIM,{"instance":instance,"started_at":datetime.now(timezone.utc).isoformat(),
                    "map_sha256":binding["map_sha256"],"input_sha256":digest(wire),
                    **({"dispatch_owner":dispatch_owner()} if os.getenv("ASSIGN_AGENT_AUTH_MODE")=="local-byok" else {})})
                if not first:
                    return lookup_status(conn,rid,intent,instance)
                invocation=None
                if os.getenv("ASSIGN_AGENT_AUTH_MODE")=="local-byok":
                    # The immutable dispatch claim and budget reservation commit
                    # together before the only provider send.
                    invocation=cny_ledger.reserve(conn,purpose="SYNCRAFT_AI_EDIT",study_id=rid,
                        run_or_generation_id=gid,step_key="generate",body=wire)
            try:
                reply=provider.generate_once(secret,wire,body.candidate_count)
            except provider.GenerationFailure as exc:
                with db.transaction() as conn:
                    if invocation is not None:
                        cny_ledger.settle(conn,invocation,reason=exc.reason,response_sha256=exc.response_hash)
                    record(conn,rid,gid,FINAL,{"status":"UNKNOWN" if exc.unknown else "FAILED",
                          "reason":exc.reason,"input_sha256":claim["input_sha256"],"output_sha256":exc.response_hash})
                return get(rid,UUID(gid))
            finally:
                del secret
            with db.transaction() as conn:
                if invocation is not None:
                    outcome=cny_ledger.settle(conn,invocation,model=reply.get("response_model"),
                                                usage=reply.get("usage"),response_sha256=reply.get("output_sha256"))
                    if outcome["state"]!="ACCOUNTED":
                        record(conn,rid,gid,FINAL,{"status":"UNKNOWN","reason":"BYOK_USAGE_RECONCILIATION_REQUIRED",
                               "input_sha256":claim["input_sha256"],"output_sha256":reply.get("output_sha256")})
                    else:
                        record(conn,rid,gid,REPLY,reply)
                else:
                    record(conn,rid,gid,REPLY,reply)
            if invocation is not None and outcome["state"]!="ACCOUNTED":
                return get(rid,UUID(gid))
        finish_candidates(db,rid,intent,parent,claim,reply)
        return get(rid,UUID(gid))
    from .cpu_derivative_detail import routes as derivative_routes
    api.include_router(derivative_routes(db))
    from .syncraft_campaign import router as campaigns
    combined = APIRouter()
    combined.include_router(api)
    combined.include_router(campaigns(db,vault,send))
    return combined
