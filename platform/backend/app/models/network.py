"""
SNMP-polled network devices (Network → SNMP & discovery).

  snmp_devices   a router / switch / firewall / UPS read over SNMP v2c or v3: the community
                 string (v2c) or the v3 passphrases are stored encrypted in `secret`, the v3
                 user name and protocols in `snmp_v3`; `snapshot` is the last poll (interfaces
                 with counters and rates, CPU); `watch_ifaces` are the interfaces
                 (uplinks…) that raise incidents when down or saturated; `lldp_neighbors`
                 the last LLDP neighbour table (walked every few polls)
  snmp_samples   one row per poll: up?, CPU, and {ifIndex: [in_bps, out_bps]} for charts
  netflow_talkers  NetFlow per exporter per minute: the top conversations (src, dst,
                 protocol, service port) by bytes; kept 7 days
"""
from datetime import datetime

from sqlalchemy import JSON, BigInteger, Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

SNMP_INTERVALS = (60, 120, 300, 600, 900)


class SnmpDevice(Base):
    __tablename__ = "snmp_devices"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    host: Mapped[str] = mapped_column(String(255))
    port: Mapped[int] = mapped_column(Integer, default=161)
    secret: Mapped[str] = mapped_column(Text)              # Fernet {"community": …} (v2c) or {"auth_pass", "priv_pass"} (v3)
    snmp_version: Mapped[str] = mapped_column(String(3), default="2c")        # 2c | 3
    snmp_v3: Mapped[dict | None] = mapped_column(JSON)                         # {username, auth_proto, priv_proto, context}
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
    lldp_neighbors: Mapped[list | None] = mapped_column(JSON)
    lldp_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SnmpSample(Base):
    __tablename__ = "snmp_samples"
    __table_args__ = (Index("ix_snmp_samples_device_ts", "device_id", "ts"), Index("ix_snmp_samples_ts", "ts"))

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("snmp_devices.id", ondelete="CASCADE"))
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    up: Mapped[bool] = mapped_column(Boolean)
    cpu_pct: Mapped[float | None] = mapped_column(Float)
    ifaces: Mapped[dict | None] = mapped_column(JSON)


class NetflowTalker(Base):
    __tablename__ = "netflow_talkers"
    __table_args__ = (Index("ix_netflow_talkers_exporter_ts", "exporter", "ts"), Index("ix_netflow_talkers_ts", "ts"))

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True))              # start of the minute
    exporter: Mapped[str] = mapped_column(String(45))
    src: Mapped[str] = mapped_column(String(45))
    dst: Mapped[str] = mapped_column(String(45))
    proto: Mapped[int] = mapped_column(Integer)
    port: Mapped[int] = mapped_column(Integer)                                 # the service port (lower of the two), 0 if none
    bytes: Mapped[int] = mapped_column(BigInteger)
    packets: Mapped[int] = mapped_column(BigInteger)
    flows: Mapped[int] = mapped_column(Integer)
