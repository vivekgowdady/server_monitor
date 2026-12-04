"""
Login flow (same rules as the legacy Flask app):

  POST /api/auth/login   username/email + password
       → 200 {user}                      signed in
       → 200 {two_factor_required: true} 2FA pending (short-lived rm_2fa cookie)
  POST /api/auth/2fa     6-digit code (or a one-time recovery code) → 200 {user}
  POST /api/auth/logout  ends this session server-side too
  GET  /api/auth/me
  POST /api/auth/2fa/recovery-codes   {code} → 10 new one-time recovery codes

Every sign-in creates a user_sessions row (its id is the token's `sid`) and
every attempt, good or bad, is written to the audit trail.
"""
from datetime import datetime, timedelta, timezone

import pyotp
import qrcode
import qrcode.image.svg

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.api.deps import check_ip, client_ip, current_user, signed_in_user
from app.core.config import get_settings
from app.core import access
from app.core.db import get_db
from app.core.security import (
    SESSION_COOKIE, TWO_FACTOR_COOKIE, check_totp, login_limiter, make_token,
    read_token, two_factor_limiter, verify_password,
)
from app.models.user import User
from app.services import audit, sessions

router = APIRouter(prefix="/auth", tags=["auth"])


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=254)
    password: str = Field(min_length=1, max_length=1024)


class TwoFactorIn(BaseModel):
    code: str = Field(min_length=6, max_length=20)       # 6 digits, or a recovery code (xxxx-xxxx)


class UserOut(BaseModel):
    id: int
    username: str
    email: str
    role: str
    is_admin: bool
    totp_enabled: bool
    totp_required: bool
    avatar_ver: int = 0
    permissions: dict[str, bool]
    role_label: str = ""
    pages: list[str] = []
    can_act: bool = True
    can_audit: bool = False
    recovery_codes_left: int = 0
    phone: str = ""

    @classmethod
    def of(cls, u: User) -> "UserOut":
        return cls(
            id=u.id, username=u.username, email=u.email, role=u.role,
            is_admin=u.is_admin, totp_enabled=bool(u.totp_enabled),
            totp_required=bool(u.totp_required), avatar_ver=u.avatar_ver or 0,
            permissions={
                "servers": u.is_admin or u.can_view_servers,
                "alerts": u.is_admin or u.can_view_alerts,
                "dvr": u.is_admin or u.can_view_dvr,
                "dbmon": u.is_admin or u.can_view_dbmon,
            },
            role_label=access.ROLES.get(u.role, (u.role,))[0], pages=access.pages_of(u), can_act=access.can_act(u),
            can_audit=access.can_audit(u), recovery_codes_left=sessions.recovery_left(u) if u.totp_enabled else 0,
            phone=u.phone or "",
        )


class LoginOut(BaseModel):
    two_factor_required: bool = False
    user: UserOut | None = None


def _set_cookie(response: Response, name: str, value: str, max_age: int) -> None:
    response.set_cookie(
        name, value, max_age=max_age, httponly=True, samesite="lax",
        secure=get_settings().session_cookie_secure, path="/api",
    )


def session_cookie(response: Response, user: User, sid: str) -> None:
    s = get_settings()
    token = make_token(user.id, user.fingerprint(), "session", timedelta(days=s.session_days), sid=sid)
    _set_cookie(response, SESSION_COOKIE, token, s.session_days * 86400)


def _sign_in(response: Response, user: User, db: Session, request: Request, method: str = "password",
             detail: dict | None = None) -> LoginOut:
    sid = sessions.start(db, request, user, method, get_settings().session_days)
    session_cookie(response, user, sid)
    response.delete_cookie(TWO_FACTOR_COOKIE, path="/api")
    user.last_login = datetime.now(timezone.utc)
    db.add(user)
    audit.log(db, request, "auth.login", user=user, target=f"user:{user.id}",
              detail={"method": method, "session": sid[:8], **(detail or {})})
    return LoginOut(user=UserOut.of(user))


def _ip_gate(request: Request, db: Session, who: str) -> None:
    try:
        check_ip(request, db)
    except HTTPException:
        audit.log(db, request, "auth.login", actor=who, result="denied", detail={"reason": "ip not allowed"})
        raise


@router.post("/login", response_model=LoginOut)
def login(body: LoginIn, request: Request, response: Response, db: Session = Depends(get_db)):
    ident = body.username.strip()
    _ip_gate(request, db, ident)
    key = f"{client_ip(request)}|{ident.lower()}"
    if login_limiter.blocked(key):
        audit.log(db, request, "auth.login", actor=ident, result="denied", detail={"reason": "too many attempts"})
        raise HTTPException(429, "Too many failed attempts. Try again in a few minutes.")

    user = db.scalars(select(User).where(or_(
        User.username == ident, func.lower(User.email) == ident.lower()))).first()
    ok = verify_password(user.password_hash if user else None, body.password)
    if not (user and ok and user.is_active):
        login_limiter.hit(key)
        audit.log(db, request, "auth.login", actor=ident, result="failed",
                  target=f"user:{user.id}" if user else "",
                  detail={"reason": "inactive account" if user and ok else "bad credentials"})
        raise HTTPException(401, "Invalid username/email or password.")
    login_limiter.reset(key)

    if user.totp_enabled:
        s = get_settings()
        token = make_token(user.id, user.fingerprint(), "2fa", timedelta(minutes=s.two_factor_minutes))
        _set_cookie(response, TWO_FACTOR_COOKIE, token, s.two_factor_minutes * 60)
        response.delete_cookie(SESSION_COOKIE, path="/api")
        return LoginOut(two_factor_required=True)
    return _sign_in(response, user, db, request)


