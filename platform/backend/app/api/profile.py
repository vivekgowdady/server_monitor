"""
My profile (any signed-in user), ported from the legacy auth.profile routes.

  PUT    /api/profile                 email and/or password (current password required)
  POST   /api/profile/2fa/disable     {password, code}; refused when an admin requires 2FA
  POST   /api/profile/avatar          raw image body (PNG/JPEG/WEBP/GIF, ≤ 3 MB)
  DELETE /api/profile/avatar
  PUT    /api/profile/phone           {phone}: for on-call SMS / WhatsApp (blank removes it)
  GET    /api/users/{id}/avatar       PNG (any signed-in user; ?v=<avatar_ver> for caching)

2FA *setup* reuses /api/auth/2fa/setup and /api/auth/2fa/confirm.
"""
import io
from datetime import datetime, timezone

from fastapi.concurrency import run_in_threadpool
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session
from werkzeug.security import generate_password_hash

from app.api.auth import UserOut, session_cookie
from app.api.deps import current_user
from app.core.db import get_db
from app.core.security import check_totp, login_limiter, two_factor_limiter, verify_password
from app.core.validators import Email
from app.models.user import User
from app.services import audit, sessions

router = APIRouter(tags=["profile"])

AVATAR_MAX_BYTES = 3 * 1024 * 1024
AVATAR_SIZE = 256


class ProfileIn(BaseModel):
    current_password: str = Field(min_length=1, max_length=1024)
    email: Email | None = None
    new_password: str | None = Field(default=None, max_length=1024)


class DisableIn(BaseModel):
    password: str = Field(min_length=1, max_length=1024)
    code: str = Field(min_length=6, max_length=8)


@router.put("/profile", response_model=UserOut)
def update_profile(body: ProfileIn, request: Request, response: Response, db: Session = Depends(get_db),
                   user: User = Depends(current_user)):
    # A stolen session must not be able to guess the password here without limit (keyed per account).
    key = f"profile|{user.id}"
    if login_limiter.blocked(key):
        raise HTTPException(429, "Too many wrong passwords. Try again in a few minutes.")
    if not verify_password(user.password_hash, body.current_password):
        login_limiter.hit(key)
        raise HTTPException(400, "Your current password is not correct.")
    login_limiter.reset(key)
    changed = False
    if body.email and body.email.lower() != (user.email or "").lower():
        clash = db.scalar(select(User.id).where(func.lower(User.email) == body.email.lower(), User.id != user.id))
        if clash:
            raise HTTPException(409, "That email is already used by another account.")
        user.email = body.email.strip().lower()
        changed = True
    if body.new_password:
        if len(body.new_password) < 8:
            raise HTTPException(422, "The new password must be at least 8 characters.")
        user.password_hash = generate_password_hash(body.new_password)
        # The password change ends every other session; re-issue this one so
        # the person who just changed it stays signed in.
        sid = getattr(request.state, "session_id", None)
        session_cookie(response, user, sid)
        ended = sessions.revoke_user(db, user.id, user.id, keep=sid)
        audit.log(db, request, "user.password_changed", target=f"user:{user.id}", detail={"other_sessions_ended": ended})
        changed = True
    if not changed:
        raise HTTPException(400, "Nothing to change.")
    db.add(user)
    return UserOut.of(user)


