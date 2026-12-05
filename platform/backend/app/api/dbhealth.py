"""
Database health (DB Monitor → Database health): PostgreSQL, MySQL, MariaDB, MongoDB, Redis, SQL Server and Oracle.

  GET    /api/db-health                    every target with its latest summary
  GET    /api/db-health/{id}?hours=6       full latest snapshot + trend samples (with per-engine graph metrics),
                                           and the AWS RDS instance it is, if its host is an RDS endpoint
  POST   /api/db-health                    (admin) add a target
  PUT    /api/db-health/{id}               (admin) change it (blank password = keep)
  DELETE /api/db-health/{id}               (admin)
  POST   /api/db-health/test               (admin) try a connection before saving
  POST   /api/db-health/{id}/check         (admin) check now

The password is Fernet-encrypted and never returned. Same page access as DB Monitor.
"""
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import require_admin
from app.core.access import require_page
from app.core.db import get_db
from app.models.cloud import CloudResource
from app.models.dbhealth import DbSample, DbTarget
from app.models.user import User
from app.services import dbhealth as svc
from app.services import notify

router = APIRouter(prefix="/db-health", tags=["db-health"])
viewer = require_page("dbmon")


def _iso(v):
    if v is None:
        return None
    return (v if v.tzinfo else v.replace(tzinfo=timezone.utc)).isoformat()


def _summary(t: DbTarget, admin: bool) -> dict:
    s = t.snapshot or {}
    c = s.get("connections") or {}
    out = {"id": t.id, "name": t.name, "engine": t.engine, "group_name": t.group_name, "status": t.status if t.enabled else "paused",
           "enabled": t.enabled, "alerts_enabled": t.alerts_enabled, "interval_secs": t.interval_secs,
           "last_check_at": _iso(t.last_check_at), "last_ok_at": _iso(t.last_ok_at), "last_error": t.last_error,
           "version": s.get("version"), "connections": c.get("total"), "max_connections": c.get("max"), "conn_pct": c.get("pct"),
           "rate": s.get("rate"), "rate_label": s.get("rate_label"), "cache_hit": s.get("cache_hit"),
           "role": (s.get("replication") or {}).get("role"), "replication_lag": (s.get("replication") or {}).get("lag_secs"),
           "blocked": len(s.get("blocked") or []), "long_running": len(s.get("long_running") or []),
           "longest_secs": max((x.get("seconds") or 0 for x in s.get("long_running") or []), default=0),
           "size_bytes": s.get("size_bytes"), "server_table": t.server_table,
           **{k: (s.get("metrics") or {}).get(k) for k in ("cpu", "reads", "writes", "mem_bytes", "avg_ms")}}
    if admin:
        out.update(host=t.host, port=t.port, dbname=t.dbname, username=t.username, ssl=t.ssl, collect_queries=t.collect_queries,
                   options=t.options or {})
    return out


@router.get("")
def list_targets(db: Session = Depends(get_db), user: User = Depends(viewer)):
    ts = db.scalars(select(DbTarget).order_by(DbTarget.group_name, DbTarget.name)).all()
    return {"targets": [_summary(t, user.is_admin) for t in ts], "can_manage": user.is_admin}


