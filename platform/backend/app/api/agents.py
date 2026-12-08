"""
Agents: installing monitoring agents.

Agents connect to the ingest API with two values from Settings → Agents:
the Access key (X-Access-Key, an IPAK… ID) and the Secret access key
(X-API-Key). The person installing an agent enters both, with the server
address and the reporting interval, in the installer.

Admin (session):
  GET  /api/agents                 installed agents + connection details
  PUT  /api/agents/settings        {ingest_url, default_interval}

Public (used by installers; no secrets in the files):
  GET  /api/agent/install.sh       Linux installer (any distribution)
  GET  /api/agent/agent.py         the agent itself
  GET  /api/agent/hwinfo.py        its CPU temperature / GPU sensors module
  GET  /api/agent/appmon.py        its Docker / services module
  GET  /api/agent/logmon.py        its log collection module
  GET  /api/agent/inventory.py     its hardware inventory / security posture module
  GET  /api/agent/actions.py       its opt-in recovery actions module
  GET  /api/agent/windows          InfraPulseAgent.exe, when built
  GET  /api/agent/privacy          the agent privacy policy (Markdown; a browser is sent to the /privacy page)
  GET  /api/agent/connect-info     the server address, so an installer given the
                                   dashboard address can find where to send data
"""
import ipaddress
import os
import re
import socket
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, PlainTextResponse, RedirectResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.api.deps import require_admin
from app.core.config import REPO_ROOT
from app.core.db import get_db
from app.models.user import User
from app.services import app_settings as settings_store
from app.services import windows_agent
from app.services.metrics import effective_status

router = APIRouter(tags=["agents"])

FILES = Path(__file__).resolve().parents[1] / "agent_files"
AGENT_SOURCE = REPO_ROOT / "agent" / "agent.py"
HWINFO_SOURCE = REPO_ROOT / "agent" / "hwinfo.py"
APPMON_SOURCE = REPO_ROOT / "agent" / "appmon.py"
LOGMON_SOURCE = REPO_ROOT / "agent" / "logmon.py"
INVENTORY_SOURCE = REPO_ROOT / "agent" / "inventory.py"
ACTIONS_SOURCE = REPO_ROOT / "agent" / "actions.py"
PRIVACY = REPO_ROOT / "agent" / "PRIVACY.md"
WINDOWS_EXE = windows_agent.EXE
ACTIVITY = {"checking": "being fetched", "downloading": "downloading", "building": "being built"}
INGEST_KEY = "agent_ingest_url"
INTERVAL_KEY = "agent_default_interval"
INTERVALS = (5, 10, 15, 30, 60, 120, 300)      # seconds between reports, offered in the installers
DEFAULT_INTERVAL = 10


def ingest_url(db: Session, request: Request) -> str:
    """Where agents send metrics: admin-set, else PLATFORM_AGENT_URL from .env, else this host
    (the name or domain the browser used) on API_PORT, the ingest API's port (8000 by default)."""
    saved = settings_store.get(db, INGEST_KEY, "").strip() or os.getenv("PLATFORM_AGENT_URL", "").strip()
    if saved:
        return saved.rstrip("/")
    host = urlsplit(str(request.base_url)).hostname or "localhost"
    if ":" in host:                                   # IPv6 literal
        host = f"[{host}]"
    return f"{request.url.scheme}://{host}:{os.getenv('API_PORT') or '8000'}"


def default_interval(db: Session) -> int:
    try:
        v = int(settings_store.get(db, INTERVAL_KEY, "") or DEFAULT_INTERVAL)
    except ValueError:
        return DEFAULT_INTERVAL
    return v if v in INTERVALS else DEFAULT_INTERVAL


def lan_addresses() -> list[str]:
    """This server's IPv4 addresses other machines may reach (for install commands)."""
    found = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if not ipaddress.ip_address(ip).is_loopback and not ip.startswith("169.254.") and ip not in found:
                found.append(ip)
    except OSError:
        pass
    # private LAN ranges first (192.168 / 10 / 172.16-31), then the rest
    return sorted(found, key=lambda ip: (not ipaddress.ip_address(ip).is_private, not ip.startswith("192.168."), ip))


# ── admin ──

class AgentSettingsIn(BaseModel):
    ingest_url: str = Field(default="", max_length=300)
    default_interval: int = DEFAULT_INTERVAL

    @field_validator("ingest_url")
    @classmethod
    def _url(cls, v: str) -> str:
        v = v.strip().rstrip("/")
        if v and not re.match(r"^https?://[^\s/]+(/\S*)?$", v):
            raise ValueError("Enter a URL like http://monitor.example.com:8000")
        return v

    @field_validator("default_interval")
    @classmethod
    def _interval(cls, v: int) -> int:
        if v not in INTERVALS:
            raise ValueError(f"Choose one of {', '.join(map(str, INTERVALS))} seconds")
        return v


