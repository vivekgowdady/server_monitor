"""
Application tracing (APM) via OpenTelemetry.

Ingest (no session; the ingest token is the credential):
    POST /api/otlp/v1/traces    OTLP/HTTP, JSON encoding, optional gzip
        Authorization: Bearer <token>   or   x-infrapulse-token: <token>
    Protobuf isn't accepted: set OTEL_EXPORTER_OTLP_PROTOCOL=http/json.

Read (page "apps"):
    GET  /api/traces/services                 per service: requests/min, error %, p50/p95/p99
    GET  /api/traces/services/{name}          one service: timeline + top operations
    GET  /api/traces                          recent / slowest / failed traces
    GET  /api/traces/{trace_id}               every span of one trace (waterfall)
    GET  /api/traces/setup                    endpoint, token (admins), retention
Admin:
    POST /api/traces/setup/token              new ingest token
    PUT  /api/traces/setup                    retention days
"""
import json
import os
import zlib
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.api.deps import require_admin
from app.core.access import require_page
from app.core.db import get_db
from app.models.trace import TraceSpan
from app.models.user import User
from app.services import app_settings
from app.services import traces as svc

router = APIRouter(tags=["traces"])

INGEST_PATH = "/api/otlp/v1/traces"
PROTOBUF_HINT = "Protobuf isn't supported. Set OTEL_EXPORTER_OTLP_PROTOCOL=http/json."
MAX_MINUTES = 7 * 24 * 60


def _err(code: int, msg: str) -> JSONResponse:
    return JSONResponse({"detail": msg}, status_code=code)


def _request_token(request: Request) -> str:
    auth = request.headers.get("authorization", "")
    if auth[:7].lower() == "bearer ":
        return auth[7:].strip()
    return request.headers.get("x-infrapulse-token", "").strip()


async def _read_capped(request: Request, cap: int) -> bytes | None:
    """The raw body, or None when it is larger than `cap`."""
    length = request.headers.get("content-length", "")
    if length.isdigit() and int(length) > cap:
        return None
    buf = bytearray()
    async for chunk in request.stream():
        buf += chunk
        if len(buf) > cap:
            return None
    return bytes(buf)


def _gunzip(data: bytes, cap: int) -> bytes | None:
    """Decompress gzip without ever holding more than `cap` bytes; None if larger."""
    d = zlib.decompressobj(16 + zlib.MAX_WBITS)
    out = d.decompress(data, cap + 1)
    if len(out) > cap or d.unconsumed_tail:
        return None
    out += d.flush()
    if len(out) > cap:
        return None
    if not d.eof:
        raise zlib.error("truncated gzip stream")
    return out


def _auth(db: Session, token: str) -> JSONResponse | None:
    if not svc.token_configured(db):
        return _err(401, "Trace ingest isn't set up yet. An admin can create the token on the Traces page.")
    if not svc.check_token(db, token):
        return _err(401, "Invalid or missing ingest token")
    return None


def _parse_and_store(db: Session, body) -> JSONResponse:
    try:
        rows, rejected, why = svc.parse_otlp_json(body)
    except svc.OtlpError as e:
        return _err(400, str(e))
    svc.store(db, rows)
    db.commit()
    if rejected:
        return JSONResponse({"partialSuccess": {"rejectedSpans": str(rejected), "errorMessage": why}})
    return JSONResponse({})


@router.post("/otlp/v1/traces")
async def otlp_ingest(request: Request, db: Session = Depends(get_db)):
    ctype = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if ctype in ("application/x-protobuf", "application/protobuf"):
        return _err(415, PROTOBUF_HINT)
    if ctype != "application/json":
        return _err(415, "Send OTLP/HTTP with Content-Type application/json. " + PROTOBUF_HINT)
    token = _request_token(request)
    if not token:
        return _err(401, "Invalid or missing ingest token")
    encoding = request.headers.get("content-encoding", "").strip().lower()
    if encoding not in ("", "identity", "gzip"):
        return _err(415, "Only gzip Content-Encoding is supported")
    denied = await run_in_threadpool(_auth, db, token)
    if denied is not None:
        return denied
    raw = await _read_capped(request, svc.MAX_BODY_BYTES)
    if raw is None:
        return _err(413, f"Request body too large (limit {svc.MAX_BODY_BYTES // (1024 * 1024)} MB)")
    # Decompressing and parsing up to 10 MB is CPU work: keep it off the event loop.
    return await run_in_threadpool(_decode_parse_store, db, raw, encoding == "gzip")


