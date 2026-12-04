from datetime import datetime, timedelta, timezone

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.security import SESSION_COOKIE, read_token
from app.models.user import User

# Sent as `detail` when an admin requires 2FA and the user hasn't set it up.
TWO_FACTOR_SETUP_REQUIRED = "two_factor_setup_required"


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "?"


NETWORK_NOT_ALLOWED = "Sign-in isn't allowed from your network. Ask an administrator to add it to the IP allowlist."


def check_ip(request: Request, db: Session) -> None:
    """Security policy: when an IP allowlist is set, only those networks may use the app."""
    from app.services import policy  # noqa: PLC0415
    if not policy.ip_allowed(client_ip(request), policy.allowlist(db)):
        raise HTTPException(403, NETWORK_NOT_ALLOWED)


def signed_in_user(request: Request, db: Session = Depends(get_db)) -> User:
    """Any valid session, including users who still have to set up 2FA.
    Only /auth/me and the 2FA setup endpoints use this directly.
    The session must exist and not be revoked, expired or idle too long."""
    from app.models.audit import UserSession  # noqa: PLC0415
    from app.services import policy  # noqa: PLC0415
    check_ip(request, db)
    data = read_token(request.cookies.get(SESSION_COOKIE), "session")
    if not data or not str(data.get("sub", "")).isdigit() or not data.get("sid"):
        raise HTTPException(401, "Not signed in")
    user = db.get(User, int(data["sub"]))
    if not user or not user.is_active or user.fingerprint() != data.get("fp"):
        raise HTTPException(401, "Session expired")
    sess = db.get(UserSession, str(data["sid"]))
    now = datetime.now(timezone.utc)
    aware = lambda v: v if v is None or v.tzinfo else v.replace(tzinfo=timezone.utc)  # noqa: E731
    if sess is None or sess.user_id != user.id or sess.revoked_at is not None or (sess.expires_at and aware(sess.expires_at) < now):
        raise HTTPException(401, "Session ended. Sign in again.")
    idle = policy.int_setting(db, "session_idle_minutes", 0)
    last = aware(sess.last_seen_at) or aware(sess.created_at)
    if idle and last and now - last > timedelta(minutes=idle):
        sess.revoked_at = now
        db.commit()
        raise HTTPException(401, "Signed out after inactivity. Sign in again.")
    if last is None or now - last > timedelta(seconds=60):
        sess.last_seen_at = now
    request.state.session_id = sess.id
    request.state.user = user
    request.state.actor = (user.id, user.username)  # plain values: still readable after a rollback
    request.state.audit_bind = db.get_bind()      # lets the audit middleware record this request
    return user


def current_user(request: Request, user: User = Depends(signed_in_user), db: Session = Depends(get_db)) -> User:
    """Signed in and allowed to use the app (same rule as the legacy app's
    _enforce_totp_required: an admin-required 2FA must be set up first;
    the 'require 2FA for admins' policy adds every Super Admin)."""
    from app.services import policy  # noqa: PLC0415
    if not user.totp_enabled and policy.two_factor_required(db, user):
        raise HTTPException(403, TWO_FACTOR_SETUP_REQUIRED)
    return user


def require_admin(user: User = Depends(current_user)) -> User:
    if not user.is_admin:
        raise HTTPException(403, "Admin only")
    return user
