"""Loopback-only CPU application. No optional execution backend is imported here."""
import asyncio
from contextlib import asynccontextmanager, suppress
import hashlib
import os
from pathlib import Path
import re
import subprocess
from uuid import UUID

import psycopg
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler

from . import m22_release_controls, research_management
from .config import Settings
from .db import Database, DatabaseBusy, json_value, serializable
from .models import ResearchCreate
from .security import COOKIE, LocalBoundary, Sessions


class BodyLimit:
    """Bound incoming writes even when Content-Length is absent or inaccurate."""

    def __init__(self, app, limit=4 * 1024 * 1024):
        self.app = app
        self.limit = limit

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] in {"GET", "HEAD", "OPTIONS"}:
            return await self.app(scope, receive, send)
        headers = dict(scope["headers"])
        declared = headers.get(b"content-length", b"0")
        reject = JSONResponse({"detail": "REQUEST_TOO_LARGE"}, status_code=413)
        if not declared.isdigit() or len(declared) > 16 or int(declared) > self.limit:
            return await reject(scope, receive, send)
        body = bytearray()
        while True:
            msg = await receive()
            if msg["type"] == "http.disconnect":
                return
            part = msg.get("body", b"")
            if len(body) + len(part) > self.limit:
                return await reject(scope, receive, send)
            body.extend(part)
            if not msg.get("more_body"):
                break
        replay = {"type": "http.request", "body": bytes(body), "more_body": False}
        del body

        async def bounded_receive():
            nonlocal replay
            if replay is not None:
                msg, replay = replay, None
                return msg
            return await receive()
        await self.app(scope, bounded_receive, send)


