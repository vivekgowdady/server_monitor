"""
Sign-in sessions (user_sessions) and 2FA recovery codes.

Every sign-in creates a row; its id goes into the session JWT as `sid`, so a
session can be ended from the server (sign out, an admin's revoke, a password
change) even though the JWT itself is still valid.
"""
import json
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import Request
from sqlalchemy import select, update
from sqlalchemy.orm import Session
from werkzeug.security import check_password_hash, generate_password_hash

from app.models.audit import UserSession
from app.models.user import User

RECOVERY_CODES = 10
_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"          # no 0/o, 1/l/i


def now() -> datetime:
    return datetime.now(timezone.utc)


def aware(v: datetime | None) -> datetime | None:
    return v if v is None or v.tzinfo else v.replace(tzinfo=timezone.utc)


def start(db: Session, request: Request, user: User, method: str, days: int) -> str:
    sid = secrets.token_urlsafe(24)
    t = now()
    db.add(UserSession(id=sid, user_id=user.id, created_at=t, last_seen_at=t, expires_at=t + timedelta(days=days),
                       ip=(request.client.host if request.client else "")[:64],
                       user_agent=(request.headers.get("user-agent") or "")[:300], method=method))
    db.flush()
    return sid


def active(db: Session, user_id: int | None = None) -> list[UserSession]:
    q = select(UserSession).where(UserSession.revoked_at.is_(None))
    if user_id is not None:
        q = q.where(UserSession.user_id == user_id)
    t = now()
    return [s for s in db.scalars(q.order_by(UserSession.last_seen_at.desc())).all()
            if not s.expires_at or aware(s.expires_at) > t]


def revoke(db: Session, sid: str, by: int | None) -> bool:
    s = db.get(UserSession, sid)
    if not s or s.revoked_at is not None:
        return False
    s.revoked_at, s.revoked_by = now(), by
    return True


def revoke_user(db: Session, user_id: int, by: int | None, keep: str | None = None) -> int:
    q = update(UserSession).where(UserSession.user_id == user_id, UserSession.revoked_at.is_(None))
    if keep:
        q = q.where(UserSession.id != keep)
    return db.execute(q.values(revoked_at=now(), revoked_by=by)).rowcount or 0


def out(s: UserSession, current: str | None = None, names: dict | None = None) -> dict:
    iso = lambda v: aware(v).isoformat() if v else None  # noqa: E731
    d = {"id": s.id, "user_id": s.user_id, "created_at": iso(s.created_at), "last_seen_at": iso(s.last_seen_at),
         "expires_at": iso(s.expires_at), "ip": s.ip, "user_agent": s.user_agent, "method": s.method,
         "current": s.id == current}
    if names is not None:
        d["username"] = names.get(s.user_id, f"#{s.user_id}")
    return d


# ── recovery codes ──

def new_recovery_codes(user: User) -> list[str]:
    """Replace the user's codes with fresh ones; the plain codes are shown once."""
    codes = ["".join(secrets.choice(_ALPHABET) for _ in range(4)) + "-" + "".join(secrets.choice(_ALPHABET) for _ in range(4))
             for _ in range(RECOVERY_CODES)]
    user.totp_recovery = json.dumps([generate_password_hash(c) for c in codes])
    return codes


def _hashes(user: User) -> list[str]:
    try:
        v = json.loads(user.totp_recovery or "[]")
    except ValueError:
        return []
    return [h for h in v if isinstance(h, str)] if isinstance(v, list) else []


def recovery_left(user: User) -> int:
    return len(_hashes(user))


def use_recovery_code(user: User, code: str) -> bool:
    """True and burns the code if it is one of the user's unused codes."""
    code = (code or "").strip().lower().replace(" ", "")
    if len(code) == 8:
        code = code[:4] + "-" + code[4:]
    if len(code) != 9:
        return False
    hashes = _hashes(user)
    for h in hashes:
        if check_password_hash(h, code):
            hashes.remove(h)
            user.totp_recovery = json.dumps(hashes)
            return True
    return False
