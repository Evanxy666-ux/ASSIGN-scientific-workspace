"""Loopback review gateway. Upstream readers only receive GET/HEAD requests."""
from contextlib import asynccontextmanager
from secrets import token_urlsafe, compare_digest
from urllib.parse import urlsplit
from uuid import UUID, uuid4
import re
import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
import uvicorn

P2="678e058f-19fe-4ab1-aa64-36d41919ccac"
CURRENT="http://127.0.0.1:44770"
SOURCE_READERS={39774,39775,43774,43775,43776,43777,43778}
A=39773
P=43771
COOKIE="assign_ux_navigation_review"
SCIENCE={"context","workspace","overview","binding-predictions","poses","analysis-jobs","selection","selections","molecules","target","screening","references","snapshots","runs","reports","artifacts","studies","capabilities"}
COMMON={"/api/v1/researches","/api/v1/health/local-review","/api/v1/health/live","/api/v1/capabilities","/api/v1/cases"}
PASSTHROUGH={"content-type","content-disposition","x-content-sha256","x-assign-dataset-version","etag","accept-ranges","content-range"}
studies=re.compile(r"^/api/v1/researches/([0-9a-f-]{36})(/.*)?$")
def error(code,status,headers=None):
    return JSONResponse({"detail":code},status_code=status,headers={"Cache-Control":"no-store",**(headers or {})})
def checked_url(value):
    dest=urlsplit(value)
    return (dest.scheme=="http" and dest.hostname=="127.0.0.1" and dest.port in SOURCE_READERS and
            not dest.username and not dest.password and (dest.path=="/binding-predictions" or dest.path.startswith("/api/v1/researches/")))
def upstream(path):
    if path in COMMON or path.startswith("/api/v1/cases/"):return A
    found=studies.fullmatch(path)
    if not found:return None
    rid,tail=found[1],found[2] or ""
    if str(UUID(rid))!=rid:return None
    if tail.startswith("/cpu/project-agent") or tail.startswith("/cpu/contact-agent"):
        return P
    if tail.startswith("/cpu/research-agent/reviewed"):return A
    if tail=="" or tail.startswith("/cpu/"):
        category=tail.split("/")[2] if tail else ""
        if rid==P2 and (not category or category in SCIENCE):return 39775
        return A
    if tail in ("/overview","/summary","/metadata"):return A
    return None
@asynccontextmanager
async def lifespan(app):
    app.state.pool={p:httpx.AsyncClient(base_url=f"http://127.0.0.1:{p}",trust_env=False,follow_redirects=False,timeout=25.0) for p in (A,P,39775)}
    app.state.nonce=token_urlsafe(32)
    try:yield
    finally:
        for client in app.state.pool.values():await client.aclose()
app=FastAPI(lifespan=lifespan,docs_url=None,redoc_url=None,openapi_url=None)
async def fetch(port,path,query,headers=None,method="GET"):
    client=app.state.pool[port]
    if port!=39775 and not client.cookies:
        init=await client.get("/api/v1/session");init.raise_for_status()
    response=await client.request(method,path,params=query,headers=headers or {})
    if response.status_code in (401,403) and port!=39775:
        init=await client.get("/api/v1/session");init.raise_for_status()
        response=await client.request(method,path,params=query,headers=headers or {})
    return response
