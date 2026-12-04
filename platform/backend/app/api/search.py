"""
Universal search (the app bar's search box, Ctrl+K).

  GET /api/search?q=…   servers, incidents, endpoint checks / devices, SNMP devices, databases,
                        DVR sites, on-call schedules and (admins) users, each limited to what the
                        signed-in person may open. Pages are matched in the browser.
"""
from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, or_, select, text
from sqlalchemy.orm import Session

from app.api.deps import current_user
from app.api.incidents import visible as incidents_visible
from app.api.servers import allowed_tables
from app.core import access
from app.core.db import get_db
from app.models.check import EndpointCheck
from app.models.dbhealth import DbTarget
from app.models.incident import Incident
from app.models.network import SnmpDevice
from app.models.oncall import OnCallSchedule
from app.models.user import User

router = APIRouter(tags=["search"])
PER_GROUP = 6


def _like(q: str) -> str:
    return "%" + q.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _safe(db: Session, fn) -> list[dict]:
    """One group failing (a table not there yet) must not break the others."""
    try:
        with db.begin_nested():
            return fn()
    except Exception:
        return []


@router.get("/search")
def search(q: str = Query("", max_length=100), db: Session = Depends(get_db), user: User = Depends(current_user)):
    q = q.strip()
    if len(q) < 2:
        return {"q": q, "results": []}
    like, pages = _like(q), set(access.pages_of(user))
    out: list[dict] = []

    if "servers" in pages:
        def servers():
            allowed = allowed_tables(db, user)
            rows = db.execute(text("""
                SELECT table_name, system_name, location, hostname, public_ip, status FROM machine_registry
                WHERE lower(system_name) LIKE :l ESCAPE '\\' OR lower(location) LIKE :l ESCAPE '\\'
                   OR lower(coalesce(hostname, '')) LIKE :l ESCAPE '\\' OR lower(coalesce(public_ip, '')) LIKE :l ESCAPE '\\'
                   OR lower(table_name) LIKE :l ESCAPE '\\'
                ORDER BY system_name LIMIT 50"""), {"l": like}).mappings()
            return [{"kind": "server", "title": r["system_name"], "sub": " · ".join(x for x in (r["location"], r["hostname"], r["public_ip"]) if x),
                     "path": f"/servers/{r['table_name']}", "status": r["status"]}
                    for r in rows if allowed is None or r["table_name"] in allowed][:PER_GROUP]
        out += _safe(db, servers)

    if "incidents" in pages:
        def incidents():
            qry = select(Incident).where(or_(func.lower(Incident.title).like(like, escape="\\"),
                                             func.lower(Incident.detail).like(like, escape="\\")))
            if q.lstrip("#").isdigit():
                qry = select(Incident).where(or_(Incident.id == int(q.lstrip("#")), func.lower(Incident.title).like(like, escape="\\")))
            f = incidents_visible(db, user)
            if f is not None:
                qry = qry.where(f)
            rows = db.scalars(qry.order_by(Incident.status == "resolved", Incident.opened_at.desc()).limit(PER_GROUP))
            return [{"kind": "incident", "title": i.title, "sub": f"#{i.id} · {i.severity} · {i.status}", "path": f"/incidents/{i.id}",
                     "status": "resolved" if i.status == "resolved" else i.severity} for i in rows]
        out += _safe(db, incidents)

    if "network" in pages:
        def checks():
            rows = db.scalars(select(EndpointCheck).where(or_(
                func.lower(EndpointCheck.name).like(like, escape="\\"), func.lower(EndpointCheck.target).like(like, escape="\\"),
                func.lower(EndpointCheck.group_name).like(like, escape="\\"))).order_by(EndpointCheck.name).limit(PER_GROUP))
            where = {"device": "/network/devices", "vpn": "/network/vpn"}
            return [{"kind": "check", "title": c.name, "sub": f"{c.kind.upper()} · {c.target}", "path": where.get(c.category, "/network/endpoints"),
                     "status": c.status} for c in rows]

        def snmp():
            rows = db.scalars(select(SnmpDevice).where(or_(
                func.lower(SnmpDevice.name).like(like, escape="\\"), func.lower(SnmpDevice.host).like(like, escape="\\"),
                func.lower(SnmpDevice.sys_name).like(like, escape="\\"))).order_by(SnmpDevice.name).limit(PER_GROUP))
            return [{"kind": "snmp", "title": d.name, "sub": f"SNMP · {d.host}", "path": "/network/snmp", "status": d.status} for d in rows]
        out += _safe(db, checks) + _safe(db, snmp)

    if "dbmon" in pages:
        def databases():
            rows = db.scalars(select(DbTarget).where(or_(
                func.lower(DbTarget.name).like(like, escape="\\"), func.lower(DbTarget.host).like(like, escape="\\"))).limit(PER_GROUP))
            return [{"kind": "database", "title": t.name, "sub": f"{'PostgreSQL' if t.engine == 'postgresql' else 'MySQL'} · {t.host}",
                     "path": "/databases/health", "status": t.status} for t in rows]

        def watches():
            rows = db.execute(text("""
                SELECT w.id, coalesce(w.display_name, w.table_name) AS name, w.schema_name, w.table_name FROM dbmon_watches w
                WHERE lower(coalesce(w.display_name, '')) LIKE :l ESCAPE '\\' OR lower(w.table_name) LIKE :l ESCAPE '\\'
                LIMIT :n"""), {"l": like, "n": PER_GROUP}).mappings()
            return [{"kind": "database", "title": r["name"], "sub": f"DB feed · {r['schema_name']}.{r['table_name']}", "path": "/databases",
                     "status": ""} for r in rows]
        out += _safe(db, databases) + _safe(db, watches)

    if "dvr" in pages:
        def dvr():
            from app.api.dvr import allowed_hospitals
            allowed = allowed_hospitals(db, user)
            rows = db.execute(text("SELECT id, name FROM dvr_hospitals WHERE lower(name) LIKE :l ESCAPE '\\' ORDER BY name LIMIT 30"),
                              {"l": like}).mappings()
            return [{"kind": "dvr", "title": r["name"], "sub": "CCTV / DVR site", "path": f"/dvr/{r['id']}", "status": ""}
                    for r in rows if allowed is None or r["id"] in allowed][:PER_GROUP]
        out += _safe(db, dvr)

    if "incidents" in pages:
        def schedules():
            rows = db.scalars(select(OnCallSchedule).where(func.lower(OnCallSchedule.name).like(like, escape="\\")).limit(3))
            return [{"kind": "oncall", "title": s.name, "sub": "On-call schedule", "path": "/oncall", "status": ""} for s in rows]
        out += _safe(db, schedules)

    if user.is_admin:
        def users():
            rows = db.scalars(select(User).where(or_(func.lower(User.username).like(like, escape="\\"),
                                                     func.lower(User.email).like(like, escape="\\"))).order_by(User.username).limit(PER_GROUP))
            return [{"kind": "user", "title": u.username, "sub": f"{u.email} · {access.ROLES.get(u.role, (u.role,))[0]}", "path": "/users",
                     "status": "" if u.is_active else "disabled"} for u in rows]
        out += _safe(db, users)

    return {"q": q, "results": out}
