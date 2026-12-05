"""Cloud resources: Azure and Google Cloud accounts, cloud costs.

Revision ID: 0024
Revises: 0023
Create Date: 2026-12-05
"""
import sqlalchemy as sa
from alembic import op

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Azure subscription ids (36 chars) and GCP project ids (30) don't fit in 20.
    op.alter_column("cloud_accounts", "aws_account_id", type_=sa.String(64), existing_type=sa.String(20))
    # azure_storage, cloudsql … are longer than 10.
    op.alter_column("cloud_resources", "kind", type_=sa.String(20), existing_type=sa.String(10), existing_nullable=False)
    op.add_column("cloud_accounts", sa.Column("costs_enabled", sa.Boolean, nullable=False, server_default=sa.false()))
    op.add_column("cloud_accounts", sa.Column("costs", sa.JSON))
    op.add_column("cloud_accounts", sa.Column("costs_at", sa.DateTime(timezone=True)))
    op.add_column("cloud_accounts", sa.Column("costs_error", sa.Text, nullable=False, server_default=""))


def downgrade() -> None:
    op.drop_column("cloud_accounts", "costs_error")
    op.drop_column("cloud_accounts", "costs_at")
    op.drop_column("cloud_accounts", "costs")
    op.drop_column("cloud_accounts", "costs_enabled")
    op.execute("DELETE FROM cloud_resources WHERE kind NOT IN ('ec2', 'rds', 's3')")
    op.execute("DELETE FROM cloud_accounts WHERE provider <> 'aws'")
    op.alter_column("cloud_resources", "kind", type_=sa.String(10), existing_type=sa.String(20), existing_nullable=False)
    op.alter_column("cloud_accounts", "aws_account_id", type_=sa.String(20), existing_type=sa.String(64))
