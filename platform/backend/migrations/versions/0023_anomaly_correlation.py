"""Anomaly detection rule and incident correlation (related incidents share a group).

Revision ID: 0023
Revises: 0022
Create Date: 2026-12-05
"""
import sqlalchemy as sa
from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("incidents", sa.Column("group_id", sa.Integer))
    op.create_index("ix_incidents_group_id", "incidents", ["group_id"])
    rules = sa.table("incident_rules", sa.column("rule", sa.String), sa.column("enabled", sa.Boolean),
                     sa.column("severity", sa.String), sa.column("threshold", sa.Float), sa.column("for_minutes", sa.Integer))
    # threshold = how unusual (robust z-score) a value must be; for = how long it must last
    op.bulk_insert(rules, [{"rule": "metric_anomaly", "enabled": True, "severity": "medium", "threshold": 6.0, "for_minutes": 15}])


def downgrade() -> None:
    op.execute("DELETE FROM incident_rules WHERE rule = 'metric_anomaly'")
    op.drop_index("ix_incidents_group_id", table_name="incidents")
    op.drop_column("incidents", "group_id")
