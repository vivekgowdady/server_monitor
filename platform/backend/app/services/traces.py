"""
Application tracing (APM) over OpenTelemetry.

  * parse_otlp_json()  OTLP/HTTP JSON ExportTraceServiceRequest → span rows.
                       The body is untrusted: unknown fields are ignored,
                       sizes are capped, attribute values trimmed.
  * ingest token       one per deployment, kept in app_settings as a SHA-256
                       hash (to check requests) plus a Fernet-encrypted copy
                       (so admins can see it again) when
                       SETTINGS_ENCRYPTION_KEY is set.
  * stats              per service / per operation request rate, error % and
                       p50 / p95 / p99 latency (percentile_cont on PostgreSQL,
                       the same interpolation in Python elsewhere).
  * TraceRunner        deletes spans older than the retention (default 7 days).
"""
import base64
import binascii
import hashlib
import hmac
import logging
import math
import re
import secrets
import threading
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, delete, func, insert, literal_column, or_, select
from sqlalchemy.orm import Session

from app.core.db import lock_connection
from app.models.trace import TraceSpan
from app.services import app_settings

log = logging.getLogger("traces")

RUNNER_LOCK_ID = 74210701
PURGE_EVERY_SECS = 3600

TOKEN_HASH_KEY = "otlp_token_hash"
TOKEN_ENC_KEY = "otlp_token_enc"
RETENTION_KEY = "trace_retention_days"
DEFAULT_RETENTION_DAYS = 7
MAX_RETENTION_DAYS = 90

MAX_BODY_BYTES = 10 * 1024 * 1024          # compressed or not
MAX_SPANS_PER_REQUEST = 5000
MAX_ATTRS_PER_SPAN = 64
MAX_ATTR_KEY = 100
MAX_ATTR_VALUE = 500
MAX_ATTR_DEPTH = 3

SPAN_KINDS = {"SPAN_KIND_UNSPECIFIED": 0, "SPAN_KIND_INTERNAL": 1, "SPAN_KIND_SERVER": 2, "SPAN_KIND_CLIENT": 3,
              "SPAN_KIND_PRODUCER": 4, "SPAN_KIND_CONSUMER": 5}
STATUS_CODES = {"STATUS_CODE_UNSET": 0, "STATUS_CODE_OK": 1, "STATUS_CODE_ERROR": 2}
ENTRY_KINDS = (2, 5)        # server / consumer spans are "requests"
RESOURCE_KEEP = ("service.version", "service.namespace", "service.instance.id", "host.name",
                 "deployment.environment", "deployment.environment.name", "telemetry.sdk.language")

HEX32 = re.compile(r"^[0-9a-f]{32}$")
HEX16 = re.compile(r"^[0-9a-f]{16}$")


class OtlpError(ValueError):
    """The request body isn't a usable OTLP JSON trace export."""


# ── ingest token ──

def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_token() -> str:
    return "iptr_" + secrets.token_urlsafe(32)


def regenerate_token(db: Session) -> tuple[str, bool]:
    """A new ingest token (the old one stops working). Returns (token, stored_encrypted)."""
    token = new_token()
    app_settings.put(db, TOKEN_HASH_KEY, _hash(token))
    enc = app_settings.put_encrypted(db, TOKEN_ENC_KEY, token)
    if not enc:
        app_settings.put(db, TOKEN_ENC_KEY, "")
    return token, enc


def token_configured(db: Session) -> bool:
    return bool(app_settings.get(db, TOKEN_HASH_KEY, ""))


def stored_token(db: Session) -> str:
    """The token in clear, if it was stored encrypted (else '')."""
    return app_settings.get_encrypted(db, TOKEN_ENC_KEY, "")


def check_token(db: Session, token: str) -> bool:
    want = app_settings.get(db, TOKEN_HASH_KEY, "")
    return bool(want and token) and hmac.compare_digest(want, _hash(token))


def retention_days(db: Session) -> int:
    try:
        v = int(app_settings.get(db, RETENTION_KEY, str(DEFAULT_RETENTION_DAYS)))
    except ValueError:
        return DEFAULT_RETENTION_DAYS
    return min(max(v, 1), MAX_RETENTION_DAYS)


# ── OTLP JSON parsing ──

def _trim(s, n: int) -> str:
    s = s if isinstance(s, str) else str(s)
    return s if len(s) <= n else s[: n - 1] + "…"


