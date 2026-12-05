"""Application tracing (APM): spans received over OTLP/HTTP JSON.

Revision ID: 0028
Revises: 0027
Create Date: 2026-12-05
"""
import sqlalchemy as sa
from alembic import op

revision = "0028"
down_revision = "0027"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "trace_spans",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("trace_id", sa.String(32), nullable=False),
        sa.Column("span_id", sa.String(16), nullable=False),
        sa.Column("parent_span_id", sa.String(16), nullable=False, server_default=""),
        sa.Column("service_name", sa.String(120), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("kind", sa.SmallInteger, nullable=False, server_default="0"),
        sa.Column("start_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("duration_ms", sa.Float, nullable=False, server_default="0"),
        sa.Column("status_code", sa.SmallInteger, nullable=False, server_default="0"),
        sa.Column("is_error", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("status_message", sa.String(300), nullable=False, server_default=""),
        sa.Column("http_method", sa.String(10)),
        sa.Column("http_route", sa.String(200)),
        sa.Column("http_status", sa.Integer),
        sa.Column("db_system", sa.String(40)),
        sa.Column("attributes", sa.JSON),
        sa.Column("received_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_trace_spans_service_start", "trace_spans", ["service_name", "start_time"])
    op.create_index("ix_trace_spans_trace", "trace_spans", ["trace_id"])
    op.create_index("ix_trace_spans_start", "trace_spans", ["start_time"])


def downgrade() -> None:
    op.drop_index("ix_trace_spans_start", table_name="trace_spans")
    op.drop_index("ix_trace_spans_trace", table_name="trace_spans")
    op.drop_index("ix_trace_spans_service_start", table_name="trace_spans")
    op.drop_table("trace_spans")
