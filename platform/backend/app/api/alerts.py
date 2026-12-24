"""
Alert configuration (admin only, M1).

  GET  /api/alerts/rules                     PUT /api/alerts/rules/{rule}
  GET  /api/alerts/channels                  POST /api/alerts/channels
  PUT  /api/alerts/channels/{id}             DELETE /api/alerts/channels/{id}
  POST /api/alerts/channels/{id}/test        sends a test message right now
  GET  /api/alerts/maintenance               POST /api/alerts/maintenance
  POST /api/alerts/maintenance/{id}/end      DELETE /api/alerts/maintenance/{id}
  GET  /api/alerts/delivery                  PUT /api/alerts/delivery
  GET  /api/alerts/history                   recent deliveries (new) + legacy alert emails
  GET  /api/alerts/targets                   servers / hospitals / watches for pickers
"""
import logging
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import require_admin
from app.core.db import get_db
from app.models.incident import (
    DEFAULT_RULES, RULE_LABELS, IncidentRule, MaintenanceWindow, NotificationChannel, NotificationLog,
)
from app.models.oncall import OnCallSchedule
from app.models.user import User
from app.services import app_settings as settings_store
from app.services import monitor, notify, oncall

log = logging.getLogger(__name__)
router = APIRouter(prefix="/alerts", tags=["alerts"])

Severity = Literal["critical", "high", "medium", "low", "info"]
THRESHOLD_RULES = {"server_cpu": (1, 100), "server_ram": (1, 100), "server_disk": (1, 100), "server_temp": (30, 120),
                   "cert_expiring": (1, 365), "disk_forecast": (1, 365), "log_errors": (1, 100000), "cloud_cpu": (1, 100),
                   "vuln_critical": (0.1, 10), "db_connections": (1, 100), "db_replication_lag": (1, 86400), "db_blocked": (1, 1000),
                   "db_long_query": (10, 86400), "net_if_util": (1, 100)}
RULE_UNITS = {"server_temp": "°C", "cert_expiring": "days", "disk_forecast": "days", "log_errors": "errors / 5 min",
              "vuln_critical": "CVSS", "db_replication_lag": "s", "db_blocked": "sessions", "db_long_query": "s"}


def _now():
    return datetime.now(timezone.utc)


def _iso(v):
    if v is None:
        return None
    return (v if v.tzinfo else v.replace(tzinfo=timezone.utc)).isoformat()


# ── rules ──

class RuleIn(BaseModel):
    enabled: bool
    severity: Severity
    threshold: float | None = None
    for_minutes: int = Field(ge=0, le=1440)


@router.get("/rules")
def get_rules(db: Session = Depends(get_db), _: User = Depends(require_admin)):
    rules = {r.rule: r for r in db.scalars(select(IncidentRule))}
    order = [r[0] for r in DEFAULT_RULES]
    return [{"rule": k, "label": RULE_LABELS.get(k, k), "enabled": r.enabled, "severity": r.severity,
             "threshold": r.threshold, "for_minutes": r.for_minutes, "has_threshold": k in THRESHOLD_RULES,
             "unit": RULE_UNITS.get(k, "%" if k in THRESHOLD_RULES else None)}
            for k in order if (r := rules.get(k))]