def _any_value(v, depth: int = 0):
    """OTLP AnyValue → a plain, size-limited JSON value."""
    if not isinstance(v, dict):
        return None
    if "stringValue" in v:
        return _trim(v["stringValue"], MAX_ATTR_VALUE)
    if "boolValue" in v:
        return bool(v["boolValue"])
    if "intValue" in v:
        try:
            return int(v["intValue"])
        except (TypeError, ValueError):
            return None
    if "doubleValue" in v:
        try:
            d = float(v["doubleValue"])
        except (TypeError, ValueError):
            return None
        return d if math.isfinite(d) else None
    if depth >= MAX_ATTR_DEPTH:
        return None
    if isinstance(v.get("arrayValue"), dict):
        vals = v["arrayValue"].get("values")
        if isinstance(vals, list):
            return [_any_value(x, depth + 1) for x in vals[:20]]
    if isinstance(v.get("kvlistValue"), dict):
        return _attrs(v["kvlistValue"].get("values"), depth + 1, 20)
    if "bytesValue" in v:
        return _trim(v["bytesValue"], MAX_ATTR_VALUE)
    return None


def _attrs(items, depth: int = 0, limit: int = MAX_ATTRS_PER_SPAN) -> dict:
    out: dict = {}
    if not isinstance(items, list):
        return out
    for kv in items:
        if len(out) >= limit:
            break
        if not isinstance(kv, dict) or not isinstance(kv.get("key"), str) or not kv["key"]:
            continue
        out[_trim(kv["key"], MAX_ATTR_KEY)] = _any_value(kv.get("value"), depth)
    return out


def _id(v, hexre: re.Pattern, nbytes: int) -> str | None:
    """Hex id per the OTLP JSON spec; base64 accepted (older exporters). All-zero ids are invalid."""
    if not isinstance(v, str) or not v:
        return None
    s = v.strip().lower()
    if not hexre.match(s):
        try:
            raw = base64.b64decode(v, validate=True)
        except (binascii.Error, ValueError):
            return None
        if len(raw) != nbytes:
            return None
        s = raw.hex()
    return None if s.strip("0") == "" else s


def _nanos(v) -> int | None:
    try:
        n = int(v)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


def _enum(v, names: dict[str, int], hi: int) -> int:
    if isinstance(v, str):
        if v in names:
            return names[v]
        v = v.strip()
        if not v.isdigit():
            return 0
    try:
        n = int(v)
    except (TypeError, ValueError):
        return 0
    return n if 0 <= n <= hi else 0


def _first(attrs: dict, *keys):
    for k in keys:
        if attrs.get(k) not in (None, ""):
            return attrs[k]
    return None


def _int_or_none(v) -> int | None:
    try:
        n = int(v)
    except (TypeError, ValueError):
        return None
    return n if 0 <= n < 1000 else None


