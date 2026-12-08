"""
InfraPulse traces itself: every /api request and the database queries it runs
show up on Applications → Traces as the service "infrapulse".

Off unless PLATFORM_SELF_TRACE=1. Settings (environment):
    PLATFORM_SELF_TRACE=1             turn it on
    PLATFORM_SELF_TRACE_SAMPLE=0.2    keep this share of requests (default 1 = all)
    PLATFORM_SELF_TRACE_SERVICE=...   service name shown on the page (default "infrapulse")

No OpenTelemetry packages, Collector or ingest token are needed: spans are
built here in the same shape the OTLP ingest stores, and written straight into
trace_spans by a background thread every few seconds. Only requests are
traced: background runners and their queries are not. Query text is kept
with its placeholders, never the values. Ingest calls (/api/otlp/*), the live
event stream and health checks are skipped. If the buffer fills (the database
is slow or down) new spans are dropped rather than slowing requests.
"""
import logging
import os
import random
import re
import threading
import time
from collections import deque
from contextvars import ContextVar
from datetime import datetime, timezone

from sqlalchemy import event
from sqlalchemy.engine import Engine
from starlette.routing import Match

log = logging.getLogger("self_trace")

SKIP_PREFIXES = ("/api/otlp/", "/api/events", "/api/health")
MAX_DB_SPANS = 200            # per request; the rest are only counted
MAX_STATEMENT = 300
BUFFER_ROWS = 20000
FLUSH_SECS = 5.0
FLUSH_BATCH = 2000

_current: ContextVar["_Request | None"] = ContextVar("infrapulse_self_trace", default=None)
_buffer: deque = deque(maxlen=BUFFER_ROWS)
_listeners_on = False
_flusher: "_Flusher | None" = None
_SQL_VERB = re.compile(r"^\s*(\w+)")
_SQL_TABLE = re.compile(r"\b(?:FROM|INTO|UPDATE|JOIN)\s+([\w.\"]+)", re.IGNORECASE)


def enabled() -> bool:
    return os.getenv("PLATFORM_SELF_TRACE", "0") == "1"


def _sample_rate() -> float:
    try:
        return min(1.0, max(0.0, float(os.getenv("PLATFORM_SELF_TRACE_SAMPLE", "1"))))
    except ValueError:
        return 1.0


def _service() -> str:
    return (os.getenv("PLATFORM_SELF_TRACE_SERVICE") or "infrapulse").strip()[:120] or "infrapulse"


def _hex(nbytes: int) -> str:
    return os.urandom(nbytes).hex()


def _utc(epoch: float) -> datetime:
    return datetime.fromtimestamp(epoch, timezone.utc)


class _Request:
    """One traced request: the server span plus the query spans under it."""
    __slots__ = ("trace_id", "span_id", "start", "t0", "children", "dropped", "lock")

    def __init__(self):
        self.trace_id, self.span_id = _hex(16), _hex(8)
        self.start, self.t0 = time.time(), time.perf_counter()
        self.children: list[dict] = []
        self.dropped = 0
        self.lock = threading.Lock()    # queries may run on several threadpool threads

    def at(self, perf: float) -> float:
        """perf_counter() reading → wall-clock seconds, on this request's clock."""
        return self.start + (perf - self.t0)


def _db_name(statement: str) -> str:
    verb = (_SQL_VERB.match(statement or "") or [None, "SQL"])[1].upper()
    table = _SQL_TABLE.search(statement or "")
    return f"{verb} {table.group(1).strip(chr(34))}" if table else verb


# ── database queries ──

def _before(conn, cursor, statement, parameters, context, executemany):
    if _current.get() is not None and context is not None:
        context._ip_trace_t0 = time.perf_counter()


def _record_query(context, error: BaseException | None = None):
    req = _current.get()
    t0 = getattr(context, "_ip_trace_t0", None) if context is not None else None
    if req is None or t0 is None:
        return
    context._ip_trace_t0 = None
    end = time.perf_counter()
    with req.lock:
        if len(req.children) >= MAX_DB_SPANS:
            req.dropped += 1
            return
        statement = str(getattr(context, "statement", "") or "")
        system = context.dialect.name if getattr(context, "dialect", None) is not None else None
        req.children.append({
            "trace_id": req.trace_id, "span_id": _hex(8), "parent_span_id": req.span_id,
            "name": _db_name(statement)[:200], "kind": 3,
            "start_time": _utc(req.at(t0)), "duration_ms": round((end - t0) * 1000, 3),
            "status_code": 2 if error else 0, "is_error": error is not None,
            "status_message": (type(error).__name__ + ": " + str(error))[:300] if error else "",
            "http_method": None, "http_route": None, "http_status": None, "db_system": system,
            "attributes": {"db.system": system, "db.statement": statement[:MAX_STATEMENT]},
        })


