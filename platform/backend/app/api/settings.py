"""
App settings (admin only), ported from the legacy blueprints/settings.py.
Reads/writes the same app_settings rows, so both apps stay in sync.

  GET  /api/settings                     everything the Settings page shows
  PUT  /api/settings/general             app name, home refresh
  PUT  /api/settings/retention           data_retention_days
  POST /api/settings/purge               purge old data now (background)
  PUT  /api/settings/email               SMTP host/port/sender + encrypted username/password
  PUT  /api/settings/alerts-master       the app-wide alert kill-switch
  POST /api/settings/recipients          add alert recipient
  DELETE /api/settings/recipients/{id}
  POST /api/settings/agent-key/regenerate
"""
import logging
import threading

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import require_admin
from app.api.signin import GoogleIn
from app.core.db import get_db
from app.core.validators import Email
from app.models.user import User
from app.services import app_settings as s
from app.services.retention import purge_old_data

log = logging.getLogger(__name__)
router = APIRouter(prefix="/settings", tags=["settings"])


class GeneralIn(BaseModel):
    app_name: str = Field(min_length=1, max_length=80)
    home_refresh_secs: int = Field(ge=1, le=60)


class RetentionIn(BaseModel):
    data_retention_days: int = Field(ge=s.RETENTION_MIN_DAYS, le=s.RETENTION_MAX_DAYS)


class EmailIn(BaseModel):
    smtp_host: str = Field(min_length=1, max_length=255)
    smtp_port: int = Field(ge=1, le=65535)
    alert_from_email: Email | None = None
    smtp_username: str = Field(default="", max_length=255)
    smtp_password: str | None = Field(default=None, max_length=1024)  # None/"" = keep

    @field_validator("alert_from_email", mode="before")
    @classmethod
    def _blank_sender(cls, v):
        return None if isinstance(v, str) and not v.strip() else v  # blank = use the SMTP username


class MasterIn(BaseModel):
    enabled: bool


class RecipientIn(BaseModel):
    email: Email
    label: str = Field(default="", max_length=120)


def _recipients(db: Session) -> list[dict]:
    rows = db.execute(text("SELECT id, email, label FROM alert_recipients ORDER BY label, email"))
    return [dict(r._mapping) for r in rows]


@router.get("/google")
def get_google(request: Request, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    from app.api.signin import google_settings_out  # noqa: PLC0415
    return google_settings_out(db, request)


@router.put("/google")
def put_google(request: Request, body: GoogleIn, db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    from app.api.signin import google_settings_out, save_google  # noqa: PLC0415
    save_google(db, body)
    log.warning("Google sign-in settings changed by %s (enabled=%s)", admin.username, body.enabled)
    return google_settings_out(db, request)


@router.get("")
def get_settings(db: Session = Depends(get_db), _: User = Depends(require_admin)):
    v = s.get_many(db)
    return {
        "general": {
            "app_name": v.get("app_name", "InfraPulse"),
            "home_refresh_secs": int(v.get("home_refresh_secs", "2") or 2),
        },
        "retention": {
            "data_retention_days": int(v.get("data_retention_days", "7") or 7),
            "last_purge_at": v.get("last_purge_at"),
            "last_purge_rows": int(v.get("last_purge_rows", "0") or 0),
            "last_purge_errors": int(v.get("last_purge_errors", "0") or 0),
        },
        "email": {
            "smtp_host": v.get("smtp_host", "smtp.gmail.com"),
            "smtp_port": int(v.get("smtp_port", "465") or 465),
            "alert_from_email": v.get("alert_from_email", ""),
            "smtp_username": s.get_encrypted(db, "smtp_username", ""),
            # Never sent back to the browser — only whether one is saved.
            "smtp_password_set": bool(s.get_encrypted(db, "smtp_password", "")),
            "encryption_configured": s.encryption_configured(),
        },
        "alerts_master_enabled": v.get("alerts_master_enabled", "1") == "1",
        "recipients": _recipients(db),
        "agent_api_key": v.get(s.AGENT_API_KEY, ""),
        "agent_access_key": s.agent_access_key(db),
    }


@router.put("/general")
def save_general(body: GeneralIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    s.put(db, "app_name", body.app_name.strip())
    s.put(db, "home_refresh_secs", str(body.home_refresh_secs))
    return {"ok": True}


@router.put("/retention")
def save_retention(body: RetentionIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    s.put(db, "data_retention_days", str(body.data_retention_days))
    return {"ok": True}


@router.post("/purge", status_code=202)
def purge_now(admin: User = Depends(require_admin)):
    # Can run for minutes on a big install — never on the request thread.
    def run():
        try:
            purge_old_data()
        except Exception:
            log.exception("Manual purge failed")
    threading.Thread(target=run, name="manual-purge", daemon=True).start()
    log.warning("Manual purge started by %s", admin.username)
    return {"started": True}


@router.put("/email")
def save_email(body: EmailIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    if (body.smtp_username or body.smtp_password) and not s.encryption_configured():
        raise HTTPException(400, "SETTINGS_ENCRYPTION_KEY is not set on the server, so SMTP credentials "
                                 "can't be stored. Add it to .env and restart.")
    s.put(db, "smtp_host", body.smtp_host.strip())
    s.put(db, "smtp_port", str(body.smtp_port))
    s.put(db, "alert_from_email", body.alert_from_email or "")
    if s.encryption_configured():
        s.put_encrypted(db, "smtp_username", body.smtp_username.strip())
        if body.smtp_password:
            s.put_encrypted(db, "smtp_password", body.smtp_password)
    return {"ok": True}


@router.put("/alerts-master")
def set_alerts_master(body: MasterIn, db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    s.put(db, "alerts_master_enabled", "1" if body.enabled else "0")
    log.warning("Alerts master switch set to %s by %s", body.enabled, admin.username)
    return {"enabled": body.enabled}


@router.post("/recipients", status_code=201)
def add_recipient(body: RecipientIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    email = body.email.strip().lower()
    try:
        with db.begin_nested():
            db.execute(text("INSERT INTO alert_recipients (email, label) VALUES (:e, :l)"),
                       {"e": email, "l": body.label.strip()})
    except IntegrityError:
        raise HTTPException(409, "That email is already in the list.")
    return {"recipients": _recipients(db)}


@router.delete("/recipients/{recipient_id}")
def delete_recipient(recipient_id: int, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    db.execute(text("DELETE FROM alert_recipients WHERE id = :i"), {"i": recipient_id})
    return {"recipients": _recipients(db)}


@router.post("/agent-key/regenerate")
def regenerate_agent_key(db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    access, secret = s.regenerate_agent_key(db)
    log.warning("Agent access keys regenerated by %s", admin.username)
    return {"agent_access_key": access, "agent_api_key": secret}
