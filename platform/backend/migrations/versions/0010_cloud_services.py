"""Cloud accounts: choose which services to read (EC2 / RDS / S3).

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-04
"""
import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("cloud_accounts", sa.Column("services", sa.String(50), nullable=False, server_default="ec2,rds,s3"))


def downgrade() -> None:
    op.drop_column("cloud_accounts", "services")