def _decode_parse_store(db: Session, raw: bytes, gzipped: bool):
    if gzipped:
        try:
            raw = _gunzip(raw, svc.MAX_BODY_BYTES)
        except zlib.error:
            return _err(400, "Body isn't valid gzip")
        if raw is None:
            return _err(413, f"Decompressed body too large (limit {svc.MAX_BODY_BYTES // (1024 * 1024)} MB)")
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        return _err(400, "Body isn't valid JSON")
    return _parse_and_store(db, body)


# ── read API ──

def _since(minutes: int) -> datetime:
    return datetime.now(timezone.utc) - timedelta(minutes=minutes)


def _span_out(s: TraceSpan) -> dict:
    st = s.start_time if s.start_time.tzinfo else s.start_time.replace(tzinfo=timezone.utc)
    return {"trace_id": s.trace_id, "span_id": s.span_id, "parent_span_id": s.parent_span_id,
            "service": s.service_name, "name": s.name, "kind": s.kind, "start": st.isoformat(),
            "start_us": int(st.timestamp() * 1e6), "duration_ms": s.duration_ms, "error": s.is_error,
            "status_code": s.status_code, "status_message": s.status_message, "http_method": s.http_method,
            "http_route": s.http_route, "http_status": s.http_status, "db_system": s.db_system}


@router.get("/traces/services")
def services(minutes: int = Query(60, ge=5, le=MAX_MINUTES), db: Session = Depends(get_db),
             _: User = Depends(require_page("apps"))):
    since = _since(minutes)
    where = [TraceSpan.start_time >= since, svc.entry_filter()]
    rows = svc.grouped_stats(db, TraceSpan.service_name, where, minutes)
    spans = dict(db.execute(select(TraceSpan.service_name, func.count()).where(TraceSpan.start_time >= since)
                            .group_by(TraceSpan.service_name)).all())
    names = {r["name"] for r in rows}
    for name, n in spans.items():       # services that only sent client / internal spans
        if name not in names:
            rows.append({"name": name, "count": 0, "errors": 0, "error_pct": 0.0, "rpm": 0.0,
                         "avg_ms": None, "p50_ms": None, "p95_ms": None, "p99_ms": None})
    for r in rows:
        r["spans"] = spans.get(r["name"], 0)
    last = db.scalar(select(func.max(TraceSpan.received_at)))
    return {"minutes": minutes, "services": rows, "last_received": last.isoformat() if last else None}


@router.get("/traces/services/{service}")
def service_detail(service: str, minutes: int = Query(60, ge=5, le=MAX_MINUTES), db: Session = Depends(get_db),
                   _: User = Depends(require_page("apps"))):
    since = _since(minutes)
    base = [TraceSpan.service_name == service, TraceSpan.start_time >= since]
    ops = svc.grouped_stats(db, TraceSpan.name, base + [svc.entry_filter()], minutes)[:50]
    total = svc.grouped_stats(db, TraceSpan.service_name, base + [svc.entry_filter()], minutes)
    bucket, points = svc.timeline(db, base + [svc.entry_filter()], since, minutes)
    deps = svc.grouped_stats(db, func.coalesce(TraceSpan.db_system, TraceSpan.name),
                             base + [TraceSpan.kind == 3], minutes)[:20]     # outgoing calls (client spans)
    return {"service": service, "minutes": minutes, "summary": total[0] if total else None,
            "operations": ops, "dependencies": deps, "bucket_secs": bucket, "timeline": points}


