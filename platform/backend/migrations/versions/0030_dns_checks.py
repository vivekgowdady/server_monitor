"""DNS checks: which record type to look up and, optionally, which DNS server to ask.

Revision ID: 0030
Revises: 0029
"""
import sqlalchemy as sa
from alembic import op

revision = "0030"
down_revision = "0029"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("endpoint_checks", sa.Column("dns_record_type", sa.String(10), nullable=False, server_default="A"))
    op.add_column("endpoint_checks", sa.Column("dns_server", sa.String(255), nullable=False, server_default=""))


def downgrade() -> None:
    op.drop_column("endpoint_checks", "dns_server")
    op.drop_column("endpoint_checks", "dns_record_type")
