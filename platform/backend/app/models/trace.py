"""
Application traces (APM) sent by OpenTelemetry SDKs / collectors over
OTLP/HTTP JSON (POST /api/otlp/v1/traces). One row per span; purged after
the trace retention (default 7 days) by app.services.traces.TraceRunner.
"""
from datetime import datetime

from sqlalchemy import JSON, BigInteger, Boolean, DateTime, Float, Index, Integer, SmallInteger, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class TraceSpan(Base):
    __tablename__ = "trace_spans"
    __table_args__ = (Index("ix_trace_spans_service_start", "service_name", "start_time"),
                      Index("ix_trace_spans_trace", "trace_id"),
                      Index("ix_trace_spans_start", "start_time"),
                      Index("ix_trace_spans_received", "received_at"))

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True)
    trace_id: Mapped[str] = mapped_column(String(32))
    span_id: Mapped[str] = mapped_column(String(16))
    parent_span_id: Mapped[str] = mapped_column(String(16), default="")
    service_name: Mapped[str] = mapped_column(String(120))
    name: Mapped[str] = mapped_column(String(200))
    kind: Mapped[int] = mapped_column(SmallInteger, default=0)       # OTLP SpanKind: 1 internal, 2 server, 3 client, 4 producer, 5 consumer
    start_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    duration_ms: Mapped[float] = mapped_column(Float, default=0)
    status_code: Mapped[int] = mapped_column(SmallInteger, default=0)  # 0 unset, 1 ok, 2 error
    is_error: Mapped[bool] = mapped_column(Boolean, default=False)
    status_message: Mapped[str] = mapped_column(String(300), default="")
    http_method: Mapped[str | None] = mapped_column(String(10))
    http_route: Mapped[str | None] = mapped_column(String(200))
    http_status: Mapped[int | None] = mapped_column(Integer)
    db_system: Mapped[str | None] = mapped_column(String(40))
    attributes: Mapped[dict | None] = mapped_column(JSON)
    received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