def parse_otlp_json(body, now: datetime | None = None) -> tuple[list[dict], int, str]:
    """Rows ready for INSERT, number of spans rejected, and why the first one was."""
    if not isinstance(body, dict):
        raise OtlpError("Expected a JSON object with resourceSpans")
    resource_spans = body.get("resourceSpans", body.get("resource_spans"))
    if resource_spans is None:
        return [], 0, ""
    if not isinstance(resource_spans, list):
        raise OtlpError("resourceSpans must be a list")
    now = now or datetime.now(timezone.utc)
    lo_ns = int((now - timedelta(days=MAX_RETENTION_DAYS)).timestamp() * 1e9)
    hi_ns = int((now + timedelta(days=1)).timestamp() * 1e9)
    rows: list[dict] = []
    rejected, why = 0, ""
    seen = 0

    def reject(reason: str):
        nonlocal rejected, why
        rejected += 1
        why = why or reason

    for rs in resource_spans:
        if not isinstance(rs, dict):
            continue
        res = rs.get("resource") if isinstance(rs.get("resource"), dict) else {}
        rattrs = _attrs(res.get("attributes"), limit=128)
        service = _trim(str(rattrs.get("service.name") or "unknown_service"), 120)
        rkeep = {f"resource.{k}": rattrs[k] for k in RESOURCE_KEEP if rattrs.get(k) not in (None, "")}
        scopes = rs.get("scopeSpans", rs.get("instrumentationLibrarySpans"))
        if not isinstance(scopes, list):
            continue
        for ss in scopes:
            if not isinstance(ss, dict) or not isinstance(ss.get("spans"), list):
                continue
            for sp in ss["spans"]:
                seen += 1
                if seen > MAX_SPANS_PER_REQUEST:
                    raise OtlpError(f"Too many spans in one request (limit {MAX_SPANS_PER_REQUEST})")
                if not isinstance(sp, dict):
                    reject("span is not an object")
                    continue
                trace_id = _id(sp.get("traceId"), HEX32, 16)
                span_id = _id(sp.get("spanId"), HEX16, 8)
                if not trace_id or not span_id:
                    reject("invalid traceId or spanId")
                    continue
                parent = _id(sp.get("parentSpanId"), HEX16, 8) or ""
                start, end = _nanos(sp.get("startTimeUnixNano")), _nanos(sp.get("endTimeUnixNano"))
                if start is None or not lo_ns <= start <= hi_ns:
                    reject("startTimeUnixNano missing or out of range")
                    continue
                end = end if end is not None and end >= start else start
                attrs = _attrs(sp.get("attributes"))
                status = sp.get("status") if isinstance(sp.get("status"), dict) else {}
                code = _enum(status.get("code"), STATUS_CODES, 2)
                http_status = _int_or_none(_first(attrs, "http.response.status_code", "http.status_code"))
                kind = _enum(sp.get("kind"), SPAN_KINDS, 5)
                route = _first(attrs, "http.route")
                if route is None and kind == 2:
                    target = _first(attrs, "url.path", "http.target")
                    route = str(target).split("?", 1)[0] if target is not None else None
                method = _first(attrs, "http.request.method", "http.method")
                db_system = _first(attrs, "db.system", "db.system.name")
                is_error = code == 2 or (kind == 2 and http_status is not None and http_status >= 500)
                name = sp.get("name") if isinstance(sp.get("name"), str) and sp.get("name") else "(unnamed)"
                rows.append({
                    "trace_id": trace_id, "span_id": span_id, "parent_span_id": parent,
                    "service_name": service, "name": _trim(name, 200), "kind": kind,
                    "start_time": datetime.fromtimestamp(start / 1e9, timezone.utc),
                    "duration_ms": round((end - start) / 1e6, 3),
                    "status_code": code, "is_error": is_error,
                    "status_message": _trim(status.get("message") or "", 300),
                    "http_method": _trim(str(method), 10) if method is not None else None,
                    "http_route": _trim(str(route), 200) if route is not None else None,
                    "http_status": http_status,
                    "db_system": _trim(str(db_system), 40) if db_system is not None else None,
                    "attributes": {**rkeep, **attrs} or None,
                    "received_at": now,
                })
    return rows, rejected, why


def store(db: Session, rows: list[dict]) -> int:
    if rows:
        db.execute(insert(TraceSpan), rows)
    return len(rows)


# ── stats ──

def percentile(sorted_vals: list[float], q: float) -> float | None:
    """Same as PostgreSQL percentile_cont (linear interpolation)."""
    if not sorted_vals:
        return None
    pos = q * (len(sorted_vals) - 1)
    lo, hi = math.floor(pos), math.ceil(pos)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo)


def entry_filter():
    """Spans that stand for a request: server / consumer spans, or trace roots."""
    return or_(TraceSpan.kind.in_(ENTRY_KINDS), TraceSpan.parent_span_id == "")


def _pg(db: Session) -> bool:
    return db.get_bind().dialect.name == "postgresql"


def _r(v, n=2):
    return None if v is None else round(float(v), n)


