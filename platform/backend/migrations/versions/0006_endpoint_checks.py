"""Endpoint checks (TCP / RTSP / HTTP / SSL) and their incident rules.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-01
"""
import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "endpoint_checks",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("name", sa.String(120), nullable=False, unique=True),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("target", sa.String(500), nullable=False),
        sa.Column("group_name", sa.String(120), nullable=False, server_default=""),
        sa.Column("interval_secs", sa.Integer, nullable=False, server_default="60"),
        sa.Column("timeout_secs", sa.Integer, nullable=False, server_default="10"),
        sa.Column("fail_threshold", sa.Integer, nullable=False, server_default="2"),
        sa.Column("expected_status", sa.String(60), nullable=False, server_default="200-399"),
        sa.Column("keyword", sa.String(200), nullable=False, server_default=""),
        sa.Column("verify_tls", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("cert_warn_days", sa.Integer, nullable=False, server_default="14"),
        sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("alerts_enabled", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True)),
        sa.Column("status", sa.String(10), nullable=False, server_default="pending"),
        sa.Column("last_checked_at", sa.DateTime(timezone=True)),
        sa.Column("last_latency_ms", sa.Float),
        sa.Column("last_message", sa.Text, nullable=False, server_default=""),
        sa.Column("last_change_at", sa.DateTime(timezone=True)),
        sa.Column("consecutive_failures", sa.Integer, nullable=False, server_default="0"),
        sa.Column("cert_expires_at", sa.DateTime(timezone=True)),
    )
    op.create_table(
        "endpoint_check_results",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("check_id", sa.Integer, sa.ForeignKey("endpoint_checks.id", ondelete="CASCADE"), nullable=False),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ok", sa.Boolean, nullable=False),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("latency_ms", sa.Float),
        sa.Column("message", sa.Text, nullable=False, server_default=""),
    )
    op.create_index("ix_endpoint_check_results_check_ts", "endpoint_check_results", ["check_id", "ts"])
    op.create_index("ix_endpoint_check_results_ts", "endpoint_check_results", ["ts"])
    rules = sa.table("incident_rules", sa.column("rule", sa.String), sa.column("enabled", sa.Boolean),
                     sa.column("severity", sa.String), sa.column("threshold", sa.Float), sa.column("for_minutes", sa.Integer))
    op.bulk_insert(rules, [
        {"rule": "check_down", "enabled": True, "severity": "high", "threshold": None, "for_minutes": 0},
        {"rule": "cert_expiring", "enabled": True, "severity": "medium", "threshold": 14.0, "for_minutes": 0},
    ])


def downgrade() -> None:
    op.execute("DELETE FROM incident_rules WHERE rule IN ('check_down', 'cert_expiring')")
    op.drop_table("endpoint_check_results")
    op.drop_table("endpoint_checks")
