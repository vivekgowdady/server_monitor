"""
Network topology and fleet analytics.

  GET /api/topology              sites with their servers, DVRs, network devices, VPN tunnels and cloud regions
  GET /api/analytics?days=7|30   per-server averages / peaks / uptime, fleet daily trend, incident statistics
"""
from collections import Counter
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Query
from psycopg2 import sql
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.api.servers import allowed_tables, raw_cursor, servers_user
from app.core.access import require_page
from app.core.db import get_db
from app.models.check import EndpointCheck
from app.models.cloud import CloudAccount, CloudResource
from app.models.incident import RULE_LABELS, Incident
from app.models.user import User
from app.services import metrics as m

router = APIRouter(tags=["insights"])

_CHECK_STATE = {"up": "up", "down": "down", "warning": "warning", "pending": "unknown", "paused": "unknown"}


def _aware(v):
    return v if v is None or v.tzinfo else v.replace(tzinfo=timezone.utc)


@router.get("/topology", dependencies=[Depends(require_page("network"))])
def topology(db: Session = Depends(get_db), user: User = Depends(servers_user)):
    sites: dict[str, dict] = {}

    def site(name: str, kind: str = "site") -> dict:
        name = (name or "").strip() or "Unassigned"
        return sites.setdefault(name, {"name": name, "kind": kind, "nodes": [], "links": []})

    allowed = allowed_tables(db, user)
    for r in db.execute(text("SELECT table_name, system_name, location, last_seen FROM machine_registry")).mappings():
        if allowed is not None and r["table_name"] not in allowed:
            continue
        st = m.effective_status(r["last_seen"])
        site(r["location"])["nodes"].append({"type": "server", "name": r["system_name"], "status": "up" if st == "online" else "down",
                                             "detail": st, "link": f"/servers/{r['table_name']}"})
    if user.is_admin or user.can_view_dvr:
        hids = None
        if not user.is_admin:
            hids = {x[0] for x in db.execute(text("SELECT hospital_id FROM user_hospital_access WHERE user_id = :u"), {"u": user.id})}
        try:
            with db.begin_nested():
                rows = db.execute(text("""SELECT d.name, d.ip, d.status, h.id AS hid, h.name AS hosp, l.name AS loc
                                          FROM dvr_devices d JOIN dvr_locations l ON l.id = d.location_id
                                          JOIN dvr_hospitals h ON h.id = l.hospital_id""")).mappings().all()
        except Exception:
            rows = []
        for d in rows:
            if hids is not None and d["hid"] not in hids:
                continue
            site(d["hosp"])["nodes"].append({"type": "dvr", "name": d["name"], "detail": f"{d['loc']} · {d['ip']}",
                                             "status": {"online": "up", "offline": "down"}.get(d["status"], "unknown"),
                                             "link": f"/dvr/{d['hid']}"})
    for c in db.scalars(select(EndpointCheck).where(EndpointCheck.category.in_(("device", "vpn")))):
        s = site(c.group_name)
        st = _CHECK_STATE.get(c.status, "unknown")
        if c.category == "vpn":
            s["links"].append({"name": c.name, "status": st, "detail": c.last_message, "target": c.target})
        else:
            s["nodes"].append({"type": c.device_type or "device", "name": c.name, "status": st,
                               "detail": f"{c.target} · {c.last_message}".strip(" ·"), "link": "/network/devices"})
    accounts = {a.id: a.name for a in db.scalars(select(CloudAccount))}
    for r in db.scalars(select(CloudResource).where(CloudResource.kind.in_(("ec2", "rds")))):
        st = {"ok": "up", "impaired": "down", "stopped": "warning"}.get(r.health, "unknown")
        site(f"AWS · {accounts.get(r.account_id, '')} · {r.region}", "cloud")["nodes"].append(
            {"type": r.kind, "name": r.name, "status": st, "detail": r.type, "link": "/cloud"})

    out = []
    for s in sites.values():
        states = Counter(n["status"] for n in s["nodes"])
        link_states = Counter(lk["status"] for lk in s["links"])
        if s["links"]:
            uplink = "down" if link_states["down"] == len(s["links"]) else "warning" if link_states["down"] or link_states["warning"] else "up"
        else:
            uplink = "none"
        health = "down" if s["nodes"] and states["down"] == len(s["nodes"]) else \
            "warning" if states["down"] or states["warning"] or uplink in ("down", "warning") else "up" if s["nodes"] else "unknown"
        out.append({**s, "uplink": uplink, "health": health, "counts": dict(states)})
    out.sort(key=lambda s: (s["kind"] == "cloud", {"down": 0, "warning": 1, "up": 2, "unknown": 3}[s["health"]], s["name"].lower()))
    return {"sites": out}


