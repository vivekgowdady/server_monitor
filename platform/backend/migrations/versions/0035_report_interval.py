"""Each agent's report interval, so a server that reports every 2 or 5 minutes isn't shown offline between reports.

Revision ID: 0035
Revises: 0034
Create Date: 2026-12-09
"""
from alembic import op

revision = "0035"
down_revision = "0034"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Legacy table; additive only. Filled by the ingest API when an agent registers.
    op.execute("ALTER TABLE machine_registry ADD COLUMN IF NOT EXISTS report_interval INTEGER")


def downgrade() -> None:
    op.execute("ALTER TABLE machine_registry DROP COLUMN IF EXISTS report_interval")
