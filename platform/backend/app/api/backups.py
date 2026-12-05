"""
Backups: heartbeat monitors for backup jobs (and any other scheduled job).

  GET    /api/backups                   jobs, their state and recent runs
  POST   /api/backups                   add            (admin)
  PUT    /api/backups/{id}              change         (admin)
  DELETE /api/backups/{id}              remove         (admin)
  POST   /api/backups/{id}/token        new ping URL   (admin; the old one stops working)
  GET    /api/backups/{id}/runs         run history
  GET|POST /api/ping/{token}            called by the backup job — no login:
             ?status=ok (default) | fail | start   &msg=…   &size=<bytes>   &duration=<secs>

State: new (never pinged) · running · ok · late (no success within every_hours + grace) · failed.
"""
import os
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import require_admin
from app.api.servers import servers_user
from app.core.access import require_actor, require_page
from app.core.db import get_db
from app.models.backup import BackupJob, BackupRun
from app.models.user import User

router = APIRouter(tags=["backups"])
PING_STATUSES = ("ok", "fail", "start")


def _now():
    return datetime.now(timezone.utc)


def _aware(v):
    return v if v is None or v.tzinfo else v.replace(tzinfo=timezone.utc)


def _iso(v):
    v = _aware(v)
    return v.isoformat() if v else None


def state(j: BackupJob, now: datetime | None = None) -> str:
    now = now or _now()
    if not j.enabled:
        return "paused"
    if j.last_status == "fail":
        return "failed"
    due = (_aware(j.last_ok_at) or _aware(j.created_at) or now) + timedelta(hours=j.every_hours, minutes=j.grace_minutes)
    if now > due:
        return "late"
    if j.last_status == "start":
        return "running"
    return "ok" if j.last_ok_at else "new"


def restore_out(j: BackupJob, now: datetime) -> dict:
    """Restore-test state: off | never | ok | failed | overdue."""
    every = j.restore_every_days or 0
    last = _aware(j.last_restore_at)
    if not every:
        st = "off"
    elif j.last_restore_ok is False:
        st = "failed"
    elif now > (last or _aware(j.created_at) or now) + timedelta(days=every):
        st = "overdue"
    else:
        st = "ok" if last else "never"
    return {"restore_every_days": every, "restore_state": st, "last_restore_at": _iso(j.last_restore_at),
            "last_restore_ok": j.last_restore_ok, "last_restore_message": j.last_restore_message,
            "next_restore_due_at": ((last or _aware(j.created_at) or now) + timedelta(days=every)).isoformat() if every else None}


def record_restore(db: Session, j: BackupJob, ok: bool, message: str, source_ip: str, duration: float | None = None) -> None:
    now = _now()
    j.last_restore_at, j.last_restore_ok, j.last_restore_message = now, ok, message[:2000]
    db.add(BackupRun(job_id=j.id, ts=now, status="ok" if ok else "fail", message=message[:2000], kind="restore",
                     duration_secs=duration, source_ip=source_ip[:64]))


def _out(j: BackupJob, request: Request | None = None, admin: bool = False) -> dict:
    now = _now()
    last_ok = _aware(j.last_ok_at)
    due = (last_ok or _aware(j.created_at) or now) + timedelta(hours=j.every_hours)
    out = {"id": j.id, "name": j.name, "group_name": j.group_name, "description": j.description, "every_hours": j.every_hours,
           "grace_minutes": j.grace_minutes, "enabled": j.enabled, "alerts_enabled": j.alerts_enabled, "state": state(j, now),
           "last_ping_at": _iso(j.last_ping_at), "last_ok_at": _iso(j.last_ok_at), "last_status": j.last_status,
           "last_message": j.last_message, "last_duration_secs": j.last_duration_secs, "last_size_bytes": j.last_size_bytes,
           "next_due_at": due.isoformat(), **restore_out(j, now)}
    if admin:
        base = os.getenv("PLATFORM_PUBLIC_URL", "").rstrip("/") or (str(request.base_url).rstrip("/") if request else "")
        out["ping_url"] = f"{base}/api/ping/{j.token}"
        out["restore_ping_url"] = f"{base}/api/ping/{j.token}/restore"
    return out


class JobIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    group_name: str = Field(default="", max_length=120)
    description: str = Field(default="", max_length=300)
    every_hours: float = Field(default=24, ge=0.25, le=24 * 31)
    grace_minutes: int = Field(default=60, ge=0, le=24 * 60)
    enabled: bool = True
    alerts_enabled: bool = True
    restore_every_days: int = Field(default=0, ge=0, le=365)

    @field_validator("name", "group_name", "description")
    @classmethod
    def _strip(cls, v: str) -> str:
        return v.strip()


def _get(db: Session, jid: int) -> BackupJob:
    j = db.get(BackupJob, jid)
    if j is None:
        raise HTTPException(404, "Backup job not found")
    return j


