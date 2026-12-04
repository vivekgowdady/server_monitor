"""
InfraPulse — backend API (FastAPI).

Run locally:  python platform/run_dev.py   (or: uvicorn app.main:app --port 8100)
"""
import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.api import (
    agents, alerts, auth, automation, backups, checks, cloud, dbmon, dvr, home, incidents, insights, inventory, logs, signin, overview, profile, reports, review, routing, servers,
    settings, terminal, users,
)
from app.core.config import get_settings

_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Start the incident engine and the endpoint-check runner (one each per
    deployment, via advisory locks). PLATFORM_ENGINE=0 turns both off (tests,
    extra API-only workers); PLATFORM_CHECKS=0/1 overrides it for the checks."""
    engine_thread = None
    if os.getenv("PLATFORM_ENGINE", "1") == "1":
        from app.core.db import get_engine, session_factory
        from app.services.incident_engine import EngineThread
        engine_log = logging.getLogger("incident_engine")
        engine_log.setLevel(logging.INFO)
        if not engine_log.handlers:  # uvicorn doesn't configure app loggers
            h = logging.StreamHandler()
            h.setFormatter(logging.Formatter("%(levelname)s:     [engine] %(message)s"))
            engine_log.addHandler(h)
        engine_thread = EngineThread(get_engine(), session_factory)
        engine_thread.start()
    check_runner = cloud_runner = None
    if os.getenv("PLATFORM_CHECKS", os.getenv("PLATFORM_ENGINE", "1")) == "1":
        from app.core.db import get_engine, session_factory
        from app.services.checks import CheckRunner
        checks_log = logging.getLogger("checks")
        checks_log.setLevel(logging.INFO)
        if not checks_log.handlers:
            h = logging.StreamHandler()
            h.setFormatter(logging.Formatter("%(levelname)s:     [checks] %(message)s"))
            checks_log.addHandler(h)
        check_runner = CheckRunner(get_engine(), session_factory)
        check_runner.start()
        from app.services.cloud import CloudRunner
        cloud_log = logging.getLogger("cloud")
        cloud_log.setLevel(logging.INFO)
        if not cloud_log.handlers:
            h = logging.StreamHandler()
            h.setFormatter(logging.Formatter("%(levelname)s:     [cloud] %(message)s"))
            cloud_log.addHandler(h)
        cloud_runner = CloudRunner(get_engine(), session_factory)
        cloud_runner.start()
    yield
    if engine_thread:
        engine_thread.stop_event.set()
    if check_runner:
        check_runner.stop_event.set()
    if cloud_runner:
        cloud_runner.stop_event.set()


def create_app() -> FastAPI:
    get_settings().secret  # fail at startup, not on first login, if the secret is weak

    app = FastAPI(title="InfraPulse", version="0.1.0", lifespan=lifespan,
                  docs_url="/api/docs", redoc_url=None, openapi_url="/api/openapi.json")

    @app.middleware("http")
    async def csrf_guard(request: Request, call_next):
        # Session cookies are SameSite=Lax; additionally require a custom
        # header on every state-changing call. Browsers can't send it
        # cross-site without a CORS preflight, which this API never allows.
        # /api/agent/* is called by installers with a token, never a cookie;
        # /api/ping/<token> by backup jobs (the token is the credential).
        path = request.url.path
        if request.method not in _SAFE_METHODS and path.startswith("/api/") \
                and not path.startswith(("/api/agent/", "/api/ping/")) \
                and request.headers.get("x-requested-with") != "XMLHttpRequest":
            return JSONResponse({"detail": "Missing X-Requested-With header"}, status_code=403)
        return await call_next(request)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        resp = await call_next(request)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        resp.headers.setdefault("Cache-Control", "no-store")
        return resp

    @app.get("/api/health", tags=["meta"])
    def health():
        return {"status": "ok"}

    app.include_router(auth.router, prefix="/api")
    app.include_router(overview.router, prefix="/api")
    app.include_router(servers.router, prefix="/api")
    app.include_router(users.router, prefix="/api")
    app.include_router(settings.router, prefix="/api")
    app.include_router(dbmon.router, prefix="/api")
    app.include_router(dvr.router, prefix="/api")
    app.include_router(reports.router, prefix="/api")
    app.include_router(incidents.router, prefix="/api")
    app.include_router(alerts.router, prefix="/api")
    app.include_router(profile.router, prefix="/api")
    app.include_router(home.router, prefix="/api")
    app.include_router(agents.router, prefix="/api")
    app.include_router(checks.router, prefix="/api")
    app.include_router(logs.router, prefix="/api")
    app.include_router(routing.router, prefix="/api")
    app.include_router(terminal.router, prefix="/api")
    app.include_router(review.router, prefix="/api")
    app.include_router(cloud.router, prefix="/api")
    app.include_router(inventory.router, prefix="/api")
    app.include_router(backups.router, prefix="/api")
    app.include_router(insights.router, prefix="/api")
    app.include_router(automation.router, prefix="/api")
    app.include_router(signin.router, prefix="/api")
    return app


app = create_app()
