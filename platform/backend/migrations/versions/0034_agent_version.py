"""Agent version reported by each machine (for pushed agent updates).

Revision ID: 0034
Revises: 0033
Create Date: 2026-12-08
"""
from alembic import op

revision = "0034"
down_revision = "0033"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Legacy table; additive only.
    op.execute("ALTER TABLE machine_registry ADD COLUMN IF NOT EXISTS agent_version TEXT")


def downgrade() -> None:
    op.execute("ALTER TABLE machine_registry DROP COLUMN IF EXISTS agent_version")
