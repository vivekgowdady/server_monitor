"""Audit trail (append-only), sign-in sessions, 2FA recovery codes.

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-04
"""
import sqlalchemy as sa
from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "audit_events",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("actor_id", sa.Integer),
        sa.Column("actor", sa.String(120), nullable=False, server_default=""),
        sa.Column("ip", sa.String(64), nullable=False, server_default=""),
        sa.Column("action", sa.String(80), nullable=False),
        sa.Column("target", sa.String(300), nullable=False, server_default=""),
        sa.Column("result", sa.String(10), nullable=False, server_default="ok"),
        sa.Column("detail", sa.JSON),
    )
    op.create_index("ix_audit_events_at", "audit_events", ["at"])
    op.create_index("ix_audit_events_actor", "audit_events", ["actor_id", "at"])
    op.create_index("ix_audit_events_action", "audit_events", ["action", "at"])
    # Append-only: no edits, and nothing younger than 180 days can be deleted.
    op.execute("""
        CREATE OR REPLACE FUNCTION audit_events_guard() RETURNS trigger AS $$
        BEGIN
            IF TG_OP = 'UPDATE' THEN
                RAISE EXCEPTION 'audit_events is append-only';
            END IF;
            IF OLD.at > NOW() - INTERVAL '180 days' THEN
                RAISE EXCEPTION 'audit events are kept for at least 180 days';
            END IF;
            RETURN OLD;
        END $$ LANGUAGE plpgsql
    """)
    op.execute("""CREATE TRIGGER audit_events_guard BEFORE UPDATE OR DELETE ON audit_events
                  FOR EACH ROW EXECUTE FUNCTION audit_events_guard()""")
    op.create_table(
        "user_sessions",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("user_id", sa.Integer, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True)),
        sa.Column("expires_at", sa.DateTime(timezone=True)),
        sa.Column("ip", sa.String(64), nullable=False, server_default=""),
        sa.Column("user_agent", sa.String(300), nullable=False, server_default=""),
        sa.Column("method", sa.String(20), nullable=False, server_default="password"),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.Column("revoked_by", sa.Integer),
    )
    op.create_index("ix_user_sessions_user", "user_sessions", ["user_id"])
    op.execute("ALTER TABLE webapp_users ADD COLUMN IF NOT EXISTS totp_recovery TEXT")


def downgrade() -> None:
    op.drop_table("user_sessions")
    op.execute("DROP TRIGGER IF EXISTS audit_events_guard ON audit_events")
    op.execute("DROP FUNCTION IF EXISTS audit_events_guard()")
    op.drop_table("audit_events")
