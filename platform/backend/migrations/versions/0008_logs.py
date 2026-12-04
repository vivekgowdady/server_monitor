"""Log entries from the agents, and the 'Error burst in logs' incident rule.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-04
"""
import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "log_entries",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("server_table", sa.String(80), nullable=False),
        sa.Column("source", sa.String(120), nullable=False, server_default=""),
        sa.Column("app", sa.String(120), nullable=False, server_default=""),
        sa.Column("level", sa.String(10), nullable=False),
        sa.Column("message", sa.Text, nullable=False, server_default=""),
    )
    op.create_index("ix_log_entries_ts", "log_entries", ["ts"])
    op.create_index("ix_log_entries_server_ts", "log_entries", ["server_table", "ts"])
    op.create_index("ix_log_entries_level_ts", "log_entries", ["level", "ts"])
    rules = sa.table("incident_rules", sa.column("rule", sa.String), sa.column("enabled", sa.Boolean),
                     sa.column("severity", sa.String), sa.column("threshold", sa.Float), sa.column("for_minutes", sa.Integer))
    # Off by default: what counts as "too many errors" differs per fleet.
    op.bulk_insert(rules, [
        {"rule": "log_errors", "enabled": False, "severity": "medium", "threshold": 50.0, "for_minutes": 0},
    ])


def downgrade() -> None:
    op.execute("DELETE FROM incident_rules WHERE rule = 'log_errors'")
    op.drop_table("log_entries")
