"""
InfraPulse — backend API (FastAPI).

Run locally:  python platform/run_dev.py   (or: uvicorn app.main:app --port 8100)
"""
import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from app.api import (
    agents, alerts, auth, automation, backups, checks, cloud, dbmon, dvr, home, incidents, insights, inventory, logs, signin, overview, profile, reports, review, routing, servers,
    assets, dbhealth, events, hooks, network_tools, oncall, push, report_schedules, slo, search, security_center, settings, terminal, tickets, traces, users, virtualization,
)
from app.core.config import get_settings

_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


class LocalClientAddress:
    """uvicorn sets the client address to None when every address in X-Forwarded-For is the trusted
    proxy's own, i.e. someone opened the app on this computer (http://127.0.0.1). Say so instead:
    sign-in, sessions and the audit log all need an address."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        client = scope.get("client")
        if client and client[0] is None:
            scope = {**scope, "client": ("127.0.0.1", client[1])}
        await self.app(scope, receive, send)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Start the incident engine and the endpoint-check runner (one each per
    deployment, via advisory locks). PLATFORM_ENGINE=0 turns both off (tests,
    extra API-only workers); PLATFORM_CHECKS=0/1 overrides it for the checks."""
    from app.core import self_trace
    if self_trace.enabled():  # PLATFORM_SELF_TRACE=1: InfraPulse's own requests on Traces
        from app.core.db import session_factory
        self_trace.start(session_factory)
    engine_thread = None
    win_agent = None
    if os.getenv("PLATFORM_ENGINE", "1") == "1":
        # InfraPulseAgent.exe for Settings → Agents: built here on Windows, else downloaded from the GitHub release.
        from app.services.windows_agent import WindowsAgentFetcher
        wa_log = logging.getLogger("windows_agent")
        wa_log.setLevel(logging.INFO)
        if not wa_log.handlers:
            h = logging.StreamHandler()
            h.setFormatter(logging.Formatter("%(levelname)s:     [windows-agent] %(message)s"))
            wa_log.addHandler(h)
        win_agent = WindowsAgentFetcher()
        win_agent.start()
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
    check_runner = cloud_runner = sec_runner = db_runner = report_runner = snmp_runner = monitor_runner = virt_runner = netflow_collector = trace_runner = None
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
        from app.services.secscan import SecurityRunner
        sec_log = logging.getLogger("secscan")
        sec_log.setLevel(logging.INFO)
        if not sec_log.handlers:
            h = logging.StreamHandler()
            h.setFormatter(logging.Formatter("%(levelname)s:     [secscan] %(message)s"))
            sec_log.addHandler(h)
        sec_runner = SecurityRunner(get_engine(), session_factory)
        sec_runner.start()
        from app.services.dbhealth import DbHealthRunner
        db_log = logging.getLogger("dbhealth")
        db_log.setLevel(logging.INFO)
        if not db_log.handlers:
            h = logging.StreamHandler()
            h.setFormatter(logging.Formatter("%(levelname)s:     [dbhealth] %(message)s"))
            db_log.addHandler(h)
        db_runner = DbHealthRunner(get_engine(), session_factory)
        db_runner.start()
        from app.services.scheduled_reports import ReportRunner
        rpt_log = logging.getLogger("reports")
        rpt_log.setLevel(logging.INFO)
        if not rpt_log.handlers:
            h = logging.StreamHandler()
            h.setFormatter(logging.Formatter("%(levelname)s:     [reports] %(message)s"))
            rpt_log.addHandler(h)
        report_runner = ReportRunner(get_engine(), session_factory)
        report_runner.start()
        from app.services.snmpmon import SnmpRunner
        snmp_log = logging.getLogger("snmp")
        snmp_log.setLevel(logging.INFO)
        if not snmp_log.handlers:
            h = logging.StreamHandler()
            h.setFormatter(logging.Formatter("%(levelname)s:     [snmp] %(message)s"))
            snmp_log.addHandler(h)
        snmp_runner = SnmpRunner(get_engine(), session_factory)
        snmp_runner.start()
        # NetFlow v5/v9 listener (UDP, off unless PLATFORM_NETFLOW=1).
        from app.services import netflow
        if netflow.enabled():
            netflow_collector = netflow.NetflowCollector(session_factory)
            netflow_collector.start()
        from app.services.virtualization import VirtRunner
        virt_log = logging.getLogger("virtualization")
        virt_log.setLevel(logging.INFO)
        if not virt_log.handlers:
            h = logging.StreamHandler()
            h.setFormatter(logging.Formatter("%(levelname)s:     [virt] %(message)s"))
            virt_log.addHandler(h)
        virt_runner = VirtRunner(get_engine(), session_factory)
        virt_runner.start()
        from app.services.traces import TraceRunner
        trace_runner = TraceRunner(get_engine(), session_factory)   # purges old spans
        trace_runner.start()
        # Server status, DVR pings, DB Monitor, retention: idle until an admin
        # moves them here from the legacy checker (Alerts → Delivery).
        from app.services.monitor import MonitorRunner
        mon_log = logging.getLogger("monitor")
        mon_log.setLevel(logging.INFO)
        if not mon_log.handlers:
            h = logging.StreamHandler()
            h.setFormatter(logging.Formatter("%(levelname)s:     [monitor] %(message)s"))
            mon_log.addHandler(h)
        monitor_runner = MonitorRunner(get_engine(), session_factory)
        monitor_runner.start()
    yield
    if win_agent:
        win_agent.stop_event.set()
    if engine_thread:
        engine_thread.stop_event.set()
    if check_runner:
        check_runner.stop_event.set()
    if cloud_runner:
        cloud_runner.stop_event.set()
    if sec_runner:
        sec_runner.stop_event.set()
    if db_runner:
        db_runner.stop_event.set()
    if report_runner:
        report_runner.stop_event.set()
    if snmp_runner:
        snmp_runner.stop_event.set()
    if monitor_runner:
        monitor_runner.stop_event.set()
    if virt_runner:
        virt_runner.stop_event.set()
    if netflow_collector:
        netflow_collector.stop()
    if trace_runner:
        trace_runner.stop_event.set()
    self_trace.stop()