@router.put("/rules/{rule}")
def save_rule(rule: str, body: RuleIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    r = db.get(IncidentRule, rule)
    if r is None:
        raise HTTPException(404, "Unknown rule")
    if rule in THRESHOLD_RULES:
        lo, hi = THRESHOLD_RULES[rule]
        if body.threshold is None or not lo <= body.threshold <= hi:
            raise HTTPException(422, f"Threshold must be between {lo} and {hi}.")
        r.threshold = body.threshold
    r.enabled, r.severity, r.for_minutes = body.enabled, body.severity, body.for_minutes
    return {"ok": True}


# ── channels ──

class ChannelIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    type: Literal["email", "telegram", "slack", "teams", "webhook", "sms", "whatsapp", "voice", "push", "oncall"]
    enabled: bool = True
    purpose: Literal["primary", "escalation"] = "primary"
    min_severity: Severity = "high"
    notify_resolved: bool = True
    config: dict = {}


def _channel_out(ch: NotificationChannel) -> dict:
    try:
        cfg, err = notify.public_config(notify.decrypt_config(ch.config_enc)), None
    except notify.ChannelConfigError as e:
        cfg, err = {}, str(e)
    return {"id": ch.id, "name": ch.name, "type": ch.type, "enabled": ch.enabled, "purpose": ch.purpose,
            "min_severity": ch.min_severity, "notify_resolved": ch.notify_resolved, "config": cfg, "config_error": err}


def _check_refs(db: Session, clean: dict) -> dict:
    """An on-call channel must point at a schedule and at SMS / WhatsApp channels that exist."""
    if db.get(OnCallSchedule, clean["schedule_id"]) is None:
        raise HTTPException(422, "Choose an on-call schedule (Alerts → On-call).")
    for ctype in ("sms", "whatsapp"):
        cid = clean.get(f"{ctype}_channel_id")
        if cid and getattr(db.get(NotificationChannel, cid), "type", None) != ctype:
            raise HTTPException(422, f"Pick an existing {'SMS' if ctype == 'sms' else 'WhatsApp'} channel.")
    return clean


def _clean_config(ctype: str, cfg: dict, old: dict | None = None, db: Session | None = None) -> dict:
    """Masked values coming back from the form mean "keep the saved secret"."""
    merged = dict(cfg)
    for k, v in cfg.items():
        if old and k in notify.SECRET_KEYS and isinstance(v, str) and (v.startswith("••••") or not v.strip()):
            if k in old:
                merged[k] = old[k]
            else:
                merged.pop(k, None)
    try:
        clean = notify.validate_config(ctype, merged)
    except notify.ChannelConfigError as e:
        raise HTTPException(422, str(e))
    return _check_refs(db, clean) if ctype == "oncall" and db is not None else clean


@router.get("/channels")
def list_channels(db: Session = Depends(get_db), _: User = Depends(require_admin)):
    return [_channel_out(c) for c in db.scalars(select(NotificationChannel).order_by(NotificationChannel.id))]


@router.post("/channels", status_code=201)
def create_channel(body: ChannelIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    try:
        enc = notify.encrypt_config(_clean_config(body.type, body.config, db=db))
    except notify.ChannelConfigError as e:
        raise HTTPException(400, str(e))
    ch = NotificationChannel(name=body.name.strip(), type=body.type, enabled=body.enabled, purpose=body.purpose,
                             min_severity=body.min_severity, notify_resolved=body.notify_resolved,
                             config_enc=enc, created_at=_now())
    try:
        with db.begin_nested():
            db.add(ch)
    except IntegrityError:
        raise HTTPException(409, "A channel with that name already exists.")
    return _channel_out(ch)


def _channel(db: Session, cid: int) -> NotificationChannel:
    ch = db.get(NotificationChannel, cid)
    if ch is None:
        raise HTTPException(404, "Channel not found")
    return ch


@router.put("/channels/{cid}")
def update_channel(cid: int, body: ChannelIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    ch = _channel(db, cid)
    try:
        old = notify.decrypt_config(ch.config_enc) if body.type == ch.type else None
    except notify.ChannelConfigError:
        old = None
    try:
        ch.config_enc = notify.encrypt_config(_clean_config(body.type, body.config, old, db))
    except notify.ChannelConfigError as e:
        raise HTTPException(400, str(e))
    ch.name, ch.type, ch.enabled, ch.purpose = body.name.strip(), body.type, body.enabled, body.purpose
    ch.min_severity, ch.notify_resolved = body.min_severity, body.notify_resolved
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:
        raise HTTPException(409, "A channel with that name already exists.")
    return _channel_out(ch)


@router.delete("/channels/{cid}", status_code=204)
def delete_channel(cid: int, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    db.delete(_channel(db, cid))


@router.post("/channels/{cid}/test")
def test_channel(cid: int, db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    ch = _channel(db, cid)
    try:
        cfg = notify.decrypt_config(ch.config_enc)
    except notify.ChannelConfigError as e:
        return {"ok": False, "error": str(e)}
    msg = notify.Message(kind="test", incident_id=None, severity="info", title=f"Test from {ch.name}",
                         detail=f"This is a test notification sent by {admin.username}. If you can read this, "
                                f"the '{ch.name}' channel works.", status="test",
                         opened_at=_now().astimezone().strftime("%d %b %Y %H:%M"))
    err = oncall.deliver_via(db, ch.type, cfg, msg, notify.smtp_settings(db) if ch.type in ("email", "oncall") else None,
                             lambda t, c, m, s: notify.deliver(t, c, m, s, retries=0))
    db.add(NotificationLog(at=_now(), incident_id=None, channel_id=ch.id, channel_name=ch.name, kind="test",
                           success=err is None, error=err))
    return {"ok": err is None, "error": err}


# ── maintenance windows ──

class MaintenanceIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    starts_at: datetime
    ends_at: datetime
    scope: Literal["all", "server", "hospital", "watch"] = "all"
    server_table: str | None = None
    hospital_id: int | None = None
    watch_id: int | None = None

    @model_validator(mode="after")
    def _check(self):
        for f in ("starts_at", "ends_at"):
            v = getattr(self, f)
            if v.tzinfo is None:
                setattr(self, f, v.replace(tzinfo=timezone.utc))
        if self.ends_at <= self.starts_at:
            raise ValueError("The end must be after the start.")
        need = {"server": self.server_table, "hospital": self.hospital_id, "watch": self.watch_id}
        if self.scope in need and need[self.scope] in (None, ""):
            raise ValueError(f"Pick the {self.scope} this window covers.")
        return self


def _targets(db: Session) -> dict:
    out = {"servers": [], "hospitals": [], "watches": []}
    for key, q in (("servers", "SELECT table_name AS id, system_name || ' (' || location || ')' AS name FROM machine_registry ORDER BY 2"),
                   ("hospitals", "SELECT id, name FROM dvr_hospitals ORDER BY name"),
                   ("watches", "SELECT id, COALESCE(display_name, schema_name || '.' || table_name) AS name FROM dbmon_watches ORDER BY 2")):
        try:
            with db.begin_nested():
                out[key] = [dict(r._mapping) for r in db.execute(text(q))]
        except Exception:
            pass
    return out


@router.get("/targets")
def targets(db: Session = Depends(get_db), _: User = Depends(require_admin)):
    return _targets(db)


@router.get("/maintenance")
def list_maintenance(db: Session = Depends(get_db), _: User = Depends(require_admin)):
    t = _targets(db)
    names = {"server": {x["id"]: x["name"] for x in t["servers"]}, "hospital": {x["id"]: x["name"] for x in t["hospitals"]},
             "watch": {x["id"]: x["name"] for x in t["watches"]}}
    now = _now()
    out = []
    for w in db.scalars(select(MaintenanceWindow).order_by(MaintenanceWindow.starts_at.desc()).limit(200)):
        s, e = (w.starts_at if w.starts_at.tzinfo else w.starts_at.replace(tzinfo=timezone.utc)), \
               (w.ends_at if w.ends_at.tzinfo else w.ends_at.replace(tzinfo=timezone.utc))
        target = {"server": w.server_table, "hospital": w.hospital_id, "watch": w.watch_id}.get(w.scope)
        out.append({"id": w.id, "title": w.title, "starts_at": _iso(s), "ends_at": _iso(e), "scope": w.scope,
                    "target": names.get(w.scope, {}).get(target, target) if w.scope != "all" else "Everything",
                    "state": "active" if s <= now < e else ("upcoming" if now < s else "ended")})
    return out


@router.post("/maintenance", status_code=201)
def create_maintenance(body: MaintenanceIn, db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    w = MaintenanceWindow(title=body.title.strip(), starts_at=body.starts_at, ends_at=body.ends_at, scope=body.scope,
                          server_table=body.server_table if body.scope == "server" else None,
                          hospital_id=body.hospital_id if body.scope == "hospital" else None,
                          watch_id=body.watch_id if body.scope == "watch" else None,
                          created_by=admin.id, created_at=_now())
    db.add(w)
    db.flush()
    return {"id": w.id}


@router.post("/maintenance/{wid}/end")
def end_maintenance(wid: int, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    w = db.get(MaintenanceWindow, wid)
    if w is None:
        raise HTTPException(404, "Not found")
    now = _now()
    if (w.ends_at if w.ends_at.tzinfo else w.ends_at.replace(tzinfo=timezone.utc)) > now:
        w.ends_at = now
    return {"ok": True}


@router.delete("/maintenance/{wid}", status_code=204)
def delete_maintenance(wid: int, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    w = db.get(MaintenanceWindow, wid)
    if w is not None:
        db.delete(w)


# ── delivery settings ──

class DeliveryIn(BaseModel):
    alerts_master_enabled: bool
    legacy_email_alerts: bool
    platform_runs_checks: bool = False
    renotify_minutes: int = Field(ge=0, le=1440)
    escalate_minutes: int = Field(ge=0, le=1440)


@router.get("/delivery")
def get_delivery(db: Session = Depends(get_db), _: User = Depends(require_admin)):
    smtp = notify.smtp_settings(db)
    return {
        "alerts_master_enabled": settings_store.get(db, "alerts_master_enabled", "1") == "1",
        "legacy_email_alerts": settings_store.get(db, "legacy_email_alerts", "1") == "1",
        "platform_runs_checks": settings_store.get(db, monitor.SWITCH_KEY, "0") == "1",
        "checks_last_run": settings_store.get(db, monitor.HEARTBEAT_KEY, "") or None,
        "renotify_minutes": int(settings_store.get(db, "incident_renotify_minutes", "60") or 0),
        "escalate_minutes": int(settings_store.get(db, "incident_escalate_minutes", "0") or 0),
        "encryption_configured": settings_store.encryption_configured(),
        "smtp_configured": bool(smtp["username"] and smtp["password"]),
        "channels": len(db.scalars(select(NotificationChannel.id).where(NotificationChannel.enabled.is_(True))).all()),
    }


@router.put("/delivery")
def save_delivery(body: DeliveryIn, db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    settings_store.put(db, "alerts_master_enabled", "1" if body.alerts_master_enabled else "0")
    settings_store.put(db, "legacy_email_alerts", "1" if body.legacy_email_alerts else "0")
    settings_store.put(db, monitor.SWITCH_KEY, "1" if body.platform_runs_checks else "0")
    settings_store.put(db, "incident_renotify_minutes", str(body.renotify_minutes))
    settings_store.put(db, "incident_escalate_minutes", str(body.escalate_minutes))
    log.warning("Alert delivery settings changed by %s: %s", admin.username, body.model_dump())
    return get_delivery(db, admin)


# ── history ──

@router.get("/history")
def history(limit: int = Query(100, ge=1, le=500), db: Session = Depends(get_db), _: User = Depends(require_admin)):
    new = db.scalars(select(NotificationLog).order_by(NotificationLog.at.desc()).limit(limit)).all()
    legacy = []
    try:
        with db.begin_nested():
            legacy = [dict(r._mapping) for r in db.execute(text(
                "SELECT sent_at, alert_type, source, machine_key, subject, success FROM alert_log "
                "ORDER BY sent_at DESC LIMIT :n"), {"n": limit})]
    except Exception:
        pass
    return {
        "deliveries": [{"at": _iso(d.at), "channel": d.channel_name, "kind": d.kind, "incident_id": d.incident_id,
                        "success": d.success, "error": d.error} for d in new],
        "legacy": [{**r, "sent_at": _iso(r["sent_at"]) if r.get("sent_at") else None} for r in legacy],
    }
