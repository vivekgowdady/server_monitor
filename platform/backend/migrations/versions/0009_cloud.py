"""Cloud accounts / resources (AWS EC2, RDS, S3) and their incident rules.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-04
"""
import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "cloud_accounts",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("name", sa.String(120), nullable=False, unique=True),
        sa.Column("provider", sa.String(10), nullable=False, server_default="aws"),
        sa.Column("config_enc", sa.Text, nullable=False),
        sa.Column("regions", sa.String(500), nullable=False, server_default=""),
        sa.Column("sync_secs", sa.Integer, nullable=False, server_default="300"),
        sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("alerts_enabled", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True)),
        sa.Column("aws_account_id", sa.String(20)),
        sa.Column("last_sync_at", sa.DateTime(timezone=True)),
        sa.Column("last_sync_ms", sa.Float),
        sa.Column("last_error", sa.Text, nullable=False, server_default=""),
    )
    op.create_table(
        "cloud_resources",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("account_id", sa.Integer, sa.ForeignKey("cloud_accounts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("region", sa.String(30), nullable=False),
        sa.Column("resource_id", sa.String(255), nullable=False),
        sa.Column("name", sa.String(255), nullable=False, server_default=""),
        sa.Column("state", sa.String(40), nullable=False, server_default=""),
        sa.Column("health", sa.String(10), nullable=False, server_default="unknown"),
        sa.Column("health_detail", sa.Text, nullable=False, server_default=""),
        sa.Column("type", sa.String(80), nullable=False, server_default=""),
        sa.Column("cpu_percent", sa.Float),
        sa.Column("details", sa.JSON),
        sa.Column("first_seen", sa.DateTime(timezone=True)),
        sa.Column("last_seen", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("account_id", "kind", "region", "resource_id", name="uq_cloud_resource"),
    )
    op.create_index("ix_cloud_resources_account_id", "cloud_resources", ["account_id"])
    rules = sa.table("incident_rules", sa.column("rule", sa.String), sa.column("enabled", sa.Boolean),
                     sa.column("severity", sa.String), sa.column("threshold", sa.Float), sa.column("for_minutes", sa.Integer))
    op.bulk_insert(rules, [
        {"rule": "cloud_unhealthy", "enabled": True, "severity": "high", "threshold": None, "for_minutes": 0},
        {"rule": "cloud_cpu", "enabled": True, "severity": "medium", "threshold": 90.0, "for_minutes": 15},
    ])


def downgrade() -> None:
    op.execute("DELETE FROM incident_rules WHERE rule IN ('cloud_unhealthy', 'cloud_cpu')")
    op.drop_table("cloud_resources")
    op.drop_table("cloud_accounts")
