"""
Sign-in extras: password reset by email code, and Google sign-in.

  GET  /api/auth/options               what the login page offers (Google button, reset by email)
  POST /api/auth/forgot                {email} → a 6-digit code is emailed (if the account exists)
  POST /api/auth/forgot/verify         {email, code} → is the code right
  POST /api/auth/forgot/reset          {email, code, password} → new password
  GET  /api/auth/google/start          redirect to Google
  GET  /api/auth/google/callback       back from Google → signed in (or 2FA step)

Same rules as the legacy app: Google only signs in accounts an admin already
created (matched by verified email); 2FA still applies; reset codes are
hashed, expire after 15 minutes and burn after 5 wrong tries; the answer to
"forgot" never reveals whether an email has an account.
"""
import logging
import os
import secrets
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import httpx
import jwt
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from werkzeug.security import check_password_hash, generate_password_hash

from app.api.auth import _ip_gate, _set_cookie, _sign_in
from app.api.deps import client_ip
from app.core.config import get_settings
from app.core.db import get_db
from app.core.security import SESSION_COOKIE, TWO_FACTOR_COOKIE, RateLimiter, make_token, read_token
from app.core.validators import Email
from app.models.user import User
from app.services import app_settings as store
from app.services import audit, notify, sessions

log = logging.getLogger(__name__)
router = APIRouter(prefix="/auth", tags=["auth"])

OTP_MINUTES = 15
OTP_MAX_ATTEMPTS = 5
GOOGLE_AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN = "https://oauth2.googleapis.com/token"
STATE_COOKIE = "ip_gstate"
forgot_limiter = RateLimiter(5, 60 * 60)          # reset emails per IP per hour
otp_limiter = RateLimiter(10, 15 * 60)            # code checks per IP per 15 min


def _now():
    return datetime.now(timezone.utc)


# ── what the login page shows ──

def google_config(db: Session) -> dict:
    return {"enabled": store.get(db, "google_sso_enabled", "0") == "1",
            "client_id": store.get(db, "google_client_id", ""),
            "client_secret": store.get_encrypted(db, "google_client_secret", ""),
            "allowed_domain": store.get(db, "google_allowed_domain", "")}


def google_ready(db: Session) -> bool:
    g = google_config(db)
    return g["enabled"] and bool(g["client_id"]) and bool(g["client_secret"])


def smtp_ready(db: Session) -> bool:
    smtp = notify.smtp_settings(db)
    return bool(smtp.get("host") and smtp.get("username") and smtp.get("password"))


@router.get("/options")
def options(db: Session = Depends(get_db)):
    return {"google": google_ready(db), "password_reset": smtp_ready(db),
            "app_name": store.get(db, "app_name", "InfraPulse") or "InfraPulse"}


# ── forgot password ──

class ForgotIn(BaseModel):
    email: Email


class CodeIn(ForgotIn):
    code: str = Field(min_length=6, max_length=6, pattern=r"^\d{6}$")


class ResetIn(CodeIn):
    password: str = Field(min_length=8, max_length=1024)


def _user_by_email(db: Session, email: str) -> User | None:
    return db.scalars(select(User).where(func.lower(User.email) == email.strip().lower())).first()


def _check_code(db: Session, request: Request, body: CodeIn) -> User:
    key = f"{client_ip(request)}|otp"
    if otp_limiter.blocked(key):
        raise HTTPException(429, "Too many attempts. Try again in a few minutes.")
    otp_limiter.hit(key)
    user = _user_by_email(db, body.email)
    bad = HTTPException(400, "That code is wrong or has expired. Ask for a new one.")
    if not user or not user.is_active or not user.reset_otp_hash or not user.reset_otp_expires:
        raise bad
    expires = user.reset_otp_expires if user.reset_otp_expires.tzinfo else user.reset_otp_expires.replace(tzinfo=timezone.utc)
    if _now() > expires or (user.reset_otp_attempts or 0) >= OTP_MAX_ATTEMPTS:
        raise bad
    if not check_password_hash(user.reset_otp_hash, body.code):
        user.reset_otp_attempts = (user.reset_otp_attempts or 0) + 1
        if user.reset_otp_attempts >= OTP_MAX_ATTEMPTS:      # burn it: no brute-forcing the 6 digits
            user.reset_otp_hash, user.reset_otp_expires = None, None
        db.commit()
        raise bad
    return user


