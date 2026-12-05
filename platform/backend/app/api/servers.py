"""
Servers API (M2), ported from the legacy blueprints/servers.py.

  GET  /api/servers                         list + latest CPU/RAM/disk/PM2 per server
  GET  /api/servers/{t}                     registry info
  GET  /api/servers/{t}/live                latest snapshot + rates
  GET  /api/servers/{t}/metric-history      bucketed trend (?metric=&hours= | &start=&end=; &format=csv)
  GET  /api/servers/{t}/uptime              online/offline timeline (?hours=)
  GET  /api/servers/{t}/gpu-history         per-GPU load history + stats (?minutes=)
  GET  /api/servers/{t}/disk-forecast       disk-full prediction per partition
  GET  /api/servers/disk-forecast           the same for every server you can see
  GET  /api/servers/apps                    PM2 / Docker / services of every server you can see
  GET  /api/servers/{t}/alerts              alert log page (?offset=&limit=)
  POST /api/servers/{t}/toggle-alerts       mute / unmute alert emails (admin)
  PUT  /api/servers/{t}                     rename, location, organization, department (admin)
  POST /api/servers/bulk-group              set organization / department of many servers (admin)
  DELETE /api/servers/{t}?confirm=<name>    delete the server and all its data (admin)

Access: admins see every server; other users need can_view_servers and see
only the servers listed for them in user_server_access (same as legacy).
"""
import csv
import io
import re
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field
from psycopg2 import sql
from psycopg2.extras import RealDictCursor
from sqlalchemy import bindparam, text
from sqlalchemy.orm import Session

from app.api.deps import current_user, require_admin
from app.core import access
from app.core.access import require_page
from app.core.db import get_db
from app.models.user import User
from app.services import forecast as fc
from app.services import metrics as m

router = APIRouter(prefix="/servers", tags=["servers"])

_REGISTRY_COLS = ("system_name, location, table_name, os_type, hostname, public_ip, "
                  "registered_at, last_seen, status, alerts_enabled, organization, department")


def servers_user(user: User = Depends(current_user)) -> User:
    if not (user.is_admin or user.can_view_servers):
        raise HTTPException(403, "You don't have access to servers")
    return user


def allowed_tables(db: Session, user: User) -> set[str] | None:
    """None = every server (admin)."""
    if user.is_admin:
        return None
    rows = db.execute(text("SELECT table_name FROM user_server_access WHERE user_id = :u"), {"u": user.id})
    out = {r[0] for r in rows}
    orgs, depts = access.org_scope(user), access.dept_scope(user)
    if orgs or depts:
        # Every server in the organizations / departments given to this user.
        try:
            with db.begin_nested():
                for r in db.execute(text("SELECT table_name, organization, department FROM machine_registry")):
                    if (r[1] and r[1] in orgs) or (r[2] and r[2] in depts):
                        out.add(r[0])
        except Exception:                      # columns not there yet (old database)
            pass
    return out


def check_access(db: Session, user: User, table_name: str) -> None:
    if not m.TABLE_RE.match(table_name):
        raise HTTPException(404, "Server not found")
    allowed = allowed_tables(db, user)
    if allowed is not None and table_name not in allowed:
        raise HTTPException(403, "You don't have access to this server")


def raw_cursor(db: Session):
    """psycopg2 dict cursor on the request's transaction (for dynamic machine_* tables)."""
    return db.connection().connection.cursor(cursor_factory=RealDictCursor)


def _iso(v):
    return v.isoformat() if isinstance(v, datetime) else v


def _registry_row(cur, table_name: str) -> dict:
    cur.execute(f"SELECT {_REGISTRY_COLS} FROM machine_registry WHERE table_name = %s", (table_name,))
    row = cur.fetchone()
    if not row:
        raise HTTPException(404, "Server not found")
    return {**{k: _iso(v) for k, v in row.items()}, "status": m.effective_status(row["last_seen"])}


