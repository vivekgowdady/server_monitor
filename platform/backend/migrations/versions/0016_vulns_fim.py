"""CVE matching (OSV.dev) and file-integrity monitoring.

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-04
"""
import sqlalchemy as sa
from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "vuln_advisories",
        sa.Column("id", sa.String(80), primary_key=True),
        sa.Column("summary", sa.Text, nullable=False, server_default=""),
        sa.Column("severity", sa.String(12), nullable=False, server_default="unknown"),
        sa.Column("score", sa.Float),
        sa.Column("cves", sa.JSON),
        sa.Column("modified", sa.String(40), nullable=False, server_default=""),
        sa.Column("affected", sa.JSON),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "vuln_findings",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("table_name", sa.String(120), nullable=False),
        sa.Column("package", sa.String(200), nullable=False),
        sa.Column("version", sa.String(120), nullable=False, server_default=""),
        sa.Column("vuln_id", sa.String(80), nullable=False),
        sa.Column("fixed_version", sa.String(120), nullable=False, server_default=""),
        sa.Column("first_seen", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("table_name", "package", "vuln_id", name="uq_vuln_finding"),
    )
    op.create_index("ix_vuln_findings_table", "vuln_findings", ["table_name"])
    op.create_table(
        "vuln_scans",
        sa.Column("table_name", sa.String(120), primary_key=True),
        sa.Column("ecosystem", sa.String(60), nullable=False, server_default=""),
        sa.Column("package_count", sa.Integer, nullable=False, server_default="0"),
        sa.Column("packages_hash", sa.String(64), nullable=False, server_default=""),
        sa.Column("scanned_at", sa.DateTime(timezone=True)),
        sa.Column("status", sa.String(10), nullable=False, server_default="ok"),
        sa.Column("error", sa.Text, nullable=False, server_default=""),
    )
    op.create_table(
        "fim_state",
        sa.Column("table_name", sa.String(120), primary_key=True),
        sa.Column("last_ts", sa.DateTime(timezone=True)),
        sa.Column("baseline_at", sa.DateTime(timezone=True)),
        sa.Column("files", sa.JSON),
    )
    op.create_table(
        "fim_events",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("table_name", sa.String(120), nullable=False),
        sa.Column("path", sa.String(500), nullable=False),
        sa.Column("change", sa.String(20), nullable=False),
        sa.Column("severity", sa.String(10), nullable=False, server_default="medium"),
        sa.Column("detail", sa.JSON),
        sa.Column("detected_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("acknowledged_by", sa.Integer),
        sa.Column("acknowledged_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_fim_events_table", "fim_events", ["table_name", "detected_at"])
    rules = sa.table("incident_rules", sa.column("rule", sa.String), sa.column("enabled", sa.Boolean),
                     sa.column("severity", sa.String), sa.column("threshold", sa.Float), sa.column("for_minutes", sa.Integer))
    op.bulk_insert(rules, [
        {"rule": "file_changed", "enabled": True, "severity": "high", "threshold": None, "for_minutes": 0},
        {"rule": "vuln_critical", "enabled": True, "severity": "high", "threshold": 9.0, "for_minutes": 0},
    ])


def downgrade() -> None:
    op.execute("DELETE FROM incident_rules WHERE rule IN ('file_changed', 'vuln_critical')")
    op.drop_table("fim_events")
    op.drop_table("fim_state")
    op.drop_table("vuln_scans")
    op.drop_table("vuln_findings")
    op.drop_table("vuln_advisories")
