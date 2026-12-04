"""Users: pages per user, organization / department scope; password-reset columns
(created by the legacy app too; IF NOT EXISTS keeps both happy).

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-04
"""
from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for ddl in ("ALTER TABLE webapp_users ADD COLUMN IF NOT EXISTS pages TEXT",
                "ALTER TABLE webapp_users ADD COLUMN IF NOT EXISTS org_scope TEXT",
                "ALTER TABLE webapp_users ADD COLUMN IF NOT EXISTS dept_scope TEXT",
                "ALTER TABLE webapp_users ADD COLUMN IF NOT EXISTS reset_otp_hash TEXT",
                "ALTER TABLE webapp_users ADD COLUMN IF NOT EXISTS reset_otp_expires TIMESTAMPTZ",
                "ALTER TABLE webapp_users ADD COLUMN IF NOT EXISTS reset_otp_attempts INTEGER NOT NULL DEFAULT 0"):
        op.execute(ddl)


def downgrade() -> None:
    for c in ("dept_scope", "org_scope", "pages"):
        op.execute(f"ALTER TABLE webapp_users DROP COLUMN IF EXISTS {c}")