def _after(conn, cursor, statement, parameters, context, executemany):
    _record_query(context)


def _error(exception_context):
    _record_query(exception_context.execution_context, exception_context.original_exception)


def _listen():
    global _listeners_on
    if not _listeners_on:
        event.listen(Engine, "before_cursor_execute", _before)
        event.listen(Engine, "after_cursor_execute", _after)
        event.listen(Engine, "handle_error", _error)
        _listeners_on = True


# ── requests ──

class SelfTraceMiddleware:
    """Pure ASGI (not BaseHTTPMiddleware) so the request's context reaches the
    threadpool where sync endpoints and their database sessions run."""

    def __init__(self, app, sink=None):
        self.app = app
        self.sink = sink or _buffer.extend

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "") if scope["type"] == "http" else ""
        if not path.startswith("/api/") or path.startswith(SKIP_PREFIXES) or random.random() >= _sample_rate():
            await self.app(scope, receive, send)
            return
        req = _Request()
        status = {"code": None}

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
            await send(message)

        token = _current.set(req)
        error: BaseException | None = None
        try:
            await self.app(scope, receive, send_wrapper)
        except BaseException as e:
            error = e
            raise
        finally:
            _current.reset(token)
            try:
                self.sink(self._rows(scope, req, status["code"], error))
            except Exception:   # tracing must never break a request
                log.debug("self-trace: could not record a request", exc_info=True)

    def _route(self, scope) -> str:
        route = scope.get("route")
        if getattr(route, "path", None):
            return route.path
        app = scope.get("app")
        for r in getattr(app, "routes", []) or []:
            try:
                if r.matches(scope)[0] == Match.FULL:
                    return r.path
            except Exception:
                continue
        return scope.get("path", "")

    def _rows(self, scope, req: _Request, code, error) -> list[dict]:
        end = time.perf_counter()
        method = scope.get("method", "GET")
        route = self._route(scope)
        code = code if code is not None else 500
        attrs = {"http.request.method": method, "http.route": route, "url.path": scope.get("path", ""),
                 "http.response.status_code": code}
        if req.dropped:
            attrs["infrapulse.queries_not_shown"] = req.dropped
        with req.lock:
            children = list(req.children)
        attrs["infrapulse.queries"] = len(children) + req.dropped
        server = {
            "trace_id": req.trace_id, "span_id": req.span_id, "parent_span_id": "",
            "name": f"{method} {route}"[:200], "kind": 2,
            "start_time": _utc(req.start), "duration_ms": round((end - req.t0) * 1000, 3),
            "status_code": 2 if (error or code >= 500) else 0, "is_error": bool(error) or code >= 500,
            "status_message": (type(error).__name__ + ": " + str(error))[:300] if error else "",
            "http_method": method[:10], "http_route": route[:200], "http_status": code, "db_system": None,
            "attributes": attrs,
        }
        service, now = _service(), datetime.now(timezone.utc)
        rows = [server, *children]
        for r in rows:
            r["service_name"] = service
            r["received_at"] = now
        return rows


# ── writing ──

class _Flusher(threading.Thread):
    def __init__(self, session_factory):
        super().__init__(name="self-trace", daemon=True)
        self.session_factory = session_factory
        self.stop_event = threading.Event()

    def flush(self) -> int:
        from app.services import traces as svc
        written = 0
        while _buffer:
            batch = []
            while _buffer and len(batch) < FLUSH_BATCH:
                batch.append(_buffer.popleft())
            db = self.session_factory()
            try:
                svc.store(db, batch)
                db.commit()
                written += len(batch)
            except Exception as e:
                db.rollback()
                log.warning("self-trace: could not save %d spans (%s); dropped", len(batch), e)
                return written
            finally:
                db.close()
        return written

    def run(self):
        while not self.stop_event.wait(FLUSH_SECS):
            self.flush()
        self.flush()


def install(app):
    """Wire up the middleware and query listeners (call from create_app)."""
    _listen()
    app.add_middleware(SelfTraceMiddleware)


def start(session_factory):
    """Start the writer thread (call from the app's startup)."""
    global _flusher
    if _flusher is None or not _flusher.is_alive():
        _flusher = _Flusher(session_factory)
        _flusher.start()
        log.warning("self-trace on: requests appear on Traces as %r (sample %.0f%%)",
                    _service(), _sample_rate() * 100)


def stop():
    global _flusher
    if _flusher is not None:
        _flusher.stop_event.set()
        _flusher.join(timeout=10)
        _flusher = None