@router.get("/traces")
def list_traces(service: str = "", operation: str = "", sort: str = Query("recent", pattern="^(recent|slowest)$"),
                errors: bool = False, min_ms: float = Query(0, ge=0), minutes: int = Query(60, ge=5, le=MAX_MINUTES),
                limit: int = Query(50, ge=1, le=200), db: Session = Depends(get_db),
                _: User = Depends(require_page("apps"))):
    where = [TraceSpan.start_time >= _since(minutes), svc.entry_filter()]
    if service:
        where.append(TraceSpan.service_name == service)
    if operation:
        where.append(TraceSpan.name == operation)
    if errors:
        where.append(TraceSpan.is_error.is_(True))
    if min_ms:
        where.append(TraceSpan.duration_ms >= min_ms)
    order = TraceSpan.duration_ms.desc() if sort == "slowest" else TraceSpan.start_time.desc()
    picked: list[TraceSpan] = []
    seen: set[str] = set()
    for s in db.scalars(select(TraceSpan).where(and_(*where)).order_by(order).limit(limit * 4)):
        if s.trace_id not in seen:      # one row per trace: its first matching entry span
            seen.add(s.trace_id)
            picked.append(s)
        if len(picked) >= limit:
            break
    counts: dict[str, tuple[int, int]] = {}
    if seen:
        counts = {t: (n, e or 0) for t, n, e in db.execute(
            select(TraceSpan.trace_id, func.count(), func.count().filter(TraceSpan.is_error.is_(True)))
            .where(TraceSpan.trace_id.in_(seen)).group_by(TraceSpan.trace_id))}
    out = []
    for s in picked:
        d = _span_out(s)
        d["span_count"], d["error_spans"] = counts.get(s.trace_id, (1, 0))
        out.append(d)
    return {"traces": out}


@router.get("/traces/setup")
def setup(request: Request, db: Session = Depends(get_db), user: User = Depends(require_page("apps"))):
    base = os.getenv("PLATFORM_PUBLIC_URL", "").rstrip("/") or str(request.base_url).rstrip("/")
    out = {"endpoint": base + INGEST_PATH, "configured": svc.token_configured(db), "is_admin": user.is_admin,
           "retention_days": svc.retention_days(db), "token": None, "token_hidden": False,
           "max_spans": svc.MAX_SPANS_PER_REQUEST}
    if user.is_admin and out["configured"]:
        out["token"] = svc.stored_token(db) or None
        out["token_hidden"] = out["token"] is None
    return out


@router.post("/traces/setup/token")
def regenerate(db: Session = Depends(get_db), _: User = Depends(require_admin)):
    token, enc = svc.regenerate_token(db)
    return {"token": token, "stored_encrypted": enc,
            "note": None if enc else "SETTINGS_ENCRYPTION_KEY isn't set, so this token is shown only now. Copy it."}


class SetupIn(BaseModel):
    retention_days: int = Field(ge=1, le=svc.MAX_RETENTION_DAYS)


@router.put("/traces/setup")
def update_setup(body: SetupIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    app_settings.put(db, svc.RETENTION_KEY, str(body.retention_days))
    return {"retention_days": body.retention_days}


@router.get("/traces/{trace_id}")
def get_trace(trace_id: str, db: Session = Depends(get_db), _: User = Depends(require_page("apps"))):
    tid = trace_id.strip().lower()
    if not svc.HEX32.match(tid):
        raise HTTPException(404, "Trace not found")
    spans = list(db.scalars(select(TraceSpan).where(TraceSpan.trace_id == tid)
                            .order_by(TraceSpan.start_time, TraceSpan.id).limit(2000)))
    if not spans:
        raise HTTPException(404, "Trace not found")
    out = [_span_out(s) | {"attributes": s.attributes or {}} for s in spans]
    start = min(s["start_us"] for s in out)
    end = max(s["start_us"] + int(s["duration_ms"] * 1000) for s in out)
    ids = {s["span_id"] for s in out}
    root = next((s for s in out if not s["parent_span_id"] or s["parent_span_id"] not in ids), out[0])
    return {"trace_id": tid, "start_us": start, "duration_ms": round((end - start) / 1000, 3),
            "services": sorted({s["service"] for s in out}), "root": {"service": root["service"], "name": root["name"]},
            "errors": sum(1 for s in out if s["error"]), "truncated": len(out) >= 2000, "spans": out}
