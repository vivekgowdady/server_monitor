"""Rename stored defaults from Reformmed to InfraPulse.

Only values that are still the old *defaults* change: the app name shown in
the title bar, and the email of the auto-created first admin. Anything an
admin typed in themselves is left alone.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-01
"""
import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def _exists(table: str) -> bool:
    return op.get_bind().execute(sa.text("SELECT to_regclass(:t) IS NOT NULL"), {"t": table}).scalar()


def upgrade() -> None:
    # On a new database these legacy tables may not exist yet; there's then nothing to rename.
    if _exists("app_settings"):
        op.execute("""
        UPDATE app_settings SET value = 'InfraPulse'
        WHERE key = 'app_name' AND value = 'Reformmed INFRA Monitor'
    """)
    if _exists("webapp_users"):
        op.execute("""
        UPDATE webapp_users SET email = 'admin@infrapulse.local'
        WHERE email = 'admin@reformmed.local'
          AND NOT EXISTS (SELECT 1 FROM webapp_users WHERE email = 'admin@infrapulse.local')
    """)


def downgrade() -> None:
    op.execute("UPDATE app_settings SET value = 'Reformmed INFRA Monitor' WHERE key = 'app_name' AND value = 'InfraPulse'")
    op.execute("UPDATE webapp_users SET email = 'admin@reformmed.local' WHERE email = 'admin@infrapulse.local'")
