"""
DB Monitor API (M2), ported from the legacy blueprints/dbmonitor.py web routes.

Checks themselves (querying external DBs, LIVE/DEAD, alert emails) stay in the
legacy background checker (offline_checker.py → check_watch), which stores
each result in dbmon_watches.last_check. This API only reads those results
and manages the configuration, so alerts are never sent twice.

  GET    /api/dbmon                                 connections, watches + latest status
  GET    /api/dbmon/watches/{id}/status             status incl. per-location/area breakdown
  POST   /api/dbmon/connections                     (admin)
  DELETE /api/dbmon/connections/{id}                (admin)
  POST   /api/dbmon/connections/{id}/test           (admin) opens an outbound connection
  POST   /api/dbmon/watches                         (admin)
  PATCH  /api/dbmon/watches/{id}                    (admin) monitoring / alerts / display name
  DELETE /api/dbmon/watches/{id}                    (admin)
  PUT    /api/dbmon/groups                          (admin) set a hospital group's exact members
  PATCH  /api/dbmon/watches/{id}/locations/{loc_id} (admin) monitoring / alerts
  PATCH  /api/dbmon/watches/{id}/areas/{area_id}    (admin) monitoring / alerts
"""
import json
from datetime import datetime

import psycopg2
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import current_user, require_admin
from app.core.db import get_db
from app.models.user import User

router = APIRouter(prefix="/dbmon", tags=["dbmon"])

DEAD_THRESHOLD_MINUTES = 5  # must match the legacy checker


def dbmon_user(user: User = Depends(current_user)) -> User:
    if not (user.is_admin or user.can_view_dbmon):
        raise HTTPException(403, "You don't have access to DB Monitor")
    return user


class ConnectionIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    host: str = Field(min_length=1, max_length=255)
    port: int = Field(default=5432, ge=1, le=65535)
    dbname: str = Field(min_length=1, max_length=120)
    username: str = Field(min_length=1, max_length=120)
    password: str = Field(default="", max_length=1024)


class WatchIn(BaseModel):
    conn_id: int
    schema_name: str = Field(min_length=1, max_length=120)
    table_name: str = Field(min_length=1, max_length=120)
    display_name: str = Field(default="", max_length=200)


class WatchPatch(BaseModel):
    monitoring: bool | None = None
    alerts_enabled: bool | None = None
    display_name: str | None = Field(default=None, max_length=200)


class ItemPatch(BaseModel):
    monitoring: bool | None = None
    alerts_enabled: bool | None = None


class GroupIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    watch_ids: list[int] = []


def _iso(v):
    return v.isoformat() if isinstance(v, datetime) else v


def _json(v):
    """JSONB arrives parsed from Postgres; tolerate text too."""
    if isinstance(v, (str, bytes)):
        try:
            return json.loads(v)
        except ValueError:
            return None
    return v


def _public_check(check: dict | None, is_admin: bool) -> dict | None:
    """Driver errors name internal hosts / DB users; only admins see them."""
    if not check:
        return None
    if check.get("error"):
        return {"error": check["error"] if is_admin else "Status check failed."}
    return {k: check.get(k) for k in ("is_dead", "total_rows", "last_row_time", "rows_last_5min",
                                      "rows_last_1min", "time_col", "location_col", "area_col")}


def _watch_out(r, is_admin: bool) -> dict:
    d = {
        "id": r["id"], "conn_id": r["conn_id"], "conn_name": r["conn_name"],
        "schema_name": r["schema_name"], "table_name": r["table_name"],
        "display_name": r["display_name"] or f"{r['schema_name']}.{r['table_name']}",
        "group_name": r["group_name"], "monitoring": bool(r["monitoring"]), "alerts_enabled": bool(r["alerts_enabled"]),
        "checked_at": _iso(r["last_checked_at"]),
        "check": _public_check(_json(r["last_check"]), is_admin) if r["monitoring"] else None,
    }
    if is_admin:
        d["alert_emails"] = r["alert_emails"]
    return d


