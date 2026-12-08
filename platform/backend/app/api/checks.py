"""
Endpoint checks (Network → Endpoints).

  GET    /api/checks                     all checks + 24 h uptime / latency + summary
  GET    /api/checks/{id}/history        results for a period (chart, failures)
  POST   /api/checks                     add            (admin)
  PUT    /api/checks/{id}                change         (admin)
  DELETE /api/checks/{id}                remove         (admin)
  POST   /api/checks/{id}/run            run it now     (admin)
  POST   /api/checks/test                try settings without saving (admin)
"""
import re
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import case, delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import require_admin
from app.api.servers import servers_user
from app.core.access import require_page
from app.core.db import get_db
from app.models.check import CATEGORIES, DEVICE_TYPES, DNS_RECORD_TYPES, INTERVALS, KINDS, EndpointCheck, EndpointCheckResult
from app.models.user import User
from app.services import checks as runner

router = APIRouter(prefix="/checks", tags=["checks"], dependencies=[Depends(require_page("network"))])


def _now():
    return datetime.now(timezone.utc)


def _iso(dt):
    if dt is None:
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).isoformat()


class CheckIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    kind: str
    target: str = Field(min_length=1, max_length=500)
    group_name: str = Field(default="", max_length=120)
    interval_secs: int = 60
    timeout_secs: int = Field(default=10, ge=1, le=60)
    fail_threshold: int = Field(default=2, ge=1, le=10)
    expected_status: str = Field(default="200-399", max_length=60)
    keyword: str = Field(default="", max_length=200)
    verify_tls: bool = True
    cert_warn_days: int = Field(default=14, ge=1, le=365)
    enabled: bool = True
    alerts_enabled: bool = True
    category: str = "endpoint"
    device_type: str = ""
    dns_record_type: str = "A"
    dns_server: str = Field(default="", max_length=255)

    @field_validator("name", "target", "group_name", "keyword", "expected_status", "dns_server")
    @classmethod
    def _strip(cls, v: str) -> str:
        return v.strip()

    @field_validator("kind")
    @classmethod
    def _kind(cls, v: str) -> str:
        if v not in KINDS:
            raise ValueError(f"Type must be one of {', '.join(KINDS)}")
        return v

    @field_validator("dns_record_type")
    @classmethod
    def _rtype(cls, v: str) -> str:
        v = (v or "A").strip().upper()
        if v not in DNS_RECORD_TYPES:
            raise ValueError(f"Record type must be one of {', '.join(DNS_RECORD_TYPES)}")
        return v

    @field_validator("category")
    @classmethod
    def _category(cls, v: str) -> str:
        if v not in CATEGORIES:
            raise ValueError(f"Category must be one of {', '.join(CATEGORIES)}")
        return v

    @field_validator("device_type")
    @classmethod
    def _device_type(cls, v: str) -> str:
        if v and v not in DEVICE_TYPES:
            raise ValueError(f"Device type must be one of {', '.join(DEVICE_TYPES)}")
        return v

    @field_validator("interval_secs")
    @classmethod
    def _interval(cls, v: int) -> int:
        if v not in INTERVALS:
            raise ValueError(f"Interval must be one of {', '.join(map(str, INTERVALS))} seconds")
        return v

    @model_validator(mode="after")
    def _target(self):
        t = self.target
        if self.kind == "http":
            if not re.match(r"^https?://[^\s/]+", t, re.I):
                raise ValueError("Enter a full URL starting with http:// or https://")
            if not runner.validate_expected(self.expected_status):
                raise ValueError("Expected status: use codes, ranges or classes, e.g. 200-399, 200,204 or 2xx")
        elif self.kind == "dns":
            if not runner.valid_dns_name(t):
                raise ValueError("Target: enter a domain name, e.g. example.com")
            if not runner.valid_dns_server(self.dns_server):
                raise ValueError("DNS server: enter an IP address, e.g. 8.8.8.8 or 1.1.1.1:53 (or leave it blank)")
        elif self.kind == "ping":
            if not runner.valid_ping_host(t):
                raise ValueError("Target: enter a host name or IP address (no port)")
        else:
            try:
                runner.split_host_port(t, None if self.kind == "tcp" else {"rtsp": 554, "ssl": 443}[self.kind])
            except ValueError as e:
                raise ValueError(f"Target: {e}") from None
        if self.timeout_secs >= self.interval_secs:
            raise ValueError("The timeout must be shorter than the interval")
        return self


def _stats_24h(db: Session) -> dict[int, dict]:
    since = _now() - timedelta(hours=24)
    rows = db.execute(select(EndpointCheckResult.check_id, func.count(),
                             func.sum(case((EndpointCheckResult.ok.is_(True), 1), else_=0)),
                             func.avg(EndpointCheckResult.latency_ms))
                      .where(EndpointCheckResult.ts >= since).group_by(EndpointCheckResult.check_id)).all()
    return {cid: {"uptime_24h": round(ok * 100 / n, 2) if n else None,
                  "avg_latency_24h": round(float(avg), 1) if avg is not None else None, "samples_24h": n}
            for cid, n, ok, avg in rows}