@router.get("/agents")
def agents_overview(request: Request, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    rows = db.execute(text("""SELECT table_name, system_name, location, os_type, hostname, public_ip,
                                     registered_at, last_seen, status FROM machine_registry
                              ORDER BY system_name, location""")).mappings().all()
    if not WINDOWS_EXE.exists():
        windows_agent.kick()            # fetch it now if the startup pass never ran or failed
    return {
        "agents": [{**dict(r), "status": effective_status(r["last_seen"]),
                    "registered_at": r["registered_at"].isoformat() if r["registered_at"] else None,
                    "last_seen": r["last_seen"].isoformat() if r["last_seen"] else None} for r in rows],
        "ingest_url": ingest_url(db, request),
        "ingest_url_saved": settings_store.get(db, INGEST_KEY, ""),
        "access_key": settings_store.agent_access_key(db),
        "secret_key": settings_store.get(db, settings_store.AGENT_API_KEY, ""),
        "default_interval": default_interval(db),
        "intervals": list(INTERVALS),
        "lan_addresses": lan_addresses(),
        "windows_build": WINDOWS_EXE.exists(),
        "windows_size_mb": round(WINDOWS_EXE.stat().st_size / 1e6, 1) if WINDOWS_EXE.exists() else None,
        "windows_activity": windows_agent.state["activity"], "windows_error": windows_agent.state["error"],
    }


@router.put("/agents/settings")
def save_agent_settings(body: AgentSettingsIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    settings_store.put(db, INGEST_KEY, body.ingest_url)
    settings_store.put(db, INTERVAL_KEY, str(body.default_interval))
    return {"ok": True}


# ── public (installers) ──

@router.get("/agent/install.sh", response_class=PlainTextResponse)
def install_script():
    # Always LF: a CRLF script fails in bash.
    return PlainTextResponse((FILES / "install.sh").read_text(encoding="utf-8").replace("\r\n", "\n"),
                             media_type="text/x-shellscript")


@router.get("/agent/agent.py", response_class=PlainTextResponse)
def agent_source():
    return PlainTextResponse(AGENT_SOURCE.read_text(encoding="utf-8").replace("\r\n", "\n"), media_type="text/x-python")


@router.get("/agent/hwinfo.py", response_class=PlainTextResponse)
def hwinfo_source():
    return PlainTextResponse(HWINFO_SOURCE.read_text(encoding="utf-8").replace("\r\n", "\n"), media_type="text/x-python")


@router.get("/agent/appmon.py", response_class=PlainTextResponse)
def appmon_source():
    return PlainTextResponse(APPMON_SOURCE.read_text(encoding="utf-8").replace("\r\n", "\n"), media_type="text/x-python")


@router.get("/agent/logmon.py", response_class=PlainTextResponse)
def logmon_source():
    return PlainTextResponse(LOGMON_SOURCE.read_text(encoding="utf-8").replace("\r\n", "\n"), media_type="text/x-python")


@router.get("/agent/inventory.py", response_class=PlainTextResponse)
def inventory_source():
    return PlainTextResponse(INVENTORY_SOURCE.read_text(encoding="utf-8").replace("\r\n", "\n"), media_type="text/x-python")


@router.get("/agent/actions.py", response_class=PlainTextResponse)
def actions_source():
    return PlainTextResponse(ACTIONS_SOURCE.read_text(encoding="utf-8").replace("\r\n", "\n"), media_type="text/x-python")


@router.get("/agent/privacy", response_class=PlainTextResponse)
def privacy_policy(request: Request):
    # People opening the link in a browser get the formatted page; the installer (curl) and the app get the text.
    if "text/html" in request.headers.get("accept", ""):
        return RedirectResponse("/privacy#agent", status_code=307)
    return PlainTextResponse(PRIVACY.read_text(encoding="utf-8").replace("\r\n", "\n"), media_type="text/markdown")


@router.get("/agent/connect-info")
def connect_info(request: Request, db: Session = Depends(get_db)):
    # Not secret: just the address agents send to (no keys).
    return {"server": ingest_url(db, request), "default_interval": default_interval(db)}


@router.get("/agent/windows")
def windows_download():
    if not WINDOWS_EXE.exists():
        windows_agent.kick()
        busy = windows_agent.state["activity"]
        raise HTTPException(404, f"The Windows agent is {ACTIVITY.get(busy, busy)} now; try again in a minute." if busy else
                            "The Windows agent isn't on this server yet: " + (windows_agent.state["error"] or "it is fetched at startup."))
    return FileResponse(WINDOWS_EXE, media_type="application/vnd.microsoft.portable-executable",
                        filename="InfraPulseAgent.exe")