@router.get("/analytics", dependencies=[Depends(require_page("analytics"))])
def analytics(days: int = Query(7, ge=1, le=93), db: Session = Depends(get_db), user: User = Depends(servers_user)):
    now = datetime.now(timezone.utc)
    since = now - timedelta(days=days)
    allowed = allowed_tables(db, user)
    servers, daily = [], {}
    if db.bind.dialect.name == "postgresql":
        cur = raw_cursor(db)
        cur.execute("SELECT table_name, system_name, location FROM machine_registry ORDER BY system_name, location")
        for r in cur.fetchall():
            t = r["table_name"] or ""
            if not m.TABLE_RE.match(t) or (allowed is not None and t not in allowed):
                continue
            cur.execute("SAVEPOINT an")
            try:
                cur.execute(sql.SQL("""SELECT AVG(cpu_percent) AS cpu, MAX(cpu_percent) AS cpu_max, AVG(ram_percent) AS ram,
                                              MAX(ram_percent) AS ram_max, COUNT(*) AS n FROM {} WHERE ts > %s""")
                            .format(sql.Identifier(t)), (since,))
                a = cur.fetchone()
                cur.execute(sql.SQL("""SELECT date_trunc('day', ts) AS d, AVG(cpu_percent) AS cpu, AVG(ram_percent) AS ram
                                       FROM {} WHERE ts > %s GROUP BY 1""").format(sql.Identifier(t)), (since,))
                for d in cur.fetchall():
                    slot = daily.setdefault(d["d"].date().isoformat(), {"cpu": [], "ram": []})
                    if d["cpu"] is not None:
                        slot["cpu"].append(float(d["cpu"]))
                    if d["ram"] is not None:
                        slot["ram"].append(float(d["ram"]))
                up = m.uptime_timeline(cur, t, days * 24)
                cur.execute("RELEASE SAVEPOINT an")
            except Exception:
                cur.execute("ROLLBACK TO SAVEPOINT an")
                continue
            r1 = lambda v: round(float(v), 1) if v is not None else None  # noqa: E731
            servers.append({"table_name": t, "system_name": r["system_name"], "location": r["location"],
                            "cpu_avg": r1(a["cpu"]), "cpu_max": r1(a["cpu_max"]), "ram_avg": r1(a["ram"]), "ram_max": r1(a["ram_max"]),
                            "samples": a["n"], "uptime_pct": up.get("uptime_pct"), "outages": up.get("outages"),
                            "longest_outage_secs": up.get("longest_outage_secs")})
    trend = [{"day": d, "cpu": round(sum(v["cpu"]) / len(v["cpu"]), 1) if v["cpu"] else None,
              "ram": round(sum(v["ram"]) / len(v["ram"]), 1) if v["ram"] else None} for d, v in sorted(daily.items())]

    # Incidents in the window (same visibility as the Incidents page).
    from app.api.incidents import visible  # noqa: PLC0415
    q = select(Incident).where(Incident.opened_at >= since)
    f = visible(db, user)
    if f is not None:
        q = q.where(f)
    incs = db.scalars(q).all()
    per_day = Counter(_aware(i.opened_at).date().isoformat() for i in incs)
    day_list = [(since + timedelta(days=k + 1)).date().isoformat() for k in range(days)]
    acked = [(_aware(i.acknowledged_at) - _aware(i.opened_at)).total_seconds() / 60 for i in incs if i.acknowledged_at]
    fixed = [(_aware(i.resolved_at) - _aware(i.opened_at)).total_seconds() / 60 for i in incs if i.resolved_at]
    by_rule = Counter(i.rule for i in incs)
    noisy = Counter((i.title.split(": ", 1)[-1] if ": " in i.title else i.title) for i in incs)
    return {
        "days": days, "servers": servers, "trend": trend,
        "incidents": {
            "total": len(incs), "per_day": [{"day": d, "count": per_day.get(d, 0)} for d in day_list],
            "by_severity": dict(Counter(i.severity for i in incs)), "by_source": dict(Counter(i.source for i in incs)),
            "by_rule": [{"rule": k, "label": RULE_LABELS.get(k, k), "count": v} for k, v in by_rule.most_common(10)],
            "noisiest": [{"subject": k, "count": v} for k, v in noisy.most_common(10)],
            "mtta_minutes": round(sum(acked) / len(acked), 1) if acked else None,
            "mttr_minutes": round(sum(fixed) / len(fixed), 1) if fixed else None,
            "auto_resolved": sum(1 for i in incs if i.resolved_at and i.resolved_by is None),
        },
        "summary": {
            "uptime_pct": round(sum(s["uptime_pct"] for s in servers if s["uptime_pct"] is not None)
                                / max(1, sum(1 for s in servers if s["uptime_pct"] is not None)), 2) if servers else None,
            "cpu_avg": round(sum(s["cpu_avg"] for s in servers if s["cpu_avg"] is not None)
                             / max(1, sum(1 for s in servers if s["cpu_avg"] is not None)), 1) if servers else None,
            "busiest": max(servers, key=lambda s: s["cpu_avg"] or 0)["system_name"] if servers else None,
            "outages": sum(s["outages"] or 0 for s in servers),
        },
    }