@router.get("")
def list_servers(db: Session = Depends(get_db), user: User = Depends(servers_user)):
    allowed = allowed_tables(db, user)
    cur = raw_cursor(db)
    cur.execute("SELECT alert_type, threshold FROM alert_config")
    th = {r["alert_type"]: r["threshold"] for r in cur.fetchall()}
    thresholds = {"cpu": th.get("cpu") or 90, "ram": th.get("ram") or 90, "disk": th.get("disk") or 85}

    if allowed is not None and not allowed:
        return {"servers": [], "thresholds": thresholds, "can_manage": user.is_admin}
    if allowed is None:
        cur.execute(f"SELECT {_REGISTRY_COLS} FROM machine_registry ORDER BY system_name, location")
    else:
        cur.execute(f"SELECT {_REGISTRY_COLS} FROM machine_registry WHERE table_name = ANY(%s) "
                    "ORDER BY system_name, location", (list(allowed),))
    servers = [{**{k: _iso(v) for k, v in r.items()}, "status": m.effective_status(r["last_seen"])}
               for r in cur.fetchall()]

    for s in servers:
        s.update(cpu=None, ram=None, disk=None, pm2=None, hot=False)
        if not m.TABLE_RE.match(s["table_name"] or ""):
            continue
        # A broken or missing machine table only blanks that row's meters.
        cur.execute("SAVEPOINT srv")
        try:
            cur.execute(sql.SQL(
                "SELECT cpu_percent, ram_percent, disk_partitions, "
                "to_jsonb(t)->'pm2_processes' AS pm2 FROM {} t ORDER BY ts DESC LIMIT 1"
            ).format(sql.Identifier(s["table_name"])))
            row = cur.fetchone()
            cur.execute("RELEASE SAVEPOINT srv")
        except Exception:
            cur.execute("ROLLBACK TO SAVEPOINT srv")
            continue
        if not row:
            continue
        s["cpu"] = round(m.num(row["cpu_percent"]) or 0.0, 1)
        s["ram"] = round(m.num(row["ram_percent"]) or 0.0, 1)
        s["disk"] = m.fullest_disk_pct(row.get("disk_partitions"))
        s["pm2"] = m.pm2_summary(m.parse_pm2(row.get("pm2")))
        s["hot"] = ((s["cpu"] or 0) >= thresholds["cpu"] or (s["ram"] or 0) >= thresholds["ram"]
                    or (s["disk"] or 0) >= thresholds["disk"])
    return {"servers": servers, "thresholds": thresholds, "can_manage": user.is_admin}


@router.get("/disk-forecast", dependencies=[Depends(require_page("capacity"))])
def fleet_disk_forecast(db: Session = Depends(get_db), user: User = Depends(servers_user)):
    allowed = allowed_tables(db, user)
    cur = raw_cursor(db)
    cur.execute("SELECT system_name, location, table_name, last_seen FROM machine_registry "
                "ORDER BY system_name, location")
    rows = [r for r in cur.fetchall() if m.TABLE_RE.match(r["table_name"] or "")
            and (allowed is None or r["table_name"] in allowed)]
    out = []
    for r in rows:
        cur.execute("SAVEPOINT fc")
        try:
            parts = fc.cached_server_forecast(cur, r["table_name"])     # shared with the incident engine
            cur.execute("RELEASE SAVEPOINT fc")
        except Exception:                    # missing / broken machine table
            cur.execute("ROLLBACK TO SAVEPOINT fc")
            continue
        status = m.effective_status(r["last_seen"])
        for p in parts:
            out.append({**p, "table_name": r["table_name"], "system_name": r["system_name"],
                        "location": r["location"], "server_status": status})
    order = {"full": 0, "growing": 1, "stable": 2, "learning": 3}
    out.sort(key=lambda f: (order[f["status"]], f["days_to_full"] if f["days_to_full"] is not None else 1e9,
                            f["system_name"] or "", f["mountpoint"]))
    return {"partitions": out, "window_days": fc.FORECAST_DAYS}


@router.get("/apps", dependencies=[Depends(require_page("apps"))])
def fleet_apps(db: Session = Depends(get_db), user: User = Depends(servers_user)):
    """Latest PM2 processes, top processes, Docker containers and services of every server you can see."""
    allowed = allowed_tables(db, user)
    cur = raw_cursor(db)
    cur.execute("SELECT system_name, location, table_name, last_seen FROM machine_registry "
                "ORDER BY system_name, location")
    out = []
    for r in cur.fetchall():
        t = r["table_name"] or ""
        if not m.TABLE_RE.match(t) or (allowed is not None and t not in allowed):
            continue
        item = {"table_name": t, "system_name": r["system_name"], "location": r["location"],
                "status": m.effective_status(r["last_seen"]), "last_seen": _iso(r["last_seen"]),
                "pm2": [], "pm2_at": None, "processes": [], "docker": None, "services": None, "apps_at": None}
        cur.execute("SAVEPOINT apps")
        try:
            cur.execute(sql.SQL("SELECT ts, to_jsonb(t)->'pm2_processes' AS pm2, top_processes FROM {} t "
                                "ORDER BY ts DESC LIMIT 1").format(sql.Identifier(t)))
            row = cur.fetchone()
            if row:
                item["pm2"], item["pm2_at"] = m.parse_pm2(row["pm2"]), _iso(row["ts"])
                procs = [p for p in m.json_list(row["top_processes"])
                         if p.get("pid") not in (0, None) and p.get("name") != "System Idle Process"]
                procs.sort(key=lambda p: -(m.num(p.get("cpu_percent")) or 0))
                item["processes"] = procs[:15]
            item.update(_apps_snapshot(cur, t))
            cur.execute("RELEASE SAVEPOINT apps")
        except Exception:                    # missing / broken machine table
            cur.execute("ROLLBACK TO SAVEPOINT apps")
        out.append(item)
    return {"servers": out}


