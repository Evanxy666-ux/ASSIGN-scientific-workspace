"""Read-only local science pages for one pinned dataset. No browser session crosses ports."""
from ipaddress import ip_address
import json
from types import SimpleNamespace
from urllib.parse import parse_qsl, urlsplit, urlunsplit
from uuid import UUID

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from . import m23_reviewed_scope as scope


def reader_app(native, view, environment):
    port = scope.PORTS[environment]
    cfg = native.state.settings
    addr = urlsplit(cfg.dsn)
    main = SimpleNamespace(instance_mode=cfg.instance_mode, origin=f"http://127.0.0.1:{port}",
                           api_host=f"127.0.0.1:{scope.API_PG[environment][0]}",
                           dsn=urlunsplit((addr.scheme, addr.netloc, "/assign_reviewed_after", "", "")))
    reg, _ = scope._registry(main)
    spec = reg["views"][view]
    scope.require(cfg.origin == spec["reader_origin"] and
                  addr.path == "/" + spec["database"], "REVIEWED_READER_DATABASE_MISMATCH")
    allowed = {reg["studies"]["p2y14r"]}
    if view == "before":
        allowed.add(reg["studies"]["ror1"])
    readers = {v["reader_origin"] for v in reg["views"].values()}
    valid_origins = readers | {main.origin}
    return scoped_reader_app(native,cfg,main,spec,allowed,valid_origins)


def scoped_reader_app(native,cfg,main,spec,allowed,valid_origins):
    host = urlsplit(cfg.origin).netloc
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    allowed_common = {"/api/v1/session", "/api/v1/health/local-review", "/api/v1/health/live",
                      "/api/v1/capabilities", "/api/v1/researches"}
    csp = ("default-src 'self'; script-src 'self' 'unsafe-inline' 'wasm-unsafe-eval'; "
           "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self'; "
           "font-src 'self' data:; worker-src 'self' blob:; object-src 'self'; frame-src 'self'; "
           "frame-ancestors 'self'; base-uri 'self'; form-action 'none'")
    def deny(code, status=403):
        return JSONResponse({"detail":code},status_code=status,headers={"Cache-Control":"no-store"})
    @app.api_route("/{path:path}", methods=["GET","HEAD","OPTIONS","POST","PUT","PATCH","DELETE","TRACE","CONNECT"])
    async def read(path:str, request:Request):
        if not request.client or not ip_address(request.client.host).is_loopback or request.headers.get("host","")!=host:
            return deny("REVIEWED_READER_LOOPBACK_ONLY")
        if request.method not in {"GET","HEAD"}:
            return deny("REVIEWED_READER_READ_ONLY",405)
        path="/"+path
        raw=request.scope.get("raw_path",b"")
        if b"%" in raw or "\\" in path or ".." in path.split("/") or path.startswith("//"):
            return deny("REVIEWED_READER_BAD_PATH",400)
        site=request.headers.get("sec-fetch-site","")
        source=request.headers.get("origin")
        ref=request.headers.get("referer")
        if ref:
            item=urlsplit(ref)
            if item.scheme+"://"+item.netloc not in valid_origins:
                return deny("REVIEWED_READER_UNRELATED_ORIGIN")
        if (source not in (None,*valid_origins) or site=="cross-site"
                or (site=="same-site" and request.headers.get("sec-fetch-mode")!="navigate")):
            return deny("REVIEWED_READER_UNRELATED_ORIGIN")
        if path.startswith("/api/"):
            is_scoped=path.startswith("/api/v1/researches/")
            if is_scoped:
                parts=path.split("/")
                if len(parts)<5 or parts[4] not in allowed or not (len(parts)==5 or parts[5]=="cpu"):
                    return deny("REVIEWED_READER_STUDY_NOT_AUTHORIZED",404)
                if len(parts)>6 and parts[6] not in {
                    "context","workspace","overview","binding-predictions","poses","analysis-jobs","selection","selections",
                    "molecules","target","screening","references","snapshots","runs","reports","artifacts","studies","capabilities"
                }:
                    return deny("REVIEWED_READER_SOURCE_NOT_ALLOWED",404)
            elif path not in allowed_common:
                return deny("REVIEWED_READER_SOURCE_NOT_ALLOWED",404)
            # Reconstruct solely the validated read request. Never relay a first-party cookie, authorization or CSRF.
            # Allowed cross-port navigations are now verified; the native FastAPI app still checks Host and loopback.
            transport=httpx.ASGITransport(app=native,client=("127.0.0.1",0))
            target=cfg.origin
        else:
            if path=="/binding-predictions":
                params=parse_qsl(request.url.query,keep_blank_values=True)
                if len(dict(params))!=len(params) or dict(params).get("study") not in allowed:
                    return deny("REVIEWED_READER_STUDY_NOT_AUTHORIZED",404)
            elif not path.startswith("/_next/static/") and path not in {"/favicon.ico","/icon.svg"}:
                return deny("REVIEWED_READER_SOURCE_NOT_ALLOWED",404)
            transport=None
            target=main.origin
        headers={k:request.headers[k] for k in ("accept","accept-language","range") if k in request.headers}
        # Next's own navigation uses RSC only for this allowlisted page.
        if transport is None and "rsc" in request.headers:
            headers["rsc"]=request.headers["rsc"]
        try:
            async with httpx.AsyncClient(trust_env=False,transport=transport,follow_redirects=False,timeout=20.0) as client:
                if transport is not None and path != "/api/v1/session":
                    initialized = await client.get(target + "/api/v1/session")
                    if initialized.status_code != 200:
                        return deny("REVIEWED_READER_SESSION_UNAVAILABLE", 503)
                r=await client.request(request.method,target+path,params=list(request.query_params.multi_items()),headers=headers)
        except httpx.HTTPError:
            return deny("REVIEWED_READER_UNAVAILABLE",503)
        if 300<=r.status_code<400 and r.status_code!=304:
            return deny("REVIEWED_READER_UNEXPECTED_REDIRECT",409)
        if path=="/api/v1/researches" and r.status_code==200:
            items=r.json()["items"]
            data=json.dumps({"items":[row for row in items if str(row.get("id",row.get("research_id"))) in allowed]},ensure_ascii=False).encode()
        else:
            data=r.content
        out={k:v for k,v in r.headers.items() if k in {
            "content-type","content-disposition","x-content-sha256","etag","accept-ranges","content-range"
        }}
        out.update({"Cache-Control":"no-store","Content-Security-Policy":csp,"Referrer-Policy":"same-origin",
                    "X-Content-Type-Options":"nosniff","X-ASSIGN-Dataset-Version":spec["dataset_version"]})
        return Response(data,status_code=r.status_code,headers=out)
    return app
