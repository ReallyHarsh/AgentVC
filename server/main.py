"""FastAPI application: REST API, SSE stream, webhook receiver and dashboard."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from server.analysis.worker import AnalysisRunner, AnalysisWorker
from server.api import admin, agents, claims, context, contracts, dashboard, events, inbox, ledger, verify, webhooks
from server.services.context_store import ContextStore
from server.config import Settings
from server.gitmirror import MIN_MERGE_TREE_VERSION, GitMirror, git_version
from server.resources import resource_dir
from server.services.common import ServiceContext, ServiceError
from server.storage.sqlite_repo import SqliteStorage

log = logging.getLogger("avcs")


def create_app(settings: Settings | None = None, ctx: ServiceContext | None = None,
               inline_analysis: bool = False) -> FastAPI:
    """Build the app. Tests pass `ctx` (fake clock) and `inline_analysis` (no thread)."""
    settings = settings or (ctx.settings if ctx else Settings.from_env())
    logging.basicConfig(level=settings.log_level,
                        format="ts=%(asctime)s level=%(levelname)s logger=%(name)s msg=%(message)s")
    if ctx is None:
        storage = SqliteStorage(settings.db_path)
        ctx = ServiceContext(storage=storage, settings=settings)
    ctx.storage.migrate()
    mirror = GitMirror(settings.mirror_dir, fetch_interval=10.0)

    worker: AnalysisWorker | None = None
    if inline_analysis or not settings.start_worker:
        ctx.analysis = AnalysisRunner(ctx, mirror, raise_errors=inline_analysis)
    else:
        worker = AnalysisWorker(ctx, mirror)
        ctx.analysis = worker

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        try:
            version = git_version()
            if version < MIN_MERGE_TREE_VERSION:
                log.warning("git %s is older than %s: forecasts will be 'unknown'", version,
                            MIN_MERGE_TREE_VERSION)
        except Exception:
            log.warning("git is not available: forecasts, blast radius and honesty are disabled")
        if worker:
            worker.start()
        yield
        if worker:
            worker.stop()

    app = FastAPI(
        title="AgentVCS",
        version="0.1.0",
        description="Air-traffic control for AI coding agents. Every endpoint except /healthz and "
                    "/webhooks/github requires `Authorization: Bearer <token>`. Agent-scoped endpoints "
                    "also need the `X-AVCS-Agent` header returned by `POST /agents/session`.",
        lifespan=lifespan,
    )
    app.state.ctx = ctx
    app.state.mirror = mirror
    app.state.context_store = ContextStore(settings.redis_url)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        return response

    @app.exception_handler(ServiceError)
    async def service_error(_: Request, exc: ServiceError):
        return JSONResponse({"detail": exc.message, **exc.details}, status_code=exc.status_code)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_: Request, exc: RequestValidationError):
        errors = [{"loc": e.get("loc"), "msg": e.get("msg")} for e in exc.errors()]
        return JSONResponse({"detail": "invalid request", "errors": errors}, status_code=422)

    @app.get("/healthz", tags=["ops"])
    @app.get("/health", tags=["ops"])
    def healthz():
        return {"ok": True, "time": ctx.now()}

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon():
        from fastapi import Response
        return Response(status_code=204)

    for module in (agents, claims, ledger, contracts, inbox, events, verify, webhooks, admin, dashboard, context):
        app.include_router(module.router)
    app.mount("/static", StaticFiles(directory=str(resource_dir("web") / "static")), name="static")
    return app


def run() -> None:
    """Console entry point `avcs-server`: serve with uvicorn using AVCS_HOST/AVCS_PORT."""
    import os

    import uvicorn

    uvicorn.run(
        create_app(),
        host=os.environ.get("AVCS_HOST", "127.0.0.1"),
        port=int(os.environ.get("AVCS_PORT", "8000")),
        proxy_headers=True,
        forwarded_allow_ips=os.getenv("AVCS_FORWARDED_ALLOW_IPS", "*"),
    )


def __getattr__(name: str):
    # `uvicorn server.main:app` builds the app lazily so importing this module has no side effects.
    if name == "app":
        global app
        app = create_app()
        return app
    raise AttributeError(name)
