"""
Incidents (M1). Owned by the platform (Alembic migration 0002), unlike the
legacy tables it reads.

  incidents             one row per problem occurrence; dedup by `key`
  incident_events       timeline: opened, acknowledged, assigned, note, notified, resolved…
  incident_conditions   engine state per key: is the condition true right now, and since when
  incident_rules        what raises an incident, how severe, after how long
  notification_channels where notifications go (email, Telegram, Slack, Teams, webhook)
  notification_log      every delivery attempt
  maintenance_windows   planned work: incidents still open, but nobody is notified
"""
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

SEVERITIES = ("critical", "high", "medium", "low", "info")
SEVERITY_RANK = {s: i for i, s in enumerate(SEVERITIES)}  # lower = more severe
STATUSES = ("open", "acknowledged", "resolved")


class Incident(Base):
    __tablename__ = "incidents"
    __table_args__ = (Index("ix_incidents_key_status", "key", "status"),
                      Index("ix_incidents_opened_at", "opened_at"),
                      Index("ix_incidents_unresolved", "opened_at", postgresql_where=text("status <> 'resolved'")))

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String(300))           # e.g. server:machine_x:cpu
    rule: Mapped[str] = mapped_column(String(50))
    source: Mapped[str] = mapped_column(String(20))         # server | dvr | dbmon | check | cloud | backup | security | database | network | slo | asset
    severity: Mapped[str] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(String(15), default="open")
    title: Mapped[str] = mapped_column(String(300))
    detail: Mapped[str] = mapped_column(Text, default="")
    # What it's about (for access control and links)
    server_table: Mapped[str | None] = mapped_column(String(80))
    hospital_id: Mapped[int | None] = mapped_column(Integer)
    watch_id: Mapped[int | None] = mapped_column(Integer)

    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    acknowledged_by: Mapped[int | None] = mapped_column(Integer)
    assigned_to: Mapped[int | None] = mapped_column(Integer)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_by: Mapped[int | None] = mapped_column(Integer)   # NULL + resolved = auto-resolved
    resolution: Mapped[str | None] = mapped_column(Text)
    # Why nobody was notified, if so: "muted" | "maintenance" | "master_off"
    suppressed: Mapped[str | None] = mapped_column(String(20))
    notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_reminder_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    escalated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    peak_value: Mapped[float | None] = mapped_column(Float)
    # Related incidents (same server / site / hospital, opened close together) share the first one's id.
    group_id: Mapped[int | None] = mapped_column(Integer, index=True)


class IncidentEvent(Base):
    __tablename__ = "incident_events"
    __table_args__ = (Index("ix_incident_events_incident", "incident_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    incident_id: Mapped[int] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"))
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    kind: Mapped[str] = mapped_column(String(20))   # opened, acknowledged, assigned, note, notified, resolved, reopened…
    user_id: Mapped[int | None] = mapped_column(Integer)
    message: Mapped[str] = mapped_column(Text, default="")


