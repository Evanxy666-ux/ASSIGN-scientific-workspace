"""Candidate UI entry for on-demand progress review, with side-effect-free historical reads."""
from urllib.parse import urlsplit,parse_qs
from uuid import UUID, uuid4
import json
import re
from fastapi import APIRouter,HTTPException,Request
from fastapi.responses import RedirectResponse
from pydantic import Field
from .models import StrictModel
from .security import COOKIE
from .m23_research_agent import command_key
from .m23_project_agent import control
from . import m23_project_agent as agent

ROOT="/api/v1/researches/{rid}/cpu/project-agent"
class Start(StrictModel):
    objective:str=Field(min_length=2,max_length=300)

def submission_receipt(receipt_id, rid, status, *, run_id=None, reason=None):
    receipt = {"id":receipt_id, "study":str(rid), "status":status}
    if run_id:
        receipt["run_id"] = str(UUID(str(run_id)))
    if reason:
        receipt["reason"] = reason if re.fullmatch(r"[A-Z][A-Z0-9_]{1,79}",reason) else "PROJECT_REQUEST_REJECTED"
    # The candidate launcher already captures process output for local operator review.
    print(json.dumps({"event":"PROJECT_SUBMISSION", **receipt}, separators=(",",":")),flush=True)
    return receipt


def exposed(s):
    prefix=ROOT.format(rid=s["study"])+"/runs/"+s["id"]+"/sources/"
    observations=[]
    for i,v in enumerate(s["observations"]):
        if v.get("operation_ack"):observations.append({**v,"ref":"O"+str(i+1)});continue
        raw=v["raw"]
        pub={k:raw.get(k) for k in ("stage","status","observed_at","latest_event_at","tasks","pending","facts","permissions","job_id","operation_id",
             "result_id","result_sha256","registration_state","registration_receipt_id","observation_id")}
        pub["evidence"]=[{"kind":e.get("kind"),"label":e.get("label"),"sha256":e.get("sha256"),
                          "href":prefix+str(i)+"/"+str(j) if e.get("href") else None} for j,e in enumerate(raw.get("links") or raw.get("evidence") or [])]
        observations.append({"ref":"O"+str(i+1),"action":v["action"],"decision_id":v["decision_id"],"raw":pub})
    return {k:s.get(k) for k in ("id","study","objective","version","status","reason","checkpoint","conclusion",
                                  "decisions","calls","updated_at")} | {"observations":observations}

def router(settings,runner):
    api=APIRouter(prefix=ROOT)
    @api.get("")
    def index(rid:UUID,request:Request):
        with control(settings,True) as c:
            results=c.execute("SELECT state FROM m23_project_run WHERE study_id=%s ORDER BY state->>'updated_at' DESC",(rid,)).fetchall()
        view=None;can_start=False;existing=None;reason=None
        try:
            scope=runner.data.scope_for(settings,rid)
            view=scope["view"]
            admission=agent.review_admission(settings,rid,view)
            matches=[row["state"] for row in results if row["state"]["grant_sha"]==admission["grant_sha256"]
                     and row["state"]["view"]==view and row["state"]["study"]==str(rid)
                     and row["state"]["version"]==scope["dataset_version"]]
            expected=admission.get("registered_run_id")
            if len(matches)==1 and (expected is None or str(expected)==matches[0]["id"]):
                existing=matches[0]["id"]
            can_start=bool(admission["may_create"] or existing is not None)
            if not can_start:reason="PROJECT_ARCHIVED_RUN_BINDING_MISMATCH"
        except HTTPException as error:
            reason=error.detail if isinstance(error.detail,str) and re.fullmatch(r"[A-Z][A-Z0-9_]{1,79}",error.detail) else "PROJECT_SCOPE_UNAVAILABLE"
        mode="OCCUPIED" if existing else "AVAILABLE" if can_start else "UNAVAILABLE"
        return {"enabled":can_start,"admission_status":mode,"admission_reason":reason,"existing_run_id":existing,"provider_ready":runner.vault.status(request.cookies.get(COOKIE))["configured"],
                "runs":[{k:x["state"].get(k) for k in ("id","study","objective","status","updated_at")} for x in results]}
    @api.post("/runs")
    def start(rid:UUID,body:Start,request:Request):
        receipt_id=str(uuid4())
        try:
            command_key(request);sid=request.cookies.get(COOKIE)
            s,created=agent.create(settings,runner.data,rid,body.objective,
                                   provider_ready=runner.vault.status(sid)["configured"])
        except HTTPException as error:
            if not 400 <= error.status_code < 500:
                raise
            details=dict(error.detail) if isinstance(error.detail,dict) else {"code":str(error.detail)}
            submission_receipt(receipt_id,rid,"REJECTED",reason=details["code"])
            headers={**(error.headers or {}),"X-Assign-Submission-Id":receipt_id}
            if details.get("existing_run_id"):
                headers["X-Assign-Existing-Run"]=str(UUID(details["existing_run_id"]))
            raise HTTPException(error.status_code,details["code"],headers=headers) from error
        kind="created" if created else "reused"
        receipt=submission_receipt(receipt_id,rid,kind.upper(),run_id=s["id"])
        if created:runner.schedule(str(rid),s["id"],sid)
        return {**exposed(s), "submission_kind":kind, "submission":receipt}
    @api.get("/runs/{aid}")
    def get(rid:UUID,aid:UUID):return exposed(runner.read(rid,aid))
    @api.post("/runs/{aid}/resume")
    def resume(rid:UUID,aid:UUID,request:Request):
        command_key(request);sid=request.cookies.get(COOKIE);s=runner.read(rid,aid)
        if s["status"] not in agent.TERMINAL:
            admission=agent.review_admission(settings,rid,s["view"])
            if not admission["may_create"] or admission["grant_sha256"]!=s["grant_sha"]:
                raise HTTPException(403,"PROJECT_ARCHIVE_READ_ONLY")
            if runner.vault.status(sid)["configured"]:
                runner.schedule(str(rid),str(aid),sid)
        return exposed(s)
    @api.get("/runs/{aid}/sources/{n}/{j}")
    def source(rid:UUID,aid:UUID,n:int,j:int):
        s=runner.read(rid,aid)
        if not 0<=n<len(s["observations"]):raise HTTPException(404,"PROJECT_SOURCE_UNKNOWN")
        raw=s["observations"][n].get("raw") or {};ev=raw.get("links") or raw.get("evidence") or []
        if not 0<=j<len(ev):raise HTTPException(404,"PROJECT_SOURCE_UNKNOWN")
        url=ev[j].get("href","")
        u=urlsplit(url)
        if (u.scheme!="http" or u.hostname!="127.0.0.1" or u.port not in (43770,43777,43778)
              or u.username or u.password or not (parse_qs(u.query).get("study")==[str(rid)] or
                  u.path.startswith("/api/v1/researches/"+str(rid)+"/"))):
            raise HTTPException(409,"PROJECT_SOURCE_SCOPE_MISMATCH")
        return RedirectResponse(url,status_code=303)
    return api
