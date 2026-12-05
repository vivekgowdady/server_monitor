"""SLO targets, asset / warranty records, backup restore tests.

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-05
"""
import sqlalchemy as sa
from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None

NEW_RULES = [
    {"rule": "slo_budget", "enabled": True, "severity": "high", "threshold": 0.0, "for_minutes": 0},
    {"rule": "backup_restore_overdue", "enabled": True, "severity": "medium", "threshold": None, "for_minutes": 0},
    {"rule": "warranty_expiring", "enabled": False, "severity": "low", "threshold": 30.0, "for_minutes": 0},
]


def upgrade() -> None:
    op.create_table(
        "slo_targets",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("name", sa.String(120), nullable=False, unique=True),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("target", sa.String(120), nullable=False),
        sa.Column("objective_pct", sa.Float, nullable=False, server_default="99.9"),
        sa.Column("window_days", sa.Integer, nullable=False, server_default="30"),
        sa.Column("created_at", sa.DateTime(timezone=True)),
        sa.Column("actual_pct", sa.Float),
        sa.Column("budget_remaining_pct", sa.Float),
        sa.Column("evaluated_at", sa.DateTime(timezone=True)),
    )
    op.create_table(
        "asset_records",
        sa.Column("server_table", sa.String(120), primary_key=True),
        sa.Column("asset_tag", sa.String(60), nullable=False, server_default=""),
        sa.Column("vendor", sa.String(120), nullable=False, server_default=""),
        sa.Column("purchase_date", sa.Date),
        sa.Column("warranty_until", sa.Date),
        sa.Column("cost", sa.Float),
        sa.Column("invoice_ref", sa.String(120), nullable=False, server_default=""),
        sa.Column("notes", sa.Text, nullable=False, server_default=""),
        sa.Column("updated_at", sa.DateTime(timezone=True)),
        sa.Column("updated_by", sa.String(120), nullable=False, server_default=""),
    )
    op.add_column("backup_jobs", sa.Column("restore_every_days", sa.Integer, nullable=False, server_default="0"))
    op.add_column("backup_jobs", sa.Column("last_restore_at", sa.DateTime(timezone=True)))
    op.add_column("backup_jobs", sa.Column("last_restore_ok", sa.Boolean))
    op.add_column("backup_jobs", sa.Column("last_restore_message", sa.Text, nullable=False, server_default=""))
    op.add_column("backup_runs", sa.Column("kind", sa.String(10), nullable=False, server_default="backup"))
    rules = sa.table("incident_rules", sa.column("rule", sa.String), sa.column("enabled", sa.Boolean),
                     sa.column("severity", sa.String), sa.column("threshold", sa.Float), sa.column("for_minutes", sa.Integer))
    op.bulk_insert(rules, NEW_RULES)


def downgrade() -> None:
    op.execute("DELETE FROM incident_rules WHERE rule IN ('slo_budget', 'backup_restore_overdue', 'warranty_expiring')")
    op.drop_column("backup_runs", "kind")
    for c in ("last_restore_message", "last_restore_ok", "last_restore_at", "restore_every_days"):
        op.drop_column("backup_jobs", c)
    op.drop_table("asset_records")
    op.drop_table("slo_targets")