@router.post("/profile/2fa/disable", response_model=UserOut)
def disable_2fa(body: DisableIn, request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    from app.services import policy  # noqa: PLC0415
    if policy.two_factor_required(db, user):
        raise HTTPException(400, "Your administrator requires 2FA on this account.")
    if not user.totp_enabled:
        raise HTTPException(400, "2FA is not turned on.")
    key = f"2fa-off|{user.id}"
    if two_factor_limiter.blocked(key):
        raise HTTPException(429, "Too many wrong attempts. Try again in a few minutes.")
    if not verify_password(user.password_hash, body.password):
        two_factor_limiter.hit(key)
        raise HTTPException(400, "Incorrect password.")
    if not check_totp(user.totp_secret, user.id, body.code):
        two_factor_limiter.hit(key)
        raise HTTPException(400, "Enter a current code from your authenticator app.")
    two_factor_limiter.reset(key)
    user.totp_secret, user.totp_enabled, user.totp_recovery = None, False, None
    db.add(user)
    audit.log(db, request, "user.2fa_disabled", target=f"user:{user.id}")
    return UserOut.of(user)


def normalise_avatar(data: bytes) -> bytes:
    """Decode and re-encode as a fresh 256×256 PNG: only pixels are stored,
    never the uploaded file, so a disguised HTML/SVG/script can't be served back."""
    from PIL import Image, ImageOps
    Image.MAX_IMAGE_PIXELS = 40_000_000          # refuse decompression bombs
    img = Image.open(io.BytesIO(data))
    if img.format not in ("PNG", "JPEG", "WEBP", "GIF"):
        raise ValueError("unsupported format")
    img = ImageOps.exif_transpose(img).convert("RGBA")
    img = ImageOps.fit(img, (AVATAR_SIZE, AVATAR_SIZE), Image.LANCZOS)
    out = io.BytesIO()
    img.save(out, format="PNG", optimize=True)
    return out.getvalue()


@router.post("/profile/avatar", response_model=UserOut)
async def upload_avatar(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > AVATAR_MAX_BYTES:
            raise HTTPException(413, "That image is larger than 3 MB.")
        chunks.append(chunk)
    data = b"".join(chunks)
    try:
        png = await run_in_threadpool(normalise_avatar, data)   # image decode / resize: not on the event loop
    except Exception:
        raise HTTPException(400, "That file isn't a supported image (PNG, JPG, WEBP or GIF).")
    db.execute(text("""
        INSERT INTO user_avatars (user_id, image, updated_at) VALUES (:u, :img, :t)
        ON CONFLICT (user_id) DO UPDATE SET image = excluded.image, updated_at = excluded.updated_at
    """), {"u": user.id, "img": png, "t": datetime.now(timezone.utc)})
    user.avatar_ver = (user.avatar_ver or 0) + 1
    db.add(user)
    return UserOut.of(user)


class PhoneIn(BaseModel):
    phone: str = Field(default="", max_length=30)


def clean_phone(raw: str) -> str | None:
    """E.164 or nothing; raises 422 with a readable message."""
    from app.services import notify
    if not raw.strip():
        return None
    try:
        return notify.phones([raw])[0]
    except notify.ChannelConfigError as e:
        raise HTTPException(422, str(e))


@router.put("/profile/phone", response_model=UserOut)
def set_phone(body: PhoneIn, request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    before = user.phone or ""
    user.phone = clean_phone(body.phone)
    db.add(user)
    audit.log(db, request, "user.phone", target=f"user:{user.id}", user=user,
              detail={"changes": {"phone": [audit.mask_phone(before), audit.mask_phone(user.phone)]}})
    return UserOut.of(user)


@router.delete("/profile/avatar", response_model=UserOut)
def remove_avatar(db: Session = Depends(get_db), user: User = Depends(current_user)):
    db.execute(text("DELETE FROM user_avatars WHERE user_id = :u"), {"u": user.id})
    user.avatar_ver = 0
    db.add(user)
    return UserOut.of(user)


@router.get("/users/{user_id}/avatar")
def get_avatar(user_id: int, db: Session = Depends(get_db), _: User = Depends(current_user)):
    img = db.execute(text("SELECT image FROM user_avatars WHERE user_id = :u"), {"u": user_id}).scalar()
    if img is None:
        raise HTTPException(404, "No photo")
    return Response(bytes(img), media_type="image/png",
                    headers={"Cache-Control": "private, max-age=86400", "Content-Security-Policy": "default-src 'none'"})