class IncidentCondition(Base):
    __tablename__ = "incident_conditions"

    key: Mapped[str] = mapped_column(String(300), primary_key=True)
    active: Mapped[bool] = mapped_column(Boolean, default=False)
    since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Incident raised for the current active streak (prevents a manually
    # resolved incident from being re-opened until the problem clears once).
    incident_id: Mapped[int | None] = mapped_column(Integer)


class IncidentRule(Base):
    __tablename__ = "incident_rules"

    rule: Mapped[str] = mapped_column(String(50), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    severity: Mapped[str] = mapped_column(String(10))
    threshold: Mapped[float | None] = mapped_column(Float)
    for_minutes: Mapped[int] = mapped_column(Integer, default=0)


class NotificationChannel(Base):
    __tablename__ = "notification_channels"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    type: Mapped[str] = mapped_column(String(20))       # email | telegram | slack | teams | webhook
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    purpose: Mapped[str] = mapped_column(String(15), default="primary")   # primary | escalation
    min_severity: Mapped[str] = mapped_column(String(10), default="high")
    notify_resolved: Mapped[bool] = mapped_column(Boolean, default=True)
    # JSON settings, Fernet-encrypted (bot tokens, webhook URLs, secrets)
    config_enc: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class NotificationLog(Base):
    __tablename__ = "notification_log"
    __table_args__ = (Index("ix_notification_log_at", "at"), Index("ix_notification_log_incident", "incident_id", "at"))

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    incident_id: Mapped[int | None] = mapped_column(ForeignKey("incidents.id", ondelete="SET NULL"))
    channel_id: Mapped[int | None] = mapped_column(ForeignKey("notification_channels.id", ondelete="SET NULL"))
    channel_name: Mapped[str] = mapped_column(String(120))
    kind: Mapped[str] = mapped_column(String(15))     # opened | resolved | reminder | escalation | test
    success: Mapped[bool] = mapped_column(Boolean)
    error: Mapped[str | None] = mapped_column(Text)


class MaintenanceWindow(Base):
    __tablename__ = "maintenance_windows"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(200))
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # all | server | hospital | watch
    scope: Mapped[str] = mapped_column(String(15), default="all")
    server_table: Mapped[str | None] = mapped_column(String(80))
    hospital_id: Mapped[int | None] = mapped_column(Integer)
    watch_id: Mapped[int | None] = mapped_column(Integer)
    created_by: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


# Defaults (rule, label, severity, threshold, for_minutes)
DEFAULT_RULES = [
    ("server_offline", "Server offline", "critical", None, 0),
    ("server_cpu", "High CPU", "high", 90.0, 5),
    ("server_ram", "High memory", "high", 90.0, 5),
    ("server_disk", "Disk filling up", "high", 85.0, 0),
    ("server_temp", "High CPU temperature", "medium", 80.0, 5),
    ("dvr_offline", "DVR offline", "high", None, 0),
    ("dbmon_stopped", "Database feed stopped", "high", None, 0),
    ("dbmon_location_stopped", "Location stopped sending data", "medium", None, 0),
    ("check_down", "Endpoint check failing", "high", None, 0),
    ("cert_expiring", "Certificate expiring", "medium", 14.0, 0),
    ("disk_forecast", "Disk predicted full", "medium", 7.0, 0),
    ("log_errors", "Error burst in logs", "medium", 50.0, 0),
    ("cloud_unhealthy", "Cloud resource unhealthy", "high", None, 0),
    ("cloud_cpu", "High CPU on cloud resource", "medium", 90.0, 15),
    ("backup_missed", "Backup didn't run", "high", None, 0),
    ("backup_failed", "Backup failed", "high", None, 0),
    ("file_changed", "Critical file changed", "high", None, 0),
    ("vuln_critical", "Critical vulnerability", "high", 9.0, 0),
    ("db_down", "Database unreachable", "critical", None, 2),
    ("db_connections", "Database connections near the limit", "high", 85.0, 5),
    ("db_replication_lag", "Database replication lag", "high", 300.0, 5),
    ("db_blocked", "Blocked database sessions", "medium", 5.0, 5),
    ("db_long_query", "Long-running database query", "medium", 1800.0, 0),
    ("snmp_down", "Network device not answering SNMP", "high", None, 5),
    ("net_if_down", "Watched network interface down", "high", None, 2),
    ("net_if_util", "Network interface saturated", "medium", 90.0, 10),
    ("slo_budget", "SLO error budget used up", "high", 0.0, 0),
    ("backup_restore_overdue", "Backup restore test overdue or failed", "medium", None, 0),
    ("warranty_expiring", "Hardware warranty expiring", "low", 30.0, 0),
    ("metric_anomaly", "Unusual CPU / memory for this server", "medium", 6.0, 15),
    ("virt_source_down", "Hypervisor / Kubernetes API unreachable", "high", None, 10),
    ("virt_host_down", "Hypervisor host offline", "high", None, 2),
    ("k8s_node_not_ready", "Kubernetes node NotReady", "high", None, 5),
    ("k8s_deploy_degraded", "Deployment below desired replicas", "medium", None, 10),
]
RULE_LABELS = {r[0]: r[1] for r in DEFAULT_RULES}


class PushSubscription(Base):
    """A browser / installed app that turned on notifications (Web Push)."""
    __tablename__ = "push_subscriptions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, index=True)
    endpoint: Mapped[str] = mapped_column(Text, unique=True)
    p256dh: Mapped[str] = mapped_column(String(200))
    auth: Mapped[str] = mapped_column(String(100))
    user_agent: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
