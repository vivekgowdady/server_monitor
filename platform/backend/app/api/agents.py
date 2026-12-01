"""
Agents: installing and enrolling monitoring agents.

Admin (session):
  GET    /api/agents                    registered agents + install settings + tokens
  PUT    /api/agents/settings           {ingest_url}  where agents send metrics
  POST   /api/agents/tokens             create an install token (shown once)
  DELETE /api/agents/tokens/{id}        revoke

Public (used by installers; no session, no secrets in the files):
  GET  /api/agent/install.sh            Linux installer (any distribution)
  GET  /api/agent/agent.py              the agent itself
  GET  /api/agent/windows               InfraPulseAgent.exe, when built
  POST /api/agent/enroll                install token → ingest URL + agent key
"""
import hashlib
import re
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.api.deps import client_ip, require_admin
from app.core.config import REPO_ROOT
from app.core.db import get_db
from app.core.security import RateLimiter
from app.models.agent import EnrollmentToken
from app.models.user import User
from app.services import app_settings as settings_store
from app.services.metrics import effective_status

router = APIRouter(tags=["agents"])

FILES = Path(__file__).resolve().parents[1] / "agent_files"
AGENT_SOURCE = REPO_ROOT / "agent" / "agent.py"
WINDOWS_EXE = Path(__file__).resolve().parents[2] / "downloads" / "InfraPulseAgent.exe"
INGEST_KEY = "agent_ingest_url"
enroll_limiter = RateLimiter(limit=20, window_secs=15 * 60)
_NAME_RE = re.compile(r"^[\w .@()-]{1,60}$")


def _now():
    return datetime.now(timezone.utc)


def _aware(v):
    return v if v is None or v.tzinfo else v.replace(tzinfo=timezone.utc)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def ingest_url(db: Session, request: Request) -> str:
    """Where agents send metrics. Admin-set, else this host on port 8000 (the ingest API)."""
    saved = settings_store.get(db, INGEST_KEY, "").strip()
    if saved:
        return saved.rstrip("/")
    host = urlsplit(str(request.base_url)).hostname or "localhost"
    return f"{request.url.scheme}://{host}:8000"


# ── admin ──

class IngestIn(BaseModel):
    ingest_url: str = Field(max_length=300)

    @field_validator("ingest_url")
    @classmethod
    def _url(cls, v: str) -> str:
        v = v.strip().rstrip("/")
        if v and not re.match(r"^https?://[^\s/]+(/\S*)?$", v):
            raise ValueError("Enter a URL like http://monitor.example.com:8000")
        return v


class TokenIn(BaseModel):
    note: str = Field(default="", max_length=200)
    expires_hours: int = Field(default=24, ge=1, le=720)
    max_uses: int = Field(default=10, ge=1, le=1000)


def _token_out(t: EnrollmentToken, now: datetime) -> dict:
    exp = _aware(t.expires_at)
    state = "revoked" if t.revoked else "expired" if exp <= now else "used up" if t.uses >= t.max_uses else "active"
    return {"id": t.id, "prefix": t.prefix, "note": t.note, "created_at": t.created_at.isoformat() if t.created_at else None,
            "expires_at": exp.isoformat(), "uses": t.uses, "max_uses": t.max_uses, "state": state,
            "last_used_at": _aware(t.last_used_at).isoformat() if t.last_used_at else None}