@router.get("/{table_name}/disk-forecast", dependencies=[Depends(require_page("capacity"))])
def disk_forecast(table_name: str, db: Session = Depends(get_db), user: User = Depends(servers_user)):
    check_access(db, user, table_name)
    cur = raw_cursor(db)
    _registry_row(cur, table_name)
    return {"partitions": fc.server_forecast(cur, table_name, with_points=True), "window_days": fc.FORECAST_DAYS}


@router.get("/{table_name}")
def server_info(table_name: str, db: Session = Depends(get_db), user: User = Depends(servers_user)):
    check_access(db, user, table_name)
    cur = raw_cursor(db)
    info = _registry_row(cur, table_name)
    info["os_version"] = None
    cur.execute("SAVEPOINT info")
    try:
        cur.execute(sql.SQL("SELECT os_version FROM {} ORDER BY ts DESC LIMIT 1").format(sql.Identifier(table_name)))
        row = cur.fetchone()
        info["os_version"] = row["os_version"] if row else None
        cur.execute("RELEASE SAVEPOINT info")
    except Exception:          # older machine tables have no os_version column
        cur.execute("ROLLBACK TO SAVEPOINT info")
    return {"server": info, "thresholds": m.ANALYTICS_THRESHOLDS, "can_manage": user.is_admin}


@router.get("/{table_name}/gpu-history")
def gpu_history(table_name: str, minutes: int = Query(60, ge=5, le=10080), db: Session = Depends(get_db),
                user: User = Depends(servers_user)):
    check_access(db, user, table_name)
    cur = raw_cursor(db)
    _registry_row(cur, table_name)
    return m.gpu_history(cur, table_name, minutes)


@router.get("/{table_name}/live")
def live(table_name: str, db: Session = Depends(get_db), user: User = Depends(servers_user)):
    check_access(db, user, table_name)
    cur = raw_cursor(db)
    reg = _registry_row(cur, table_name)
    cur.execute(sql.SQL("""
        SELECT ts, cpu_percent, ram_percent, swap_percent, swap_used_gb, swap_total_gb,
               net_bytes_sent, net_bytes_recv, cpu_temp, cpu_freq_mhz,
               ram_used_gb, ram_total_gb, uptime_seconds, net_packets_sent, net_packets_recv,
               disk_partitions, gpu_info, top_processes, cpu_per_core, disk_io,
               to_jsonb(t)->'pm2_processes' AS pm2_processes, to_jsonb(t)->'system_info' AS system_info
        FROM {} t ORDER BY ts DESC LIMIT 2
    """).format(sql.Identifier(table_name)))
    snap = m.live_snapshot(cur.fetchall())
    snap.update(status=reg["status"], last_seen=reg["last_seen"], **_apps_snapshot(cur, table_name))
    return snap


def _apps_snapshot(cur, table_name: str) -> dict:
    """Latest Docker / services lists (agents send them about once a minute)."""
    cur.execute("""SELECT column_name FROM information_schema.columns
                   WHERE table_name = %s AND column_name IN ('docker_info', 'services_info')""", (table_name,))
    if len(cur.fetchall()) < 2:                     # table not written by a newer ingest API yet
        return {"docker": None, "services": None, "apps_at": None}
    cur.execute(sql.SQL("""
        SELECT ts, docker_info, services_info FROM {}
        WHERE ts > NOW() - INTERVAL '15 minutes' AND (docker_info IS NOT NULL OR services_info IS NOT NULL)
        ORDER BY ts DESC LIMIT 1
    """).format(sql.Identifier(table_name)))
    row = cur.fetchone()
    if not row:
        return {"docker": None, "services": None, "apps_at": None}
    return {"docker": m.as_json(row["docker_info"]), "services": m.as_json(row["services_info"]),
            "apps_at": row["ts"].isoformat() if row["ts"] else None}


