"""
User management (admin only), ported from the legacy blueprints/users.py.

  GET    /api/users                 users + options (servers, hospitals) for the access pickers
  GET    /api/users/{id}            one user incl. server / hospital access
  POST   /api/users                 create
  PUT    /api/users/{id}            update
  POST   /api/users/{id}/reset-2fa  clear a lost authenticator
  DELETE /api/users/{id}

Rules kept from the legacy app: admins always get every permission; the last
active admin can't be demoted or disabled; nobody can delete themselves.
"""
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from werkzeug.security import generate_password_hash

from app.api.deps import require_admin
from app.core.db import get_db
from app.core.validators import Email
from app.models.user import User

router = APIRouter(prefix="/users", tags=["users"])

PERMS = ("can_view_servers", "can_view_alerts", "can_view_dvr", "can_view_dbmon")


class Permissions(BaseModel):
    can_view_servers: bool = True
    can_view_alerts: bool = True
    can_view_dvr: bool = True
    can_view_dbmon: bool = False


class UserIn(BaseModel):
    username: str = Field(min_length=2, max_length=64)
    email: Email
    role: Literal["admin", "user"] = "user"
    is_active: bool = True
    totp_required: bool = False
    permissions: Permissions = Permissions()
    server_access: list[str] = []
    hospital_access: list[int] = []

    @field_validator("username")
    @classmethod
    def _strip(cls, v: str) -> str:
        v = v.strip()
        if not v or any(c.isspace() for c in v):
            raise ValueError("Username can't contain spaces")
        return v


class UserCreate(UserIn):
    password: str = Field(min_length=8, max_length=1024)


class UserUpdate(UserIn):
    password: str | None = Field(default=None, max_length=1024)  # blank = keep

    @field_validator("password")
    @classmethod
    def _pw(cls, v: str | None) -> str | None:
        if v is None or v == "":
            return None
        if len(v) < 8:
            raise ValueError("Password must be at least 8 characters")
        return v


def _iso(v):
    return v.isoformat() if isinstance(v, datetime) else v


def _access(db: Session, user_id: int) -> tuple[list[str], list[int]]:
    servers = [r[0] for r in db.execute(
        text("SELECT table_name FROM user_server_access WHERE user_id = :u ORDER BY table_name"), {"u": user_id})]
    hospitals = [r[0] for r in db.execute(
        text("SELECT hospital_id FROM user_hospital_access WHERE user_id = :u ORDER BY hospital_id"), {"u": user_id})]
    return servers, hospitals


def _out(u: User, servers: list[str] | None = None, hospitals: list[int] | None = None) -> dict:
    d = {
        "id": u.id, "username": u.username, "email": u.email, "role": u.role,
        "is_active": bool(u.is_active), "totp_enabled": bool(u.totp_enabled),
        "totp_required": bool(u.totp_required),
        "last_login": _iso(u.last_login), "created_at": _iso(u.created_at),
        "permissions": {p: bool(getattr(u, p)) for p in PERMS},
    }
    if servers is not None:
        d["server_access"], d["hospital_access"] = servers, hospitals
    return d


def _set_access(db: Session, user_id: int, role: str, servers: list[str], hospitals: list[int]) -> None:
    db.execute(text("DELETE FROM user_server_access WHERE user_id = :u"), {"u": user_id})
    db.execute(text("DELETE FROM user_hospital_access WHERE user_id = :u"), {"u": user_id})
    if role == "admin":  # admins see everything; per-item access doesn't apply
        return
    for t in sorted(set(servers)):
        db.execute(text("INSERT INTO user_server_access (user_id, table_name) VALUES (:u, :t)"), {"u": user_id, "t": t})
    for h in sorted(set(hospitals)):
        db.execute(text("INSERT INTO user_hospital_access (user_id, hospital_id) VALUES (:u, :h)"), {"u": user_id, "h": h})


