"""Candidate UI entry for on-demand progress review, with side-effect-free historical reads."""
from urllib.parse import urlsplit,parse_qs
from uuid import UUID
from fastapi import APIRouter,HTTPException,Request
from fastapi.responses import RedirectResponse
from pydantic import Field
from .models import StrictModel
from .security import COOKIE
from .m23_research_agent import command_key
from .m23_project_agent import control
from . import m23_project_agent as agent
from . import m23_ab_scope as grants

ROOT="/api/v1/researches/{rid}/cpu/project-agent"
class Start(StrictModel):
    objective:str=Field(min_length=2,max_length=300)

def exposed(s):
    prefix=ROOT.format(rid=s["study"])+"/runs/"+s["id"]+"/sources/"
    observations=[]
    for i,v in enumerate(s["observations"]):
        if v.get("operation_ack"):observations.append({**v,"ref":"O"+str(i+1)});continue
        raw=v["raw"]
        pub={k:raw.get(k) for k in ("stage","status","observed_at","latest_status_at","tasks","pending","facts","permissions","job_id","operation_id",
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
        view=None;can_start=False
        try:
            view=runner.data.scope_for(settings,rid)["view"]
            grants.authorized(settings,"P",rid,view);can_start=True
        except HTTPException:pass
        return {"enabled":can_start,"provider_ready":runner.vault.status(request.cookies.get(COOKIE))["configured"],
                "runs":[{k:x["state"].get(k) for k in ("id","study","objective","status","updated_at")} for x in results]}
    @api.post("/runs")
    def start(rid:UUID,body:Start,request:Request):
        command_key(request);sid=request.cookies.get(COOKIE)
        if not runner.vault.status(sid)["configured"]:raise HTTPException(409,"BYOK_KEY_REQUIRED")
        s,created=agent.create(settings,runner.data,rid,body.objective)
        if created:runner.schedule(str(rid),s["id"],sid)
        return exposed(s)
    @api.get("/runs/{aid}")
    def get(rid:UUID,aid:UUID):return exposed(runner.read(rid,aid))
    @api.post("/runs/{aid}/resume")
    def resume(rid:UUID,aid:UUID,request:Request):
        command_key(request);sid=request.cookies.get(COOKIE);s=runner.read(rid,aid)
        if s["status"] not in agent.TERMINAL and runner.vault.status(sid)["configured"]:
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