@router.get("/agents")
def agents_overview(request: Request, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    rows = db.execute(text("""SELECT table_name, system_name, location, os_type, hostname, public_ip,
                                     registered_at, last_seen, status FROM machine_registry
                              ORDER BY system_name, location""")).mappings().all()
    now = _now()
    tokens = db.scalars(select(EnrollmentToken).order_by(EnrollmentToken.created_at.desc()).limit(50)).all()
    return {
        "agents": [{**{k: v for k, v in r.items()}, "status": effective_status(r["last_seen"]), "registered_at": r["registered_at"].isoformat() if r["registered_at"] else None,
                    "last_seen": r["last_seen"].isoformat() if r["last_seen"] else None} for r in rows],
        "ingest_url": ingest_url(db, request),
        "ingest_url_saved": settings_store.get(db, INGEST_KEY, ""),
        "windows_build": WINDOWS_EXE.exists(),
        "windows_size_mb": round(WINDOWS_EXE.stat().st_size / 1e6, 1) if WINDOWS_EXE.exists() else None,
        "tokens": [_token_out(t, now) for t in tokens],
    }


@router.put("/agents/settings")
def save_agent_settings(body: IngestIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    settings_store.put(db, INGEST_KEY, body.ingest_url)
    return {"ok": True}


@router.post("/agents/tokens", status_code=201)
def create_token(body: TokenIn, db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    token = "ipt_" + secrets.token_urlsafe(24)
    now = _now()
    t = EnrollmentToken(token_hash=_hash(token), prefix=token[:10], note=body.note.strip(), created_by=admin.id,
                        created_at=now, expires_at=now + timedelta(hours=body.expires_hours),
                        max_uses=body.max_uses, uses=0, revoked=False)
    db.add(t)
    db.flush()
    return {**_token_out(t, now), "token": token}    # the only time the full token is shown


@router.delete("/agents/tokens/{token_id}", status_code=204)
def revoke_token(token_id: int, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    t = db.get(EnrollmentToken, token_id)
    if t is not None:
        t.revoked = True


# ── public (installers) ──

@router.get("/agent/install.sh", response_class=PlainTextResponse)
def install_script():
    # Always LF: a CRLF script fails in bash.
    return PlainTextResponse((FILES / "install.sh").read_text(encoding="utf-8").replace("\r\n", "\n"),
                             media_type="text/x-shellscript")


@router.get("/agent/agent.py", response_class=PlainTextResponse)
def agent_source():
    return PlainTextResponse(AGENT_SOURCE.read_text(encoding="utf-8").replace("\r\n", "\n"), media_type="text/x-python")


@router.get("/agent/windows")
def windows_download():
    if not WINDOWS_EXE.exists():
        raise HTTPException(404, "The Windows agent hasn't been built on this server yet (python agent/build_windows.py).")
    return FileResponse(WINDOWS_EXE, media_type="application/vnd.microsoft.portable-executable",
                        filename="InfraPulseAgent.exe")


class EnrollIn(BaseModel):
    token: str = Field(min_length=10, max_length=200)
    name: str = Field(min_length=1, max_length=60)
    location: str = Field(default="default", min_length=1, max_length=60)
    hostname: str = Field(default="", max_length=255)
    os: str = Field(default="", max_length=30)

    @field_validator("name", "location")
    @classmethod
    def _clean(cls, v: str) -> str:
        v = v.strip()
        if not _NAME_RE.match(v):
            raise ValueError("Use letters, numbers, spaces and . _ - @ ( ) only")
        return v


@router.post("/agent/enroll")
def enroll(body: EnrollIn, request: Request, db: Session = Depends(get_db)):
    ip = client_ip(request)
    if enroll_limiter.blocked(ip):
        raise HTTPException(429, "Too many failed attempts. Try again later.")
    t = db.scalar(select(EnrollmentToken).where(EnrollmentToken.token_hash == _hash(body.token.strip())))
    now = _now()
    if t is None or t.revoked or _aware(t.expires_at) <= now or t.uses >= t.max_uses:
        enroll_limiter.hit(ip)
        raise HTTPException(401, "This install token is invalid, expired or used up. Create a new one in InfraPulse → Agents.")
    key = settings_store.get(db, settings_store.AGENT_API_KEY, "")
    if not key:
        raise HTTPException(503, "No agent key is configured yet. Open Settings → Agents once as an admin.")
    t.uses += 1
    t.last_used_at = now
    return {"api_url": ingest_url(db, request), "api_key": key, "name": body.name, "location": body.location}