@router.get("/{tid}")
def target_detail(tid: int, hours: int = Query(6, ge=1, le=24 * 31), db: Session = Depends(get_db), user: User = Depends(viewer)):
    t = db.get(DbTarget, tid)
    if not t:
        raise HTTPException(404, "Database not found.")
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    samples = db.scalars(select(DbSample).where(DbSample.target_id == tid, DbSample.ts >= since).order_by(DbSample.ts)).all()
    step = max(1, len(samples) // 600)                       # at most ~600 points
    cols = ("up", "connections", "max_connections", "active", "blocked", "long_running", "tps", "cache_hit",
            "replication_lag", "size_bytes", "deadlocks", "slow_queries")
    return {**_summary(t, user.is_admin), "snapshot": t.snapshot or {}, "cloud": _rds_for(db, t.host),
            "samples": [{"ts": _iso(s.ts), **{c: getattr(s, c) for c in cols}, "m": s.metrics or {}} for s in samples[::step]]}


def _rds_for(db: Session, host: str) -> dict | None:
    """The RDS instance whose endpoint is this host (found by Cloud resources), for its CloudWatch graphs."""
    h = (host or "").lower().rstrip(".")
    if not h.endswith(".rds.amazonaws.com"):
        return None
    for r in db.scalars(select(CloudResource).where(CloudResource.kind == "rds")):
        if ((r.details or {}).get("endpoint") or "").lower() == h:
            return {"id": r.id, "name": r.name, "region": r.region, "type": r.type}
    return None


class TargetIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    engine: Literal["postgresql", "mysql", "mariadb", "mongodb", "redis", "mssql", "oracle"]
    host: str = Field(min_length=1, max_length=255, pattern=r"^[A-Za-z0-9.\-:\[\]_]+$")
    port: int = Field(ge=1, le=65535)
    dbname: str = Field(default="", max_length=120)
    username: str = Field(default="", max_length=120)          # Redis / MongoDB can run without one
    password: str = Field(default="", max_length=500)          # blank on update = keep
    ssl: Literal["disable", "prefer", "require", "verify-full"] = "prefer"
    interval_secs: int = Field(default=60, ge=15, le=3600)
    enabled: bool = True
    alerts_enabled: bool = True
    collect_queries: bool = False
    group_name: str = Field(default="", max_length=120)
    server_table: str | None = Field(default=None, max_length=120)   # the server it runs on (host CPU / RAM graphs)
    auth_source: str = Field(default="", max_length=120, pattern=r"^[A-Za-z0-9_\-]*$")   # MongoDB
    srv: bool = False                                                 # MongoDB mongodb+srv:// (Atlas)
    redis_db: int = Field(default=0, ge=0, le=255)                    # Redis

    @field_validator("name", "host", "dbname", "username", "group_name")
    @classmethod
    def _strip(cls, v: str) -> str:
        return v.strip()

    @field_validator("server_table")
    @classmethod
    def _blank_none(cls, v: str | None) -> str | None:
        return (v or "").strip() or None

    @model_validator(mode="after")
    def _need_user(self):
        if self.engine in ("postgresql", "mysql", "mariadb", "mssql", "oracle") and not self.username:
            raise ValueError("Enter the read-only user.")
        if self.engine == "oracle" and not self.dbname:
            raise ValueError("Enter the Oracle service name.")
        return self

    def options(self) -> dict:
        if self.engine == "mongodb":
            return {"auth_source": self.auth_source or "admin", "srv": self.srv}
        if self.engine == "redis":
            return {"db": self.redis_db}
        return {}


def _encrypt(password: str) -> str:
    try:
        return notify.encrypt_config({"password": password})
    except notify.ChannelConfigError as e:
        raise HTTPException(503, str(e).replace("channel secrets", "database passwords"))


def _apply(t: DbTarget, body: TargetIn) -> None:
    for k in ("name", "engine", "host", "port", "dbname", "username", "ssl", "interval_secs", "enabled", "alerts_enabled",
              "collect_queries", "group_name", "server_table"):
        setattr(t, k, getattr(body, k))
    t.options = body.options()
    if body.password:
        t.secret = _encrypt(body.password)


@router.post("", status_code=201)
def create_target(body: TargetIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    if not body.password and body.engine not in ("redis", "mongodb"):
        raise HTTPException(422, "Enter the password of the read-only account.")
    t = DbTarget(created_at=datetime.now(timezone.utc), status="unknown", snapshot={})
    _apply(t, body)
    try:
        with db.begin_nested():
            db.add(t)
            db.flush()
    except IntegrityError:
        raise HTTPException(409, "A database with that name already exists.")
    return _summary(t, True)


@router.put("/{tid}")
def update_target(tid: int, body: TargetIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    t = db.get(DbTarget, tid)
    if not t:
        raise HTTPException(404, "Database not found.")
    moved = (t.engine, t.host, t.port) != (body.engine, body.host, body.port)
    _apply(t, body)
    if moved:                                               # a different server: old counters mean nothing
        t.snapshot, t.status, t.last_ok_at = {}, "unknown", None
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:
        raise HTTPException(409, "A database with that name already exists.")
    return _summary(t, True)


@router.delete("/{tid}", status_code=204)
def delete_target(tid: int, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    t = db.get(DbTarget, tid)
    if t:
        db.query(DbSample).filter(DbSample.target_id == tid).delete()
        db.delete(t)


class TestIn(TargetIn):
    id: int | None = None                                   # editing: use the saved password if none given


@router.post("/test")
def test_target(body: TestIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    t = DbTarget()
    _apply_plain(t, body)
    pw = body.password
    if not pw and body.id:
        saved = db.get(DbTarget, body.id)
        pw = svc.password_of(saved) if saved and saved.secret else ""
    try:
        conn = svc.connect(t, pw)
        try:
            snap = svc.collect(t, conn, False)
        finally:
            conn.close()
    except Exception as e:
        return {"ok": False, "error": svc.clean_error(e, pw)}
    missing = []
    if snap.get("slow_statements") is None:
        missing.append(snap.get("slow_statements_note", ""))
    return {"ok": True, "version": snap.get("version"), "role": (snap.get("replication") or {}).get("role"),
            "connections": (snap.get("connections") or {}).get("total"), "notes": [m for m in missing if m]}


def _apply_plain(t: DbTarget, body: TargetIn) -> None:
    for k in ("engine", "host", "port", "dbname", "username", "ssl"):
        setattr(t, k, getattr(body, k))
    t.options = body.options()


@router.post("/{tid}/check")
def check_now(tid: int, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    t = db.get(DbTarget, tid)
    if not t:
        raise HTTPException(404, "Database not found.")
    svc.check_target(db, t, datetime.now(timezone.utc))
    return _summary(t, True)