@router.post("/forgot")
def forgot(body: ForgotIn, request: Request, background: BackgroundTasks, db: Session = Depends(get_db)):
    key = f"{client_ip(request)}|reset"
    if forgot_limiter.blocked(key):
        raise HTTPException(429, "Too many requests. Try again later.")
    forgot_limiter.hit(key)
    if not smtp_ready(db):
        raise HTTPException(503, "Password reset by email isn't set up yet. Ask an administrator to reset your password.")
    generic = {"ok": True, "message": "If that email belongs to an account, a 6-digit code is on its way. It expires in 15 minutes."}
    user = _user_by_email(db, body.email)
    code = f"{secrets.randbelow(1_000_000):06d}"
    code_hash = generate_password_hash(code)       # also for unknown emails: the answer takes as long either way
    if not user or not user.is_active:
        return generic
    user.reset_otp_hash = code_hash
    user.reset_otp_expires = _now() + timedelta(minutes=OTP_MINUTES)
    user.reset_otp_attempts = 0
    db.commit()
    app = store.get(db, "app_name", "InfraPulse") or "InfraPulse"
    smtp, uid, to, name = notify.smtp_settings(db), user.id, user.email, user.username

    def send():
        err = notify.send_plain_email(smtp, [to], f"{app} password reset code: {code}",
                                      f"Hello {name},\n\nYour {app} password reset code is: {code}\n\n"
                                      f"It expires in {OTP_MINUTES} minutes. If you didn't ask to reset your password, "
                                      "ignore this email: your password stays the same.\n")
        if err:
            log.warning("password reset email to user %s failed: %s", uid, err)
    # After the response: a slow SMTP round trip would otherwise show which emails have accounts.
    background.add_task(send)
    return generic


@router.post("/forgot/verify")
def forgot_verify(body: CodeIn, request: Request, db: Session = Depends(get_db)):
    _check_code(db, request, body)
    return {"ok": True}


@router.post("/forgot/reset")
def forgot_reset(body: ResetIn, request: Request, db: Session = Depends(get_db)):
    user = _check_code(db, request, body)
    user.password_hash = generate_password_hash(body.password)      # also signs out every old session
    user.reset_otp_hash, user.reset_otp_expires, user.reset_otp_attempts = None, None, 0
    sessions.revoke_user(db, user.id, user.id)
    audit.log(db, request, "auth.password_reset", user=user, target=f"user:{user.id}", detail={"via": "email code"})
    log.warning("Password reset by email code for user %s", user.id)
    return {"ok": True, "message": "Password changed. Sign in with your new password."}


# ── Google sign-in ──

def _redirect_uri(request: Request) -> str:
    base = os.getenv("PLATFORM_PUBLIC_URL", "").rstrip("/") or str(request.base_url).rstrip("/")
    return f"{base}/api/auth/google/callback"


def _back(error: str | None = None, step: str | None = None) -> RedirectResponse:
    q = urlencode({k: v for k, v in (("error", error), ("step", step)) if v})
    return RedirectResponse(f"/login{'?' + q if q else ''}", status_code=303)


@router.get("/google/start")
def google_start(request: Request, db: Session = Depends(get_db)):
    if not google_ready(db):
        return _back("Google sign-in isn't turned on.")
    g = google_config(db)
    state = secrets.token_urlsafe(24)
    params = {"client_id": g["client_id"], "redirect_uri": _redirect_uri(request), "response_type": "code",
              "scope": "openid email profile", "state": state, "prompt": "select_account"}
    if g["allowed_domain"]:
        params["hd"] = g["allowed_domain"]
    resp = RedirectResponse(f"{GOOGLE_AUTH}?{urlencode(params)}", status_code=303)
    resp.set_cookie(STATE_COOKIE, make_token(0, state, "gstate", timedelta(minutes=10)), max_age=600, httponly=True,
                    samesite="lax", secure=get_settings().session_cookie_secure, path="/api/auth/google")
    return resp


