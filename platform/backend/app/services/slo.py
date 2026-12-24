"""
SLOs and error budgets.

An SLO says "this should be up X % of the time over the last N days". The error
budget is the downtime that allows (99.9 % over 30 days ≈ 43 minutes); the
budget left is how much of that hasn't been used yet. Below 0 the objective is
missed.

Availability comes from data the app already keeps:
  server    gaps in the agent's metric rows (the same uptime as Analytics)
  endpoint  share of passing endpoint-check results
  backup    share of successful backup runs
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.backup import BackupJob, BackupRun
from app.models.check import EndpointCheck, EndpointCheckResult
from app.models.slo import SloTarget

KINDS = ("server", "endpoint", "backup")
WINDOWS = (7, 30, 90)
AT_RISK_PCT = 25.0          # budget left below this = "at risk"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def budget(objective_pct: float, actual_pct: float | None, window_days: int) -> dict:
    """Error-budget numbers for an objective and the measured availability."""
    window_min = window_days * 24 * 60
    allowed = max(0.0, 100.0 - objective_pct) / 100.0
    out = {"allowed_minutes": round(allowed * window_min, 1), "used_minutes": None, "remaining_pct": None,
           "status": "no_data"}
    if actual_pct is None:
        return out
    bad = max(0.0, 100.0 - actual_pct) / 100.0
    out["used_minutes"] = round(bad * window_min, 1)
    if allowed <= 0:
        out["remaining_pct"] = 100.0 if bad == 0 else -100.0
    else:
        out["remaining_pct"] = round((allowed - bad) / allowed * 100.0, 1)
    out["status"] = "breached" if out["remaining_pct"] < 0 else "at_risk" if out["remaining_pct"] < AT_RISK_PCT else "ok"
    return out


def server_uptime_pg(db: Session, table: str, hours: int) -> float | None:
    """Uptime % of a server from its metric rows (PostgreSQL)."""
    from psycopg2.extras import RealDictCursor  # noqa: PLC0415
    from app.services import metrics as m  # noqa: PLC0415
    if db.get_bind().dialect.name != "postgresql":
        return None
    try:
        with db.begin_nested():       # a savepoint: a failure here must not undo the caller's work (e.g. a new SLO)
            cur = db.connection().connection.cursor(cursor_factory=RealDictCursor)
            return m.uptime_timeline(cur, table, hours).get("uptime_pct")
    except Exception:                 # e.g. the server's metric table is gone
        return None


def endpoint_availability(db: Session, check_id: int, since: datetime) -> float | None:
    total, ok = db.execute(select(func.count(EndpointCheckResult.id),
                                  func.sum(func.cast(EndpointCheckResult.ok, EndpointCheckResult.id.type)))
                           .where(EndpointCheckResult.check_id == check_id, EndpointCheckResult.ts >= since)).one()
    return round(100.0 * (ok or 0) / total, 3) if total else None


def backup_success(db: Session, job_id: int, since: datetime) -> float | None:
    rows = db.execute(select(BackupRun.status, func.count()).where(
        BackupRun.job_id == job_id, BackupRun.ts >= since, BackupRun.kind == "backup",
        BackupRun.status.in_(("ok", "fail"))).group_by(BackupRun.status)).all()
    counts = dict(rows)
    total = sum(counts.values())
    return round(100.0 * counts.get("ok", 0) / total, 3) if total else None


def subject_name(db: Session, s: SloTarget) -> str:
    if s.kind == "endpoint" and s.target.isdigit():
        c = db.get(EndpointCheck, int(s.target))
        return c.name if c else f"check #{s.target} (deleted)"
    if s.kind == "backup" and s.target.isdigit():
        j = db.get(BackupJob, int(s.target))
        return j.name if j else f"backup #{s.target} (deleted)"
    return s.target


def evaluate(db: Session, s: SloTarget, now: datetime | None = None, server_uptime=server_uptime_pg) -> dict:
    now = now or utcnow()
    since = now - timedelta(days=s.window_days)
    if s.kind == "server":
        actual = server_uptime(db, s.target, s.window_days * 24)
    elif s.kind == "endpoint":
        actual = endpoint_availability(db, int(s.target), since) if s.target.isdigit() else None
    else:
        actual = backup_success(db, int(s.target), since) if s.target.isdigit() else None
    b = budget(s.objective_pct, actual, s.window_days)
    s.actual_pct, s.budget_remaining_pct, s.evaluated_at = actual, b["remaining_pct"], now
    return {"actual_pct": actual, **b}


def out(db: Session, s: SloTarget, ev: dict) -> dict:
    return {"id": s.id, "name": s.name, "kind": s.kind, "target": s.target, "subject": subject_name(db, s),
            "objective_pct": s.objective_pct, "window_days": s.window_days,
            "evaluated_at": s.evaluated_at.isoformat() if s.evaluated_at else None, **ev}
