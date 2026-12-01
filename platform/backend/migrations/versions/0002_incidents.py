"""Incidents, notification channels and maintenance windows (M1).

Rule thresholds are seeded from the legacy alert_config so both apps start
from the same limits.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-01
"""
import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

TZ = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "incidents",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("key", sa.String(300), nullable=False),
        sa.Column("rule", sa.String(50), nullable=False),
        sa.Column("source", sa.String(20), nullable=False),
        sa.Column("severity", sa.String(10), nullable=False),
        sa.Column("status", sa.String(15), nullable=False, server_default="open"),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("detail", sa.Text, nullable=False, server_default=""),
        sa.Column("server_table", sa.String(80)),
        sa.Column("hospital_id", sa.Integer),
        sa.Column("watch_id", sa.Integer),
        sa.Column("opened_at", TZ, nullable=False),
        sa.Column("last_seen_at", TZ, nullable=False),
        sa.Column("acknowledged_at", TZ),
        sa.Column("acknowledged_by", sa.Integer),
        sa.Column("assigned_to", sa.Integer),
        sa.Column("resolved_at", TZ),
        sa.Column("resolved_by", sa.Integer),
        sa.Column("resolution", sa.Text),
        sa.Column("suppressed", sa.String(20)),
        sa.Column("notified_at", TZ),
        sa.Column("last_reminder_at", TZ),
        sa.Column("escalated_at", TZ),
        sa.Column("peak_value", sa.Float),
    )
    op.create_index("ix_incidents_key_status", "incidents", ["key", "status"])
    op.create_index("ix_incidents_opened_at", "incidents", ["opened_at"])
    # At most one unresolved incident per problem, enforced by the database.
    op.execute("CREATE UNIQUE INDEX ux_incidents_one_open_per_key ON incidents (key) WHERE status <> 'resolved'")

    op.create_table(
        "incident_events",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("incident_id", sa.Integer, sa.ForeignKey("incidents.id", ondelete="CASCADE"), nullable=False),
        sa.Column("at", TZ, nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("user_id", sa.Integer),
        sa.Column("message", sa.Text, nullable=False, server_default=""),
    )
    op.create_index("ix_incident_events_incident", "incident_events", ["incident_id"])

    op.create_table(
        "incident_conditions",
        sa.Column("key", sa.String(300), primary_key=True),
        sa.Column("active", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("since", TZ),
        sa.Column("incident_id", sa.Integer),
    )

    rules = op.create_table(
        "incident_rules",
        sa.Column("rule", sa.String(50), primary_key=True),
        sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("severity", sa.String(10), nullable=False),
        sa.Column("threshold", sa.Float),
        sa.Column("for_minutes", sa.Integer, nullable=False, server_default="0"),
    )

    op.create_table(
        "notification_channels",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("name", sa.String(120), nullable=False, unique=True),
        sa.Column("type", sa.String(20), nullable=False),
        sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("purpose", sa.String(15), nullable=False, server_default="primary"),
        sa.Column("min_severity", sa.String(10), nullable=False, server_default="high"),
        sa.Column("notify_resolved", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("config_enc", sa.Text, nullable=False),
        sa.Column("created_at", TZ, nullable=False),
    )

    op.create_table(
        "notification_log",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("at", TZ, nullable=False),
        sa.Column("incident_id", sa.Integer, sa.ForeignKey("incidents.id", ondelete="SET NULL")),
        sa.Column("channel_id", sa.Integer, sa.ForeignKey("notification_channels.id", ondelete="SET NULL")),
        sa.Column("channel_name", sa.String(120), nullable=False),
        sa.Column("kind", sa.String(15), nullable=False),
        sa.Column("success", sa.Boolean, nullable=False),
        sa.Column("error", sa.Text),
    )
    op.create_index("ix_notification_log_at", "notification_log", ["at"])

    op.create_table(
        "maintenance_windows",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("starts_at", TZ, nullable=False),
        sa.Column("ends_at", TZ, nullable=False),
        sa.Column("scope", sa.String(15), nullable=False, server_default="all"),
        sa.Column("server_table", sa.String(80)),
        sa.Column("hospital_id", sa.Integer),
        sa.Column("watch_id", sa.Integer),
        sa.Column("created_by", sa.Integer),
        sa.Column("created_at", TZ, nullable=False),
    )

    # Seed rules; take thresholds from the legacy alert_config where present.
    legacy = {}
    conn = op.get_bind()
    if conn.execute(sa.text("SELECT to_regclass('alert_config') IS NOT NULL")).scalar():
        for row in conn.execute(sa.text("SELECT alert_type, threshold FROM alert_config")):
            legacy[row[0]] = row[1]
    defaults = [
        ("server_offline", "critical", None, 0),
        ("server_cpu", "high", legacy.get("cpu") or 90.0, 5),
        ("server_ram", "high", legacy.get("ram") or 90.0, 5),
        ("server_disk", "high", legacy.get("disk") or 85.0, 0),
        ("server_temp", "medium", legacy.get("temp") or 80.0, 5),
        ("dvr_offline", "high", None, 0),
        ("dbmon_stopped", "high", None, 0),
        ("dbmon_location_stopped", "medium", None, 0),
    ]
    op.bulk_insert(rules, [{"rule": r, "enabled": True, "severity": s, "threshold": t, "for_minutes": m}
                           for r, s, t, m in defaults])


def downgrade() -> None:
    for t in ("maintenance_windows", "notification_log", "notification_channels", "incident_rules",
              "incident_conditions", "incident_events", "incidents"):
        op.drop_table(t)
