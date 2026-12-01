"""
DVR / CCTV monitor API (M2), ported from the legacy blueprints/dvr.py web routes.

Pinging DVRs and sending offline/online emails stay in the legacy background
checker (offline_checker.py → dvr.check_device), which writes status,
last_seen and went_offline on dvr_devices. This API reads that and manages
hospitals / locations / devices / DVR settings.

Access: admins see everything; other users need can_view_dvr and see only the
hospitals listed for them in user_hospital_access (same as legacy).

  GET    /api/dvr                                hospitals + summary (+ settings for admins)
  GET    /api/dvr/hospitals/{hid}                locations + devices
  POST   /api/dvr/hospitals                      (admin)
  DELETE /api/dvr/hospitals/{hid}                (admin)
  POST   /api/dvr/hospitals/{hid}/locations      (admin)
  DELETE /api/dvr/locations/{lid}                (admin)
  POST   /api/dvr/locations/{lid}/devices        (admin)
  PATCH  /api/dvr/devices/{did}                  (admin) name / ip / port
  DELETE /api/dvr/devices/{did}                  (admin)
  GET    /api/dvr/settings                       (admin)
  PUT    /api/dvr/settings                       (admin)
"""
import re
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import bindparam, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import current_user, require_admin
from app.core.db import get_db
from app.core.validators import Email
from app.models.user import User

router = APIRouter(prefix="/dvr", tags=["dvr"])

# Hostname or IPv4/IPv6 literal; no spaces, schemes or paths.
_HOST_RE = re.compile(r"^[A-Za-z0-9.\-:\[\]]{1,253}$")


def dvr_user(user: User = Depends(current_user)) -> User:
    if not (user.is_admin or user.can_view_dvr):
        raise HTTPException(403, "You don't have access to DVR Monitor")
    return user


def allowed_hospitals(db: Session, user: User) -> list[int] | None:
    """None = every hospital (admin)."""
    if user.is_admin:
        return None
    return [r[0] for r in db.execute(text("SELECT hospital_id FROM user_hospital_access WHERE user_id = :u"),
                                     {"u": user.id})]


def check_hospital(db: Session, user: User, hid: int) -> None:
    allowed = allowed_hospitals(db, user)
    if allowed is not None and hid not in allowed:
        raise HTTPException(403, "You don't have access to this hospital")


class NameIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)

    @field_validator("name")
    @classmethod
    def _strip(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Name is required")
        return v


class DeviceIn(NameIn):
    ip: str = Field(min_length=1, max_length=253)
    port: int = Field(default=80, ge=1, le=65535)

    @field_validator("ip")
    @classmethod
    def _host(cls, v: str) -> str:
        v = v.strip()
        if not _HOST_RE.match(v):
            raise ValueError("Enter an IP address or hostname (no http:// or path)")
        return v


class DevicePatch(BaseModel):
    name: str | None = Field(default=None, max_length=120)
    ip: str | None = Field(default=None, max_length=253)
    port: int | None = Field(default=None, ge=1, le=65535)

    @field_validator("ip")
    @classmethod
    def _host(cls, v: str | None) -> str | None:
        if v is None:
            return v
        v = v.strip()
        if not _HOST_RE.match(v):
            raise ValueError("Enter an IP address or hostname (no http:// or path)")
        return v


class SettingsIn(BaseModel):
    ping_interval_sec: int = Field(ge=10, le=3600)  # same clamp as legacy clean_ping_interval
    alerts_enabled: bool
    alert_emails: list[Email] = []


def _iso(v):
    return v.isoformat() if isinstance(v, datetime) else v


def _n(v) -> int:
    return int(v or 0)


def _settings(db: Session) -> dict:
    v = {k: val for k, val in db.execute(text("SELECT key, value FROM dvr_settings"))}
    try:
        interval = max(10, min(3600, int(v.get("ping_interval_sec", "30"))))
    except ValueError:
        interval = 30
    emails = [e.strip() for e in (v.get("alert_emails") or "").split(",") if e.strip()]
    return {"ping_interval_sec": interval, "alerts_enabled": v.get("alerts_enabled", "1") == "1", "alert_emails": emails}


@router.get("")
def overview(db: Session = Depends(get_db), user: User = Depends(dvr_user)):
    allowed = allowed_hospitals(db, user)
    where = "" if allowed is None else "WHERE h.id IN :ids"
    hospitals, summary = [], {"total": 0, "online": 0, "offline": 0, "unknown": 0}
    if allowed is None or allowed:
        q = text(f"""
            SELECT h.id, h.name,
                   COUNT(DISTINCT l.id) AS loc_count, COUNT(DISTINCT d.id) AS total,
                   SUM(CASE WHEN d.status = 'online' THEN 1 ELSE 0 END) AS online,
                   SUM(CASE WHEN d.status = 'offline' THEN 1 ELSE 0 END) AS offline
            FROM dvr_hospitals h
            LEFT JOIN dvr_locations l ON l.hospital_id = h.id
            LEFT JOIN dvr_devices d ON d.location_id = l.id
            {where}
            GROUP BY h.id, h.name ORDER BY h.name
        """)
        if allowed is not None:
            q = q.bindparams(bindparam("ids", expanding=True))
        rows = db.execute(q, {"ids": allowed} if allowed is not None else {}).mappings().all()
        hospitals = [{"id": r["id"], "name": r["name"], "loc_count": _n(r["loc_count"]), "total": _n(r["total"]),
                      "online": _n(r["online"]), "offline": _n(r["offline"])} for r in rows]
        for h in hospitals:
            summary["total"] += h["total"]
            summary["online"] += h["online"]
            summary["offline"] += h["offline"]
        summary["unknown"] = summary["total"] - summary["online"] - summary["offline"]
    out = {"hospitals": hospitals, "summary": summary, "can_manage": user.is_admin}
    if user.is_admin:
        out["settings"] = _settings(db)
    return out


@router.get("/hospitals/{hid}")
def hospital(hid: int, db: Session = Depends(get_db), user: User = Depends(dvr_user)):
    check_hospital(db, user, hid)
    h = db.execute(text("SELECT id, name FROM dvr_hospitals WHERE id = :h"), {"h": hid}).mappings().first()
    if not h:
        raise HTTPException(404, "Hospital not found")
    locs = db.execute(text("SELECT id, name FROM dvr_locations WHERE hospital_id = :h ORDER BY name"),
                      {"h": hid}).mappings().all()
    devs = db.execute(text("""
        SELECT d.id, d.location_id, d.name, d.ip, d.port, d.status, d.last_seen, d.went_offline, d.fail_count
        FROM dvr_devices d JOIN dvr_locations l ON l.id = d.location_id
        WHERE l.hospital_id = :h ORDER BY l.name, d.name
    """), {"h": hid}).mappings().all()
    by_loc: dict[int, list] = {}
    for d in devs:
        by_loc.setdefault(d["location_id"], []).append({
            "id": d["id"], "name": d["name"], "ip": d["ip"], "port": d["port"], "status": d["status"],
            "last_seen": _iso(d["last_seen"]), "went_offline": _iso(d["went_offline"]),
            "fail_count": _n(d["fail_count"]),
        })
    return {"hospital": dict(h), "can_manage": user.is_admin,
            "locations": [{"id": l["id"], "name": l["name"], "devices": by_loc.get(l["id"], [])} for l in locs]}


# ── admin: structure ──

def _insert(db: Session, sql: str, params: dict, conflict: str) -> int:
    try:
        with db.begin_nested():
            return db.execute(text(sql + " RETURNING id"), params).scalar()
    except IntegrityError:
        raise HTTPException(409, conflict)


@router.post("/hospitals", status_code=201)
def add_hospital(body: NameIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    return {"id": _insert(db, "INSERT INTO dvr_hospitals (name) VALUES (:n)", {"n": body.name},
                          "A hospital with that name already exists.")}


@router.delete("/hospitals/{hid}", status_code=204)
def delete_hospital(hid: int, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    # Locations and devices go by ON DELETE CASCADE; access rows have no FK.
    db.execute(text("DELETE FROM user_hospital_access WHERE hospital_id = :h"), {"h": hid})
    db.execute(text("DELETE FROM dvr_hospitals WHERE id = :h"), {"h": hid})


@router.post("/hospitals/{hid}/locations", status_code=201)
def add_location(hid: int, body: NameIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    if db.execute(text("SELECT 1 FROM dvr_hospitals WHERE id = :h"), {"h": hid}).first() is None:
        raise HTTPException(404, "Hospital not found")
    return {"id": _insert(db, "INSERT INTO dvr_locations (hospital_id, name) VALUES (:h, :n)",
                          {"h": hid, "n": body.name}, "This hospital already has a location with that name.")}


@router.delete("/locations/{lid}", status_code=204)
def delete_location(lid: int, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    db.execute(text("DELETE FROM dvr_locations WHERE id = :l"), {"l": lid})


@router.post("/locations/{lid}/devices", status_code=201)
def add_device(lid: int, body: DeviceIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    if db.execute(text("SELECT 1 FROM dvr_locations WHERE id = :l"), {"l": lid}).first() is None:
        raise HTTPException(404, "Location not found")
    return {"id": _insert(db, "INSERT INTO dvr_devices (location_id, name, ip, port) VALUES (:l, :n, :ip, :p)",
                          {"l": lid, "n": body.name, "ip": body.ip, "p": body.port}, "Could not add DVR.")}


@router.patch("/devices/{did}")
def update_device(did: int, body: DevicePatch, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    if db.execute(text("SELECT 1 FROM dvr_devices WHERE id = :d"), {"d": did}).first() is None:
        raise HTTPException(404, "DVR not found")
    sets = {k: v for k, v in body.model_dump().items() if v is not None and (k != "name" or v.strip())}
    if "name" in sets:
        sets["name"] = sets["name"].strip()
    if {"ip", "port"} & sets.keys():
        # New address: forget the old verdict so the checker re-evaluates it.
        db.execute(text("UPDATE dvr_devices SET status = 'unknown', fail_count = 0, went_offline = NULL, "
                        "alert_sent = FALSE WHERE id = :d"), {"d": did})
    for k, v in sets.items():  # k is one of name/ip/port (model fields), never user text
        db.execute(text(f"UPDATE dvr_devices SET {k} = :v WHERE id = :d"), {"v": v, "d": did})
    return {"ok": True}


@router.delete("/devices/{did}", status_code=204)
def delete_device(did: int, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    db.execute(text("DELETE FROM dvr_devices WHERE id = :d"), {"d": did})


# ── admin: settings ──

@router.get("/settings")
def get_dvr_settings(db: Session = Depends(get_db), _: User = Depends(require_admin)):
    recipients = [dict(r._mapping) for r in db.execute(text("SELECT email, label FROM alert_recipients ORDER BY label, email"))]
    return {**_settings(db), "recipients": recipients}


@router.put("/settings")
def save_dvr_settings(body: SettingsIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    values = {"ping_interval_sec": str(body.ping_interval_sec), "alerts_enabled": "1" if body.alerts_enabled else "0",
              "alert_emails": ", ".join(dict.fromkeys(e.strip().lower() for e in body.alert_emails))}
    for k, v in values.items():
        db.execute(text("""INSERT INTO dvr_settings (key, value) VALUES (:k, :v)
                           ON CONFLICT (key) DO UPDATE SET value = excluded.value"""), {"k": k, "v": v})
    return _settings(db)
