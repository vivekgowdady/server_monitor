from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.security import SESSION_COOKIE, read_token
from app.models.user import User

# Sent as `detail` when an admin requires 2FA and the user hasn't set it up.
TWO_FACTOR_SETUP_REQUIRED = "two_factor_setup_required"


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "?"


def signed_in_user(request: Request, db: Session = Depends(get_db)) -> User:
    """Any valid session, including users who still have to set up 2FA.
    Only /auth/me and the 2FA setup endpoints use this directly."""
    data = read_token(request.cookies.get(SESSION_COOKIE), "session")
    if not data or not str(data.get("sub", "")).isdigit():
        raise HTTPException(401, "Not signed in")
    user = db.get(User, int(data["sub"]))
    if not user or not user.is_active or user.fingerprint() != data.get("fp"):
        raise HTTPException(401, "Session expired")
    return user


def current_user(user: User = Depends(signed_in_user)) -> User:
    """Signed in and allowed to use the app (same rule as the legacy app's
    _enforce_totp_required: an admin-required 2FA must be set up first)."""
    if user.totp_required and not user.totp_enabled:
        raise HTTPException(403, TWO_FACTOR_SETUP_REQUIRED)
    return user


def require_admin(user: User = Depends(current_user)) -> User:
    if not user.is_admin:
        raise HTTPException(403, "Admin only")
    return user
