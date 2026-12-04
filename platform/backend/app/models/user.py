"""
Maps the legacy `webapp_users` table so the new platform logs in with the
same accounts, passwords and 2FA. The legacy app still owns this table's
schema (db.py); Alembic here is told to ignore it (see migrations/env.py).
"""
import hashlib
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class User(Base):
    __tablename__ = "webapp_users"
    __table_args__ = {"info": {"legacy": True}}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(Text, unique=True)
    email: Mapped[str] = mapped_column(Text, unique=True)
    password_hash: Mapped[str] = mapped_column(Text)
    role: Mapped[str] = mapped_column(Text, default="user")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    last_login: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    can_view_dvr: Mapped[bool] = mapped_column(Boolean, default=True)
    can_view_dbmon: Mapped[bool] = mapped_column(Boolean, default=False)
    can_view_alerts: Mapped[bool] = mapped_column(Boolean, default=True)
    can_view_servers: Mapped[bool] = mapped_column(Boolean, default=True)

    totp_secret: Mapped[str | None] = mapped_column(Text)
    totp_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    # Admin-set: user must set up 2FA before using the app
    totp_required: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    avatar_ver: Mapped[int] = mapped_column(Integer, default=0)
    # Platform additions (migration 0014): pages this user may open (JSON list, NULL = role preset),
    # organizations / departments whose servers they see (JSON lists), password-reset code.
    pages: Mapped[str | None] = mapped_column(Text)
    org_scope: Mapped[str | None] = mapped_column(Text)
    dept_scope: Mapped[str | None] = mapped_column(Text)
    reset_otp_hash: Mapped[str | None] = mapped_column(Text)
    reset_otp_expires: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reset_otp_attempts: Mapped[int] = mapped_column(Integer, default=0)
    totp_recovery: Mapped[str | None] = mapped_column(Text)              # JSON list of hashed one-time recovery codes
    phone: Mapped[str | None] = mapped_column(String(20))                # E.164, for on-call SMS / WhatsApp

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"

    def fingerprint(self) -> str:
        """Same as the legacy app: changes when the password does, which
        invalidates every session issued before the change."""
        return hashlib.sha256((self.password_hash or "").encode()).hexdigest()[:16]
