"""Windows CVE matching: MSRC security update documents, source of each finding / advisory.

Revision ID: 0027
Revises: 0026
Create Date: 2026-12-05
"""
import sqlalchemy as sa
from alembic import op

revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "msrc_documents",
        sa.Column("id", sa.String(12), primary_key=True),
        sa.Column("released_at", sa.DateTime(timezone=True)),
        sa.Column("current_release", sa.String(40), nullable=False, server_default=""),
        sa.Column("cves", sa.Integer, nullable=False, server_default="0"),
        sa.Column("data", sa.JSON),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.add_column("vuln_findings", sa.Column("source", sa.String(10), nullable=False, server_default="osv"))
    op.add_column("vuln_advisories", sa.Column("source", sa.String(10), nullable=False, server_default="osv"))


def downgrade() -> None:
    op.drop_column("vuln_advisories", "source")
    op.drop_column("vuln_findings", "source")
    op.drop_table("msrc_documents")
