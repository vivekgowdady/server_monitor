"""Indexes for queries that ran as sequential scans on growing tables.

  incidents          unresolved incidents (engine twice per cycle, Home, the
                     incidents summary on every tab): partial index, stays tiny
  notification_log   per-incident delivery list (incident page, ON DELETE SET NULL)
  trace_spans        "last span received" on the Traces page (max(received_at))
  db_samples /
  snmp_samples       retention purge by age (only (target, ts) indexes existed)

Revision ID: 0029
Revises: 0028
"""
from alembic import op
import sqlalchemy as sa

revision = "0029"
down_revision = "0028"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("ix_incidents_unresolved", "incidents", ["opened_at"],
                    postgresql_where=sa.text("status <> 'resolved'"))
    op.create_index("ix_notification_log_incident", "notification_log", ["incident_id", "at"])
    op.create_index("ix_trace_spans_received", "trace_spans", ["received_at"])
    op.create_index("ix_db_samples_ts", "db_samples", ["ts"])
    op.create_index("ix_snmp_samples_ts", "snmp_samples", ["ts"])


def downgrade() -> None:
    op.drop_index("ix_snmp_samples_ts", table_name="snmp_samples")
    op.drop_index("ix_db_samples_ts", table_name="db_samples")
    op.drop_index("ix_trace_spans_received", table_name="trace_spans")
    op.drop_index("ix_notification_log_incident", table_name="notification_log")
    op.drop_index("ix_incidents_unresolved", table_name="incidents")
