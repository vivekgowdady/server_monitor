"""Virtualization sources (Proxmox VE, VMware vCenter, Kubernetes) and their incident rules.

Revision ID: 0025
Revises: 0024
Create Date: 2026-12-05
"""
import sqlalchemy as sa
from alembic import op

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None

RULES = [
    {"rule": "virt_source_down", "enabled": True, "severity": "high", "threshold": None, "for_minutes": 10},
    {"rule": "virt_host_down", "enabled": True, "severity": "high", "threshold": None, "for_minutes": 2},
    {"rule": "k8s_node_not_ready", "enabled": True, "severity": "high", "threshold": None, "for_minutes": 5},
    {"rule": "k8s_deploy_degraded", "enabled": True, "severity": "medium", "threshold": None, "for_minutes": 10},
]


def upgrade() -> None:
    op.create_table(
        "virt_sources",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("name", sa.String(120), nullable=False, unique=True),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("url", sa.String(500), nullable=False),
        sa.Column("config_enc", sa.Text, nullable=False),
        sa.Column("ca_cert", sa.Text, nullable=False, server_default=""),
        sa.Column("verify_tls", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("sync_secs", sa.Integer, nullable=False, server_default="300"),
        sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("alerts_enabled", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True)),
        sa.Column("status", sa.String(10), nullable=False, server_default="unknown"),
        sa.Column("last_sync_at", sa.DateTime(timezone=True)),
        sa.Column("last_ok_at", sa.DateTime(timezone=True)),
        sa.Column("last_sync_ms", sa.Float),
        sa.Column("last_error", sa.Text, nullable=False, server_default=""),
        sa.Column("snapshot", sa.JSON),
    )
    rules = sa.table("incident_rules", sa.column("rule", sa.String), sa.column("enabled", sa.Boolean),
                     sa.column("severity", sa.String), sa.column("threshold", sa.Float), sa.column("for_minutes", sa.Integer))
    op.bulk_insert(rules, RULES)


def downgrade() -> None:
    op.execute("DELETE FROM incident_rules WHERE rule IN ('virt_source_down', 'virt_host_down', "
               "'k8s_node_not_ready', 'k8s_deploy_degraded')")
    op.drop_table("virt_sources")