def _parse_instant(v: str):
    try:
        dt = datetime.fromisoformat(v.strip().replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


@router.get("/{table_name}/metric-history")
def metric_history(
    table_name: str,
    metric: str,
    hours: int = Query(1),
    start: str | None = None,
    end: str | None = None,
    mount: str = Query("/", max_length=255),
    core: int = Query(0, ge=0, le=4095),
    format: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(servers_user),
):
    check_access(db, user, table_name)
    if metric not in m.GAUGE_METRICS and metric not in m.RATE_METRICS:
        raise HTTPException(400, "Unknown metric.")
    s = e = None
    if start or end:
        s, e = _parse_instant(start or ""), _parse_instant(end or "")
        if s is None or e is None:
            raise HTTPException(400, "Invalid date range.")
        if e - s < 60 or e - s > m.HISTORY_MAX_DAYS * 86400:
            raise HTTPException(400, f"Range must be between 1 minute and {m.HISTORY_MAX_DAYS} days.")
    hours = max(1, min(hours, m.UPTIME_MAX_HOURS))
    cur = raw_cursor(db)
    _registry_row(cur, table_name)
    d = m.metric_history(cur, table_name, metric, s, e, hours, mount, core)
    if format == "csv":
        return _csv(d, table_name)
    return d


def _csv(d: dict, table_name: str) -> Response:
    buf = io.StringIO()
    w = csv.writer(buf)
    metric = d["metric"]
    if metric in m.RATE_METRICS:
        a, b = m.RATE_METRICS[metric]["cols"]
        w.writerow(["time_utc", a + "_avg", a + "_max", b + "_avg", b + "_max"])
        keys = ("a", "a_max", "b", "b_max")
    else:
        w.writerow(["time_utc", metric + "_avg", metric + "_min", metric + "_max"])
        keys = ("avg", "min", "max")
    for p in d["points"]:
        if all(p[k] is None for k in keys):
            continue
        w.writerow([datetime.fromtimestamp(p["t"], timezone.utc).strftime("%Y-%m-%d %H:%M:%S")]
                   + [p[k] for k in keys])
    name = f"{table_name.removeprefix('machine_')}_{metric}_{datetime.now():%Y%m%d_%H%M}.csv"
    return Response(buf.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/{table_name}/uptime")
def uptime(table_name: str, hours: int = Query(24), db: Session = Depends(get_db),
           user: User = Depends(servers_user)):
    check_access(db, user, table_name)
    cur = raw_cursor(db)
    _registry_row(cur, table_name)
    return m.uptime_timeline(cur, table_name, max(1, min(hours, m.UPTIME_MAX_HOURS)))


@router.get("/{table_name}/alerts")
def alert_log(table_name: str, offset: int = Query(0, ge=0), limit: int = Query(10, ge=1, le=100),
              db: Session = Depends(get_db), user: User = Depends(servers_user)):
    check_access(db, user, table_name)
    cur = raw_cursor(db)
    reg = _registry_row(cur, table_name)
    key = f"{reg['system_name']}@{reg['location']}"
    cur.execute("SELECT COUNT(*) AS n FROM alert_log WHERE machine_key = %s", (key,))
    total = cur.fetchone()["n"]
    cur.execute("""SELECT alert_type, subject, sent_at, success FROM alert_log
                   WHERE machine_key = %s ORDER BY sent_at DESC LIMIT %s OFFSET %s""", (key, limit, offset))
    return {"total": total, "offset": offset, "limit": limit,
            "alerts": [{k: _iso(v) for k, v in r.items()} for r in cur.fetchall()]}


class ServerEdit(BaseModel):
    system_name: str = Field(min_length=1, max_length=60)
    location: str = Field(min_length=1, max_length=60)
    organization: str | None = Field(default=None, max_length=80)     # None = leave as it is
    department: str | None = Field(default=None, max_length=80)


class BulkGroup(BaseModel):
    tables: list[str] = Field(min_length=1, max_length=1000)
    organization: str | None = Field(default=None, max_length=80)     # None = leave as it is, "" = clear
    department: str | None = Field(default=None, max_length=80)


_GROUP_RE = re.compile(r"^[A-Za-z0-9 ._@()&/,'\-]{0,80}$")


def _group_value(label: str, v: str | None) -> str | None:
    if v is None:
        return None
    v = " ".join(v.split())
    if not _GROUP_RE.match(v):
        raise HTTPException(422, f"{label}: use letters, numbers, spaces and . _ - @ ( ) & / , ' only.")
    return v


_LABEL_RE = re.compile(r"^[A-Za-z0-9 ._@()\-]{1,60}$")


@router.put("/{table_name}")
def edit_server(table_name: str, body: ServerEdit, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Rename how a server is shown. Its agent keeps reporting into the same table: the
    ingest API never overwrites the name on re-registration."""
    check_access(db, user, table_name)
    name, loc = body.system_name.strip(), body.location.strip()
    for label, v in (("Name", name), ("Location", loc)):
        if not _LABEL_RE.match(v):
            raise HTTPException(422, f"{label}: use letters, numbers, spaces and . _ - @ ( ) only.")
    org, dept = _group_value("Organization", body.organization), _group_value("Department", body.department)
    cur = raw_cursor(db)
    old = _registry_row(cur, table_name)
    cur.execute("UPDATE machine_registry SET system_name = %s, location = %s, organization = COALESCE(%s, organization), "
                "department = COALESCE(%s, department) WHERE table_name = %s", (name, loc, org, dept, table_name))
    # Keep the server's alert history attached (the legacy alert log is keyed by name@location).
    old_key, new_key = f"{old['system_name']}@{old['location']}", f"{name}@{loc}"
    if old_key != new_key:
        cur.execute("SAVEPOINT ak")
        try:
            cur.execute("UPDATE alert_log SET machine_key = %s WHERE machine_key = %s", (new_key, old_key))
            cur.execute("RELEASE SAVEPOINT ak")
        except Exception:
            cur.execute("ROLLBACK TO SAVEPOINT ak")
    return {"server": {**old, "system_name": name, "location": loc,
                       "organization": old.get("organization") if org is None else org,
                       "department": old.get("department") if dept is None else dept}}


@router.post("/bulk-group")
def bulk_group(body: BulkGroup, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Set the organization and / or department of several servers at once."""
    org, dept = _group_value("Organization", body.organization), _group_value("Department", body.department)
    if org is None and dept is None:
        raise HTTPException(422, "Choose an organization or a department to set.")
    tables = [t for t in dict.fromkeys(body.tables) if m.TABLE_RE.match(t)]
    res = db.execute(text("UPDATE machine_registry SET organization = COALESCE(:o, organization), "
                          "department = COALESCE(:d, department) WHERE table_name IN :t")
                     .bindparams(bindparam("t", expanding=True)), {"o": org, "d": dept, "t": tables})
    return {"updated": res.rowcount or 0}


# Rows about one server in other tables (legacy and platform); missing tables are skipped.
_SERVER_REFS = (("user_server_access", "table_name"), ("machine_alert_overrides", "table_name"),
                ("log_entries", "server_table"), ("automation_rules", "table_name"), ("automation_actions", "table_name"),
                ("maintenance_windows", "server_table"))


@router.delete("/{table_name}")
def delete_server(table_name: str, confirm: str = Query(..., max_length=60), db: Session = Depends(get_db),
                  user: User = Depends(require_admin)):
    """Delete a server and ALL its data (metrics, logs, access, overrides, automation).
    `confirm` must be the server's current name. A still-running agent registers again
    as a new server, so uninstall the agent first to remove a server for good."""
    check_access(db, user, table_name)
    cur = raw_cursor(db)
    reg = _registry_row(cur, table_name)
    if confirm.strip() != (reg["system_name"] or ""):
        raise HTTPException(422, "Type the server's name exactly to confirm.")
    removed = {}
    for tbl, col in _SERVER_REFS:
        cur.execute("SAVEPOINT ref")
        try:
            cur.execute(sql.SQL("DELETE FROM {} WHERE {} = %s").format(sql.Identifier(tbl), sql.Identifier(col)), (table_name,))
            removed[tbl] = cur.rowcount
            cur.execute("RELEASE SAVEPOINT ref")
        except Exception:
            cur.execute("ROLLBACK TO SAVEPOINT ref")
    cur.execute("DELETE FROM machine_registry WHERE table_name = %s", (table_name,))
    cur.execute(sql.SQL("DROP TABLE IF EXISTS {}").format(sql.Identifier(table_name)))
    return {"deleted": table_name, "name": reg["system_name"], "removed": removed}


@router.post("/{table_name}/toggle-alerts")
def toggle_alerts(table_name: str, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    check_access(db, user, table_name)
    cur = raw_cursor(db)
    cur.execute("""UPDATE machine_registry SET alerts_enabled = NOT alerts_enabled
                   WHERE table_name = %s RETURNING alerts_enabled""", (table_name,))
    row = cur.fetchone()
    if not row:
        raise HTTPException(404, "Server not found")
    return {"alerts_enabled": row["alerts_enabled"]}
