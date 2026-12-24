"""
Home dashboard (GET /api/home): everything the landing page shows, scoped to
what the signed-in user may see.

  servers    counts, fleet averages, servers needing attention, recently seen
  dvr        DVR counts (DVR permission + hospital access)
  dbmon      DB feed health (DB Monitor permission)
  incidents  active counts + opened per day for the last 14 days
"""
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends
from psycopg2 import sql
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import current_user
from app.api.dvr import allowed_hospitals
from app.api.incidents import visible
from app.api.servers import allowed_tables, raw_cursor
from app.core.access import pages_of
from app.core.db import get_db
from app.models.incident import SEVERITIES, Incident
from app.models.user import User
from app.services import metrics as m

router = APIRouter(prefix="/home", tags=["home"])
TREND_DAYS = 14


def _iso(v):
    return v.isoformat() if isinstance(v, datetime) else v


def _servers(db: Session, user: User, cur) -> dict | None:
    if not (user.is_admin or user.can_view_servers):
        return None
    allowed = allowed_tables(db, user)
    cur.execute("SELECT alert_type, threshold FROM alert_config")
    th = {r["alert_type"]: r["threshold"] for r in cur.fetchall()}
    limits = {"cpu": th.get("cpu") or 90, "ram": th.get("ram") or 90, "disk": th.get("disk") or 85}
    cur.execute("""SELECT table_name, system_name, location, status, last_seen, os_type, report_interval
                   FROM machine_registry ORDER BY last_seen DESC NULLS LAST""")
    rows = [{**r, "status": m.status_of(r)} for r in cur.fetchall()
            if allowed is None or r["table_name"] in allowed]

    fleet, attention = [], []
    for r in rows:
        item = {"table_name": r["table_name"], "name": r["system_name"], "location": r["location"],
                "status": r["status"], "last_seen": _iso(r["last_seen"]), "os_type": r["os_type"],
                "cpu": None, "ram": None, "disk": None}
        if r["status"] == "online" and m.TABLE_RE.match(r["table_name"] or ""):
            cur.execute("SAVEPOINT home")
            try:
                cur.execute(sql.SQL("SELECT cpu_percent, ram_percent, disk_partitions FROM {} ORDER BY ts DESC LIMIT 1")
                            .format(sql.Identifier(r["table_name"])))
                last = cur.fetchone()
                cur.execute("RELEASE SAVEPOINT home")
            except Exception:
                cur.execute("ROLLBACK TO SAVEPOINT home")
                last = None
            if last:
                item.update(cpu=round(m.num(last["cpu_percent"]) or 0, 1), ram=round(m.num(last["ram_percent"]) or 0, 1),
                            disk=m.fullest_disk_pct(last["disk_partitions"]))
                fleet.append(item)
        item["peak"] = max([v for v in (item["cpu"], item["ram"], item["disk"]) if v is not None], default=None)
        reasons = []
        if r["status"] != "online":
            reasons.append("offline")
        for k in ("cpu", "ram", "disk"):
            if item[k] is not None and item[k] >= limits[k]:
                reasons.append(f"{k} {item[k]:.0f}%")
        if reasons:
            attention.append({**item, "reasons": reasons})

    def avg(k):
        vals = [f[k] for f in fleet if f[k] is not None]
        return round(sum(vals) / len(vals), 1) if vals else None

    online = sum(1 for r in rows if r["status"] == "online")
    busiest = sorted(fleet, key=lambda f: -(f["peak"] or 0))[:6]
    attention.sort(key=lambda a: (a["status"] == "online", -(a["peak"] or 0)))
    return {"total": len(rows), "online": online, "offline": len(rows) - online, "limits": limits,
            "avg": {"cpu": avg("cpu"), "ram": avg("ram"), "disk": avg("disk")},
            "attention": attention[:8], "busiest": busiest,
            "recent": [{"table_name": r["table_name"], "name": r["system_name"], "location": r["location"],
                        "status": r["status"], "last_seen": _iso(r["last_seen"]), "os_type": r["os_type"]}
                       for r in rows[:6]]}


def _dvr(db: Session, user: User, cur) -> dict | None:
    if not (user.is_admin or user.can_view_dvr):
        return None
    allowed = allowed_hospitals(db, user)
    if allowed is not None and not allowed:
        return {"total": 0, "online": 0, "offline": 0, "hospitals": 0}
    cur.execute("""SELECT l.hospital_id, d.status FROM dvr_devices d JOIN dvr_locations l ON l.id = d.location_id""")
    devs = [r for r in cur.fetchall() if allowed is None or r["hospital_id"] in allowed]
    return {"total": len(devs), "online": sum(d["status"] == "online" for d in devs),
            "offline": sum(d["status"] == "offline" for d in devs), "hospitals": len({d["hospital_id"] for d in devs})}


def _dbmon(user: User, cur) -> dict | None:
    if not (user.is_admin or user.can_view_dbmon):
        return None
    cur.execute("SELECT monitoring, last_check FROM dbmon_watches")
    out = {"total": 0, "live": 0, "stopped": 0, "paused": 0, "rows_per_min": 0}
    for w in cur.fetchall():
        out["total"] += 1
        chk = m.as_json(w["last_check"]) or {}
        if not w["monitoring"]:
            out["paused"] += 1
        elif chk.get("error") or chk.get("is_dead"):
            out["stopped"] += 1
        elif chk:
            out["live"] += 1
        out["rows_per_min"] += int(chk.get("rows_last_1min") or 0)
    return out


def _incidents(db: Session, user: User) -> dict:
    since = (datetime.now(timezone.utc) - timedelta(days=TREND_DAYS - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
    f = visible(db, user)
    q = select(Incident.opened_at, Incident.severity, Incident.status).where(Incident.opened_at >= since)
    active_q = select(Incident.severity).where(Incident.status != "resolved")
    if f is not None:
        q, active_q = q.where(f), active_q.where(f)
    days = [(since + timedelta(days=i)).date() for i in range(TREND_DAYS)]
    trend = {s: [0] * TREND_DAYS for s in SEVERITIES}
    for opened, sev, _ in db.execute(q):
        opened = opened if opened.tzinfo else opened.replace(tzinfo=timezone.utc)
        i = (opened.astimezone(timezone.utc).date() - days[0]).days      # same (UTC) days as `since` and `days`
        if 0 <= i < TREND_DAYS and sev in trend:
            trend[sev][i] += 1
    active = [r[0] for r in db.execute(active_q)]
    return {"days": [d.isoformat() for d in days], "trend": trend,
            "active": len(active), "by_severity": {s: active.count(s) for s in SEVERITIES}}


@router.get("")
def home(db: Session = Depends(get_db), user: User = Depends(current_user)):
    cur = raw_cursor(db)
    out = {"servers": _servers(db, user, cur),
           "incidents": _incidents(db, user) if "incidents" in pages_of(user) else None}
    for key, fn in (("dvr", lambda: _dvr(db, user, cur)), ("dbmon", lambda: _dbmon(user, cur))):
        cur.execute("SAVEPOINT home_part")
        try:
            out[key] = fn()
            cur.execute("RELEASE SAVEPOINT home_part")
        except Exception:          # tables of an unused module may not exist yet
            cur.execute("ROLLBACK TO SAVEPOINT home_part")
            out[key] = None
    return out
