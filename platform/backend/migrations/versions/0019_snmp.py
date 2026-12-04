"""SNMP devices and samples; network incident rules.

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-04
"""
import sqlalchemy as sa
from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "snmp_devices",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("name", sa.String(120), nullable=False, unique=True),
        sa.Column("host", sa.String(255), nullable=False),
        sa.Column("port", sa.Integer, nullable=False, server_default="161"),
        sa.Column("secret", sa.Text, nullable=False),
        sa.Column("group_name", sa.String(120), nullable=False, server_default=""),
        sa.Column("device_type", sa.String(20), nullable=False, server_default="other"),
        sa.Column("interval_secs", sa.Integer, nullable=False, server_default="300"),
        sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("alerts_enabled", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("watch_ifaces", sa.JSON),
        sa.Column("status", sa.String(10), nullable=False, server_default="unknown"),
        sa.Column("sys_name", sa.String(255), nullable=False, server_default=""),
        sa.Column("sys_descr", sa.Text, nullable=False, server_default=""),
        sa.Column("last_poll_at", sa.DateTime(timezone=True)),
        sa.Column("last_ok_at", sa.DateTime(timezone=True)),
        sa.Column("last_error", sa.Text, nullable=False, server_default=""),
        sa.Column("snapshot", sa.JSON),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "snmp_samples",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("device_id", sa.Integer, sa.ForeignKey("snmp_devices.id", ondelete="CASCADE"), nullable=False),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("up", sa.Boolean, nullable=False),
        sa.Column("cpu_pct", sa.Float),
        sa.Column("ifaces", sa.JSON),
    )
    op.create_index("ix_snmp_samples_device_ts", "snmp_samples", ["device_id", "ts"])
    rules = sa.table("incident_rules", sa.column("rule", sa.String), sa.column("enabled", sa.Boolean),
                     sa.column("severity", sa.String), sa.column("threshold", sa.Float), sa.column("for_minutes", sa.Integer))
    op.bulk_insert(rules, [
        {"rule": "snmp_down", "enabled": True, "severity": "high", "threshold": None, "for_minutes": 5},
        {"rule": "net_if_down", "enabled": True, "severity": "high", "threshold": None, "for_minutes": 2},
        {"rule": "net_if_util", "enabled": True, "severity": "medium", "threshold": 90.0, "for_minutes": 10},
    ])


def downgrade() -> None:
    op.execute("DELETE FROM incident_rules WHERE rule IN ('snmp_down', 'net_if_down', 'net_if_util')")
    op.drop_index("ix_snmp_samples_device_ts", "snmp_samples")
    op.drop_table("snmp_samples")
    op.drop_table("snmp_devices")
