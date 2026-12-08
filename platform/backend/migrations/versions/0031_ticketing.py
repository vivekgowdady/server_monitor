"""Ticketing on top of incidents.

Every incident becomes a ticket with a type (monitoring alerts are type "incident";
people create service requests, problems, changes and tasks by hand). `status` keeps
its meaning for the engine (open → acknowledged → resolved); `stage` refines an
acknowledged ticket (in_progress, pending, on_hold) and `closed_at` marks a resolved
one as closed.

  incidents (+ columns)  type, stage, category, tags, requester, due date, SLA clock,
                         change approval and plan, problem root cause, satisfaction
  ticket_attachments     files on a ticket (stored in the database)
  ticket_watchers        people who get updates on a ticket
  ticket_links           related / duplicate / caused-by / parent-of between tickets
  ticket_categories      categories, optionally per type, with a default assignee
  ticket_sla             response and resolution targets per priority
  ticket_canned          canned responses
  ticket_views           saved list filters (own, or shared with everyone)

Revision ID: 0031
Revises: 0030
"""
import sqlalchemy as sa
from alembic import op

revision = "0031"
down_revision = "0030"
branch_labels = None
depends_on = None

NEW_COLUMNS = [
    sa.Column("ticket_type", sa.String(20), nullable=False, server_default="incident"),
    sa.Column("stage", sa.String(15)),
    sa.Column("closed_at", sa.DateTime(timezone=True)),
    sa.Column("category", sa.String(80), nullable=False, server_default=""),
    sa.Column("tags", sa.String(400), nullable=False, server_default=""),
    sa.Column("requester_name", sa.String(120), nullable=False, server_default=""),
    sa.Column("requester_email", sa.String(200), nullable=False, server_default=""),
    sa.Column("created_by", sa.Integer),
    sa.Column("due_at", sa.DateTime(timezone=True)),
    sa.Column("first_response_at", sa.DateTime(timezone=True)),
    sa.Column("sla_response_due", sa.DateTime(timezone=True)),
    sa.Column("sla_resolve_due", sa.DateTime(timezone=True)),
    sa.Column("sla_paused_at", sa.DateTime(timezone=True)),
    sa.Column("sla_breached", sa.String(20), nullable=False, server_default=""),
    sa.Column("merged_into", sa.Integer),
    sa.Column("approval", sa.String(10), nullable=False, server_default=""),
    sa.Column("approved_by", sa.Integer),
    sa.Column("approved_at", sa.DateTime(timezone=True)),
    sa.Column("planned_start", sa.DateTime(timezone=True)),
    sa.Column("planned_end", sa.DateTime(timezone=True)),
    sa.Column("root_cause", sa.Text, nullable=False, server_default=""),
    sa.Column("workaround", sa.Text, nullable=False, server_default=""),
    sa.Column("csat_token", sa.String(64)),
    sa.Column("csat_score", sa.Integer),
    sa.Column("csat_comment", sa.Text),
    sa.Column("csat_at", sa.DateTime(timezone=True)),
]

SLA_DEFAULTS = [("critical", 15, 240), ("high", 60, 480), ("medium", 240, 1440), ("low", 480, 4320)]


def upgrade() -> None:
    for c in NEW_COLUMNS:
        op.add_column("incidents", c)
    op.create_index("ix_incidents_ticket_type", "incidents", ["ticket_type"])
    op.create_index("ix_incidents_csat_token", "incidents", ["csat_token"], unique=True)

    op.create_table(
        "ticket_attachments",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("incident_id", sa.Integer, sa.ForeignKey("incidents.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("filename", sa.String(255), nullable=False),
        sa.Column("content_type", sa.String(120), nullable=False, server_default="application/octet-stream"),
        sa.Column("size", sa.Integer, nullable=False),
        sa.Column("data", sa.LargeBinary, nullable=False),
        sa.Column("uploaded_by", sa.Integer),
        sa.Column("uploaded_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "ticket_watchers",
        sa.Column("incident_id", sa.Integer, sa.ForeignKey("incidents.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("user_id", sa.Integer, primary_key=True),
    )
    op.create_table(
        "ticket_links",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("incident_id", sa.Integer, sa.ForeignKey("incidents.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("other_id", sa.Integer, sa.ForeignKey("incidents.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("kind", sa.String(15), nullable=False),
        sa.Column("created_by", sa.Integer),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("incident_id", "other_id", "kind", name="uq_ticket_links"),
    )
    op.create_table(
        "ticket_categories",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("ticket_type", sa.String(20), nullable=False, server_default=""),
        sa.Column("default_assignee", sa.Integer),
        sa.UniqueConstraint("name", "ticket_type", name="uq_ticket_categories"),
    )
    op.create_table(
        "ticket_sla",
        sa.Column("priority", sa.String(10), primary_key=True),
        sa.Column("response_minutes", sa.Integer),
        sa.Column("resolve_minutes", sa.Integer),
    )
    op.bulk_insert(sa.table("ticket_sla", sa.column("priority"), sa.column("response_minutes"), sa.column("resolve_minutes")),
                   [{"priority": p, "response_minutes": r, "resolve_minutes": f} for p, r, f in SLA_DEFAULTS])
    op.create_table(
        "ticket_canned",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("title", sa.String(120), nullable=False, unique=True),
        sa.Column("body", sa.Text, nullable=False),
        sa.Column("created_by", sa.Integer),
    )
    op.create_table(
        "ticket_views",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("user_id", sa.Integer, nullable=False, index=True),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("filters", sa.Text, nullable=False),
        sa.Column("shared", sa.Boolean, nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    for t in ("ticket_views", "ticket_canned", "ticket_sla", "ticket_categories", "ticket_links", "ticket_watchers",
              "ticket_attachments"):
        op.drop_table(t)
    op.drop_index("ix_incidents_csat_token", table_name="incidents")
    op.drop_index("ix_incidents_ticket_type", table_name="incidents")
    for c in reversed(NEW_COLUMNS):
        op.drop_column("incidents", c.name)
