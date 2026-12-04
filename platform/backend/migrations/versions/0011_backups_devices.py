"""Backup heartbeat monitors; endpoint checks get a category (endpoint / device / vpn),
a device type and a 'ping' kind for Network devices and VPN.

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-04
"""
import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "backup_jobs",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("name", sa.String(120), nullable=False, unique=True),
        sa.Column("group_name", sa.String(120), nullable=False, server_default=""),
        sa.Column("description", sa.String(300), nullable=False, server_default=""),
        sa.Column("token", sa.String(64), nullable=False, unique=True),
        sa.Column("every_hours", sa.Float, nullable=False, server_default="24"),
        sa.Column("grace_minutes", sa.Integer, nullable=False, server_default="60"),
        sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("alerts_enabled", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True)),
        sa.Column("last_ping_at", sa.DateTime(timezone=True)),
        sa.Column("last_ok_at", sa.DateTime(timezone=True)),
        sa.Column("last_status", sa.String(10), nullable=False, server_default=""),
        sa.Column("last_message", sa.Text, nullable=False, server_default=""),
        sa.Column("last_started_at", sa.DateTime(timezone=True)),
        sa.Column("last_duration_secs", sa.Float),
        sa.Column("last_size_bytes", sa.BigInteger),
    )
    op.create_table(
        "backup_runs",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("job_id", sa.Integer, sa.ForeignKey("backup_jobs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("message", sa.Text, nullable=False, server_default=""),
        sa.Column("duration_secs", sa.Float),
        sa.Column("size_bytes", sa.BigInteger),
        sa.Column("source_ip", sa.String(64), nullable=False, server_default=""),
    )
    op.create_index("ix_backup_runs_job_ts", "backup_runs", ["job_id", "ts"])
    op.create_index("ix_backup_runs_ts", "backup_runs", ["ts"])

    op.add_column("endpoint_checks", sa.Column("category", sa.String(10), nullable=False, server_default="endpoint"))
    op.add_column("endpoint_checks", sa.Column("device_type", sa.String(20), nullable=False, server_default=""))
    op.add_column("endpoint_checks", sa.Column("packet_loss", sa.Float))

    rules = sa.table("incident_rules", sa.column("rule", sa.String), sa.column("enabled", sa.Boolean),
                     sa.column("severity", sa.String), sa.column("threshold", sa.Float), sa.column("for_minutes", sa.Integer))
    op.bulk_insert(rules, [
        {"rule": "backup_missed", "enabled": True, "severity": "high", "threshold": None, "for_minutes": 0},
        {"rule": "backup_failed", "enabled": True, "severity": "high", "threshold": None, "for_minutes": 0},
    ])


def downgrade() -> None:
    op.execute("DELETE FROM incident_rules WHERE rule IN ('backup_missed', 'backup_failed')")
    op.drop_column("endpoint_checks", "packet_loss")
    op.drop_column("endpoint_checks", "device_type")
    op.drop_column("endpoint_checks", "category")
    op.drop_table("backup_runs")
    op.drop_table("backup_jobs")