@router.get("")
def overview(db: Session = Depends(get_db), user: User = Depends(dbmon_user)):
    watches = db.execute(text("""
        SELECT w.id, w.conn_id, w.schema_name, w.table_name, w.display_name, w.group_name,
               w.monitoring, w.alerts_enabled, w.alert_emails, w.last_check, w.last_checked_at,
               c.name AS conn_name
        FROM dbmon_watches w JOIN dbmon_connections c ON c.id = w.conn_id
        ORDER BY c.name, w.schema_name, w.table_name
    """)).mappings().all()
    out = {"watches": [_watch_out(w, user.is_admin) for w in watches],
           "dead_threshold_minutes": DEAD_THRESHOLD_MINUTES, "can_manage": user.is_admin}
    # Explicit columns: the stored DB password never leaves the server.
    conns = db.execute(text("SELECT id, name, host, port, dbname, username, created_at "
                            "FROM dbmon_connections ORDER BY name")).mappings().all()
    if user.is_admin:
        out["connections"] = [{**dict(c), "created_at": _iso(c["created_at"])} for c in conns]
    else:
        out["connections"] = [{"id": c["id"], "name": c["name"]} for c in conns]
    return out


def _items(db: Session, table: str, watch_id: int, order: str):
    return db.execute(text(f"SELECT * FROM {table} WHERE watch_id = :w ORDER BY {order}"), {"w": watch_id}).mappings().all()


@router.get("/watches/{watch_id}/status")
def watch_status(watch_id: int, db: Session = Depends(get_db), user: User = Depends(dbmon_user)):
    w = db.execute(text("SELECT id, monitoring, last_check, last_checked_at FROM dbmon_watches WHERE id = :i"),
                   {"i": watch_id}).mappings().first()
    if not w:
        raise HTTPException(404, "Watch not found")
    if not w["monitoring"]:
        return {"monitoring": False}
    check = _json(w["last_check"])
    if not check:
        return {"monitoring": True, "pending": True}
    if check.get("error"):
        return {"monitoring": True, **_public_check(check, user.is_admin)}

    def item(row):
        recent = row["recent_rows"] or 0
        return {"id": row["id"], "monitoring": bool(row["monitoring"]), "alerts_enabled": bool(row["alerts_enabled"]),
                "alert_emails": row["alert_emails"] if user.is_admin else "",
                "is_dead": (recent == 0) if row["monitoring"] else None,
                "last_seen": _iso(row["last_seen"]), "recent_rows": recent}

    locations = []
    if check.get("location_col"):
        has_areas = bool(check.get("area_col"))
        areas_by_loc: dict[str, list] = {}
        if has_areas:
            for a in _items(db, "dbmon_watch_areas", watch_id, "location_value, area_value"):
                areas_by_loc.setdefault(a["location_value"], []).append(a)
        for loc in _items(db, "dbmon_watch_locations", watch_id, "location_value"):
            areas = [{**item(a), "area": a["area_value"]} for a in areas_by_loc.get(loc["location_value"], [])]
            locations.append({**item(loc), "location": loc["location_value"],
                              "area_count": len(areas) if has_areas else None, "areas": areas})
    return {**_public_check(check, user.is_admin), "monitoring": True,
            "checked_at": _iso(w["last_checked_at"]), "locations": locations}


# ── admin: connections ──

