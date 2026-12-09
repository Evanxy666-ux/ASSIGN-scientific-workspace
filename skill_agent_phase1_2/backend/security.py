"""Loopback Host + same-origin browser boundary and per-session CSRF nonce."""
from ipaddress import ip_address
import secrets
import re
import time
from urllib.parse import urlparse
from fastapi import HTTPException
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

COOKIE = 'assign_local_session'


class Sessions:
    def __init__(self):
        self.entries = {}

    def issue(self):
        now = time.monotonic()
        self.entries = {key: value for key, value in self.entries.items() if value[1] > now}
        session, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        self.entries[session] = (csrf, now + 43200)
        return session, csrf

    def get(self, session):
        entry = self.entries.get(session or '')
        return entry[0] if entry and entry[1] > time.monotonic() else None


class LocalBoundary(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        if request.app.state.settings.instance_mode == 'local-review':
            try:
                peer = ip_address(request.client.host) if request.client else None
            except ValueError:
                peer = None
            if peer is None or not peer.is_loopback:
                return JSONResponse({'detail': 'LOOPBACK_CLIENT_REQUIRED'}, status_code=403)
        settings = request.app.state.settings
        web = urlparse(settings.origin)
        api = urlparse('http://' + settings.api_host)
        def aliases(port):
            return {f'{host}:{port}' if port else host for host in ('localhost', '127.0.0.1')}
        web_hosts = aliases(web.port) | {web.netloc.lower()}
        host = request.headers.get('host', '').lower()
        if host not in web_hosts | aliases(api.port):
            return JSONResponse({'detail': 'HOST_NOT_ALLOWED'}, status_code=403)
        origin = request.headers.get('origin')
        if origin and origin not in {web.scheme + '://' + name for name in web_hosts}:
            return JSONResponse({'detail': 'ORIGIN_NOT_ALLOWED'}, status_code=403)
        if request.headers.get('sec-fetch-site') in {'cross-site', 'same-site'}:
            return JSONResponse({'detail': 'CROSS_ORIGIN_REQUEST_DENIED'}, status_code=403)
        if request.method not in {"GET", "HEAD", "OPTIONS"} and request.url.path.startswith("/api/"):
            from .m22_release_controls import quiescent
            if quiescent():
                return JSONResponse({"detail": "RELEASE_QUIESCENT"}, status_code=503)
        public_health = request.method == 'GET' and request.url.path in {'/api/v1/health/live','/api/v1/health/local-review'}
        if request.url.path.startswith('/api/') and request.url.path != '/api/v1/session' and not public_health:
            csrf = request.app.state.sessions.get(request.cookies.get(COOKIE))
            if not csrf:
                return JSONResponse({'detail': 'LOCAL_SESSION_REQUIRED'}, status_code=401)
            if request.method not in {'GET', 'HEAD', 'OPTIONS'}:
                if not secrets.compare_digest(request.headers.get('x-csrf-token', ''), csrf):
                    return JSONResponse({'detail': 'CSRF_TOKEN_REQUIRED'}, status_code=403)
                if settings.instance_mode=='local-review':
                    unified = getattr(request.app.state, 'unified_assistant', False)
                    contact = getattr(request.app.state, 'contact_agent', False)
                    reviewed = getattr(request.app.state, 'reviewed_agent', False)
                    # Frozen standalone Agent editions expose only their own command set.
                    platform_writes = unified or not (reviewed or contact)
                    allowed = platform_writes and request.method == 'POST' and (
                        request.url.path in {'/api/v1/researches', '/api/v1/providers/deepseek/configure',
                                             '/api/v1/providers/deepseek/clear', '/api/v1/capabilities/refresh'} or re.fullmatch(
                            r'/api/v1/researches/[0-9a-f-]{36}/cpu/'
                            r'(?:binding-predictions/(?:uploads(?:/[0-9a-f-]{36}/(?:parts|cancel))?|imports/[0-9a-f-]{36}/(?:validate|commit)|analysis-jobs(?:/[0-9a-f-]{36}/(?:resume|cancel))?|packages|reviewed-source|alignments(?:/[0-9a-f-]{36}/figures)?|outputs(?:/[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}/render-recovery)?)|'
                            r'research-agent/runs(?:/[0-9a-f-]{36}/(?:step|pause|resume|revoke))?|'
                            r'sources|screenings|selection|demo|reports|edits|admet-results|admet-predictions|'
                            r'syncraft/generations(?:/[0-9a-f-]{36}/(?:resume-local|proposals/[0-9a-f-]{36}/(?:candidate|admet|reports)))?|'
                            r'evidence/discoveries(?:/[0-9a-f-]{36}/(?:cancel|updates|resume|recover-references))?|'
                            r'references/[A-Za-z0-9_.:-]{1,128}/roles|molecule-imports|'
                            r'molecules/[A-Za-z0-9_.:-]{1,160}/identity-recoveries|molecular-comparisons(?:/batches)?|'
                            r'public-structures(?:/[0-9a-f-]{36}/(?:imports|structural-reference)|/tasks/[0-9a-f-]{36}/(?:resume|cancel))?|'
                            r'poses/[0-9a-f-]{36}/analyses|contact-comparisons|context|literature/searches(?:/[0-9a-f-]{36}/cancel)?|poses/compare|contacts(?:/compare)?|fishing/handoffs(?:/[0-9a-f-]{36}/returns)?)',
                            request.url.path
                        )
                    )
                    if reviewed and (unified or not contact):
                        allowed = allowed or request.method == 'POST' and (
                            request.url.path in {'/api/v1/providers/deepseek/configure', '/api/v1/providers/deepseek/clear'}
                            or re.fullmatch(r'/api/v1/researches/[0-9a-f-]{36}/cpu/research-agent/reviewed/'
                                            r'runs(?:/[0-9a-f-]{36}/(?:pause|resume|revoke))?', request.url.path)
                        )
                    if contact:
                        allowed = allowed or request.method == 'POST' and (
                            request.url.path in {'/api/v1/providers/deepseek/configure','/api/v1/providers/deepseek/clear'}
                            or re.fullmatch(r'/api/v1/researches/[0-9a-f-]{36}/cpu/contact-agent/runs'
                                            r'(?:/[0-9a-f-]{36}/resume)?',request.url.path)
                        )
                    if getattr(request.app.state, 'project_agent', False) and request.method == 'POST':
                        # Only the study-scoped Agent command surface. The project router checks the grant and intent.
                        project_command = re.fullmatch(
                            r'/api/v1/researches/[0-9a-f-]{36}/cpu/project-agent/runs(?:/[0-9a-f-]{36}/resume)?',
                            request.url.path)
                        allowed = allowed or bool(project_command)
                    if getattr(request.app.state, 'unified_assistant', False) and request.method == 'POST':
                        allowed = allowed or re.fullmatch(
                            r'/api/v1/researches/[0-9a-f-]{36}/cpu/assistant/runs(?:/[0-9a-f-]{36}/cancel)?',
                            request.url.path)
                    if getattr(request.app.state, "m3_cloud", False):
                        path = request.url.path
                        if request.method == "POST":
                            allowed = allowed or bool(
                                re.fullmatch(r"/api/v1/m3/cloud-profiles(?:/[0-9a-f-]{36}/"
                                             r"(?:trust|reset-trust|probe|bootstrap|clear-credential))?", path)
                                or re.fullmatch(r"/api/v1/researches/[0-9a-f-]{36}/cpu/m3/"
                                                r"(?:plans(?:/[0-9a-f-]{36}/(?:approve|cancel))?|windows|msa)", path)
                            )
                        elif request.method == "DELETE":
                            allowed = allowed or bool(re.fullmatch(r"/api/v1/m3/cloud-profiles/[0-9a-f-]{36}", path))
                    if not allowed:
                        return JSONResponse({'detail':'LOCAL_CPU_REVIEW_ACTION_UNAVAILABLE'}, status_code=403)
                from . import m22_fresh_grant
                try:
                    m22_fresh_grant.http_write(request.url.path, request.method)
                except HTTPException as exc:
                    return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
                size = request.headers.get('content-length', '0')
                scientific_source=re.fullmatch(r'/api/v1/researches/[0-9a-f-]{36}/prospective-protocols/sources',request.url.path)
                size_limit=(8 if scientific_source else 4)*1024*1024
                if not size.isdigit() or int(size) > size_limit:
                    return JSONResponse({'detail': 'REQUEST_TOO_LARGE'}, status_code=413)
                # Enforce the actual length too (chunked clients cannot bypass this).
                if len(await request.body()) > size_limit:
                    return JSONResponse({'detail': 'REQUEST_TOO_LARGE'}, status_code=413)
        response = await call_next(request)
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Referrer-Policy'] = 'no-referrer'
        # Retain private-response protection and prohibit SSE compression/buffering.
        streaming = response.headers.get('content-type', '').startswith('text/event-stream')
        response.headers['Cache-Control'] = 'no-store, no-transform' if streaming else 'no-store'
        response.headers['Content-Security-Policy'] = "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        return response