@router.post("/2fa", response_model=LoginOut)
def verify_two_factor(body: TwoFactorIn, request: Request, response: Response,
                      db: Session = Depends(get_db)):
    data = read_token(request.cookies.get(TWO_FACTOR_COOKIE), "2fa")
    if not data or not str(data.get("sub", "")).isdigit():
        raise HTTPException(401, "Sign in again.")
    user = db.get(User, int(data["sub"]))
    if not user or not user.is_active or not user.totp_enabled or user.fingerprint() != data.get("fp"):
        raise HTTPException(401, "Sign in again.")
    _ip_gate(request, db, user.username)

    key = f"{client_ip(request)}|2fa|{user.id}"
    if two_factor_limiter.blocked(key):
        response.delete_cookie(TWO_FACTOR_COOKIE, path="/api")
        raise HTTPException(429, "Too many wrong codes. Sign in again in a few minutes.")
    code = body.code.strip()
    used_recovery = False
    if not (code.isdigit() and check_totp(user.totp_secret, user.id, code)):
        used_recovery = not code.isdigit() and sessions.use_recovery_code(user, code)
        if not used_recovery:
            two_factor_limiter.hit(key)
            audit.log(db, request, "auth.2fa", user=user, target=f"user:{user.id}", result="failed")
            raise HTTPException(401, "Invalid code. Check your authenticator app (or use a recovery code) and try again.")
    two_factor_limiter.reset(key)
    method = str(data.get("m") or "password")
    extra = {"recovery_code": True, "recovery_codes_left": sessions.recovery_left(user)} if used_recovery else {}
    return _sign_in(response, user, db, request, method if method in ("password", "google") else "password", extra)


@router.post("/logout", status_code=204)
def logout(request: Request, response: Response, db: Session = Depends(get_db)):
    data = read_token(request.cookies.get(SESSION_COOKIE), "session")
    if data and data.get("sid") and str(data.get("sub", "")).isdigit():
        user = db.get(User, int(data["sub"]))
        if sessions.revoke(db, str(data["sid"]), int(data["sub"])):
            audit.log(db, request, "auth.logout", user=user, target=f"user:{data['sub']}")
    response.delete_cookie(SESSION_COOKIE, path="/api")
    response.delete_cookie(TWO_FACTOR_COOKIE, path="/api")


@router.get("/me", response_model=UserOut)
def me(user: User = Depends(signed_in_user), db: Session = Depends(get_db)):
    from app.services import policy  # noqa: PLC0415
    out = UserOut.of(user)
    out.totp_required = policy.two_factor_required(db, user)   # the app shows the 2FA setup screen when unmet
    return out


# ── 2FA setup (same flow as the legacy profile page) ──

class TwoFactorSetupOut(BaseModel):
    secret: str
    otpauth_uri: str
    qr_svg: str


@router.post("/2fa/setup", response_model=TwoFactorSetupOut)
def two_factor_setup(user: User = Depends(signed_in_user), db: Session = Depends(get_db)):
    if user.totp_enabled:
        raise HTTPException(400, "2FA is already enabled on this account.")
    # Reuse an unconfirmed secret so a repeat call doesn't break a QR code
    # the user already scanned.
    if not user.totp_secret:
        user.totp_secret = pyotp.random_base32()
        db.add(user)
    uri = pyotp.TOTP(user.totp_secret).provisioning_uri(name=user.email, issuer_name="InfraPulse")
    img = qrcode.make(uri, image_factory=qrcode.image.svg.SvgPathImage, box_size=8, border=2)
    return TwoFactorSetupOut(secret=user.totp_secret, otpauth_uri=uri, qr_svg=img.to_string(encoding="unicode"))


class TwoFactorConfirmOut(UserOut):
    recovery_codes: list[str] = []


@router.post("/2fa/confirm", response_model=TwoFactorConfirmOut)
def two_factor_confirm(body: TwoFactorIn, request: Request, user: User = Depends(signed_in_user),
                       db: Session = Depends(get_db)):
    if user.totp_enabled:
        raise HTTPException(400, "2FA is already enabled on this account.")
    key = f"{client_ip(request)}|2fa-setup|{user.id}"
    if two_factor_limiter.blocked(key):
        raise HTTPException(429, "Too many wrong codes. Try again in a few minutes.")
    if not check_totp(user.totp_secret, user.id, body.code):
        two_factor_limiter.hit(key)
        raise HTTPException(400, "That code didn't match. Check the current 6-digit code in your app.")
    two_factor_limiter.reset(key)
    user.totp_enabled = True
    codes = sessions.new_recovery_codes(user)
    db.add(user)
    audit.log(db, request, "user.2fa_enabled", user=user, target=f"user:{user.id}")
    return TwoFactorConfirmOut(**UserOut.of(user).model_dump(), recovery_codes=codes)


class RecoveryCodesOut(BaseModel):
    recovery_codes: list[str]


@router.post("/2fa/recovery-codes", response_model=RecoveryCodesOut)
def regenerate_recovery_codes(body: TwoFactorIn, request: Request, user: User = Depends(current_user),
                              db: Session = Depends(get_db)):
    """New set of recovery codes (the old ones stop working). Needs a current authenticator code."""
    if not user.totp_enabled:
        raise HTTPException(400, "Turn on 2-step verification first.")
    key = f"{client_ip(request)}|2fa-codes|{user.id}"
    if two_factor_limiter.blocked(key):
        raise HTTPException(429, "Too many wrong codes. Try again in a few minutes.")
    if not check_totp(user.totp_secret, user.id, body.code):
        two_factor_limiter.hit(key)
        raise HTTPException(400, "Enter a current code from your authenticator app.")
    codes = sessions.new_recovery_codes(user)
    db.add(user)
    audit.log(db, request, "user.recovery_codes", target=f"user:{user.id}")
    return RecoveryCodesOut(recovery_codes=codes)
