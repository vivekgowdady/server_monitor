"""
Automation (Operations → Automation): admin-approved recovery actions.

  automation_actions  one requested action: what, on which machine, its approval and result
  automation_events   audit trail: requested, approved, rejected, cancelled, sent, succeeded, failed, expired
  automation_rules    recovery rules: when a PM2 app / service / container is down for N minutes,
                      propose a restart (an admin approves it), or run it at once (auto_run)
  automation_schedules  run an action at a date/time, once or repeating (hourly / daily / weekly / monthly)

Which actions a machine allows is decided on the machine (agent opt-in) and
reported in machine_registry.actions_allowed.
"""
from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

ACTIONS = {"pm2_restart": "Restart PM2 app", "service_restart": "Restart service", "docker_restart": "Restart container"}
TARGET_KEY = {"pm2_restart": "name", "service_restart": "unit", "docker_restart": "container", "agent_update": "version"}
# Created only by Agents → Update (signed manifest as the target), never requested, ruled or scheduled by hand.
SYSTEM_ACTIONS = {"agent_update": "Update agent"}
ACTION_LABELS = {**ACTIONS, **SYSTEM_ACTIONS}
OPEN_STATUSES = ("pending", "approved", "sent")
STATUSES = OPEN_STATUSES + ("succeeded", "failed", "rejected", "cancelled", "expired")


class AutomationAction(Base):
    __tablename__ = "automation_actions"
    __table_args__ = (Index("ix_automation_actions_table_status", "table_name", "status"),
                      Index("ix_automation_actions_requested_at", "requested_at"))

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    table_name: Mapped[str] = mapped_column(String(80))
    action: Mapped[str] = mapped_column(String(30))
    target: Mapped[dict] = mapped_column(JSON, default=dict)
    reason: Mapped[str] = mapped_column(Text, default="")
    source: Mapped[str] = mapped_column(String(10), default="manual")     # manual | rule
    rule_id: Mapped[int | None] = mapped_column(Integer)
    schedule_id: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(12), default="pending")
    requested_by: Mapped[int | None] = mapped_column(Integer)            # NULL = proposed by a rule
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    approved_by: Mapped[int | None] = mapped_column(Integer)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decided_by: Mapped[int | None] = mapped_column(Integer)              # rejected / cancelled by
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    output: Mapped[str] = mapped_column(Text, default="")


class AutomationEvent(Base):
    __tablename__ = "automation_events"
    __table_args__ = (Index("ix_automation_events_action", "action_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    action_id: Mapped[int] = mapped_column(ForeignKey("automation_actions.id", ondelete="CASCADE"))
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    kind: Mapped[str] = mapped_column(String(12))
    user_id: Mapped[int | None] = mapped_column(Integer)
    message: Mapped[str] = mapped_column(Text, default="")


class AutomationRule(Base):
    __tablename__ = "automation_rules"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    table_name: Mapped[str] = mapped_column(String(80))
    action: Mapped[str] = mapped_column(String(30))
    target: Mapped[dict] = mapped_column(JSON, default=dict)
    for_minutes: Mapped[int] = mapped_column(Integer, default=5)          # down this long before proposing
    cooldown_minutes: Mapped[int] = mapped_column(Integer, default=60)    # at most one proposal per cooldown
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    auto_run: Mapped[bool] = mapped_column(Boolean, default=False)          # run at once, no approval wait
    created_by: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    down_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_proposed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_state: Mapped[str] = mapped_column(String(80), default="")


REPEATS = ("once", "hourly", "daily", "weekly", "monthly")


class AutomationSchedule(Base):
    __tablename__ = "automation_schedules"
    __table_args__ = (Index("ix_automation_schedules_next", "enabled", "next_run_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    table_name: Mapped[str] = mapped_column(String(80))
    action: Mapped[str] = mapped_column(String(30))
    target: Mapped[dict] = mapped_column(JSON, default=dict)
    run_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))          # first run
    repeat: Mapped[str] = mapped_column(String(10), default="once")
    auto_run: Mapped[bool] = mapped_column(Boolean, default=True)             # False = ask an admin at run time
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_action_id: Mapped[int | None] = mapped_column(Integer)
    last_result: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
