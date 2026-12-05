"""
Backups (Insights → Backups): heartbeat monitors. Each backup job calls its
secret ping URL when it finishes (or fails); a job that stays silent longer
than its schedule + grace, or reports a failure, raises an incident.

  backup_jobs  one monitored job: schedule, grace, token, latest result
  backup_runs  each ping (start / ok / fail), purged with the data retention setting
"""
from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class BackupJob(Base):
    __tablename__ = "backup_jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    group_name: Mapped[str] = mapped_column(String(120), default="")
    description: Mapped[str] = mapped_column(String(300), default="")
    token: Mapped[str] = mapped_column(String(64), unique=True)
    every_hours: Mapped[float] = mapped_column(Float, default=24.0)      # expected time between successful runs
    grace_minutes: Mapped[int] = mapped_column(Integer, default=60)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    alerts_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_ping_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_ok_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_status: Mapped[str] = mapped_column(String(10), default="")    # start | ok | fail | ""
    last_message: Mapped[str] = mapped_column(Text, default="")
    last_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_duration_secs: Mapped[float | None] = mapped_column(Float)
    last_size_bytes: Mapped[int | None] = mapped_column(BigInteger().with_variant(Integer, "sqlite"))
    # Restore tests: a backup only counts if it can be restored. 0 = not tracked.
    restore_every_days: Mapped[int] = mapped_column(Integer, default=0)
    last_restore_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_restore_ok: Mapped[bool | None] = mapped_column(Boolean)
    last_restore_message: Mapped[str] = mapped_column(Text, default="")


class BackupRun(Base):
    __tablename__ = "backup_runs"
    __table_args__ = (Index("ix_backup_runs_job_ts", "job_id", "ts"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("backup_jobs.id", ondelete="CASCADE"))
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    status: Mapped[str] = mapped_column(String(10))
    message: Mapped[str] = mapped_column(Text, default="")
    duration_secs: Mapped[float | None] = mapped_column(Float)
    size_bytes: Mapped[int | None] = mapped_column(BigInteger().with_variant(Integer, "sqlite"))
    source_ip: Mapped[str] = mapped_column(String(64), default="")
    kind: Mapped[str] = mapped_column(String(10), default="backup")      # backup | restore
