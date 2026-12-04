"""
Audit trail and sign-in sessions.

  audit_events   append-only record of who did what: sign-ins (and failures),
                 every state-changing API call, and before/after values for user
                 and settings changes. A database trigger refuses UPDATE, and
                 DELETE of anything younger than AUDIT_MIN_DAYS (CERT-In asks for
                 180 days of logs), so the app itself can't rewrite history.
  user_sessions  one row per sign-in; a session can be revoked at any time
                 (the session cookie carries its id).
"""
from datetime import datetime

from sqlalchemy import JSON, BigInteger, DateTime, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

AUDIT_MIN_DAYS = 180


class AuditEvent(Base):
    __tablename__ = "audit_events"
    __table_args__ = (Index("ix_audit_events_at", "at"), Index("ix_audit_events_actor", "actor_id", "at"),
                      Index("ix_audit_events_action", "action", "at"))

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    actor_id: Mapped[int | None] = mapped_column(Integer)
    actor: Mapped[str] = mapped_column(String(120), default="")         # username at the time (or the email tried)
    ip: Mapped[str] = mapped_column(String(64), default="")
    action: Mapped[str] = mapped_column(String(80))                      # e.g. auth.login, user.update, api.post
    target: Mapped[str] = mapped_column(String(300), default="")         # what it was about
    result: Mapped[str] = mapped_column(String(10), default="ok")        # ok | failed | denied
    detail: Mapped[dict] = mapped_column(JSON, default=dict)


class UserSession(Base):
    __tablename__ = "user_sessions"
    __table_args__ = (Index("ix_user_sessions_user", "user_id"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ip: Mapped[str] = mapped_column(String(64), default="")
    user_agent: Mapped[str] = mapped_column(String(300), default="")
    method: Mapped[str] = mapped_column(String(20), default="password")  # password | google
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_by: Mapped[int | None] = mapped_column(Integer)
