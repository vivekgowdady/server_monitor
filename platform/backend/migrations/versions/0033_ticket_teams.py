"""Ticketing, part 2: teams, auto-assign rules, notification matrix, escalations, business hours,
templates / recurring tickets, custom fields, tasks and time logs.

Revision ID: 0033
Revises: 0032
Create Date: 2026-12-08
"""
import sqlalchemy as sa
from alembic import op

revision = "0033"
down_revision = "0032"
branch_labels = None
depends_on = None

# event → recipients (same as the behaviour before this migration, plus the team)
NOTIFY_DEFAULTS = {
    "created": '["requester", "assignee", "team", "watchers"]',
    "assigned": '["assignee", "team"]',
    "status": '["requester", "assignee", "watchers"]',
    "reply": '["requester", "assignee", "watchers"]',
    "note": '["assignee", "watchers"]',
    "resolved": '["requester", "assignee", "watchers"]',
    "reopened": '["assignee", "team", "watchers"]',
    "approval": '["role:admin", "assignee", "creator"]',
    "sla_breach": '["assignee", "team_lead"]',
}


def upgrade() -> None:
    op.add_column("incidents", sa.Column("team_id", sa.Integer))
    op.add_column("incidents", sa.Column("custom", sa.Text, nullable=False, server_default="{}"))
    op.add_column("incidents", sa.Column("time_spent", sa.Integer, nullable=False, server_default="0"))
    op.create_index("ix_incidents_team", "incidents", ["team_id"])
    op.add_column("ticket_sla", sa.Column("business_hours", sa.Boolean, nullable=False, server_default=sa.false()))

    op.create_table(
        "ticket_teams",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("name", sa.String(80), nullable=False, unique=True),
        sa.Column("description", sa.Text, nullable=False, server_default=""),
        sa.Column("email", sa.String(200), nullable=False, server_default=""),
        sa.Column("lead_id", sa.Integer),
        sa.Column("assign_mode", sa.String(15), nullable=False, server_default="none"),
        sa.Column("last_assigned_id", sa.Integer),
        sa.Column("created_at", sa.DateTime(timezone=True)),
    )
    op.create_table(
        "ticket_team_members",
        sa.Column("team_id", sa.Integer, sa.ForeignKey("ticket_teams.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("user_id", sa.Integer, primary_key=True),
    )
    op.create_table(
        "ticket_assign_rules",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("position", sa.Integer, nullable=False, server_default="0"),
        sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("match_type", sa.String(20), nullable=False, server_default=""),
        sa.Column("match_category", sa.String(80), nullable=False, server_default=""),
        sa.Column("match_priority", sa.String(10), nullable=False, server_default=""),
        sa.Column("match_source", sa.String(20), nullable=False, server_default=""),
        sa.Column("match_keyword", sa.String(120), nullable=False, server_default=""),
        sa.Column("team_id", sa.Integer),
        sa.Column("assignee_id", sa.Integer),
    )
    op.create_table(
        "ticket_notify_rules",
        sa.Column("event", sa.String(20), primary_key=True),
        sa.Column("recipients", sa.Text, nullable=False, server_default="[]"),
        sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.true()),
    )
    rules = sa.table("ticket_notify_rules", sa.column("event", sa.String), sa.column("recipients", sa.Text),
                     sa.column("enabled", sa.Boolean))
    op.bulk_insert(rules, [{"event": e, "recipients": r, "enabled": True} for e, r in NOTIFY_DEFAULTS.items()])
    op.create_table(
        "ticket_escalations",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("match_priority", sa.String(10), nullable=False, server_default=""),
        sa.Column("match_type", sa.String(20), nullable=False, server_default=""),
        sa.Column("trigger", sa.String(10), nullable=False),
        sa.Column("offset_minutes", sa.Integer, nullable=False, server_default="0"),
        sa.Column("recipients", sa.Text, nullable=False, server_default="[]"),
        sa.Column("reassign_team_id", sa.Integer),
        sa.Column("raise_priority", sa.Boolean, nullable=False, server_default=sa.false()),
    )
    op.create_table(
        "ticket_escalation_hits",
        sa.Column("incident_id", sa.Integer, sa.ForeignKey("incidents.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("escalation_id", sa.Integer, sa.ForeignKey("ticket_escalations.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "ticket_templates",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("name", sa.String(120), nullable=False, unique=True),
        sa.Column("ticket_type", sa.String(20), nullable=False, server_default="service_request"),
        sa.Column("title", sa.String(300), nullable=False, server_default=""),
        sa.Column("detail", sa.Text, nullable=False, server_default=""),
        sa.Column("severity", sa.String(10), nullable=False, server_default="medium"),
        sa.Column("category", sa.String(80), nullable=False, server_default=""),
        sa.Column("tags", sa.String(400), nullable=False, server_default=""),
        sa.Column("team_id", sa.Integer),
        sa.Column("assignee_id", sa.Integer),
        sa.Column("custom", sa.Text, nullable=False, server_default="{}"),
        sa.Column("tasks", sa.Text, nullable=False, server_default="[]"),
        sa.Column("repeat", sa.String(10), nullable=False, server_default="none"),
        sa.Column("next_run_at", sa.DateTime(timezone=True)),
        sa.Column("last_ticket_id", sa.Integer),
        sa.Column("created_by", sa.Integer),
        sa.Column("created_at", sa.DateTime(timezone=True)),
    )
    op.create_table(
        "ticket_fields",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("key", sa.String(40), nullable=False, unique=True),
        sa.Column("label", sa.String(80), nullable=False),
        sa.Column("kind", sa.String(10), nullable=False, server_default="text"),
        sa.Column("options", sa.Text, nullable=False, server_default=""),
        sa.Column("ticket_type", sa.String(20), nullable=False, server_default=""),
        sa.Column("required", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("position", sa.Integer, nullable=False, server_default="0"),
    )
    op.create_table(
        "ticket_tasks",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("incident_id", sa.Integer, sa.ForeignKey("incidents.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("done", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("assignee_id", sa.Integer),
        sa.Column("done_by", sa.Integer),
        sa.Column("done_at", sa.DateTime(timezone=True)),
        sa.Column("position", sa.Integer, nullable=False, server_default="0"),
    )
    op.create_table(
        "ticket_time_logs",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("incident_id", sa.Integer, sa.ForeignKey("incidents.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("user_id", sa.Integer),
        sa.Column("minutes", sa.Integer, nullable=False),
        sa.Column("note", sa.String(500), nullable=False, server_default=""),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    for t in ("ticket_time_logs", "ticket_tasks", "ticket_fields", "ticket_templates", "ticket_escalation_hits",
              "ticket_escalations", "ticket_notify_rules", "ticket_assign_rules", "ticket_team_members", "ticket_teams"):
        op.drop_table(t)
    op.drop_column("ticket_sla", "business_hours")
    op.drop_index("ix_incidents_team", table_name="incidents")
    for c in ("time_spent", "custom", "team_id"):
        op.drop_column("incidents", c)