@router.get("/backups", dependencies=[Depends(require_page("backups"))])
def list_jobs(request: Request, db: Session = Depends(get_db), user: User = Depends(servers_user)):
    jobs = [_out(j, request, user.is_admin) for j in db.scalars(select(BackupJob).order_by(BackupJob.group_name, BackupJob.name))]
    since = _now() - timedelta(days=7)
    runs = db.scalars(select(BackupRun).where(BackupRun.ts >= since, BackupRun.status != "start")).all()
    counts = {s: sum(1 for j in jobs if j["state"] == s) for s in ("ok", "late", "failed", "running", "new", "paused")}
    return {"jobs": jobs, "can_manage": user.is_admin, "summary": {
        **counts, "total": len(jobs),
        "runs_7d": len(runs), "failed_runs_7d": sum(1 for r in runs if r.status == "fail"),
        "success_rate_7d": round(sum(1 for r in runs if r.status == "ok") * 100 / len(runs), 1) if runs else None}}


@router.get("/backups/{jid}/runs", dependencies=[Depends(require_page("backups"))])
def runs(jid: int, limit: int = Query(100, ge=1, le=500), db: Session = Depends(get_db), _: User = Depends(servers_user)):
    _get(db, jid)
    rows = db.scalars(select(BackupRun).where(BackupRun.job_id == jid).order_by(BackupRun.ts.desc()).limit(limit))
    return [{"ts": _iso(r.ts), "status": r.status, "message": r.message, "duration_secs": r.duration_secs,
             "size_bytes": r.size_bytes, "kind": r.kind or "backup"} for r in rows]


@router.post("/backups", status_code=201, dependencies=[Depends(require_page("backups"))])
def create(body: JobIn, request: Request, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    j = BackupJob(**body.model_dump(), token=secrets.token_urlsafe(24), created_at=_now(), last_status="", last_message="")
    try:
        with db.begin_nested():
            db.add(j)
            db.flush()
    except IntegrityError:
        raise HTTPException(409, "A backup job with that name already exists.")
    return _out(j, request, True)


@router.put("/backups/{jid}", dependencies=[Depends(require_page("backups"))])
def update(jid: int, body: JobIn, request: Request, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    j = _get(db, jid)
    for k, v in body.model_dump().items():
        setattr(j, k, v)
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:
        raise HTTPException(409, "A backup job with that name already exists.")
    return _out(j, request, True)


@router.post("/backups/{jid}/token", dependencies=[Depends(require_page("backups"))])
def new_token(jid: int, request: Request, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    j = _get(db, jid)
    j.token = secrets.token_urlsafe(24)
    return _out(j, request, True)


@router.delete("/backups/{jid}", status_code=204, dependencies=[Depends(require_page("backups"))])
def remove(jid: int, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    j = _get(db, jid)
    db.execute(delete(BackupRun).where(BackupRun.job_id == jid))
    db.delete(j)


@router.api_route("/ping/{token}", methods=["GET", "POST"])
def ping(token: str, request: Request, status: str = "ok", msg: str = Query("", max_length=2000),
         size: int | None = Query(None, ge=0), duration: float | None = Query(None, ge=0),
         db: Session = Depends(get_db)):
    """Called by the backup script itself; the token in the URL is the only credential."""
    if status not in PING_STATUSES:
        raise HTTPException(400, "status must be ok, fail or start")
    j = db.scalar(select(BackupJob).where(BackupJob.token == token)) if 16 <= len(token) <= 64 else None
    if j is None:
        raise HTTPException(404, "Unknown ping URL")
    now = _now()
    if status == "start":
        j.last_started_at = now
    elif duration is None and j.last_started_at and j.last_status == "start":
        duration = round((now - _aware(j.last_started_at)).total_seconds(), 1)
    j.last_ping_at, j.last_status, j.last_message = now, status, msg[:2000]
    if status == "ok":
        j.last_ok_at = now
    if status != "start":
        j.last_duration_secs, j.last_size_bytes = duration, size
    db.add(BackupRun(job_id=j.id, ts=now, status=status, message=msg[:2000], duration_secs=duration if status != "start" else None,
                     size_bytes=size, source_ip=(request.client.host if request.client else "")[:64]))
    return {"ok": True, "job": j.name, "status": status}


class RestoreIn(BaseModel):
    ok: bool
    message: str = Field(default="", max_length=2000)


@router.post("/backups/{jid}/restore", dependencies=[Depends(require_page("backups"))])
def log_restore(jid: int, body: RestoreIn, request: Request, db: Session = Depends(get_db), user: User = Depends(require_actor)):
    """Record a restore test done by hand (who did it goes in the message and the audit log)."""
    j = _get(db, jid)
    msg = body.message.strip() or ("Restored and checked" if body.ok else "Restore failed")
    record_restore(db, j, body.ok, f"{msg} (recorded by {user.username})", request.client.host if request.client else "")
    db.flush()
    return _out(j, request, user.is_admin)


@router.api_route("/ping/{token}/restore", methods=["GET", "POST"])
def ping_restore(token: str, request: Request, status: str = "ok", msg: str = Query("", max_length=2000),
                 duration: float | None = Query(None, ge=0), db: Session = Depends(get_db)):
    """Called by an automated restore test (restore into a scratch database, run checks, report)."""
    if status not in ("ok", "fail"):
        raise HTTPException(400, "status must be ok or fail")
    j = db.scalar(select(BackupJob).where(BackupJob.token == token)) if 16 <= len(token) <= 64 else None
    if j is None:
        raise HTTPException(404, "Unknown ping URL")
    record_restore(db, j, status == "ok", msg, request.client.host if request.client else "", duration)
    return {"ok": True, "job": j.name, "restore": status}
