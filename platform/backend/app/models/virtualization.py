"""
Virtualization sources (Infrastructure → Virtual machines): hypervisors and
Kubernetes clusters read over their APIs.

  virt_sources   one Proxmox VE / VMware vCenter / Kubernetes API to read:
                 URL, Fernet-encrypted credentials, TLS options, and the latest
                 inventory as one JSON snapshot (hosts, VMs, or nodes, pods,
                 deployments), refreshed by the virtualization runner
"""
from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Float, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

KINDS = ("proxmox", "vmware", "kubernetes")
KIND_LABELS = {"proxmox": "Proxmox VE", "vmware": "VMware vCenter", "kubernetes": "Kubernetes"}
SYNC_INTERVALS = (300, 600, 900, 1800, 3600)


class VirtSource(Base):
    __tablename__ = "virt_sources"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    kind: Mapped[str] = mapped_column(String(20))                          # proxmox | vmware | kubernetes
    url: Mapped[str] = mapped_column(String(500))
    # proxmox {token_id, secret}; vmware {username, password}; kubernetes {token} — Fernet-encrypted
    config_enc: Mapped[str] = mapped_column(Text)
    ca_cert: Mapped[str] = mapped_column(Text, default="")                 # PEM, optional (not secret)
    verify_tls: Mapped[bool] = mapped_column(Boolean, default=True)
    sync_secs: Mapped[int] = mapped_column(Integer, default=300)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    alerts_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(10), default="unknown")     # unknown | ok | partial | down
    last_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_ok_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_sync_ms: Mapped[float | None] = mapped_column(Float)
    last_error: Mapped[str] = mapped_column(Text, default="")              # "" = last sync fully worked
    snapshot: Mapped[dict | None] = mapped_column(JSON)                    # what the last good sync found
