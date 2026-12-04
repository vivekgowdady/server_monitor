"""
Logs collected by the agents (journald, log files, PM2 error logs, Windows
Event Log). Warning and worse by default; purged with the data retention
setting. Written by the ingest API (server/main.py, POST /logs).
"""
from datetime import datetime

from sqlalchemy import BigInteger, DateTime, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

LOG_LEVELS = ("emergency", "alert", "critical", "error", "warning", "notice", "info", "debug")
LOG_RANK = {name: i for i, name in enumerate(LOG_LEVELS)}
ERROR_LEVELS = LOG_LEVELS[:4]            # error or worse


class LogEntry(Base):
    __tablename__ = "log_entries"
    __table_args__ = (Index("ix_log_entries_server_ts", "server_table", "ts"),
                      Index("ix_log_entries_level_ts", "level", "ts"))

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    server_table: Mapped[str] = mapped_column(String(80))
    source: Mapped[str] = mapped_column(String(120), default="")     # journal:nginx.service, /var/log/x.log, pm2:app, eventlog:System
    app: Mapped[str] = mapped_column(String(120), default="")        # program / provider
    level: Mapped[str] = mapped_column(String(10))
    message: Mapped[str] = mapped_column(Text, default="")