@router.post("/connections", status_code=201)
def add_connection(body: ConnectionIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    try:
        with db.begin_nested():
            cid = db.execute(text("""
                INSERT INTO dbmon_connections (name, host, port, dbname, username, password)
                VALUES (:name, :host, :port, :dbname, :username, :password) RETURNING id
            """), {**body.model_dump(), "name": body.name.strip(), "host": body.host.strip()}).scalar()
    except IntegrityError:
        raise HTTPException(409, "A connection with that name already exists.")
    return {"id": cid}


@router.delete("/connections/{conn_id}", status_code=204)
def delete_connection(conn_id: int, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    # ON DELETE CASCADE removes its watches (and their locations/areas) too.
    db.execute(text("DELETE FROM dbmon_connections WHERE id = :i"), {"i": conn_id})


@router.post("/connections/{conn_id}/test")
def test_connection(conn_id: int, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    row = db.execute(text("SELECT host, port, dbname, username, password FROM dbmon_connections WHERE id = :i"),
                     {"i": conn_id}).mappings().first()
    if not row:
        raise HTTPException(404, "Connection not found")
    try:
        c = psycopg2.connect(host=row["host"], port=row["port"], dbname=row["dbname"], user=row["username"],
                             password=row["password"], connect_timeout=5, options="-c statement_timeout=5000")
        try:
            cur = c.cursor()
            cur.execute("SELECT version()")
            version = cur.fetchone()[0]
        finally:
            c.close()
        return {"ok": True, "version": str(version)}
    except Exception as e:  # report the driver's message to the admin
        return {"ok": False, "error": str(e).strip()[:500]}


# ── admin: watches ──

def _watch_exists(db: Session, watch_id: int) -> None:
    if db.execute(text("SELECT 1 FROM dbmon_watches WHERE id = :i"), {"i": watch_id}).first() is None:
        raise HTTPException(404, "Watch not found")


@router.post("/watches", status_code=201)
def add_watch(body: WatchIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    if db.execute(text("SELECT 1 FROM dbmon_connections WHERE id = :i"), {"i": body.conn_id}).first() is None:
        raise HTTPException(404, "Connection not found")
    schema, table = body.schema_name.strip(), body.table_name.strip()
    try:
        with db.begin_nested():
            wid = db.execute(text("""
                INSERT INTO dbmon_watches (conn_id, schema_name, table_name, display_name, alert_emails)
                VALUES (:c, :s, :t, :d, '') RETURNING id
            """), {"c": body.conn_id, "s": schema, "t": table,
                   "d": body.display_name.strip() or f"{schema}.{table}"}).scalar()
    except IntegrityError:
        raise HTTPException(409, "Already watching this table.")
    return {"id": wid}


@router.patch("/watches/{watch_id}")
def update_watch(watch_id: int, body: WatchPatch, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    _watch_exists(db, watch_id)
    if body.monitoring is not None:
        # Clear the stored check so a resumed watch shows "checking", not stale numbers.
        db.execute(text("UPDATE dbmon_watches SET monitoring = :m, last_check = NULL WHERE id = :i"),
                   {"m": body.monitoring, "i": watch_id})
    if body.alerts_enabled is not None:
        db.execute(text("UPDATE dbmon_watches SET alerts_enabled = :a WHERE id = :i"),
                   {"a": body.alerts_enabled, "i": watch_id})
    if body.display_name is not None and body.display_name.strip():
        db.execute(text("UPDATE dbmon_watches SET display_name = :d WHERE id = :i"),
                   {"d": body.display_name.strip(), "i": watch_id})
    return {"ok": True}


@router.delete("/watches/{watch_id}", status_code=204)
def delete_watch(watch_id: int, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    db.execute(text("DELETE FROM dbmon_watches WHERE id = :i"), {"i": watch_id})


@router.put("/groups")
def save_group(body: GroupIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    """The checked watches become this group's exact membership (legacy save_group)."""
    name = body.name.strip()
    ids = sorted(set(body.watch_ids))
    members = db.execute(text("SELECT id FROM dbmon_watches WHERE group_name = :g"), {"g": name}).scalars().all()
    for wid in members:
        if wid not in ids:
            db.execute(text("UPDATE dbmon_watches SET group_name = NULL WHERE id = :i"), {"i": wid})
    for wid in ids:
        db.execute(text("UPDATE dbmon_watches SET group_name = :g WHERE id = :i"), {"g": name, "i": wid})
    return {"ok": True}


def _patch_item(db: Session, table: str, watch_id: int, item_id: int, body: ItemPatch) -> dict:
    row = db.execute(text(f"SELECT id FROM {table} WHERE id = :i AND watch_id = :w"),
                     {"i": item_id, "w": watch_id}).first()
    if row is None:
        raise HTTPException(404, "Not found")
    if body.monitoring is not None:
        db.execute(text(f"UPDATE {table} SET monitoring = :m WHERE id = :i"), {"m": body.monitoring, "i": item_id})
    if body.alerts_enabled is not None:
        db.execute(text(f"UPDATE {table} SET alerts_enabled = :a WHERE id = :i"), {"a": body.alerts_enabled, "i": item_id})
    return {"ok": True}


@router.patch("/watches/{watch_id}/locations/{loc_id}")
def update_location(watch_id: int, loc_id: int, body: ItemPatch, db: Session = Depends(get_db),
                    _: User = Depends(require_admin)):
    return _patch_item(db, "dbmon_watch_locations", watch_id, loc_id, body)


@router.patch("/watches/{watch_id}/areas/{area_id}")
def update_area(watch_id: int, area_id: int, body: ItemPatch, db: Session = Depends(get_db),
                _: User = Depends(require_admin)):
    return _patch_item(db, "dbmon_watch_areas", watch_id, area_id, body)