def chemistry_status():
    executable = os.environ.get("ASSIGN_RDKIT_PYTHON")
    base = {"id": "rdkit", "verified": False, "version": None}
    if not executable or not Path(executable).is_absolute() or not Path(executable).is_file():
        return dict(base, status="MISSING_DEPENDENCY", reason="LOCAL_RDKIT_ENVIRONMENT_REQUIRED")
    try:
        check = subprocess.run([executable, "-I", "-B", "-c",
            "from rdkit import Chem, rdBase; print(rdBase.rdkitVersion)"],
            capture_output=True, text=True, timeout=20, check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return dict(base, status="FAILED", reason="RDKIT_IMPORT_FAILED")
    version = check.stdout.strip()
    matches = version in {"2026.3.4", "2026.03.4"}
    return {**base, "version": version, "status": "AVAILABLE" if matches else "BLOCKED",
            "reason": None if matches else "RDKIT_ENVIRONMENT_VERSION_DRIFT"}


def create_app(settings=None):
    settings = settings or Settings.environment()
    if settings.instance_mode != "local-review":
        raise ValueError("CPU_LOCAL_REVIEW_MODE_REQUIRED")
    db = Database(settings)
    @asynccontextmanager
    async def lifespan(application):
        from . import m22_fresh_grant
        if application.state.unified_assistant:
            from .extension_migrations import verify_or_apply
            with db.transaction() as conn:
                verify_or_apply(conn, verify_only=True)
                if application.state.m3_cloud:
                    from .extension_migrations import verify_or_apply_m3
                    verify_or_apply_m3(conn, verify_only=True)
            await asyncio.to_thread(assistant_runner.recover_interrupted)
            await asyncio.to_thread(cpu_syncraft_generation.reconcile_orphaned_dispatches, db)
        if application.state.unified_assistant or not application.state.reviewed_agent:
            await asyncio.to_thread(m22_fresh_grant.activate, db)
        async def expire_keys():
            while True:
                await asyncio.sleep(30)
                vault.cleanup()
        async def recover_discoveries():
            # DB startup may lag the local web/API launcher.
            for delay in (0, 2, 8):
                await asyncio.sleep(delay)
                try:
                    await asyncio.to_thread(cpu_discoveries.resume,db)
                    return
                except (psycopg.OperationalError, DatabaseBusy):
                    continue
            import logging
            logging.getLogger(__name__).warning("Discovery recovery waiting for local database")
        timer = asyncio.create_task(expire_keys())
        cloud_schedule = asyncio.create_task(cloud_worker.run()) if cloud_worker else None
        recovery = (asyncio.create_task(recover_discoveries())
                    if (application.state.unified_assistant or not application.state.reviewed_agent) and m22_release_controls.may_resume_discovery() else None)
        try:
            yield
        finally:
            if recovery:
                recovery.cancel()
                with suppress(asyncio.CancelledError):
                    await recovery
            if cloud_schedule:
                cloud_schedule.cancel()
                with suppress(asyncio.CancelledError):
                    await cloud_schedule
            timer.cancel()
            with suppress(asyncio.CancelledError):
                await timer
            if reviewed_runner is not None:
                await asyncio.to_thread(reviewed_runner.shutdown)
            if progress_runner is not None:
                await asyncio.to_thread(progress_runner.shutdown)
            if contact_runner is not None:
                await asyncio.to_thread(contact_runner.shutdown)
            if assistant_runner is not None:
                await asyncio.to_thread(assistant_runner.shutdown)
            vault.shutdown()

    app = FastAPI(lifespan=lifespan, title="ASSIGN CPU Scientific Workspace", docs_url=None, redoc_url=None,
                  openapi_url=None)
    app.state.settings = settings
    app.state.sessions = Sessions()
    from . import case_library, cpu_byok, cpu_syncraft_generation
    app.state.unified_assistant = os.environ.get("ASSIGN_AGENT_AUTH_MODE") == "local-byok"
    secrets_root = os.environ.get("ASSIGN_SECRETS_ROOT") if app.state.unified_assistant else None
    storage = cpu_byok.DPAPIVault(secrets_root) if secrets_root else None
    vault = cpu_byok.SessionVault(app.state.sessions, persistent=storage)
    reviewed_runner = None
    progress_runner = None
    contact_runner = None
    assistant_runner = None
    app.state.contact_agent = not app.state.unified_assistant and os.environ.get("ASSIGN_M23B_ENABLED") == "1"
    app.state.project_agent = app.state.contact_agent and os.environ.get("ASSIGN_M23_PROJECT_ENABLED") == "1"
    app.state.reviewed_agent = app.state.contact_agent or (not app.state.unified_assistant and os.environ.get("ASSIGN_M23_REVIEWED_ENABLED") == "1")
    if app.state.contact_agent:
        from .m23b_agent_routes import router as contact_router
        from .m23b_agent import Runner as ContactRunner
        contact_runner = ContactRunner(settings,vault)
        app.include_router(contact_router(settings,contact_runner))
        if app.state.project_agent:
            from .m23_project_routes import router as project_router
            from .m23_project_agent import Runner as ProjectRunner
            progress_runner = ProjectRunner(settings,vault)
            app.include_router(project_router(settings,progress_runner))
    if not app.state.unified_assistant and os.environ.get("ASSIGN_M23_REVIEWED_ENABLED") == "1":
        from .m23_reviewed_routes import router as reviewed_router
        from .m23_reviewed_runtime import Runner
        reviewed_runner = Runner(db, vault)
        app.state.reviewed_runner = reviewed_runner
        app.include_router(reviewed_router(db, reviewed_runner))
    if app.state.unified_assistant:
        from . import unified_assistant
        assistant_runner = unified_assistant.Runner(db, vault)
        app.include_router(unified_assistant.router(db, assistant_runner))
    elif not app.state.reviewed_agent:
        from .m23_research_agent import router as research_agent_router
        app.include_router(research_agent_router(db, vault))
    app.include_router(case_library.router())
    app.include_router(cpu_byok.router(vault, db))
    app.include_router(cpu_syncraft_generation.router(db, vault))
    app.state.m3_cloud = app.state.unified_assistant and os.environ.get("ASSIGN_ENABLE_M3_CLOUD") == "1"
    cloud_worker = None
    if app.state.m3_cloud:
        from . import m3_cloud_jobs, m3_cloud_profiles
        app.include_router(m3_cloud_profiles.router(db))
        app.include_router(m3_cloud_jobs.router(db))
        cloud_worker = m3_cloud_jobs.CloudWorker(db)
    app.add_middleware(LocalBoundary)
    app.add_middleware(BodyLimit)

    from .cpu_guidance import lookup as guidance, router as guidance_router
    app.include_router(guidance_router())

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        if "/api/v1/m3/" in request.url.path or "/cpu/m3/" in request.url.path:
            return JSONResponse({"detail": "M3_INPUT_INVALID"}, status_code=422)
        if "/cpu/assistant/" in request.url.path:
            return JSONResponse({"detail": "ASSISTANT_INVALID_INPUT"}, status_code=422)
        if (request.url.path.startswith("/api/v1/providers/deepseek/") or
                "/cpu/syncraft/generations" in request.url.path):
            return JSONResponse({"detail":"BYOK_INVALID_INPUT"}, status_code=422)
        if "/cpu/binding-predictions/" in request.url.path:
            return JSONResponse({"detail":[{"type":item["type"],"loc":item["loc"]} for item in exc.errors()]}, status_code=422)
        return await request_validation_exception_handler(request, exc)

    @app.exception_handler(HTTPException)
    async def qualified_error(request, exc):
        body = {"detail":exc.detail}
        if isinstance(exc.detail,str):
            body["guidance"] = {lang:guidance(exc.detail,lang) for lang in ("zh","en")}
        return JSONResponse(body,status_code=exc.status_code,headers=exc.headers)

    @app.exception_handler(DatabaseBusy)
    @app.exception_handler(psycopg.OperationalError)
    def database_unavailable(request, exc):
        return JSONResponse({"detail": "LOCAL_DATABASE_UNAVAILABLE"}, status_code=503)

    async def mutate(request, operation, *, replay=None):
        key = request.headers.get("idempotency-key", "")
        if not re.fullmatch(r"[A-Za-z0-9_-]{8,120}", key):
            raise HTTPException(422, "IDEMPOTENCY_KEY_REQUIRED")
        body_hash = hashlib.sha256(await request.body()).hexdigest()
        from .m22_fresh_grant import idempotency_endpoint
        endpoint = idempotency_endpoint(request.method, request.url.path)

        def transaction():
            with db.transaction() as conn:
                conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (endpoint + ":" + key,))
                research_id = request.path_params.get("rid")
                if research_id:
                    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("m1-study:" + str(research_id),))
                old = conn.execute("SELECT body_sha256,response FROM idempotency_keys WHERE endpoint=%s AND key=%s",
                                   (endpoint, key)).fetchone()
                if old:
                    if old["body_sha256"] != body_hash:
                        raise HTTPException(409, "IDEMPOTENCY_BODY_CONFLICT")
                    if replay is not None:
                        return serializable(replay(conn, old["response"]))
                    return old["response"]
                result = serializable(operation(conn))
                conn.execute("INSERT INTO idempotency_keys(endpoint,key,body_sha256,response,status_code) VALUES(%s,%s,%s,%s,200)",
                             (endpoint, key, body_hash, json_value(result)))
                return result
        try:
            return await asyncio.to_thread(transaction)
        except HTTPException as failure:
            rid = request.path_params.get("rid")
            detail = failure.detail
            if rid and failure.status_code in {409,422} and isinstance(detail,str) and re.fullmatch(r"[A-Z][A-Z_0-9]{2,90}",detail):
                def log_failure():
                    from .cpu_research import ticket
                    with db.transaction() as conn:
                        if conn.execute("SELECT 1 FROM researches WHERE id=%s",(rid,)).fetchone():
                            fingerprint = hashlib.sha256((endpoint+":"+body_hash+":"+detail).encode()).hexdigest()
                            ticket(conn,rid,"CPU_FAILURE",fingerprint,{"operation":endpoint.rsplit("/",1)[-1],
                                   "request_sha256":body_hash,"reason":detail,"status":"FAILED"})
                await asyncio.to_thread(log_failure)
            raise

    @app.get("/api/v1/session")
    def session(request: Request):
        sid = request.cookies.get(COOKIE)
        csrf = app.state.sessions.get(sid)
        if not csrf:
            sid, csrf = app.state.sessions.issue()
        response = JSONResponse({"csrf_token": csrf, "csrf": csrf})
        response.set_cookie(COOKIE, sid, httponly=True, samesite="strict", path="/", max_age=43200)
        return response

    @app.get("/api/v1/health/live")
    def live():
        return {"status": "OK", "mode": "local-review"}

    @app.get("/api/v1/health/local-review")
    def ready():
        with db.transaction() as conn:
            version = conn.execute("SELECT version_num FROM alembic_version").fetchone()
        if not version or version["version_num"] != "0034_research_management":
            raise HTTPException(503, "SCHEMA_MIGRATION_REQUIRED")
        return {"status": "READY", "revision": version["version_num"], "mode": "local-review"}

    @app.get("/api/v1/capabilities")
    def capabilities(request: Request):
        chemistry=chemistry_status()
        items = [chemistry, {**chemistry, "id":"syncraft","reason":"LOCAL_DETERMINISTIC_RULES" if chemistry["status"]=="AVAILABLE" else chemistry["reason"]}]
        plip_configured = bool(os.getenv("ASSIGN_PLIP_PYTHON") or (os.getenv("ASSIGN_PLIP_WSL_DISTRO") and os.getenv("ASSIGN_PLIP_WSL_PYTHON")))
        if plip_configured:
            try:
                from ..scientific.m1_plip import _arguments
                args = _arguments(Path(__file__).resolve().parent)
                probe = args[:-2] + ["-c", "import rdkit,gemmi,openbabel; from importlib.metadata import version;print(version('plip'))"]
                rc = subprocess.run(probe,timeout=12,capture_output=True,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
                plip_state = "AVAILABLE" if not rc.returncode else "MISSING_DEPENDENCY"
                plip_version = rc.stdout.decode().strip() if not rc.returncode else None
            except (OSError, ValueError, subprocess.SubprocessError):
                plip_state, plip_version = "FAILED", None
        else:
            plip_state, plip_version = "NOT_CONFIGURED", None
        items.append({"id":"plip","status":plip_state,"version":plip_version,"verified":False,"reason":"LOCAL_TOOL_PROBE"})
        items.append({"id":"admet_read","status":"AVAILABLE","version":"1","verified":False,"reason":"SAVED_MODEL_RESULTS"})
        from ..scientific.m1_admet import invoke
        try:
            info=invoke()
            items.append({"id":"admet","status":"AVAILABLE","version":info["version"],"verified":False,"reason":"LOCAL_TOOL_PROBE"})
        except ValueError as failure:
            state="NOT_CONFIGURED" if str(failure)=="ADMET_RUNTIME_NOT_CONFIGURED" else "FAILED"
            items.append({"id":"admet","status":state,"version":None,"verified":False,"reason":str(failure)})
        items.append({**chemistry, "id": "target_fishing_local", "reason": "LOCAL_FILE_HANDOFF" if chemistry["status"] == "AVAILABLE" else chemistry["reason"]})
        configured = vault.status(request.cookies.get(COOKIE))["configured"]
        items.append({"id":"ai", "status":"AVAILABLE" if configured else "NOT_CONFIGURED", "version":None,
                      "reason":"BYOK_SESSION_CONFIGURED" if configured else "BYOK_KEY_REQUIRED", "verified":False})
        items.append({"id":"external_data", "status":"AVAILABLE", "verified":False,
                      "version":"1", "reason":"PUBLIC_ACCESSION_QUERY_OR_SAVED_EVIDENCE"})
        for name in ("remote_gpu", "local_gpu"):
            items.append({"id": name, "status": "NOT_IMPLEMENTED" if name in {"local_gpu","syncraft"} else "NOT_CONFIGURED",
                          "version": None, "reason": "NOT_ENABLED_IN_CPU_PROFILE", "verified": False})
        if progress_runner is not None:
            items.append({"id":"m23_project","status":"AVAILABLE","version":"1","verified":False,"reason":"ON_DEMAND_PROJECT_REVIEW"})
        if app.state.contact_agent:
            items.append({"id":"m23b_contact","status":"AVAILABLE","verified":False,"version":"1","reason":"STUDY_SCOPED_CONTACT_AGENT"})
        if app.state.unified_assistant:
            items.append({"id":"unified_assistant","status":"AVAILABLE","version":"local-byok","verified":True,
                          "reason":"STUDY_SCOPED_ASSISTANT"})
        return {"mode": "local-review", "items": items}

    @app.get("/api/v1/researches/{rid}/cpu/activity")
    def activity(rid: UUID, view: str = "history"):
        from .discovery_activity import discovery_jobs
        if view not in {"history", "tasks"}:
            raise HTTPException(422, "ACTIVITY_VIEW_INVALID")
        with db.transaction() as conn:
            research_management.lookup(conn, rid)
            items = conn.execute("""
                SELECT * FROM (
                    SELECT id::text, kind, created_at, metadata->>'job_id' AS job_id,
                        CASE WHEN kind='CPU_FAILURE' THEN 'FAILED' WHEN kind='CPU_DISCOVERY_STAGE' THEN metadata->>'status' ELSE 'RECORDED' END AS status,
                        coalesce(metadata->>'reason',metadata->>'stage',kind) AS label,
                        coalesce(metadata->>'provenance',
                            CASE WHEN kind='CPU_DEMO' THEN 'SIMULATED' ELSE 'LOCAL_RECORD' END) AS source_type
                    FROM input_batches WHERE research_id=%s AND kind=ANY(%s)
                    UNION ALL
                    SELECT 'handoff-event-'||e.id, e.kind, e.created_at, NULL::text AS job_id,
                        CASE WHEN e.state='WAITING_EXTERNAL_DRUGCLIP_RESULT' THEN 'WAITING_EXTERNAL'
                             WHEN e.state='HOLD' THEN 'FAILED' ELSE 'RECEIVED' END,
                        e.state, 'LOCAL_HANDOFF_RECORD'
                    FROM external_handoff_events e JOIN external_handoffs h ON h.id=e.handoff_id
                    WHERE h.research_id=%s AND h.manifest->>'contract'=%s
                ) AS activity ORDER BY created_at DESC, id DESC LIMIT 200
            """, (rid, ["CPU_SOURCE", "CPU_SCREEN", "CPU_SELECTION", "CPU_DEMO", "CPU_EDIT",
                        "CPU_CONTACTS", "CPU_CONTACT_COMPARE", "CPU_ADMET_RESULT", "CPU_REPORT", "CPU_FAILURE", "CPU_REFERENCE_EVIDENCE", "CPU_DISCOVERY_JOB", "CPU_DISCOVERY_STAGE", "CPU_DISCOVERY_EVIDENCE", "CPU_DISCOVERY_REPORT"], rid, cpu_fishing.CONTRACT)
            ).fetchall()
            jobs = {row["id"]:row for row in discovery_jobs(conn, rid)}
        visible = []
        for row in items:
            if row["kind"] == "CPU_DISCOVERY_JOB":
                continue
            if row["kind"] in {"CPU_DISCOVERY_STAGE","CPU_DISCOVERY_EVIDENCE"}:
                if view == "tasks":
                    continue
                parent = jobs.get(row["job_id"])
                if row["kind"] == "CPU_DISCOVERY_STAGE":
                    row = {**row,"status":"STAGE_RECORDED","event_status":row["status"],
                           "job_status":parent["status"] if parent else "LEASE_EXPIRED_NEEDS_REVIEW"}
            visible.append(row)
        visible.extend(jobs.values())
        visible.sort(key=lambda row: (row["created_at"],row["id"]), reverse=True)
        return {"research_id": rid, "mode": "LOCAL_CPU", "items": visible[:200]}

    @app.get("/api/v1/researches")
    def studies():
        with db.transaction() as conn:
            return {"items": research_management.cpu_study_list(conn)}

    @app.get("/api/v1/researches/{research_id}")
    def research(research_id: UUID):
        with db.transaction() as conn:
            return research_management.lookup(conn, research_id)

    @app.post("/api/v1/researches")
    async def new_research(body: ResearchCreate, request: Request):
        def create_scoped(conn):
            result = research_management.create(conn, body)
            if result.get("action") == "CREATED":
                from ..scientific.contracts import digest
                from . import m22_validation
                m22_validation.reserve(conn, result["id"], "create_study", str(result["id"]), {"study": 1})
                cpu_research.ticket(conn, result["id"], "CPU_STUDY_PURPOSE", digest("purpose-v1"),
                                    {"purpose": body.study_purpose, "source": "RESEARCH_CREATION"})
            return result
        return await mutate(request, create_scoped)

    from . import cpu_research, cpu_reports, cpu_admet, cpu_contacts, cpu_fishing
    app.include_router(cpu_fishing.router(db,mutate))
    from . import cpu_context, cpu_references, cpu_pose_evidence
    app.include_router(cpu_context.router(db, mutate))
    app.include_router(cpu_references.router(db, mutate))
    from . import cpu_discoveries, cpu_discovery_reports, cpu_public_structures, cpu_molecule_library
    app.include_router(cpu_discoveries.router(db,mutate))
    app.include_router(cpu_molecule_library.router(db,mutate))
    app.include_router(cpu_public_structures.router(db,mutate))
    app.include_router(cpu_discovery_reports.router(db))
    from . import cpu_contact_analyses, m2_intake, m2_analysis_jobs
    from . import m22_native_preflight
    app.include_router(m22_native_preflight.router(db))
    app.include_router(m2_analysis_jobs.router(db, mutate))
    from . import m2_packages, m2_alignment, m2_outputs
    app.include_router(m2_outputs.router(db, mutate))
    app.include_router(m2_alignment.router(db, mutate))
    app.include_router(m2_packages.router(db, mutate))
    app.include_router(m2_intake.router(db, mutate))
    app.include_router(cpu_contact_analyses.router(db, mutate))
    app.include_router(cpu_pose_evidence.router(db, mutate))
    app.include_router(cpu_research.router(db,mutate))
    app.include_router(cpu_reports.router(db,mutate))
    app.include_router(cpu_contacts.router(db,mutate))
    app.include_router(cpu_admet.router(db,mutate))
    return app