def create_app() -> FastAPI:
    get_settings().secret  # fail at startup, not on first login, if the secret is weak

    app = FastAPI(title="InfraPulse", version="0.1.1", lifespan=lifespan,
                  docs_url="/api/docs", redoc_url=None, openapi_url="/api/openapi.json")

    @app.middleware("http")
    async def csrf_guard(request: Request, call_next):
        # Session cookies are SameSite=Lax; additionally require a custom
        # header on every state-changing call. Browsers can't send it
        # cross-site without a CORS preflight, which this API never allows.
        # /api/agent/* is called by installers with a token, never a cookie;
        # /api/ping/<token> by backup jobs (the token is the credential);
        # /api/hooks/* by Twilio etc. (each request is signature-checked);
        # /api/otlp/* by OpenTelemetry exporters (ingest token in a header).
        path = request.url.path
        if request.method not in _SAFE_METHODS and path.startswith("/api/") \
                and not path.startswith(("/api/agent/", "/api/ping/", "/api/hooks/", "/api/otlp/")) \
                and request.headers.get("x-requested-with") != "XMLHttpRequest":
            return JSONResponse({"detail": "Missing X-Requested-With header"}, status_code=403)
        return await call_next(request)

    @app.middleware("http")
    async def audit_trail(request: Request, call_next):
        # Catch-all: every state-changing call by a signed-in user lands in the
        # audit trail (method, path, status). Endpoints that record a richer
        # event themselves (sign-in, user changes, policies…) mark the request
        # as audited, so it isn't recorded twice. Bodies are never stored.
        resp = await call_next(request)
        if request.method not in _SAFE_METHODS and request.url.path.startswith("/api/")                 and not getattr(request.state, "audited", False) and getattr(request.state, "audit_bind", None) is not None:
            from sqlalchemy.orm import Session
            from app.services import audit
            actor_id, actor = getattr(request.state, "actor", (None, ""))
            code = resp.status_code
            result = "ok" if code < 400 else "denied" if code in (401, 403) else "failed"

            def write():
                with Session(bind=request.state.audit_bind) as db:
                    audit.record(db, f"api.{request.method.lower()}", actor_id=actor_id,
                                 actor=actor, ip=request.client.host if request.client else "",
                                 target=request.url.path, result=result, detail={"status": code})
            await run_in_threadpool(write)
        return resp

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        resp = await call_next(request)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        resp.headers.setdefault("Cache-Control", "no-store")
        return resp

    app.add_middleware(LocalClientAddress)      # after the ones above, so it runs before them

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
    app.include_router(tickets.router, prefix="/api")
    app.include_router(tickets.public_router, prefix="/api")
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
    app.include_router(security_center.router, prefix="/api")
    app.include_router(oncall.router, prefix="/api")
    app.include_router(report_schedules.router, prefix="/api")
    app.include_router(network_tools.router, prefix="/api")
    app.include_router(search.router, prefix="/api")
    app.include_router(dbhealth.router, prefix="/api")
    app.include_router(events.router, prefix="/api")
    app.include_router(push.router, prefix="/api")
    app.include_router(hooks.router, prefix="/api")
    app.include_router(slo.router, prefix="/api")
    app.include_router(assets.router, prefix="/api")
    app.include_router(virtualization.router, prefix="/api")
    app.include_router(traces.router, prefix="/api")
    from app.core import self_trace
    if self_trace.enabled():  # added last, so it wraps everything and times the whole request
        self_trace.install(app)
    return app


app = create_app()
