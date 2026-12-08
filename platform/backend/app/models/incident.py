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

Ticketing (migration 0031): every incident is a ticket with a type; see
app/services/tickets.py. Tables ticket_attachments, ticket_watchers, ticket_links,
ticket_categories, ticket_sla, ticket_canned and ticket_views. Part 2 (0033): teams,
assignment rules, the notification matrix, escalations, templates (also recurring
tickets), custom fields, tasks and time logs.
"""
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Index, Integer, LargeBinary, String, Text, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

SEVERITIES = ("critical", "high", "medium", "low", "info")
SEVERITY_RANK = {s: i for i, s in enumerate(SEVERITIES)}  # lower = more severe
STATUSES = ("open", "acknowledged", "resolved")
TICKET_TYPES = ("incident", "service_request", "problem", "change", "task")
TYPE_LABELS = {"incident": "Incident", "service_request": "Service request", "problem": "Problem", "change": "Change",
               "task": "Task"}
STAGES = ("in_progress", "pending", "on_hold")        # refine an acknowledged ticket
LINK_KINDS = ("related", "duplicate", "caused_by", "parent_of")
PRIORITIES = ("critical", "high", "medium", "low")      # what people pick; monitoring can also use "info"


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

    # ── ticketing (0031) ──
    ticket_type: Mapped[str] = mapped_column(String(20), default="incident")
    stage: Mapped[str | None] = mapped_column(String(15))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    category: Mapped[str] = mapped_column(String(80), default="")
    tags: Mapped[str] = mapped_column(String(400), default="")            # comma-separated, lower case
    requester_name: Mapped[str] = mapped_column(String(120), default="")
    requester_email: Mapped[str] = mapped_column(String(200), default="")
    created_by: Mapped[int | None] = mapped_column(Integer)                 # NULL = raised by monitoring
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    first_response_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sla_response_due: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sla_resolve_due: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sla_paused_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))   # pending / on hold
    sla_breached: Mapped[str] = mapped_column(String(20), default="")      # "", "response", "resolve", "response,resolve"
    merged_into: Mapped[int | None] = mapped_column(Integer)
    approval: Mapped[str] = mapped_column(String(10), default="")          # changes: "", pending, approved, rejected
    approved_by: Mapped[int | None] = mapped_column(Integer)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    planned_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    planned_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    root_cause: Mapped[str] = mapped_column(Text, default="")
    workaround: Mapped[str] = mapped_column(Text, default="")
    csat_token: Mapped[str | None] = mapped_column(String(64), unique=True)
    csat_score: Mapped[int | None] = mapped_column(Integer)
    csat_comment: Mapped[str | None] = mapped_column(Text)
    csat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # ── ticketing, part 2 (0033) ──
    team_id: Mapped[int | None] = mapped_column(Integer, index=True)
    custom: Mapped[str] = mapped_column(Text, default="{}")                 # JSON: custom field values
    time_spent: Mapped[int] = mapped_column(Integer, default=0)             # minutes, sum of ticket_time_logs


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


# ── ticketing ────────────────────────────────────────────────────────────────

class TicketAttachment(Base):
    __tablename__ = "ticket_attachments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    incident_id: Mapped[int] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"), index=True)
    filename: Mapped[str] = mapped_column(String(255))
    content_type: Mapped[str] = mapped_column(String(120), default="application/octet-stream")
    size: Mapped[int] = mapped_column(Integer)
    data: Mapped[bytes] = mapped_column(LargeBinary)
    uploaded_by: Mapped[int | None] = mapped_column(Integer)
    uploaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class TicketWatcher(Base):
    __tablename__ = "ticket_watchers"

    incident_id: Mapped[int] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, primary_key=True)


class TicketLink(Base):
    """incident_id <kind> other_id: related, duplicate (of), caused_by (a problem), parent_of (a subtask)."""
    __tablename__ = "ticket_links"
    __table_args__ = (UniqueConstraint("incident_id", "other_id", "kind", name="uq_ticket_links"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    incident_id: Mapped[int] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"), index=True)
    other_id: Mapped[int] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(15))
    created_by: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class TicketCategory(Base):
    __tablename__ = "ticket_categories"
    __table_args__ = (UniqueConstraint("name", "ticket_type", name="uq_ticket_categories"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(80))
    ticket_type: Mapped[str] = mapped_column(String(20), default="")       # "" = every type
    default_assignee: Mapped[int | None] = mapped_column(Integer)


class TicketSla(Base):
    __tablename__ = "ticket_sla"

    priority: Mapped[str] = mapped_column(String(10), primary_key=True)
    response_minutes: Mapped[int | None] = mapped_column(Integer)          # NULL = no target
    resolve_minutes: Mapped[int | None] = mapped_column(Integer)
    business_hours: Mapped[bool] = mapped_column(Boolean, default=False)   # count only working hours


SLA_DEFAULTS = [("critical", 15, 240), ("high", 60, 480), ("medium", 240, 1440), ("low", 480, 4320)]


class TicketCanned(Base):
    __tablename__ = "ticket_canned"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(120), unique=True)
    body: Mapped[str] = mapped_column(Text)
    created_by: Mapped[int | None] = mapped_column(Integer)


class TicketView(Base):
    __tablename__ = "ticket_views"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, index=True)
    name: Mapped[str] = mapped_column(String(80))
    filters: Mapped[str] = mapped_column(Text)                              # JSON of the list's filters
    shared: Mapped[bool] = mapped_column(Boolean, default=False)


# ── ticketing, part 2 ────────────────────────────────────────────────────────

ASSIGN_MODES = ("none", "round_robin", "least_busy")
NOTIFY_EVENTS = ("created", "assigned", "status", "reply", "note", "resolved", "reopened", "approval", "sla_breach")
NOTIFY_DEFAULTS = {
    "created": ["requester", "assignee", "team", "watchers"],
    "assigned": ["assignee", "team"],
    "status": ["requester", "assignee", "watchers"],
    "reply": ["requester", "assignee", "watchers"],
    "note": ["assignee", "watchers"],
    "resolved": ["requester", "assignee", "watchers"],
    "reopened": ["assignee", "team", "watchers"],
    "approval": ["role:admin", "assignee", "creator"],
    "sla_breach": ["assignee", "team_lead"],
}
ESCALATION_TRIGGERS = ("response", "resolve", "idle")
TEMPLATE_REPEATS = ("none", "daily", "weekly", "monthly")
FIELD_KINDS = ("text", "number", "select", "date", "checkbox")


class TicketTeam(Base):
    __tablename__ = "ticket_teams"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(80), unique=True)
    description: Mapped[str] = mapped_column(Text, default="")
    email: Mapped[str] = mapped_column(String(200), default="")             # team mailbox (optional)
    lead_id: Mapped[int | None] = mapped_column(Integer)
    assign_mode: Mapped[str] = mapped_column(String(15), default="none")    # none | round_robin | least_busy
    last_assigned_id: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class TicketTeamMember(Base):
    __tablename__ = "ticket_team_members"

    team_id: Mapped[int] = mapped_column(ForeignKey("ticket_teams.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, primary_key=True)


class TicketAssignRule(Base):
    """First enabled rule (by position) whose conditions all match routes a new ticket."""
    __tablename__ = "ticket_assign_rules"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    position: Mapped[int] = mapped_column(Integer, default=0)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    match_type: Mapped[str] = mapped_column(String(20), default="")         # "" = any
    match_category: Mapped[str] = mapped_column(String(80), default="")
    match_priority: Mapped[str] = mapped_column(String(10), default="")
    match_source: Mapped[str] = mapped_column(String(20), default="")       # "" | people | monitoring | a source
    match_keyword: Mapped[str] = mapped_column(String(120), default="")     # in title or description
    team_id: Mapped[int | None] = mapped_column(Integer)
    assignee_id: Mapped[int | None] = mapped_column(Integer)


class TicketNotifyRule(Base):
    __tablename__ = "ticket_notify_rules"

    event: Mapped[str] = mapped_column(String(20), primary_key=True)
    recipients: Mapped[str] = mapped_column(Text, default="[]")             # JSON list of recipient tokens
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)


class TicketEscalation(Base):
    """response / resolve: offset minutes from the SLA due time (negative = before it).
    idle: no activity on the ticket for offset minutes (a reminder)."""
    __tablename__ = "ticket_escalations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    match_priority: Mapped[str] = mapped_column(String(10), default="")
    match_type: Mapped[str] = mapped_column(String(20), default="")
    trigger: Mapped[str] = mapped_column(String(10))
    offset_minutes: Mapped[int] = mapped_column(Integer, default=0)
    recipients: Mapped[str] = mapped_column(Text, default="[]")
    reassign_team_id: Mapped[int | None] = mapped_column(Integer)
    raise_priority: Mapped[bool] = mapped_column(Boolean, default=False)


class TicketEscalationHit(Base):
    __tablename__ = "ticket_escalation_hits"

    incident_id: Mapped[int] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"), primary_key=True)
    escalation_id: Mapped[int] = mapped_column(ForeignKey("ticket_escalations.id", ondelete="CASCADE"), primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class TicketTemplate(Base):
    """Prefills a new ticket; with a repeat it also opens one by itself (recurring tickets)."""
    __tablename__ = "ticket_templates"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    ticket_type: Mapped[str] = mapped_column(String(20), default="service_request")
    title: Mapped[str] = mapped_column(String(300), default="")
    detail: Mapped[str] = mapped_column(Text, default="")
    severity: Mapped[str] = mapped_column(String(10), default="medium")
    category: Mapped[str] = mapped_column(String(80), default="")
    tags: Mapped[str] = mapped_column(String(400), default="")
    team_id: Mapped[int | None] = mapped_column(Integer)
    assignee_id: Mapped[int | None] = mapped_column(Integer)
    custom: Mapped[str] = mapped_column(Text, default="{}")
    tasks: Mapped[str] = mapped_column(Text, default="[]")                  # JSON list of task titles
    repeat: Mapped[str] = mapped_column(String(10), default="none")         # none | daily | weekly | monthly
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_ticket_id: Mapped[int | None] = mapped_column(Integer)
    created_by: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class TicketField(Base):
    __tablename__ = "ticket_fields"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String(40), unique=True)
    label: Mapped[str] = mapped_column(String(80))
    kind: Mapped[str] = mapped_column(String(10), default="text")           # text | number | select | date | checkbox
    options: Mapped[str] = mapped_column(Text, default="")                  # select: comma-separated
    ticket_type: Mapped[str] = mapped_column(String(20), default="")        # "" = every type
    required: Mapped[bool] = mapped_column(Boolean, default=False)
    position: Mapped[int] = mapped_column(Integer, default=0)


class TicketTask(Base):
    __tablename__ = "ticket_tasks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    incident_id: Mapped[int] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(300))
    done: Mapped[bool] = mapped_column(Boolean, default=False)
    assignee_id: Mapped[int | None] = mapped_column(Integer)
    done_by: Mapped[int | None] = mapped_column(Integer)
    done_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    position: Mapped[int] = mapped_column(Integer, default=0)


class TicketTimeLog(Base):
    __tablename__ = "ticket_time_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    incident_id: Mapped[int] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int | None] = mapped_column(Integer)
    minutes: Mapped[int] = mapped_column(Integer)
    note: Mapped[str] = mapped_column(String(500), default="")
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
