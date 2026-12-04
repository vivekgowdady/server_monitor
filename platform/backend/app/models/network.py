"""
SNMP-polled network devices (Network → SNMP & discovery).

  snmp_devices   a router / switch / firewall / UPS read over SNMP v2c: the community
                 string is stored encrypted; `snapshot` is the last poll (interfaces
                 with counters and rates, CPU); `watch_ifaces` are the interfaces
                 (uplinks…) that raise incidents when down or saturated
  snmp_samples   one row per poll: up?, CPU, and {ifIndex: [in_bps, out_bps]} for charts
"""
from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

SNMP_INTERVALS = (60, 120, 300, 600, 900)


class SnmpDevice(Base):
    __tablename__ = "snmp_devices"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    host: Mapped[str] = mapped_column(String(255))
    port: Mapped[int] = mapped_column(Integer, default=161)
    secret: Mapped[str] = mapped_column(Text)                                  # Fernet {"community": …}
    group_name: Mapped[str] = mapped_column(String(120), default="")
    device_type: Mapped[str] = mapped_column(String(20), default="other")
    interval_secs: Mapped[int] = mapped_column(Integer, default=300)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    alerts_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    watch_ifaces: Mapped[list] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(10), default="unknown")         # ok | down | unknown | paused
    sys_name: Mapped[str] = mapped_column(String(255), default="")
    sys_descr: Mapped[str] = mapped_column(Text, default="")
    last_poll_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_ok_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str] = mapped_column(Text, default="")
    snapshot: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SnmpSample(Base):
    __tablename__ = "snmp_samples"
    __table_args__ = (Index("ix_snmp_samples_device_ts", "device_id", "ts"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("snmp_devices.id", ondelete="CASCADE"))
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    up: Mapped[bool] = mapped_column(Boolean)
    cpu_pct: Mapped[float | None] = mapped_column(Float)
    ifaces: Mapped[dict | None] = mapped_column(JSON)
