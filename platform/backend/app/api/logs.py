"""
Logs collected by the agents (Insights → Logs).

  GET /api/logs           entries, newest first (?server=&level=&source=&q=&hours= | &start=&end=; &before_id=&limit=)
  GET /api/logs/summary   counts per level / server / program and a timeline for the same filters

`level` is a minimum: level=error returns error, critical, alert and emergency.
Same access rules as Servers: admins see every server, other users only the
servers assigned to them.
"""
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import Integer, and_, cast, func, or_, select, text
from sqlalchemy.orm import Session

from app.api.servers import allowed_tables, servers_user
from app.core.access import require_page
from app.core.db import get_db
from app.models.log import ERROR_LEVELS, LOG_LEVELS, LOG_RANK, LogEntry
from app.models.user import User
from app.services.metrics import TABLE_RE

router = APIRouter(prefix="/logs", tags=["logs"], dependencies=[Depends(require_page("logs"))])

MAX_HOURS = 24 * 93
TIMELINE_POINTS = 96


def _instant(v: str | None):
    if not v:
        return None
    try:
        dt = datetime.fromisoformat(v.strip().replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(400, "Invalid date.")
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _filters(db: Session, user: User, server, level, source, q, hours, start, end):
    """WHERE clauses + window. Raises 403 for a server the user can't see."""
    allowed = allowed_tables(db, user)
    if level not in LOG_RANK:
        raise HTTPException(400, "Unknown level.")
    s, e = _instant(start), _instant(end)
    now = datetime.now(timezone.utc)
    if s or e:
        e = e or now
        s = s or e - timedelta(hours=24)
        if e <= s or (e - s).total_seconds() > MAX_HOURS * 3600:
            raise HTTPException(400, f"Range must be under {MAX_HOURS // 24} days.")
    else:
        e, s = now, now - timedelta(hours=max(1, min(hours, MAX_HOURS)))
    where = [LogEntry.ts > s, LogEntry.ts <= e,
             LogEntry.level.in_([lv for lv in LOG_LEVELS if LOG_RANK[lv] <= LOG_RANK[level]])]
    if server:
        if not TABLE_RE.match(server):
            raise HTTPException(404, "Server not found")
        if allowed is not None and server not in allowed:
            raise HTTPException(403, "You don't have access to this server")
        where.append(LogEntry.server_table == server)
    elif allowed is not None:
        where.append(LogEntry.server_table.in_(list(allowed) or [""]))
    if source:
        where.append(or_(LogEntry.source == source, LogEntry.app == source))
    if q and q.strip():
        term = q.strip()[:200].replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        where.append(or_(LogEntry.message.ilike(f"%{term}%", escape="\\"), LogEntry.app.ilike(f"%{term}%", escape="\\")))
    return where, s, e


def _iso(v):
    if isinstance(v, datetime):
        return (v if v.tzinfo else v.replace(tzinfo=timezone.utc)).isoformat()
    return v


def _server_names(db: Session) -> dict[str, dict]:
    rows = db.execute(text("SELECT table_name, system_name, location FROM machine_registry")).mappings()
    return {r["table_name"]: {"system_name": r["system_name"], "location": r["location"]} for r in rows}


@router.get("")
def list_logs(
    server: str | None = None, level: str = "warning", source: str | None = None, q: str | None = None,
    hours: int = Query(24, ge=1), start: str | None = None, end: str | None = None,
    before_id: int | None = Query(None, ge=1), before_ts: str | None = None, limit: int = Query(100, ge=1, le=500),
    db: Session = Depends(get_db), user: User = Depends(servers_user),
):
    where, _, _ = _filters(db, user, server, level, source, q, hours, start, end)
    if before_id and before_ts:
        # Keyset on the sort order (ts, id): entries sent late (backfill, resent queue) have newer ids
        # but older times, so paging on id alone would skip them.
        try:
            t = datetime.fromisoformat(before_ts.replace("Z", "+00:00"))
        except ValueError:
            raise HTTPException(422, "before_ts isn't a date/time")
        where.append(or_(LogEntry.ts < t, and_(LogEntry.ts == t, LogEntry.id < before_id)))
    elif before_id:
        where.append(LogEntry.id < before_id)
    rows = db.scalars(select(LogEntry).where(and_(*where)).order_by(LogEntry.ts.desc(), LogEntry.id.desc())
                      .limit(limit + 1)).all()
    names = _server_names(db)
    out = [{"id": r.id, "ts": _iso(r.ts), "server_table": r.server_table,
            "server": names.get(r.server_table, {}).get("system_name") or r.server_table,
            "location": names.get(r.server_table, {}).get("location"),
            "source": r.source, "app": r.app, "level": r.level, "message": r.message} for r in rows[:limit]]
    return {"entries": out, "has_more": len(rows) > limit}


@router.get("/summary")
def summary(
    server: str | None = None, level: str = "warning", source: str | None = None, q: str | None = None,
    hours: int = Query(24, ge=1), start: str | None = None, end: str | None = None,
    db: Session = Depends(get_db), user: User = Depends(servers_user),
):
    where, s, e = _filters(db, user, server, level, source, q, hours, start, end)
    cond = and_(*where)
    by_level = {lv: n for lv, n in db.execute(select(LogEntry.level, func.count()).where(cond).group_by(LogEntry.level))}
    names = _server_names(db)
    err = LogEntry.level.in_(ERROR_LEVELS)
    by_server = _by_server(db, cond, names)
    by_app = [{"app": a or "(unknown)", "total": n} for a, n in db.execute(
        select(LogEntry.app, func.count()).where(cond).group_by(LogEntry.app).order_by(func.count().desc()).limit(15))]

    # Timeline: errors vs warnings per bucket.
    span = (e - s).total_seconds()
    bucket = max(60, int(span // TIMELINE_POINTS))
    counts: dict[int, dict] = {}
    if db.bind.dialect.name == "postgresql":
        bucket_expr = func.floor(func.extract("epoch", LogEntry.ts) / bucket)
    else:
        bucket_expr = cast(func.strftime("%s", LogEntry.ts), Integer) / bucket
    for k, is_err, n in db.execute(select(bucket_expr, err, func.count()).where(cond).group_by(bucket_expr, err)):
        slot = counts.setdefault(int(k), {"errors": 0, "warnings": 0})
        slot["errors" if is_err else "warnings"] += n
    start_k, end_k = int(s.timestamp() // bucket), int(e.timestamp() // bucket)
    timeline = [{"t": k * bucket, **counts.get(k, {"errors": 0, "warnings": 0})} for k in range(start_k, end_k + 1)]

    total = sum(by_level.values())
    return {
        "window_start": _iso(s), "window_end": _iso(e), "bucket_secs": bucket, "total": total,
        "errors": sum(n for lv, n in by_level.items() if lv in ERROR_LEVELS),
        "warnings": by_level.get("warning", 0),
        "by_level": by_level, "by_server": by_server, "by_app": by_app, "timeline": timeline,
        "servers": _visible_servers(db, user, names),
    }


def _by_server(db: Session, cond, names: dict) -> list[dict]:
    err = LogEntry.level.in_(ERROR_LEVELS)
    totals = {t: n for t, n in db.execute(select(LogEntry.server_table, func.count()).where(cond).group_by(LogEntry.server_table))}
    errs = {t: n for t, n in db.execute(select(LogEntry.server_table, func.count()).where(and_(cond, err))
                                        .group_by(LogEntry.server_table))}
    out = [{"server_table": t, "server": names.get(t, {}).get("system_name") or t,
            "location": names.get(t, {}).get("location"), "total": n, "errors": errs.get(t, 0)} for t, n in totals.items()]
    out.sort(key=lambda x: (-x["errors"], -x["total"], x["server"] or ""))
    return out[:50]


def _visible_servers(db: Session, user: User, names: dict) -> list[dict]:
    allowed = allowed_tables(db, user)
    return sorted(({"table_name": t, **v} for t, v in names.items() if allowed is None or t in allowed),
                  key=lambda x: (x["system_name"] or "", x["location"] or ""))
