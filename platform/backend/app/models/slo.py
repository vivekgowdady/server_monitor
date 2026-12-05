"""
Service-level objectives, asset (purchase / warranty) records, and backup
restore-test settings.

  slo_targets      an availability objective (e.g. 99.9 % over 30 days) for a
                   server, an endpoint check or a backup job; the error budget
                   is worked out from the same uptime data the app already keeps
  asset_records    purchase / warranty details per server (Hardware inventory)
"""
from datetime import date, datetime

from sqlalchemy import Date, DateTime, Float, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class SloTarget(Base):
    __tablename__ = "slo_targets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    kind: Mapped[str] = mapped_column(String(10))               # server | endpoint | backup
    target: Mapped[str] = mapped_column(String(120))            # server table, check id or backup job id
    objective_pct: Mapped[float] = mapped_column(Float, default=99.9)
    window_days: Mapped[int] = mapped_column(Integer, default=30)
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # latest evaluation (written by the incident engine cycle / on read)
    actual_pct: Mapped[float | None] = mapped_column(Float)
    budget_remaining_pct: Mapped[float | None] = mapped_column(Float)
    evaluated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AssetRecord(Base):
    __tablename__ = "asset_records"

    server_table: Mapped[str] = mapped_column(String(120), primary_key=True)
    asset_tag: Mapped[str] = mapped_column(String(60), default="")
    vendor: Mapped[str] = mapped_column(String(120), default="")
    purchase_date: Mapped[date | None] = mapped_column(Date)
    warranty_until: Mapped[date | None] = mapped_column(Date)
    cost: Mapped[float | None] = mapped_column(Float)
    invoice_ref: Mapped[str] = mapped_column(String(120), default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_by: Mapped[str] = mapped_column(String(120), default="")
