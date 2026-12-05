"""
Cloud resources (Infrastructure → Cloud resources). AWS, Azure and Google Cloud.

  cloud_accounts   a cloud account to read: credentials (Fernet-encrypted,
                   read-only role), the regions to scan (AWS) and the last
                   month-to-date / last-month cost figures
  cloud_resources  latest state of each instance / database / bucket found;
                   refreshed by the cloud runner
"""
from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

PROVIDERS = ("aws", "azure", "gcp")
# What each provider can read, in display order. CloudResource.kind is one of these.
PROVIDER_KINDS = {
    "aws": ("ec2", "rds", "s3"),
    "azure": ("azure_vm", "azure_sql", "azure_storage"),
    "gcp": ("gce", "cloudsql", "gcs"),
}
KINDS = PROVIDER_KINDS["aws"]
ALL_KINDS = tuple(k for kinds in PROVIDER_KINDS.values() for k in kinds)
SYNC_INTERVALS = (300, 600, 900, 1800, 3600)


class CloudAccount(Base):
    __tablename__ = "cloud_accounts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    provider: Mapped[str] = mapped_column(String(10), default="aws")
    # Fernet-encrypted. aws: {"access_key_id", "secret_access_key"};
    # azure: {"tenant_id", "client_id", "client_secret", "subscription_id"}; gcp: {"service_account": {key JSON}}
    config_enc: Mapped[str] = mapped_column(Text)
    regions: Mapped[str] = mapped_column(String(500), default="")        # comma separated
    services: Mapped[str] = mapped_column(String(50), default="ec2,rds,s3")   # which of PROVIDER_KINDS to read
    sync_secs: Mapped[int] = mapped_column(Integer, default=300)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    alerts_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # AWS account id (sts:GetCallerIdentity), Azure subscription id or Google Cloud project id
    aws_account_id: Mapped[str | None] = mapped_column(String(64))
    last_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_sync_ms: Mapped[float | None] = mapped_column(Float)
    last_error: Mapped[str] = mapped_column(Text, default="")            # "" = last sync fully worked
    # Spend: {"currency", "mtd", "last_month", "services": [{"name", "mtd", "last_month"}], "mtd_start", …}
    costs_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    costs: Mapped[dict | None] = mapped_column(JSON)
    costs_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))   # last attempt (refreshed ≤ every 6 h)
    costs_error: Mapped[str] = mapped_column(Text, default="")


class CloudResource(Base):
    __tablename__ = "cloud_resources"
    __table_args__ = (UniqueConstraint("account_id", "kind", "region", "resource_id", name="uq_cloud_resource"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("cloud_accounts.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(20))                        # one of ALL_KINDS
    region: Mapped[str] = mapped_column(String(30))
    resource_id: Mapped[str] = mapped_column(String(255))                # i-…, DB identifier, bucket name
    name: Mapped[str] = mapped_column(String(255), default="")
    state: Mapped[str] = mapped_column(String(40), default="")           # running / available / …
    health: Mapped[str] = mapped_column(String(10), default="unknown")   # ok | impaired | stopped | unknown
    health_detail: Mapped[str] = mapped_column(Text, default="")
    type: Mapped[str] = mapped_column(String(80), default="")            # t3.micro, postgres 16.3 db.t4g.small …
    cpu_percent: Mapped[float | None] = mapped_column(Float)
    details: Mapped[dict] = mapped_column(JSON, default=dict)            # IPs, AZ, storage, size, objects, tags…
    first_seen: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_seen: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
