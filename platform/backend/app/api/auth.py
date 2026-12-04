"""
Login flow (same rules as the legacy Flask app):

  POST /api/auth/login   username/email + password
       → 200 {user}                      signed in
       → 200 {two_factor_required: true} 2FA pending (short-lived rm_2fa cookie)
  POST /api/auth/2fa     6-digit code → 200 {user}
  POST /api/auth/logout
  GET  /api/auth/me
"""
from datetime import datetime, timedelta, timezone

import pyotp
import qrcode
import qrcode.image.svg

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.api.deps import client_ip, signed_in_user
from app.core.config import get_settings
from app.core import access
from app.core.db import get_db
from app.core.security import (
    SESSION_COOKIE, TWO_FACTOR_COOKIE, check_totp, login_limiter, make_token,
    read_token, two_factor_limiter, verify_password,
)
from app.models.user import User

router = APIRouter(prefix="/auth", tags=["auth"])


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=254)
    password: str = Field(min_length=1, max_length=1024)


class TwoFactorIn(BaseModel):
    code: str = Field(min_length=6, max_length=8)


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
        )


class LoginOut(BaseModel):
    two_factor_required: bool = False
    user: UserOut | None = None


def _set_cookie(response: Response, name: str, value: str, max_age: int) -> None:
    response.set_cookie(
        name, value, max_age=max_age, httponly=True, samesite="lax",
        secure=get_settings().session_cookie_secure, path="/api",
    )


def _sign_in(response: Response, user: User, db: Session) -> LoginOut:
    s = get_settings()
    token = make_token(user.id, user.fingerprint(), "session", timedelta(days=s.session_days))
    _set_cookie(response, SESSION_COOKIE, token, s.session_days * 86400)
    response.delete_cookie(TWO_FACTOR_COOKIE, path="/api")
    user.last_login = datetime.now(timezone.utc)
    db.add(user)
    return LoginOut(user=UserOut.of(user))


@router.post("/login", response_model=LoginOut)
def login(body: LoginIn, request: Request, response: Response, db: Session = Depends(get_db)):
    ident = body.username.strip()
    key = f"{client_ip(request)}|{ident.lower()}"
    if login_limiter.blocked(key):
        raise HTTPException(429, "Too many failed attempts. Try again in a few minutes.")

    user = db.scalars(select(User).where(or_(
        User.username == ident, func.lower(User.email) == ident.lower()))).first()
    ok = verify_password(user.password_hash if user else None, body.password)
    if not (user and ok and user.is_active):
        login_limiter.hit(key)
        raise HTTPException(401, "Invalid username/email or password.")
    login_limiter.reset(key)

    if user.totp_enabled:
        s = get_settings()
        token = make_token(user.id, user.fingerprint(), "2fa", timedelta(minutes=s.two_factor_minutes))
        _set_cookie(response, TWO_FACTOR_COOKIE, token, s.two_factor_minutes * 60)
        response.delete_cookie(SESSION_COOKIE, path="/api")
        return LoginOut(two_factor_required=True)
    return _sign_in(response, user, db)


@router.post("/2fa", response_model=LoginOut)
def verify_two_factor(body: TwoFactorIn, request: Request, response: Response,
                      db: Session = Depends(get_db)):
    data = read_token(request.cookies.get(TWO_FACTOR_COOKIE), "2fa")
    if not data or not str(data.get("sub", "")).isdigit():
        raise HTTPException(401, "Sign in again.")
    user = db.get(User, int(data["sub"]))
    if not user or not user.is_active or not user.totp_enabled or user.fingerprint() != data.get("fp"):
        raise HTTPException(401, "Sign in again.")

    key = f"{client_ip(request)}|2fa|{user.id}"
    if two_factor_limiter.blocked(key):
        response.delete_cookie(TWO_FACTOR_COOKIE, path="/api")
        raise HTTPException(429, "Too many wrong codes. Sign in again in a few minutes.")
    if not check_totp(user.totp_secret, user.id, body.code):
        two_factor_limiter.hit(key)
        raise HTTPException(401, "Invalid code. Check your authenticator app and try again.")
    two_factor_limiter.reset(key)
    return _sign_in(response, user, db)


@router.post("/logout", status_code=204)
def logout(response: Response):
    response.delete_cookie(SESSION_COOKIE, path="/api")
    response.delete_cookie(TWO_FACTOR_COOKIE, path="/api")


@router.get("/me", response_model=UserOut)
def me(user: User = Depends(signed_in_user)):
    return UserOut.of(user)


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


@router.post("/2fa/confirm", response_model=UserOut)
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
    db.add(user)
    return UserOut.of(user)