def _apply(u: User, body: UserIn) -> None:
    u.username, u.email, u.role = body.username, body.email.strip().lower(), body.role
    u.is_active, u.totp_required = body.is_active, body.totp_required
    for p in PERMS:
        setattr(u, p, True if body.role == "admin" else getattr(body.permissions, p))


def _taken(db: Session, body: UserIn, exclude_id: int | None = None) -> None:
    q = select(User.id).where((User.username == body.username) | (func.lower(User.email) == body.email.lower()))
    if exclude_id is not None:
        q = q.where(User.id != exclude_id)
    if db.scalar(q) is not None:
        raise HTTPException(409, "Username or email already exists.")


def _get(db: Session, user_id: int) -> User:
    u = db.get(User, user_id)
    if not u:
        raise HTTPException(404, "User not found")
    return u


def _options(db: Session) -> dict:
    servers = [dict(r._mapping) for r in db.execute(text(
        "SELECT table_name, system_name, location FROM machine_registry ORDER BY system_name, location"))]
    try:
        with db.begin_nested():
            hospitals = [dict(r._mapping) for r in db.execute(text("SELECT id, name FROM dvr_hospitals ORDER BY name"))]
    except Exception:  # DVR tables not created yet
        hospitals = []
    return {"servers": servers, "hospitals": hospitals}


@router.get("")
def list_users(db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    users = db.scalars(select(User).order_by(User.id)).all()
    counts = {r[0]: r[1] for r in db.execute(
        text("SELECT user_id, COUNT(*) FROM user_server_access GROUP BY user_id"))}
    rows = []
    for u in users:
        d = _out(u)
        d["server_count"] = counts.get(u.id, 0)
        rows.append(d)
    return {"users": rows, "me": admin.id, **_options(db)}


@router.get("/{user_id}")
def get_user(user_id: int, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    u = _get(db, user_id)
    return _out(u, *_access(db, user_id))


@router.post("", status_code=201)
def create_user(body: UserCreate, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    _taken(db, body)
    u = User(password_hash=generate_password_hash(body.password), totp_enabled=False)
    _apply(u, body)
    db.add(u)
    try:
        db.flush()
    except IntegrityError:
        raise HTTPException(409, "Username or email already exists.")
    _set_access(db, u.id, body.role, body.server_access, body.hospital_access)
    return _out(u, *_access(db, u.id))


@router.put("/{user_id}")
def update_user(user_id: int, body: UserUpdate, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    u = _get(db, user_id)
    _taken(db, body, exclude_id=user_id)
    if u.is_admin and u.is_active and (body.role != "admin" or not body.is_active):
        others = db.scalar(select(func.count()).select_from(User).where(
            User.role == "admin", User.is_active.is_(True), User.id != user_id))
        if not others:
            raise HTTPException(400, "This is the last active admin. Make another user admin first.")
    _apply(u, body)
    if body.password:
        u.password_hash = generate_password_hash(body.password)  # also ends their other sessions
    try:
        db.flush()
    except IntegrityError:
        raise HTTPException(409, "Username or email already exists.")
    _set_access(db, u.id, body.role, body.server_access, body.hospital_access)
    return _out(u, *_access(db, u.id))


@router.post("/{user_id}/reset-2fa")
def reset_2fa(user_id: int, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    u = _get(db, user_id)
    u.totp_secret, u.totp_enabled = None, False
    return _out(u)


@router.delete("/{user_id}", status_code=204)
def delete_user(user_id: int, db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    if user_id == admin.id:
        raise HTTPException(400, "You can't delete your own account.")
    u = _get(db, user_id)
    if u.is_admin and u.is_active:
        others = db.scalar(select(func.count()).select_from(User).where(
            User.role == "admin", User.is_active.is_(True), User.id != user_id))
        if not others:
            raise HTTPException(400, "This is the last active admin.")
    db.execute(text("DELETE FROM user_server_access WHERE user_id = :u"), {"u": user_id})
    db.execute(text("DELETE FROM user_hospital_access WHERE user_id = :u"), {"u": user_id})
    db.delete(u)
