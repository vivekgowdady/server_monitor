"""Database health: PostgreSQL / MySQL targets and samples.

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-04
"""
import sqlalchemy as sa
from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "db_targets",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("name", sa.String(120), nullable=False, unique=True),
        sa.Column("engine", sa.String(20), nullable=False),
        sa.Column("host", sa.String(255), nullable=False),
        sa.Column("port", sa.Integer, nullable=False),
        sa.Column("dbname", sa.String(120), nullable=False, server_default=""),
        sa.Column("username", sa.String(120), nullable=False),
        sa.Column("secret", sa.Text, nullable=False, server_default=""),
        sa.Column("ssl", sa.String(20), nullable=False, server_default="prefer"),
        sa.Column("interval_secs", sa.Integer, nullable=False, server_default="60"),
        sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("alerts_enabled", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("collect_queries", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("group_name", sa.String(120), nullable=False, server_default=""),
        sa.Column("status", sa.String(10), nullable=False, server_default="unknown"),
        sa.Column("last_error", sa.Text, nullable=False, server_default=""),
        sa.Column("last_check_at", sa.DateTime(timezone=True)),
        sa.Column("last_ok_at", sa.DateTime(timezone=True)),
        sa.Column("snapshot", sa.JSON),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "db_samples",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("target_id", sa.Integer, sa.ForeignKey("db_targets.id", ondelete="CASCADE"), nullable=False),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("up", sa.Boolean, nullable=False, server_default=sa.true()),
        *[sa.Column(c, sa.Integer) for c in ("connections", "max_connections", "active", "blocked", "long_running")],
        *[sa.Column(c, sa.Float) for c in ("tps", "cache_hit", "replication_lag")],
        sa.Column("size_bytes", sa.BigInteger),
        sa.Column("deadlocks", sa.Integer),
        sa.Column("slow_queries", sa.Integer),
    )
    op.create_index("ix_db_samples_target_ts", "db_samples", ["target_id", "ts"])
    rules = sa.table("incident_rules", sa.column("rule", sa.String), sa.column("enabled", sa.Boolean),
                     sa.column("severity", sa.String), sa.column("threshold", sa.Float), sa.column("for_minutes", sa.Integer))
    op.bulk_insert(rules, [
        {"rule": "db_down", "enabled": True, "severity": "critical", "threshold": None, "for_minutes": 2},
        {"rule": "db_connections", "enabled": True, "severity": "high", "threshold": 85.0, "for_minutes": 5},
        {"rule": "db_replication_lag", "enabled": True, "severity": "high", "threshold": 300.0, "for_minutes": 5},
        {"rule": "db_blocked", "enabled": True, "severity": "medium", "threshold": 5.0, "for_minutes": 5},
        {"rule": "db_long_query", "enabled": True, "severity": "medium", "threshold": 1800.0, "for_minutes": 0},
    ])


def downgrade() -> None:
    op.execute("DELETE FROM incident_rules WHERE rule IN ('db_down', 'db_connections', 'db_replication_lag', 'db_blocked', 'db_long_query')")
    op.drop_table("db_samples")
    op.drop_table("db_targets")
