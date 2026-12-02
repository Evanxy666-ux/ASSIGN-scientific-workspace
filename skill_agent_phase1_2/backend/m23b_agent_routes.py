"""Local, study-bound normal web entry points for a contact Agent."""
from typing import Literal
from hashlib import sha256
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse
from pydantic import Field

from . import m23b_agent as agent, m23_ab_scope
from .m23_research_agent import command_key
from .models import StrictModel
from .security import COOKIE

ROOT="/api/v1/researches/{rid}/cpu/contact-agent"


class Start(StrictModel):
    case_id:Literal["B1","B2","B3"]
    objective:str=Field(min_length=1,max_length=300)


def safe_links(obs):
    expected={"B1":43774,"B2":43775,"B3":43776}[obs["case_id"]]
    result={}
    items=obs.get("links") or {}
    if isinstance(items,list):
        items={str(i):item for i,item in enumerate(items)}
    for key,entry in items.items():
        href=entry.get("href") if isinstance(entry,dict) else entry
        if not isinstance(href,str):continue
        if href.startswith("/") and not href.startswith("//"):href="http://127.0.0.1:"+str(expected)+href
        url=urlsplit(href)
        if url.scheme!="http" or url.hostname!="127.0.0.1" or url.port!=expected or url.username or url.password:continue
        if not ((url.path=="/binding-predictions" and parse_qs(url.query).get("study")==[agent.STUDY])
                or url.path.startswith(f"/api/v1/researches/{agent.STUDY}/cpu/")):continue
        result[str(key)]=href
    return result


def exposed(rid,s):
    obs=s["observation"]
    base=ROOT.format(rid=rid)+"/runs/"+s["id"]+"/sources/"
    labels={str(i):item.get("label",str(i)) for i,item in enumerate(obs.get("links") or [])
            if isinstance(item,dict)}
    return {k:s.get(k) for k in ("id","study","case_id","objective","dataset_version","grant_sha","status","phase",
             "checkpoint","updated_at","reason","accounting","requests","decisions","conclusion")} | {
        "observation":{k:obs.get(k) for k in ("scientific_state","observation_id","task_id","operation_id","threshold_4","resources","allowed_actions")},
        "sources":[{"name":labels.get(key,key),"href":base+key} for key in safe_links(obs)]}


def router(settings,runner):
    api=APIRouter(prefix=ROOT)

    @api.get("")
    def index(rid:UUID,request:Request):
        if str(rid)!=agent.STUDY:return {"question":None,"cases":[],"runs":[],"provider_ready":False}
        with agent.control(settings,True) as c:
            records=c.execute("SELECT state FROM m23b_agent_run WHERE study_id=%s ORDER BY state->>'updated_at' DESC",(rid,)).fetchall()
        return {"question":agent.QUESTION,"cases":list(agent.CASES),"runs":[exposed(rid,r["state"]) for r in records],
                "provider_ready":runner.vault.status(request.cookies.get(COOKIE))["configured"]}

    @api.post("/runs")
    def start(rid:UUID,body:Start,request:Request):
        sid=request.cookies.get(COOKIE)
        agent.check(runner.vault.status(sid)["configured"],"BYOK_KEY_REQUIRED")
        grant,pin=m23_ab_scope.authorized(settings,"B",rid,body.case_id)
        seat=next(c for c in grant["cases"] if c["track"]=="B" and c["view"]==body.case_id
                  and grant["studies"][c["study"]]==str(rid))
        agent.check(sha256(body.objective.encode()).hexdigest()==seat["objective_sha256"],"CONTACT_BOUND_OBJECTIVE_REQUIRED")
        s,created=agent.create(settings,runner.science,rid,body.case_id,body.objective,command_key(request),grant_pin=pin)
        if created:runner.schedule(s["id"],sid)
        return exposed(rid,s)

    @api.get("/runs/{aid}")
    def get(rid:UUID,aid:UUID):
        with agent.control(settings,True) as c:s=agent.load(c,rid,aid)
        return exposed(rid,s)

    @api.post("/runs/{aid}/resume")
    def resume(rid:UUID,aid:UUID,request:Request):
        command_key(request)
        with agent.control(settings,True) as c:agent.load(c,rid,aid)
        s=runner.resume(str(aid),request.cookies.get(COOKIE))
        return exposed(rid,s)

    @api.get("/runs/{aid}/sources/{key}")
    def source(rid:UUID,aid:UUID,key:str):
        with agent.control(settings,True) as c:s=agent.load(c,rid,aid)
        old=safe_links(s["observation"]).get(key)
        current=runner.science.inspect(settings,s["case_id"])
        if s["observation"].get("threshold_4") and s["observation"].get("task_id"):
            current=runner.science.read(settings,s["case_id"],task_id=s["observation"]["task_id"])
        agent.check(current["dataset_version"]==s["dataset_version"] and current["case_id"]==s["case_id"],"CONTACT_SOURCE_VERSION_CHANGED")
        if not old or old!=safe_links(current).get(key):raise HTTPException(404,"CONTACT_SOURCE_CHANGED")
        return RedirectResponse(old,status_code=303)
    return api
