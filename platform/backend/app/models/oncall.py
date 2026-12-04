"""
On-call schedules and scheduled reports.

  oncall_schedules   a rotation: members in order, daily or weekly hand-over at a set
                     local time; the person on call is reached through an "oncall"
                     notification channel (email / SMS / WhatsApp)
  oncall_overrides   someone covers a shift (holiday swap…) from / to a time
  report_schedules   a report emailed daily / weekly / monthly
"""
from datetime import date, datetime

from sqlalchemy import JSON, Boolean, Date, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class OnCallSchedule(Base):
    __tablename__ = "oncall_schedules"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    timezone: Mapped[str] = mapped_column(String(60), default="Asia/Kolkata")
    rotation: Mapped[str] = mapped_column(String(10), default="weekly")        # daily | weekly
    handoff_hour: Mapped[int] = mapped_column(Integer, default=9)
    handoff_weekday: Mapped[int] = mapped_column(Integer, default=0)           # 0 = Monday (weekly only)
    start_date: Mapped[date] = mapped_column(Date)                             # the first member's first shift
    members: Mapped[list] = mapped_column(JSON, default=list)                  # user ids, in order
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class OnCallOverride(Base):
    __tablename__ = "oncall_overrides"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    schedule_id: Mapped[int] = mapped_column(ForeignKey("oncall_schedules.id", ondelete="CASCADE"))
    user_id: Mapped[int] = mapped_column(Integer)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    note: Mapped[str] = mapped_column(String(200), default="")


class ReportSchedule(Base):
    __tablename__ = "report_schedules"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    frequency: Mapped[str] = mapped_column(String(10), default="weekly")       # daily | weekly | monthly
    hour: Mapped[int] = mapped_column(Integer, default=8)
    weekday: Mapped[int] = mapped_column(Integer, default=0)                   # weekly: 0 = Monday
    monthday: Mapped[int] = mapped_column(Integer, default=1)                  # monthly: 1-28
    timezone: Mapped[str] = mapped_column(String(60), default="Asia/Kolkata")
    recipients: Mapped[list] = mapped_column(JSON, default=list)
    table_names: Mapped[list] = mapped_column(JSON, default=list)              # empty = every server
    sections: Mapped[list] = mapped_column(JSON, default=list)                 # summary | servers | incidents | security | backups
    attach_csv: Mapped[bool] = mapped_column(Boolean, default=True)
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_status: Mapped[str] = mapped_column(String(10), default="")           # ok | error
    last_error: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
