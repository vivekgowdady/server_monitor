"""Automation: scheduled actions (date/time, optional repeat) and rules that run without waiting for approval.

Revision ID: 0032
Revises: 0031
Create Date: 2026-12-08
"""
import sqlalchemy as sa
from alembic import op

revision = "0032"
down_revision = "0031"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("automation_rules", sa.Column("auto_run", sa.Boolean, nullable=False, server_default=sa.false()))
    op.add_column("automation_actions", sa.Column("schedule_id", sa.Integer))
    op.create_table(
        "automation_schedules",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("name", sa.String(120), nullable=False, unique=True),
        sa.Column("table_name", sa.String(80), nullable=False),
        sa.Column("action", sa.String(30), nullable=False),
        sa.Column("target", sa.JSON),
        sa.Column("run_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("repeat", sa.String(10), nullable=False, server_default="once"),
        sa.Column("auto_run", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("next_run_at", sa.DateTime(timezone=True)),
        sa.Column("last_run_at", sa.DateTime(timezone=True)),
        sa.Column("last_action_id", sa.Integer),
        sa.Column("last_result", sa.Text, nullable=False, server_default=""),
        sa.Column("created_by", sa.Integer),
        sa.Column("created_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_automation_schedules_next", "automation_schedules", ["enabled", "next_run_at"])


def downgrade() -> None:
    op.drop_index("ix_automation_schedules_next", table_name="automation_schedules")
    op.drop_table("automation_schedules")
    op.drop_column("automation_actions", "schedule_id")
    op.drop_column("automation_rules", "auto_run")
