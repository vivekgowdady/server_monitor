"""
Alert routing: who gets the alert emails for each machine and each DB Monitor
feed (legacy Alerts → Machine Alerts / DB Monitor tabs). Admin only.

  GET    /api/alerts/machines                     machines + per-type on/off and recipients
  PUT    /api/alerts/machines/{table}             save all six types for one machine
  DELETE /api/alerts/machines/{table}             back to the system rules
  GET    /api/alerts/dbmon                        watches with their locations / areas
  PUT    /api/alerts/dbmon/watches/{id}           alerts on/off, monitoring, recipients
  PUT    /api/alerts/dbmon/locations/{id}         alerts on/off, recipients
  PUT    /api/alerts/dbmon/areas/{id}             alerts on/off, recipients

Stored in the legacy tables (machine_alert_overrides, dbmon_watches.alert_emails
…), so the legacy checker sends its emails to these people and the incident
engine honours the same per-machine on/off switches. Thresholds stay fleet-wide.
"""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.api.deps import require_admin
from app.core.db import get_db
from app.core.validators import Email
from app.models.user import User
from app.services.metrics import TABLE_RE

router = APIRouter(prefix="/alerts", tags=["alerts"])

MACHINE_ALERT_TYPES = ("offline", "online", "cpu", "ram", "disk", "temp")
TYPE_LABELS = {"offline": "Goes offline", "online": "Back online", "cpu": "High CPU", "ram": "High memory",
               "disk": "Disk filling up", "temp": "High temperature"}
MAX_RECIPIENTS = 50


def _split(emails: str | None) -> list[str]:
    return [e.strip() for e in (emails or "").replace(";", ",").split(",") if e.strip()]


def _join(emails: list[str]) -> str:
    seen, out = set(), []
    for e in emails:
        if e.lower() not in seen:
            seen.add(e.lower())
            out.append(e)
    return ", ".join(out)


def _recipients(db: Session) -> list[dict]:
    return [dict(r._mapping) for r in db.execute(text("SELECT id, email, label FROM alert_recipients ORDER BY label, email"))]


def _defaults(db: Session) -> dict[str, dict]:
    rows = db.execute(text("SELECT alert_type, enabled, threshold FROM alert_config")).mappings()
    return {r["alert_type"]: {"enabled": bool(r["enabled"]), "threshold": r["threshold"]} for r in rows}


# ── machines ──

class TypeRoute(BaseModel):
    enabled: bool
    emails: list[Email] = Field(default_factory=list, max_length=MAX_RECIPIENTS)


class MachineRoutes(BaseModel):
    rules: dict[str, TypeRoute]


@router.get("/machines")
def machines(db: Session = Depends(get_db), _: User = Depends(require_admin)):
    defaults = _defaults(db)
    overrides: dict[str, dict] = {}
    for r in db.execute(text("SELECT table_name, alert_type, enabled, notify_emails, updated_at "
                             "FROM machine_alert_overrides")).mappings():
        overrides.setdefault(r["table_name"], {})[r["alert_type"]] = r
    out = []
    try:
        with db.begin_nested():
            regs = db.execute(text("SELECT table_name, system_name, location, alerts_enabled, organization, department "
                                   "FROM machine_registry ORDER BY system_name, location")).mappings().all()
    except Exception:                     # before migration 0013
        regs = db.execute(text("SELECT table_name, system_name, location, alerts_enabled FROM machine_registry "
                               "ORDER BY system_name, location")).mappings().all()
    for m in regs:
        own = overrides.get(m["table_name"], {})
        rules = {}
        for t in MACHINE_ALERT_TYPES:
            o = own.get(t)
            d = defaults.get(t, {"enabled": True})
            rules[t] = {"enabled": bool(o["enabled"]) if o else d["enabled"], "emails": _split(o["notify_emails"]) if o else [],
                        "custom": o is not None}
        out.append({"table_name": m["table_name"], "system_name": m["system_name"], "location": m["location"],
                    "organization": m.get("organization") or "", "department": m.get("department") or "",
                    "alerts_enabled": bool(m["alerts_enabled"]) if m["alerts_enabled"] is not None else True,
                    "rules": rules, "custom": sum(1 for r in rules.values() if r["custom"])})
    return {"types": [{"type": t, "label": TYPE_LABELS[t], "default_enabled": defaults.get(t, {"enabled": True})["enabled"],
                       "threshold": defaults.get(t, {}).get("threshold")} for t in MACHINE_ALERT_TYPES],
            "machines": out, "recipients": _recipients(db)}


def _machine(db: Session, table: str) -> None:
    if not TABLE_RE.match(table) or db.execute(text("SELECT 1 FROM machine_registry WHERE table_name = :t"),
                                                {"t": table}).first() is None:
        raise HTTPException(404, "Server not found")