@router.get("/google/callback")
def google_callback(request: Request, code: str = "", state: str = "", error: str = "", db: Session = Depends(get_db)):
    if error:
        return _back("Google sign-in was cancelled.")
    st = read_token(request.cookies.get(STATE_COOKIE), "gstate")
    if not st or not state or not secrets.compare_digest(str(st.get("fp", "")), state):
        return _back("Google sign-in expired. Try again.")
    g = google_config(db)
    if not google_ready(db):
        return _back("Google sign-in isn't turned on.")
    try:
        r = httpx.post(GOOGLE_TOKEN, timeout=15, data={"code": code, "client_id": g["client_id"], "client_secret": g["client_secret"],
                                                      "redirect_uri": _redirect_uri(request), "grant_type": "authorization_code"})
        r.raise_for_status()
        # Straight from Google's token endpoint over TLS, so the signature needn't be checked
        # (OpenID Connect Core 3.1.3.7); audience, issuer and expiry are.
        claims = jwt.decode(r.json()["id_token"], options={"verify_signature": False, "verify_aud": False})
    except Exception as e:
        log.warning("Google sign-in failed: %s", e)
        return _back("Google sign-in failed. Check the client ID / secret in Settings → Sign-in.")
    if claims.get("aud") != g["client_id"] or claims.get("iss") not in ("https://accounts.google.com", "accounts.google.com") \
            or float(claims.get("exp", 0)) < _now().timestamp():
        return _back("Google sign-in failed (token not for this app).")
    email = str(claims.get("email") or "").strip().lower()
    if not email or not claims.get("email_verified"):
        return _back("Google didn't confirm an email address.")
    if g["allowed_domain"] and (claims.get("hd") != g["allowed_domain"] and not email.endswith("@" + g["allowed_domain"])):
        return _back(f"Only {g['allowed_domain']} accounts can sign in with Google.")
    user = _user_by_email(db, email)
    if not user or not user.is_active:
        # No auto sign-up: an admin creates the account first (same as the legacy app).
        audit.log(db, request, "auth.login", actor=email, result="failed", detail={"method": "google", "reason": "no active account"})
        return _back(f"No account for {email}. Ask an administrator to create one.")
    try:
        _ip_gate(request, db, user.username)
    except HTTPException as e:
        return _back(str(e.detail))
    resp = RedirectResponse("/", status_code=303)
    resp.delete_cookie(STATE_COOKIE, path="/api/auth/google")
    if user.totp_enabled:
        s = get_settings()
        token = make_token(user.id, user.fingerprint(), "2fa", timedelta(minutes=s.two_factor_minutes), m="google")
        resp = _back(step="2fa")
        _set_cookie(resp, TWO_FACTOR_COOKIE, token, s.two_factor_minutes * 60)
        resp.delete_cookie(SESSION_COOKIE, path="/api")
        return resp
    _sign_in(resp, user, db, request, "google")
    db.commit()
    return resp


# ── settings (admin) ──

class GoogleIn(BaseModel):
    enabled: bool
    client_id: str = Field(default="", max_length=300)
    client_secret: str = Field(default="", max_length=300)          # blank = keep the saved one
    allowed_domain: str = Field(default="", max_length=120, pattern=r"^$|^[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")


def google_settings_out(db: Session, request: Request) -> dict:
    g = google_config(db)
    return {"enabled": g["enabled"], "client_id": g["client_id"], "client_secret_set": bool(g["client_secret"]),
            "allowed_domain": g["allowed_domain"], "redirect_uri": _redirect_uri(request),
            "encryption_configured": store.encryption_configured(), "ready": google_ready(db)}


def save_google(db: Session, body: GoogleIn) -> None:
    if body.client_secret and not store.encryption_configured():
        raise HTTPException(400, "SETTINGS_ENCRYPTION_KEY is not set on the server, so the client secret can't be stored.")
    cid = body.client_id.strip()
    if body.enabled and not cid:
        raise HTTPException(422, "Enter the Google client ID.")
    if body.enabled and not (body.client_secret or store.get_encrypted(db, "google_client_secret", "")):
        raise HTTPException(422, "Enter the Google client secret.")
    store.put(db, "google_client_id", cid)
    store.put(db, "google_allowed_domain", body.allowed_domain.strip().lower())
    if body.client_secret:
        store.put_encrypted(db, "google_client_secret", body.client_secret.strip())
    store.put(db, "google_sso_enabled", "1" if body.enabled else "0")