def _out(c: EndpointCheck, stats: dict | None = None) -> dict:
    exp = c.cert_expires_at
    days = None
    if exp is not None:
        exp = exp if exp.tzinfo else exp.replace(tzinfo=timezone.utc)
        days = round((exp - _now()).total_seconds() / 86400, 1)
    return {
        "id": c.id, "name": c.name, "kind": c.kind, "target": c.target, "group_name": c.group_name,
        "interval_secs": c.interval_secs, "timeout_secs": c.timeout_secs, "fail_threshold": c.fail_threshold,
        "expected_status": c.expected_status, "keyword": c.keyword, "verify_tls": c.verify_tls,
        "cert_warn_days": c.cert_warn_days, "enabled": c.enabled, "alerts_enabled": c.alerts_enabled,
        "status": c.status, "last_checked_at": _iso(c.last_checked_at), "last_latency_ms": c.last_latency_ms,
        "last_message": c.last_message, "last_change_at": _iso(c.last_change_at),
        "consecutive_failures": c.consecutive_failures, "cert_expires_at": _iso(exp), "cert_days_left": days,
        "category": c.category or "endpoint", "device_type": c.device_type or "", "packet_loss": c.packet_loss,
        "dns_record_type": c.dns_record_type or "A", "dns_server": c.dns_server or "",
        **(stats or {"uptime_24h": None, "avg_latency_24h": None, "samples_24h": 0}),
    }


def _get(db: Session, check_id: int) -> EndpointCheck:
    c = db.get(EndpointCheck, check_id)
    if c is None:
        raise HTTPException(404, "Check not found")
    return c


@router.get("")
def list_checks(category: str | None = None, db: Session = Depends(get_db), user: User = Depends(servers_user)):
    stats = _stats_24h(db)
    q = select(EndpointCheck).order_by(EndpointCheck.group_name, EndpointCheck.name)
    if category in CATEGORIES:
        q = q.where(EndpointCheck.category == category)
    items = [_out(c, stats.get(c.id)) for c in db.scalars(q)]
    counts = {s: sum(1 for c in items if c["status"] == s) for s in ("up", "warning", "down", "pending", "paused")}
    lat = [c["avg_latency_24h"] for c in items if c["avg_latency_24h"] is not None]
    return {"checks": items, "summary": {**counts, "total": len(items),
                                         "certs_expiring_30d": sum(1 for c in items if c["cert_days_left"] is not None and c["cert_days_left"] <= 30),
                                         "avg_latency_ms": round(sum(lat) / len(lat), 1) if lat else None},
            "can_manage": user.is_admin, "kinds": list(KINDS), "intervals": list(INTERVALS), "device_types": list(DEVICE_TYPES),
            "dns_record_types": list(DNS_RECORD_TYPES)}


@router.get("/{check_id}/history")
def history(check_id: int, hours: int = 24, db: Session = Depends(get_db), _: User = Depends(servers_user)):
    c = _get(db, check_id)
    hours = max(1, min(hours, 24 * 30))
    since = _now() - timedelta(hours=hours)
    rows = db.execute(select(EndpointCheckResult.ts, EndpointCheckResult.ok, EndpointCheckResult.status,
                             EndpointCheckResult.latency_ms, EndpointCheckResult.message)
                      .where(EndpointCheckResult.check_id == check_id, EndpointCheckResult.ts >= since)
                      .order_by(EndpointCheckResult.ts)).all()
    lat = sorted(r.latency_ms for r in rows if r.latency_ms is not None)
    step = max(1, len(rows) // 600)                                  # keep the chart light
    points = [{"t": _iso(r.ts), "ok": r.ok, "status": r.status, "latency_ms": r.latency_ms} for r in rows[::step]]
    failures = [{"t": _iso(r.ts), "status": r.status, "message": r.message} for r in rows if not r.ok][-25:][::-1]
    return {"check": _out(c), "hours": hours, "points": points, "failures": failures,
            "uptime": round(sum(1 for r in rows if r.ok) * 100 / len(rows), 2) if rows else None,
            "samples": len(rows), "avg_latency_ms": round(sum(lat) / len(lat), 1) if lat else None,
            "p95_latency_ms": lat[min(len(lat) - 1, int(len(lat) * 0.95))] if lat else None}


def _apply_body(c: EndpointCheck, body: CheckIn) -> None:
    probe_changed = (c.kind, c.target) != (body.kind, body.target)
    for k, v in body.model_dump().items():
        setattr(c, k, v)
    if not body.enabled:
        c.status = "paused"
    elif c.status == "paused" or probe_changed:
        c.status, c.consecutive_failures, c.last_checked_at = "pending", 0, None
    if probe_changed:
        c.cert_expires_at = None


@router.post("", status_code=201)
def create(body: CheckIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    c = EndpointCheck(created_at=_now(), status="pending", consecutive_failures=0, last_message="")
    _apply_body(c, body)
    try:
        with db.begin_nested():
            db.add(c)
            db.flush()
    except IntegrityError:
        raise HTTPException(409, "A check with that name already exists.")
    return _out(c)


@router.put("/{check_id}")
def update(check_id: int, body: CheckIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    c = _get(db, check_id)
    _apply_body(c, body)
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:
        raise HTTPException(409, "A check with that name already exists.")
    return _out(c)


@router.delete("/{check_id}", status_code=204)
def remove(check_id: int, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    c = _get(db, check_id)
    db.execute(delete(EndpointCheckResult).where(EndpointCheckResult.check_id == check_id))
    db.delete(c)


@router.post("/{check_id}/run")
def run(check_id: int, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    c = _get(db, check_id)
    if not c.enabled:
        raise HTTPException(400, "This check is paused.")
    runner.run_now(db, [c])
    return _out(c, _stats_24h(db).get(c.id))


@router.post("/test")
def test(body: CheckIn, _: User = Depends(require_admin)):
    p = runner.probe({**body.model_dump(), "id": 0})
    exp = p.cert_expires_at
    return {"ok": p.ok, "latency_ms": p.latency_ms, "message": p.message, "cert_warning": p.cert_warning, "packet_loss": p.packet_loss,
            "cert_expires_at": _iso(exp)}
