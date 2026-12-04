"""Automation: admin-approved recovery actions, their audit trail and recovery rules.

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-04
"""
import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "automation_actions",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("table_name", sa.String(80), nullable=False),
        sa.Column("action", sa.String(30), nullable=False),
        sa.Column("target", sa.JSON),
        sa.Column("reason", sa.Text, nullable=False, server_default=""),
        sa.Column("source", sa.String(10), nullable=False, server_default="manual"),
        sa.Column("rule_id", sa.Integer),
        sa.Column("status", sa.String(12), nullable=False, server_default="pending"),
        sa.Column("requested_by", sa.Integer),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("approved_by", sa.Integer),
        sa.Column("approved_at", sa.DateTime(timezone=True)),
        sa.Column("decided_by", sa.Integer),
        sa.Column("sent_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("output", sa.Text, nullable=False, server_default=""),
    )
    op.create_index("ix_automation_actions_table_status", "automation_actions", ["table_name", "status"])
    op.create_index("ix_automation_actions_requested_at", "automation_actions", ["requested_at"])
    op.create_table(
        "automation_events",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("action_id", sa.Integer, sa.ForeignKey("automation_actions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("kind", sa.String(12), nullable=False),
        sa.Column("user_id", sa.Integer),
        sa.Column("message", sa.Text, nullable=False, server_default=""),
    )
    op.create_index("ix_automation_events_action", "automation_events", ["action_id"])
    op.create_table(
        "automation_rules",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("name", sa.String(120), nullable=False, unique=True),
        sa.Column("table_name", sa.String(80), nullable=False),
        sa.Column("action", sa.String(30), nullable=False),
        sa.Column("target", sa.JSON),
        sa.Column("for_minutes", sa.Integer, nullable=False, server_default="5"),
        sa.Column("cooldown_minutes", sa.Integer, nullable=False, server_default="60"),
        sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("created_by", sa.Integer),
        sa.Column("created_at", sa.DateTime(timezone=True)),
        sa.Column("down_since", sa.DateTime(timezone=True)),
        sa.Column("last_proposed_at", sa.DateTime(timezone=True)),
        sa.Column("last_state", sa.String(80), nullable=False, server_default=""),
    )
    # What each machine opted in to, reported by its agent (legacy table; additive only).
    op.execute("ALTER TABLE machine_registry ADD COLUMN IF NOT EXISTS actions_allowed TEXT")
    op.execute("ALTER TABLE machine_registry ADD COLUMN IF NOT EXISTS actions_seen_at TIMESTAMPTZ")


def downgrade() -> None:
    op.drop_table("automation_rules")
    op.drop_table("automation_events")
    op.drop_table("automation_actions")
