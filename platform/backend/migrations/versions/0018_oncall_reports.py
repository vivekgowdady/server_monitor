"""On-call schedules, scheduled reports, phone numbers for SMS / WhatsApp.

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-04
"""
import sqlalchemy as sa
from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE webapp_users ADD COLUMN IF NOT EXISTS phone VARCHAR(20)")
    op.create_table(
        "oncall_schedules",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("name", sa.String(120), nullable=False, unique=True),
        sa.Column("timezone", sa.String(60), nullable=False, server_default="Asia/Kolkata"),
        sa.Column("rotation", sa.String(10), nullable=False, server_default="weekly"),
        sa.Column("handoff_hour", sa.Integer, nullable=False, server_default="9"),
        sa.Column("handoff_weekday", sa.Integer, nullable=False, server_default="0"),
        sa.Column("start_date", sa.Date, nullable=False),
        sa.Column("members", sa.JSON),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "oncall_overrides",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("schedule_id", sa.Integer, sa.ForeignKey("oncall_schedules.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.Integer, nullable=False),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("note", sa.String(200), nullable=False, server_default=""),
    )
    op.create_table(
        "report_schedules",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("name", sa.String(120), nullable=False, unique=True),
        sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("frequency", sa.String(10), nullable=False, server_default="weekly"),
        sa.Column("hour", sa.Integer, nullable=False, server_default="8"),
        sa.Column("weekday", sa.Integer, nullable=False, server_default="0"),
        sa.Column("monthday", sa.Integer, nullable=False, server_default="1"),
        sa.Column("timezone", sa.String(60), nullable=False, server_default="Asia/Kolkata"),
        sa.Column("recipients", sa.JSON),
        sa.Column("table_names", sa.JSON),
        sa.Column("sections", sa.JSON),
        sa.Column("attach_csv", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("next_run_at", sa.DateTime(timezone=True)),
        sa.Column("last_sent_at", sa.DateTime(timezone=True)),
        sa.Column("last_status", sa.String(10), nullable=False, server_default=""),
        sa.Column("last_error", sa.Text, nullable=False, server_default=""),
        sa.Column("created_by", sa.Integer),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("report_schedules")
    op.drop_table("oncall_overrides")
    op.drop_table("oncall_schedules")
    op.execute("ALTER TABLE webapp_users DROP COLUMN IF EXISTS phone")
