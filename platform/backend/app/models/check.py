"""
Endpoint checks (Network → Endpoints), run centrally by the backend.

  endpoint_checks         what to probe: TCP port, RTSP, HTTP(S), SSL certificate, ping or DNS
  endpoint_check_results  one row per probe (latency, status, message), purged
                          with the same retention as metrics
"""
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

KINDS = ("tcp", "rtsp", "http", "ssl", "ping", "dns")
DNS_RECORD_TYPES = ("A", "AAAA", "CNAME", "MX", "TXT", "NS", "PTR", "SOA", "SRV", "CAA")
CATEGORIES = ("endpoint", "device", "vpn")   # Network → Endpoints / Network devices / VPN
DEVICE_TYPES = ("router", "switch", "firewall", "access_point", "nvr", "camera", "printer", "ups", "server", "other")
INTERVALS = (30, 60, 120, 300, 600, 900, 1800, 3600)


class EndpointCheck(Base):
    __tablename__ = "endpoint_checks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    kind: Mapped[str] = mapped_column(String(10))                 # tcp | rtsp | http | ssl
    target: Mapped[str] = mapped_column(String(500))             # host:port, or a URL for http
    group_name: Mapped[str] = mapped_column(String(120), default="")
    interval_secs: Mapped[int] = mapped_column(Integer, default=60)
    timeout_secs: Mapped[int] = mapped_column(Integer, default=10)
    fail_threshold: Mapped[int] = mapped_column(Integer, default=2)    # failures in a row before "down"
    expected_status: Mapped[str] = mapped_column(String(60), default="200-399")
    keyword: Mapped[str] = mapped_column(String(200), default="")     # http: text the page must contain; dns: expected answer
    verify_tls: Mapped[bool] = mapped_column(Boolean, default=True)
    cert_warn_days: Mapped[int] = mapped_column(Integer, default=14)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    alerts_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # latest state, written by the runner
    status: Mapped[str] = mapped_column(String(10), default="pending")   # pending | up | warning | down | paused
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_latency_ms: Mapped[float | None] = mapped_column(Float)
    last_message: Mapped[str] = mapped_column(Text, default="")
    last_change_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    consecutive_failures: Mapped[int] = mapped_column(Integer, default=0)
    cert_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    category: Mapped[str] = mapped_column(String(10), default="endpoint")
    device_type: Mapped[str] = mapped_column(String(20), default="")
    packet_loss: Mapped[float | None] = mapped_column(Float)          # last ping, %
    dns_record_type: Mapped[str] = mapped_column(String(10), default="A")
    dns_server: Mapped[str] = mapped_column(String(255), default="")   # blank: the platform server's own resolver


class EndpointCheckResult(Base):
    __tablename__ = "endpoint_check_results"
    __table_args__ = (Index("ix_endpoint_check_results_check_ts", "check_id", "ts"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    check_id: Mapped[int] = mapped_column(Integer, ForeignKey("endpoint_checks.id", ondelete="CASCADE"))
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    ok: Mapped[bool] = mapped_column(Boolean)
    status: Mapped[str] = mapped_column(String(10))
    latency_ms: Mapped[float | None] = mapped_column(Float)
    message: Mapped[str] = mapped_column(Text, default="")
