"""Database health: MongoDB / Redis / MariaDB targets, per-engine metric samples, host server link.

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-04
"""
import sqlalchemy as sa
from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("db_targets", sa.Column("options", sa.JSON))
    op.add_column("db_targets", sa.Column("server_table", sa.String(120)))
    op.add_column("db_samples", sa.Column("metrics", sa.JSON))


def downgrade() -> None:
    op.drop_column("db_samples", "metrics")
    op.drop_column("db_targets", "server_table")
    op.drop_column("db_targets", "options")
