"""Servers: organization and department, for grouping and filtering.

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-04
"""
from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # machine_registry is the legacy table: additive only.
    op.execute("ALTER TABLE machine_registry ADD COLUMN IF NOT EXISTS organization TEXT NOT NULL DEFAULT ''")
    op.execute("ALTER TABLE machine_registry ADD COLUMN IF NOT EXISTS department TEXT NOT NULL DEFAULT ''")


def downgrade() -> None:
    op.execute("ALTER TABLE machine_registry DROP COLUMN IF EXISTS department")
    op.execute("ALTER TABLE machine_registry DROP COLUMN IF EXISTS organization")