@router.put("/machines/{table}")
def save_machine(table: str, body: MachineRoutes, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    """A type left exactly as the system default (same on/off, no recipients) is
    stored as no override, so only real customisations show as custom (legacy)."""
    _machine(db, table)
    unknown = set(body.rules) - set(MACHINE_ALERT_TYPES)
    if unknown:
        raise HTTPException(422, f"Unknown alert type: {', '.join(sorted(unknown))}")
    defaults = _defaults(db)
    custom = 0
    for t, r in body.rules.items():
        emails = _join(r.emails)
        if r.enabled == defaults.get(t, {"enabled": True})["enabled"] and not emails:
            db.execute(text("DELETE FROM machine_alert_overrides WHERE table_name = :t AND alert_type = :a"),
                       {"t": table, "a": t})
            continue
        custom += 1
        updated = db.execute(text("UPDATE machine_alert_overrides SET enabled = :e, notify_emails = :m, updated_at = CURRENT_TIMESTAMP "
                                  "WHERE table_name = :t AND alert_type = :a"),
                             {"e": r.enabled, "m": emails, "t": table, "a": t}).rowcount
        if not updated:
            db.execute(text("INSERT INTO machine_alert_overrides (table_name, alert_type, enabled, notify_emails, updated_at) "
                            "VALUES (:t, :a, :e, :m, CURRENT_TIMESTAMP)"),
                       {"e": r.enabled, "m": emails, "t": table, "a": t})
    return {"custom": custom}


@router.delete("/machines/{table}")
def reset_machine(table: str, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    _machine(db, table)
    db.execute(text("DELETE FROM machine_alert_overrides WHERE table_name = :t"), {"t": table})
    return {"custom": 0}


# ── DB Monitor ──

class WatchRoute(BaseModel):
    alerts_enabled: bool
    monitoring: bool | None = None
    emails: list[Email] = Field(default_factory=list, max_length=MAX_RECIPIENTS)


class ItemRoute(BaseModel):
    alerts_enabled: bool
    emails: list[Email] = Field(default_factory=list, max_length=MAX_RECIPIENTS)


@router.get("/dbmon")
def dbmon(db: Session = Depends(get_db), _: User = Depends(require_admin)):
    watches = [dict(r) for r in db.execute(text("""
        SELECT w.id, COALESCE(w.display_name, w.schema_name || '.' || w.table_name) AS name, w.schema_name, w.table_name,
               w.group_name, w.monitoring, w.alerts_enabled, w.alert_emails, c.name AS connection
        FROM dbmon_watches w JOIN dbmon_connections c ON c.id = w.conn_id
        ORDER BY c.name, 2""")).mappings()]
    locs: dict[int, list] = {}
    for r in db.execute(text("SELECT id, watch_id, location_value, monitoring, alerts_enabled, alert_emails "
                             "FROM dbmon_watch_locations ORDER BY location_value")).mappings():
        locs.setdefault(r["watch_id"], []).append({**dict(r), "emails": _split(r["alert_emails"]), "areas": []})
    by_loc = {(w, l["location_value"]): l for w, ls in locs.items() for l in ls}
    for r in db.execute(text("SELECT id, watch_id, location_value, area_value, monitoring, alerts_enabled, alert_emails "
                             "FROM dbmon_watch_areas ORDER BY area_value")).mappings():
        parent = by_loc.get((r["watch_id"], r["location_value"]))
        if parent is not None:
            parent["areas"].append({**dict(r), "emails": _split(r["alert_emails"])})
    for w in watches:
        w["emails"] = _split(w.pop("alert_emails"))
        w["locations"] = locs.get(w["id"], [])
        for loc in w["locations"]:
            loc.pop("alert_emails", None)
            for a in loc["areas"]:
                a.pop("alert_emails", None)
    return {"watches": watches, "recipients": _recipients(db)}


def _update(db: Session, table: str, item_id: int, fields: dict) -> dict:
    sets = ", ".join(f"{k} = :{k}" for k in fields)
    n = db.execute(text(f"UPDATE {table} SET {sets} WHERE id = :id"), {**fields, "id": item_id}).rowcount
    if not n:
        raise HTTPException(404, "Not found")
    return {"ok": True}


@router.put("/dbmon/watches/{watch_id}")
def save_watch(watch_id: int, body: WatchRoute, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    fields = {"alerts_enabled": body.alerts_enabled, "alert_emails": _join(body.emails)}
    if body.monitoring is not None:
        fields["monitoring"] = body.monitoring
    return _update(db, "dbmon_watches", watch_id, fields)


@router.put("/dbmon/locations/{item_id}")
def save_location(item_id: int, body: ItemRoute, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    return _update(db, "dbmon_watch_locations", item_id, {"alerts_enabled": body.alerts_enabled, "alert_emails": _join(body.emails)})


@router.put("/dbmon/areas/{item_id}")
def save_area(item_id: int, body: ItemRoute, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    return _update(db, "dbmon_watch_areas", item_id, {"alerts_enabled": body.alerts_enabled, "alert_emails": _join(body.emails)})