async def existing(request,path,rid):
    if request.headers.get("origin")!=CURRENT or not compare_digest(request.cookies.get(COOKIE,""),app.state.nonce) or not compare_digest(request.headers.get("X-CSRF-Token",""),app.state.nonce):
        return error("UX_REVIEW_SCOPE_REQUIRED",403)
    if int(request.headers.get("content-length","0"))>16000:return error("UX_INPUT_TOO_LARGE",413)
    data=await request.json()
    question=data.get("objective") if isinstance(data,dict) else None
    if not isinstance(question,str) or not 2<=len(question.strip())<=4000:return error("UX_REVIEW_OBJECTIVE_REQUIRED",422)
    index=await fetch(P,path.rsplit("/",1)[0],[])
    if index.status_code!=200:return error("UX_SAVED_REVIEW_UNAVAILABLE",index.status_code)
    info=index.json();saved=info.get("existing_run_id")
    if info.get("admission_status")!="OCCUPIED" or not saved:return error("UX_READ_ONLY_NEW_CHECK_DISABLED",403)
    original=await fetch(P,path+"/"+str(UUID(saved)),[])
    if original.status_code!=200:return error("UX_SAVED_REVIEW_UNAVAILABLE",original.status_code)
    row=original.json();reqid=str(uuid4())
    if row.get("study")!=rid or row.get("id")!=saved or row.get("status")!="COMPLETE":
        return error("UX_HISTORY_SCOPE_MISMATCH",409)
    meta={"X-Assign-Submission-Id":reqid,"X-Assign-Existing-Run":saved,"X-Assign-Review-Mode":"read-only","Cache-Control":"no-store"}
    if question.strip()!=row.get("objective","").strip():return error("PROJECT_AUTHORIZED_RUN_ALREADY_EXISTS",409,meta)
    return JSONResponse({**row,"submission_kind":"reused","submission":{"id":reqid,"kind":"reused","run_id":saved}},headers=meta)
@app.api_route("/{path:path}",methods=["GET","HEAD","POST","PUT","PATCH","DELETE","OPTIONS"])
async def proxy(path,req:Request):
    raw=req.scope.get("raw_path",b"")
    if not req.client or req.client.host not in ("127.0.0.1","::1") or req.headers.get("host") not in ("127.0.0.1:44771","127.0.0.1:44770"):
        return error("UX_LOCAL_ONLY",403)
    if req.headers.get("origin") not in (None,CURRENT) or req.headers.get("sec-fetch-site")=="cross-site":return error("UX_ORIGIN_REQUIRED",403)
    if b"%" in raw or "\\" in path or ".." in path.split("/") or path.startswith("/"):return error("UX_PATH_INVALID",400)
    full="/"+path
    if full=="/api/v1/session" and req.method=="GET":
        out=JSONResponse({"csrf_token":app.state.nonce},headers={"Cache-Control":"no-store"})
        out.set_cookie(COOKIE,app.state.nonce,httponly=True,samesite="strict",path="/api/");return out
    if req.method not in ("GET","HEAD"):
        hit=studies.fullmatch(full)
        if req.method=="POST" and hit and hit[2]=="/cpu/project-agent/runs":
            try:return await existing(req,full,hit[1])
            except (ValueError,httpx.HTTPError):return error("UX_REVIEW_LOOKUP_FAILED",400)
        return error("UX_CANDIDATE_UPSTREAM_READ_ONLY",405,{"Allow":"GET, HEAD"})
    try:
        port=upstream(full)
        if port is None:return error("UX_SOURCE_ROUTE_NOT_AVAILABLE",404)
        qs=list(req.query_params.multi_items());hdr={k:req.headers[k] for k in ("accept","accept-language","range") if k in req.headers}
        data=await fetch(port,full,qs,hdr,req.method)
        if full=="/api/v1/capabilities" and req.method=="GET" and data.status_code==200:
            pdoc=await fetch(P,full,qs);pdoc.raise_for_status()
            doc=data.json()
            by_id={item["id"]:item for item in doc["items"]}
            for item in pdoc.json()["items"]:
                ident=item["id"]
                if ident in {"m23_project","m23b_contact"} or ident not in by_id:
                    by_id[ident]=item
            doc["items"]=list(by_id.values())
            doc["ux_review_read_only"]=True;return JSONResponse(doc,headers={"Cache-Control":"no-store"})
        out={k:v for k,v in data.headers.items() if k in PASSTHROUGH}
        if 300<=data.status_code<400 and data.status_code!=304:
            loc=data.headers.get("location","")
            if not checked_url(loc):return error("UX_SOURCE_DESTINATION_UNVERIFIED",409)
            out["Location"]=loc
        out.update({"Cache-Control":"no-store","X-Content-Type-Options":"nosniff","X-Assign-UX-Reader-Port":str(port)})
        return Response(content=data.content if req.method=="GET" else b"",status_code=data.status_code,headers=out)
    except (ValueError,httpx.HTTPError):return error("UX_SOURCE_UNAVAILABLE",502)
if __name__=="__main__":uvicorn.run(app,host="127.0.0.1",port=44771,access_log=False,log_level="warning")