def grouped_stats(db: Session, group_col, where: list, minutes: int) -> list[dict]:
    """Per group: count, errors, error %, requests/min, avg / p50 / p95 / p99 ms."""
    if _pg(db):
        q = select(group_col.label("g"), func.count().label("n"),
                   func.count().filter(TraceSpan.is_error.is_(True)).label("e"),
                   func.avg(TraceSpan.duration_ms).label("avg"),
                   func.percentile_cont(0.5).within_group(TraceSpan.duration_ms).label("p50"),
                   func.percentile_cont(0.95).within_group(TraceSpan.duration_ms).label("p95"),
                   func.percentile_cont(0.99).within_group(TraceSpan.duration_ms).label("p99")
                   ).where(and_(*where)).group_by(group_col)
        raw = [(r.g, r.n, r.e or 0, r.avg, r.p50, r.p95, r.p99) for r in db.execute(q)]
    else:
        acc: dict = {}
        for g, d, e in db.execute(select(group_col, TraceSpan.duration_ms, TraceSpan.is_error).where(and_(*where))):
            a = acc.setdefault(g, ([], [0]))
            a[0].append(float(d or 0))
            a[1][0] += 1 if e else 0
        raw = []
        for g, (ds, e) in acc.items():
            ds.sort()
            raw.append((g, len(ds), e[0], sum(ds) / len(ds), percentile(ds, 0.5), percentile(ds, 0.95), percentile(ds, 0.99)))
    out = [{"name": g, "count": n, "errors": int(e), "error_pct": round(100.0 * e / n, 2) if n else 0.0,
            "rpm": round(n / max(minutes, 1), 2), "avg_ms": _r(a), "p50_ms": _r(p50), "p95_ms": _r(p95), "p99_ms": _r(p99)}
           for g, n, e, a, p50, p95, p99 in raw]
    out.sort(key=lambda x: -x["count"])
    return out


def timeline(db: Session, where: list, since: datetime, minutes: int) -> tuple[int, list[dict]]:
    """Requests, errors and p95 per time bucket (about 60 buckets)."""
    secs = max(60, (minutes * 60) // 60)
    if _pg(db):
        n = literal_column(str(int(secs)))      # a literal, so SELECT and GROUP BY match
        bucket = func.to_timestamp(func.floor(func.extract("epoch", TraceSpan.start_time) / n) * n)
        q = select(bucket.label("b"), func.count().label("n"),
                   func.count().filter(TraceSpan.is_error.is_(True)).label("e"),
                   func.percentile_cont(0.95).within_group(TraceSpan.duration_ms).label("p95")
                   ).where(and_(*where)).group_by("b").order_by("b")
        pts = [{"t": int(r.b.timestamp()), "count": r.n, "errors": r.e or 0, "p95_ms": _r(r.p95)} for r in db.execute(q)]
    else:
        acc: dict = {}
        for st, d, e in db.execute(select(TraceSpan.start_time, TraceSpan.duration_ms, TraceSpan.is_error).where(and_(*where))):
            ts = st if st.tzinfo else st.replace(tzinfo=timezone.utc)
            b = int(ts.timestamp()) // secs * secs
            a = acc.setdefault(b, ([], [0]))
            a[0].append(float(d or 0))
            a[1][0] += 1 if e else 0
        pts = []
        for b in sorted(acc):
            ds, e = acc[b]
            ds.sort()
            pts.append({"t": b, "count": len(ds), "errors": e[0], "p95_ms": _r(percentile(ds, 0.95))})
    return secs, pts


# ── retention ──

def purge(db: Session, now: datetime | None = None) -> int:
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=retention_days(db))
    return db.execute(delete(TraceSpan).where(TraceSpan.start_time < cutoff)).rowcount or 0


class TraceRunner(threading.Thread):
    """Hourly purge of old spans; holds a Postgres advisory lock so only one runs."""

    def __init__(self, engine, session_factory):
        super().__init__(name="trace-retention", daemon=True)
        self.engine, self.session_factory = engine, session_factory
        self.stop_event = threading.Event()

    def run(self):
        lock_conn = None
        while not self.stop_event.is_set():
            try:
                if lock_conn is None:
                    lock_conn = lock_connection(self.engine)
                    cur = lock_conn.cursor()
                    cur.execute("SELECT pg_try_advisory_lock(%s)", (RUNNER_LOCK_ID,))
                    got = cur.fetchone()[0]
                    lock_conn.commit()
                    if not got:
                        lock_conn.close()
                        lock_conn = None
                        self.stop_event.wait(300)      # another worker purges
                        continue
                    log.info("Trace retention started")
                with self.session_factory() as db:
                    n = purge(db)
                    db.commit()
                if n:
                    log.info("Deleted %s old trace spans", n)
            except Exception:
                log.exception("Trace purge failed")
                if lock_conn is not None:
                    try:
                        lock_conn.close()
                    except Exception:
                        pass
                    lock_conn = None
            self.stop_event.wait(PURGE_EVERY_SECS)
        if lock_conn is not None:
            lock_conn.close()
