"""
Incidents & tickets API.

Every incident is a ticket with a type: monitoring raises "incident" tickets by
itself; people create service requests, problems, changes and tasks (and incidents)
by hand. Workflow, SLA and emails live in app/services/tickets.py.

  GET    /api/incidents                 list (?status ?type ?severity ?source ?category ?assignee ?tag ?sla ?q ?sort)
  POST   /api/incidents                 new ticket
  POST   /api/incidents/bulk            {ids, action, value}: assign, status, priority, category, tag, merge…
  GET    /api/incidents/summary         counts, MTTA / MTTR (30 days), by type / status, SLA
  GET    /api/incidents/assignees       users a ticket can be assigned to
  GET    /api/incidents/{id}            ticket + timeline + deliveries + attachments, watchers, links, SLA
  PATCH  /api/incidents/{id}            edit fields (title, description, type, priority, category, tags, requester, dates…)
  POST   /api/incidents/{id}/ack
  POST   /api/incidents/{id}/assign     {user_id | null}
  POST   /api/incidents/{id}/status     {status, note}: open, in_progress, pending, on_hold, resolved, closed
  POST   /api/incidents/{id}/note       {message}: internal note (team only)
  POST   /api/incidents/{id}/reply      {message}: public reply, emailed to the requester
  POST   /api/incidents/{id}/resolve    {note}
  POST   /api/incidents/{id}/approval   {decision: request | approve | reject, note}   (changes)
  POST   /api/incidents/{id}/watch      {user_id?, watching}
  POST   /api/incidents/{id}/links      {other_id, kind};  DELETE /api/incidents/{id}/links/{link_id}
  POST   /api/incidents/{id}/merge      {into_id}
  POST   /api/incidents/{id}/team       {team_id | null, pick}: move to a team (pick = let the team choose a person)
  POST   /api/incidents/{id}/tasks      {title, assignee_id};  PATCH / DELETE /api/incidents/tasks/{task_id}
  POST   /api/incidents/{id}/time       {minutes, note};       DELETE /api/incidents/time/{log_id}
  POST   /api/incidents/{id}/attachments {filename, content_type, data (base64)}
  GET    /api/incidents/attachments/{aid}            download
  DELETE /api/incidents/attachments/{aid}

Visibility follows the rest of the app: server incidents need the Servers
permission and access to that server, DVR incidents the DVR permission and
access to that hospital, DB Monitor incidents the DB Monitor permission.
Tickets people create are visible to everyone who can open Incidents.
Anyone who can see a ticket can work on it; approving changes is for admins.
"""
import base64
import binascii
import json
import re
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import and_, case, false, func, literal, or_, select, text
from sqlalchemy.orm import Session

from app.api.deps import current_user
from app.core.access import require_actor, require_page
from app.core.db import get_db
from app.models.incident import (LINK_KINDS, RULE_LABELS, SEVERITIES, SEVERITY_RANK, TICKET_TYPES, TYPE_LABELS,
                                 Incident, IncidentEvent, NotificationLog, TicketAttachment, TicketCategory, TicketLink,
                                 TicketTask, TicketTeam, TicketTemplate, TicketTimeLog, TicketWatcher)
from app.models.user import User
from app.services import ticket_rules as rules
from app.services import tickets as tk

router = APIRouter(prefix="/incidents", tags=["incidents"], dependencies=[Depends(require_page("incidents"))])

SOURCES = ("server", "dvr", "dbmon", "check", "cloud", "backup", "security", "database", "network", "virtualization",
           "slo", "asset", "ticket")
MAX_ATTACHMENT = 10 * 1024 * 1024
MAX_ATTACHMENTS_PER_TICKET = 30
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
LINK_LABEL = {"related": "Related to", "duplicate": "Duplicate of", "caused_by": "Caused by", "parent_of": "Parent of"}
LINK_LABEL_BACK = {"related": "Related to", "duplicate": "Duplicated by", "caused_by": "Causes", "parent_of": "Subtask of"}


class AssignIn(BaseModel):
    user_id: int | None = None


class NoteIn(BaseModel):
    message: str = Field(min_length=1, max_length=8000)


class ResolveIn(BaseModel):
    note: str = Field(default="", max_length=4000)


class StatusIn(BaseModel):
    status: str
    note: str = Field(default="", max_length=4000)


def _clean_tags(v) -> str:
    items = v if isinstance(v, list) else str(v or "").split(",")
    tags = []
    for t in items:
        t = re.sub(r"\s+", "-", str(t).strip().lower())[:40]
        if t and t not in tags:
            tags.append(t)
    return ",".join(tags[:15])


class TicketFields(BaseModel):
    """Fields people set on a ticket (all optional on edit)."""
    title: str | None = Field(default=None, min_length=1, max_length=300)
    detail: str | None = Field(default=None, max_length=20000)
    ticket_type: str | None = None
    severity: str | None = None
    category: str | None = Field(default=None, max_length=80)
    tags: list[str] | str | None = None
    requester_name: str | None = Field(default=None, max_length=120)
    requester_email: str | None = Field(default=None, max_length=200)
    due_at: datetime | None = None
    planned_start: datetime | None = None
    planned_end: datetime | None = None
    root_cause: str | None = Field(default=None, max_length=20000)
    workaround: str | None = Field(default=None, max_length=20000)
    team_id: int | None = None
    custom: dict | None = None

    @field_validator("ticket_type")
    @classmethod
    def _type(cls, v):
        if v is not None and v not in TICKET_TYPES:
            raise ValueError(f"Type must be one of {', '.join(TICKET_TYPES)}")
        return v

    @field_validator("severity")
    @classmethod
    def _sev(cls, v):
        if v is not None and v not in SEVERITIES:
            raise ValueError(f"Priority must be one of {', '.join(SEVERITIES)}")
        return v

    @field_validator("requester_email")
    @classmethod
    def _email(cls, v):
        v = (v or "").strip()
        if v and not EMAIL_RE.match(v):
            raise ValueError("Requester email doesn't look like an email address")
        return v

    @field_validator("title", "category", "requester_name")
    @classmethod
    def _strip(cls, v):
        return v.strip() if isinstance(v, str) else v


class TicketIn(TicketFields):
    title: str = Field(min_length=1, max_length=300)
    ticket_type: str = "service_request"
    severity: str = "medium"
    assigned_to: int | None = None
    watchers: list[int] = Field(default_factory=list, max_length=50)
    notify_requester: bool = True
    template_id: int | None = None
    tasks: list[str] = Field(default_factory=list, max_length=50)


class TeamIn(BaseModel):
    team_id: int | None = None
    pick: bool = True


class TaskIn(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    assignee_id: int | None = None


class TaskPatch(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=300)
    done: bool | None = None
    assignee_id: int | None = None


class TimeIn(BaseModel):
    minutes: int = Field(ge=1, le=24 * 60)
    note: str = Field(default="", max_length=500)


class ApprovalIn(BaseModel):
    decision: str
    note: str = Field(default="", max_length=4000)


class WatchIn(BaseModel):
    user_id: int | None = None
    watching: bool = True


class LinkIn(BaseModel):
    other_id: int
    kind: str = "related"


class MergeIn(BaseModel):
    into_id: int


class AttachmentIn(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    content_type: str = Field(default="application/octet-stream", max_length=120)
    data: str = Field(min_length=1)


class BulkIn(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=500)
    action: str
    value: str | int | None = None


def _now():
    return datetime.now(timezone.utc)


def _iso(v):
    if v is None:
        return None
    if v.tzinfo is None:
        v = v.replace(tzinfo=timezone.utc)
    return v.isoformat()


def visible(db: Session, user: User):
    """SQL filter for the incidents this user may see."""
    if user.is_admin:
        return None
    parts = [Incident.source == "ticket"]                # tickets people create: everyone with Incidents
    if user.can_view_servers:
        from app.api.servers import allowed_tables  # noqa: PLC0415  (servers given one by one, by organization or department)
        tables = sorted(allowed_tables(db, user) or ())
        if tables:
            parts.append(and_(Incident.source.in_(("server", "security", "asset")), Incident.server_table.in_(tables)))
        # SLOs: a server's only with access to that server; endpoint / backup SLOs like their pages.
        parts.append(and_(Incident.source == "slo",
                          or_(Incident.server_table.is_(None), Incident.server_table.in_(tables or [""]))))
        # Endpoint checks and cloud resources: their pages are open to everyone with server access.
        parts.append(Incident.source.in_(("check", "cloud", "backup", "network", "virtualization")))
    if user.can_view_dvr:
        hids = [r[0] for r in db.execute(text("SELECT hospital_id FROM user_hospital_access WHERE user_id = :u"), {"u": user.id})]
        if hids:
            parts.append(and_(Incident.source == "dvr", Incident.hospital_id.in_(hids)))
    if user.can_view_dbmon:
        parts.append(Incident.source.in_(("dbmon", "database")))
    return or_(*parts) if parts else false()


def _scoped(db: Session, user: User, q):
    f = visible(db, user)
    return q if f is None else q.where(f)


def _names(db: Session, ids) -> dict[int, str]:
    ids = {i for i in ids if i}
    if not ids:
        return {}
    return {u.id: u.username for u in db.scalars(select(User).where(User.id.in_(ids)))}


def _who(i: Incident) -> list:
    return [i.acknowledged_by, i.assigned_to, i.resolved_by, i.created_by, i.approved_by]


def _out(i: Incident, names: dict[int, str], now: datetime | None = None, teams: dict[int, str] | None = None) -> dict:
    st = tk.display_status(i)
    return {
        "id": i.id, "key": i.key, "rule": i.rule,
        "rule_label": TYPE_LABELS.get(i.ticket_type, "Ticket") if i.source == "ticket" else RULE_LABELS.get(i.rule, i.rule),
        "source": i.source, "severity": i.severity, "status": i.status, "title": i.title, "detail": i.detail,
        "server_table": i.server_table, "hospital_id": i.hospital_id, "watch_id": i.watch_id,
        "opened_at": _iso(i.opened_at), "last_seen_at": _iso(i.last_seen_at),
        "acknowledged_at": _iso(i.acknowledged_at), "acknowledged_by": names.get(i.acknowledged_by),
        "assigned_to": i.assigned_to, "assignee": names.get(i.assigned_to),
        "resolved_at": _iso(i.resolved_at), "resolved_by": names.get(i.resolved_by),
        "auto_resolved": i.status == "resolved" and i.resolved_by is None and i.source != "ticket",
        "resolution": i.resolution, "suppressed": i.suppressed, "notified_at": _iso(i.notified_at),
        "escalated_at": _iso(i.escalated_at), "peak_value": i.peak_value, "group_id": i.group_id,
        # ticketing
        "ticket_type": i.ticket_type or "incident", "type_label": TYPE_LABELS.get(i.ticket_type or "incident"),
        "ticket_status": st, "status_label": tk.STATUS_LABELS[st], "stage": i.stage,
        "closed_at": _iso(i.closed_at), "category": i.category or "", "tags": [t for t in (i.tags or "").split(",") if t],
        "requester_name": i.requester_name or "", "requester_email": i.requester_email or "",
        "created_by": names.get(i.created_by), "manual": i.source == "ticket",
        "due_at": _iso(i.due_at), "first_response_at": _iso(i.first_response_at),
        "sla": tk.sla_state(i, now), "merged_into": i.merged_into,
        "approval": i.approval or "", "approved_by": names.get(i.approved_by), "approved_at": _iso(i.approved_at),
        "planned_start": _iso(i.planned_start), "planned_end": _iso(i.planned_end),
        "root_cause": i.root_cause or "", "workaround": i.workaround or "",
        "csat_score": i.csat_score, "csat_comment": i.csat_comment, "csat_at": _iso(i.csat_at),
        "team_id": i.team_id, "team": (teams or {}).get(i.team_id) if i.team_id else None,
        "custom": rules.custom_of(i), "time_spent": i.time_spent or 0,
    }


def _teams(db: Session) -> dict[int, str]:
    return {t.id: t.name for t in db.scalars(select(TicketTeam))}


def _get(db: Session, user: User, incident_id: int) -> Incident:
    inc = db.scalars(_scoped(db, user, select(Incident).where(Incident.id == incident_id))).first()
    if inc is None:
        raise HTTPException(404, "Ticket not found")
    return inc


def _editable(inc: Incident) -> None:
    if inc.closed_at is not None:
        raise HTTPException(400, "This ticket is closed. Create a new ticket (and link it) instead.")


def _add_event(db, inc, kind, user, message=""):
    db.add(IncidentEvent(incident_id=inc.id, at=_now(), kind=kind, user_id=user.id, message=message))


def _active_user(db: Session, uid: int) -> User:
    u = db.get(User, uid)
    if u is None or not u.is_active:
        raise HTTPException(400, "Pick an active user.")
    return u


# ── list & summary ───────────────────────────────────────────────────────────

def _filtered(db: Session, user: User, status: str, ticket_type, severity, source, category, assignee, tag, sla, q,
              team: str | None = None):
    query = _scoped(db, user, select(Incident))
    now = _now()
    if status == "active":
        query = query.where(Incident.status != "resolved")
    elif status == "new":
        query = query.where(Incident.status == "open")
    elif status == "open":
        # "Open" kept its old meaning for links and bookmarks: not acknowledged yet. ("new" says the same.)
        query = query.where(Incident.status == "open")
    elif status == "acknowledged":
        query = query.where(Incident.status == "acknowledged")
    elif status == "working":
        query = query.where(Incident.status == "acknowledged", or_(Incident.stage.is_(None), Incident.stage == "in_progress"))
    elif status in ("in_progress", "pending", "on_hold"):
        query = query.where(Incident.status == "acknowledged", Incident.stage == status)
    elif status == "resolved":
        query = query.where(Incident.status == "resolved", Incident.closed_at.is_(None))
    elif status == "closed":
        query = query.where(Incident.status == "resolved", Incident.closed_at.is_not(None))
    elif status == "done":
        query = query.where(Incident.status == "resolved")
    if ticket_type in TICKET_TYPES:
        query = query.where(Incident.ticket_type == ticket_type)
    if severity in SEVERITIES:
        query = query.where(Incident.severity == severity)
    if source in SOURCES:
        query = query.where(Incident.source == source)
    elif source == "people":
        query = query.where(Incident.source == "ticket")
    elif source == "monitoring":
        query = query.where(Incident.source != "ticket")
    if category:
        query = query.where(Incident.category == category)
    if assignee == "me":
        query = query.where(Incident.assigned_to == user.id)
    elif assignee == "none":
        query = query.where(Incident.assigned_to.is_(None))
    elif assignee and assignee.isdigit():
        query = query.where(Incident.assigned_to == int(assignee))
    if team == "none":
        query = query.where(Incident.team_id.is_(None))
    elif team == "mine":
        from app.models.incident import TicketTeamMember  # noqa: PLC0415
        mine = [m.team_id for m in db.scalars(select(TicketTeamMember).where(TicketTeamMember.user_id == user.id))]
        query = query.where(Incident.team_id.in_(mine or [0]))
    elif team and team.isdigit():
        query = query.where(Incident.team_id == int(team))
    if tag:
        t = _clean_tags(tag)
        if t:
            query = query.where((literal(",") + Incident.tags + literal(",")).like(f"%,{t},%"))
    if sla == "breached":
        query = query.where(Incident.sla_breached != "")
    elif sla == "due_soon":
        soon = now + tk.DUE_SOON
        query = query.where(Incident.status != "resolved", Incident.sla_paused_at.is_(None), or_(
            and_(Incident.sla_response_due.is_not(None), Incident.first_response_at.is_(None),
                 Incident.acknowledged_at.is_(None), Incident.sla_response_due <= soon),
            and_(Incident.sla_resolve_due.is_not(None), Incident.sla_resolve_due <= soon)))
    if q and q.strip():
        s = q.strip()
        m = re.fullmatch(r"#?(\d+)", s)
        like = f"%{s.lower()}%"
        cond = or_(func.lower(Incident.title).like(like), func.lower(Incident.detail).like(like),
                   func.lower(Incident.requester_name).like(like), func.lower(Incident.requester_email).like(like),
                   func.lower(Incident.category).like(like))
        query = query.where(or_(cond, Incident.id == int(m.group(1))) if m else cond)
    return query


@router.get("")
def list_incidents(
    status: str = Query("active"), type: str | None = Query(None, alias="type"), severity: str | None = None,
    source: str | None = None, category: str | None = Query(None, max_length=80), assignee: str | None = None,
    tag: str | None = Query(None, max_length=40), sla: str | None = None,
    q: str | None = Query(None, max_length=200), sort: str = "priority", team: str | None = Query(None, max_length=20),
    limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
    db: Session = Depends(get_db), user: User = Depends(current_user),
):
    query = _filtered(db, user, status, type, severity, source, category, assignee, tag, sla, q, team)
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    rank = case(SEVERITY_RANK, value=Incident.severity, else_=9)
    resolved_last = case((Incident.status == "resolved", 1), else_=0)
    order = {
        "newest": (Incident.opened_at.desc(),),
        "oldest": (Incident.opened_at,),
        "due": (resolved_last, func.coalesce(Incident.due_at, Incident.sla_resolve_due).is_(None),
                func.coalesce(Incident.due_at, Incident.sla_resolve_due), rank),
        "updated": (Incident.last_seen_at.desc(),),
    }.get(sort, (resolved_last, rank, Incident.opened_at.desc()))         # priority: unresolved, most severe, newest
    rows = db.scalars(query.order_by(*order).limit(limit).offset(offset)).all()
    names = _names(db, [x for i in rows for x in _who(i)])
    now = _now()
    teams = _teams(db)
    return {"total": total, "items": [_out(i, names, now, teams) for i in rows]}


@router.get("/summary")
def summary(db: Session = Depends(get_db), user: User = Depends(current_user)):
    # Polled by every open tab: read only the columns counted below, not whole rows
    # (detail text) or ORM objects.
    active = db.execute(_scoped(db, user, select(Incident.status, Incident.severity, Incident.source, Incident.assigned_to,
                                                 Incident.ticket_type, Incident.stage, Incident.sla_breached,
                                                 Incident.sla_response_due, Incident.sla_resolve_due, Incident.sla_paused_at,
                                                 Incident.first_response_at, Incident.acknowledged_at)
                                .where(Incident.status != "resolved"))).all()
    since = _now() - timedelta(days=30)
    recent = db.execute(_scoped(db, user, select(Incident.opened_at, Incident.acknowledged_at, Incident.resolved_at)
                                .where(Incident.opened_at >= since))).all()

    def minutes(pairs):
        vals = [(b if b.tzinfo else b.replace(tzinfo=timezone.utc)) - (a if a.tzinfo else a.replace(tzinfo=timezone.utc))
                for a, b in pairs if a and b]
        return round(sum(v.total_seconds() for v in vals) / len(vals) / 60, 1) if vals else None

    now = _now()
    soon = now + tk.DUE_SOON

    def due_soon(i):
        if i.sla_paused_at is not None:
            return False
        r = tk.aware(i.sla_response_due)
        f = tk.aware(i.sla_resolve_due)
        return bool((r and not i.first_response_at and not i.acknowledged_at and now <= r <= soon) or (f and now <= f <= soon))

    def stage_of(i):
        return "new" if i.status == "open" else (i.stage or "open")

    day_ago = now - timedelta(days=1)
    return {
        "open": sum(1 for i in active if i.status == "open"),
        "acknowledged": sum(1 for i in active if i.status == "acknowledged"),
        "by_severity": {s: sum(1 for i in active if i.severity == s) for s in SEVERITIES},
        "by_source": {s: sum(1 for i in active if i.source == s) for s in SOURCES},
        "by_type": {t: sum(1 for i in active if (i.ticket_type or "incident") == t) for t in TICKET_TYPES},
        "by_status": {s: sum(1 for i in active if stage_of(i) == s) for s in ("new", "open", "in_progress", "pending", "on_hold")},
        "unassigned": sum(1 for i in active if i.assigned_to is None),
        "mine": sum(1 for i in active if i.assigned_to == user.id),
        "sla_breached": sum(1 for i in active if i.sla_breached),
        "sla_due_soon": sum(1 for i in active if due_soon(i)),
        "resolved_24h": sum(1 for i in recent if i.resolved_at and
                            (i.resolved_at if i.resolved_at.tzinfo else i.resolved_at.replace(tzinfo=timezone.utc)) >= day_ago),
        "opened_30d": len(recent),
        "mtta_minutes": minutes((i.opened_at, i.acknowledged_at) for i in recent),
        "mttr_minutes": minutes((i.opened_at, i.resolved_at) for i in recent),
    }


@router.get("/assignees")
def assignees(db: Session = Depends(get_db), _: User = Depends(current_user)):
    return [{"id": u.id, "username": u.username}
            for u in db.scalars(select(User).where(User.is_active.is_(True)).order_by(User.username))]


# ── create ───────────────────────────────────────────────────────────────────

@router.post("", status_code=201)
def create(body: TicketIn, request: Request, db: Session = Depends(get_db), user: User = Depends(require_actor)):
    now = _now()
    tpl = db.get(TicketTemplate, body.template_id) if body.template_id else None
    if body.template_id and tpl is None:
        raise HTTPException(400, "That template no longer exists.")
    assignee = body.assigned_to
    if body.category and assignee is None and body.team_id is None:
        cat = db.scalars(select(TicketCategory).where(TicketCategory.name == body.category,
                                                      TicketCategory.ticket_type.in_(("", body.ticket_type)))
                         .order_by(TicketCategory.ticket_type.desc())).first()
        if cat and cat.default_assignee:
            assignee = cat.default_assignee
    if assignee is not None:
        _active_user(db, assignee)
    if body.team_id is not None and db.get(TicketTeam, body.team_id) is None:
        raise HTTPException(400, "Pick an existing team.")
    try:
        custom = rules.clean_custom(db, body.ticket_type, body.custom)
    except rules.RuleError as e:
        raise HTTPException(400, str(e))
    inc = Incident(key=f"ticket:{uuid.uuid4().hex}", rule="ticket", source="ticket", severity=body.severity, status="open",
                   title=body.title, detail=(body.detail or "").strip(), opened_at=now, last_seen_at=now,
                   ticket_type=body.ticket_type, category=body.category or "", tags=_clean_tags(body.tags),
                   requester_name=body.requester_name or "", requester_email=body.requester_email or "",
                   created_by=user.id, assigned_to=assignee, team_id=body.team_id, due_at=body.due_at,
                   planned_start=body.planned_start, planned_end=body.planned_end,
                   root_cause=(body.root_cause or "").strip(), workaround=(body.workaround or "").strip(),
                   approval="pending" if body.ticket_type == "change" else "", sla_breached="",
                   custom=json.dumps(custom), time_spent=0)
    how = rules.route(db, inc)
    tk.apply_sla(db, inc, now)
    db.add(inc)
    db.flush()
    msg = f"{TYPE_LABELS[inc.ticket_type]} created by {user.username}" + (f" from template '{tpl.name}'." if tpl else ".")
    owner = rules.describe_owner(db, inc)
    if owner:
        msg += f" Assigned to {owner}" + (f" ({how})." if how else ".")
    if inc.ticket_type == "change":
        msg += " Waiting for approval."
    _add_event(db, inc, "opened", user, msg)
    for uid in dict.fromkeys(body.watchers):
        if db.get(User, uid) is not None:
            db.add(TicketWatcher(incident_id=inc.id, user_id=uid))
    rules.add_tasks(db, inc, body.tasks or (rules.template_tasks(tpl) if tpl else []))
    db.flush()
    base = tk.public_base(request)
    rules.notify(db, inc, "created", user.id, f"New {TYPE_LABELS[inc.ticket_type].lower()}"
                 + (f" for {owner}" if owner else ""), base, inc.detail,
                 requester_what="We have received your request.", to_requester=body.notify_requester)
    return _out(inc, _names(db, _who(inc)), teams=_teams(db))


# ── one ticket ───────────────────────────────────────────────────────────────

def _links(db: Session, user: User, inc: Incident) -> list[dict]:
    rows = db.scalars(select(TicketLink).where(or_(TicketLink.incident_id == inc.id, TicketLink.other_id == inc.id))
                      .order_by(TicketLink.created_at)).all()
    other_ids = {r.other_id if r.incident_id == inc.id else r.incident_id for r in rows}
    seen = {i.id: i for i in db.scalars(_scoped(db, user, select(Incident).where(Incident.id.in_(other_ids or {0}))))}
    out = []
    for r in rows:
        forward = r.incident_id == inc.id
        oid = r.other_id if forward else r.incident_id
        o = seen.get(oid)
        if o is None:
            continue                                          # linked to something this user can't see
        out.append({"id": r.id, "kind": r.kind, "forward": forward,
                    "label": (LINK_LABEL if forward else LINK_LABEL_BACK)[r.kind],
                    "ticket": {"id": o.id, "title": o.title, "severity": o.severity, "status": o.status,
                               "ticket_status": tk.display_status(o), "ticket_type": o.ticket_type or "incident"}})
    return out


@router.get("/{incident_id}")
def get_incident(incident_id: int, db: Session = Depends(get_db), user: User = Depends(current_user)):
    inc = _get(db, user, incident_id)
    events = db.scalars(select(IncidentEvent).where(IncidentEvent.incident_id == inc.id).order_by(IncidentEvent.at, IncidentEvent.id)).all()
    deliveries = db.scalars(select(NotificationLog).where(NotificationLog.incident_id == inc.id).order_by(NotificationLog.at)).all()
    files = db.execute(select(TicketAttachment.id, TicketAttachment.filename, TicketAttachment.content_type, TicketAttachment.size,
                              TicketAttachment.uploaded_by, TicketAttachment.uploaded_at)
                       .where(TicketAttachment.incident_id == inc.id).order_by(TicketAttachment.uploaded_at)).all()
    watchers = [w.user_id for w in db.scalars(select(TicketWatcher).where(TicketWatcher.incident_id == inc.id))]
    names = _names(db, [*_who(inc), *[e.user_id for e in events], *[f.uploaded_by for f in files], *watchers])
    related = []
    if inc.group_id is not None:        # only the ones this user may see
        related = db.scalars(_scoped(db, user, select(Incident).where(
            Incident.group_id == inc.group_id, Incident.id != inc.id).order_by(Incident.opened_at).limit(50))).all()
    return {
        "incident": _out(inc, names, teams=_teams(db)),
        "related": [{"id": r.id, "title": r.title, "severity": r.severity, "status": r.status, "source": r.source,
                     "opened_at": _iso(r.opened_at)} for r in related],
        "events": [{"at": _iso(e.at), "kind": e.kind, "message": e.message, "user": names.get(e.user_id)} for e in events],
        "deliveries": [{"at": _iso(d.at), "channel": d.channel_name, "kind": d.kind, "success": d.success,
                        "error": d.error if user.is_admin else (None if d.success else "Delivery failed")} for d in deliveries],
        "attachments": [{"id": f.id, "filename": f.filename, "content_type": f.content_type, "size": f.size,
                         "uploaded_by": names.get(f.uploaded_by), "uploaded_at": _iso(f.uploaded_at),
                         "can_delete": user.is_admin or f.uploaded_by == user.id} for f in files],
        "watchers": [{"id": w, "username": names.get(w, "?")} for w in watchers],
        "watching": user.id in watchers,
        "links": _links(db, user, inc),
        "can_approve": user.is_admin,
        "tasks": [{"id": t.id, "title": t.title, "done": t.done, "assignee_id": t.assignee_id,
                   "assignee": names.get(t.assignee_id) or _names(db, [t.assignee_id]).get(t.assignee_id),
                   "done_by": _names(db, [t.done_by]).get(t.done_by) if t.done_by else None, "done_at": _iso(t.done_at)}
                  for t in db.scalars(select(TicketTask).where(TicketTask.incident_id == inc.id)
                                      .order_by(TicketTask.position, TicketTask.id))],
        "time_logs": [{"id": t.id, "user": _names(db, [t.user_id]).get(t.user_id), "minutes": t.minutes, "note": t.note,
                       "at": _iso(t.at), "can_delete": user.is_admin or t.user_id == user.id}
                      for t in db.scalars(select(TicketTimeLog).where(TicketTimeLog.incident_id == inc.id)
                                          .order_by(TicketTimeLog.at.desc()))],
        "fields": [{"key": f.key, "label": f.label, "kind": f.kind, "required": f.required,
                    "options": [o.strip() for o in f.options.split(",") if o.strip()]}
                   for f in rules.fields_for(db, inc.ticket_type or "incident")],
    }


@router.patch("/{incident_id}")
def update(incident_id: int, body: TicketFields, db: Session = Depends(get_db), user: User = Depends(require_actor)):
    inc = _get(db, user, incident_id)
    _editable(inc)
    data = body.model_dump(exclude_unset=True)
    if inc.source != "ticket":
        # Monitoring incidents: title and description come from the monitor.
        for k in ("title", "detail"):
            if k in data:
                raise HTTPException(400, "The title and description of a monitoring incident are set by the monitor.")
    labels = {"title": "title", "detail": "description", "ticket_type": "type", "severity": "priority", "category": "category",
              "tags": "tags", "requester_name": "requester", "requester_email": "requester email", "due_at": "due date",
              "planned_start": "planned start", "planned_end": "planned end", "root_cause": "root cause", "workaround": "workaround",
              "team_id": "team"}
    changed = []
    old_sev = inc.severity
    if "custom" in data:
        try:
            new = rules.clean_custom(db, data.get("ticket_type") or inc.ticket_type or "incident", data.pop("custom") or {},
                                     rules.custom_of(inc), check_required=False)
        except rules.RuleError as e:
            raise HTTPException(400, str(e))
        if new != rules.custom_of(inc):
            inc.custom = json.dumps(new)
            changed.append("custom fields")
    if data.get("team_id") is not None and db.get(TicketTeam, data["team_id"]) is None:
        raise HTTPException(400, "Pick an existing team.")
    for k, v in data.items():
        if k == "tags":
            v = _clean_tags(v)
        elif isinstance(v, str):
            v = v.strip()
        elif v is None and k in ("title", "ticket_type", "severity"):
            continue
        if v is None and k in ("category", "requester_name", "requester_email", "root_cause", "workaround", "detail"):
            v = ""
        if getattr(inc, k) != v:
            if k == "ticket_type" and v == "change" and not inc.approval:
                inc.approval = "pending"
            setattr(inc, k, v)
            changed.append(labels[k])
    if not changed:
        return _out(inc, _names(db, _who(inc)), teams=_teams(db))
    if inc.severity != old_sev:
        tk.reprioritise(db, inc, old_sev)
    _add_event(db, inc, "updated", user, f"Changed {', '.join(changed)}.")
    db.flush()
    return _out(inc, _names(db, _who(inc)), teams=_teams(db))


@router.post("/{incident_id}/ack")
def acknowledge(incident_id: int, db: Session = Depends(get_db), user: User = Depends(require_actor)):
    inc = _get(db, user, incident_id)
    if inc.status != "open":
        raise HTTPException(400, "Only new tickets can be acknowledged.")
    tk.acknowledge(inc, user.id, _now())
    _add_event(db, inc, "acknowledged", user, "Acknowledged; reminders and escalation stop.")
    db.flush()
    return _out(inc, _names(db, _who(inc)), teams=_teams(db))


@router.post("/{incident_id}/assign")
def assign(incident_id: int, body: AssignIn, request: Request, db: Session = Depends(get_db), user: User = Depends(require_actor)):
    inc = _get(db, user, incident_id)
    if inc.status == "resolved":
        raise HTTPException(400, "This ticket is already resolved.")
    if body.user_id is not None:
        target = _active_user(db, body.user_id)
        msg = f"Assigned to {target.username}."
    else:
        msg = "Unassigned."
    inc.assigned_to = body.user_id
    _add_event(db, inc, "assigned", user, msg)
    db.flush()
    if body.user_id is not None:
        rules.notify(db, inc, "assigned", user.id, f"Assigned to {msg[12:-1]} by {user.username}", tk.public_base(request),
                     to_requester=False)
    return _out(inc, _names(db, _who(inc)), teams=_teams(db))


@router.post("/{incident_id}/team")
def set_team(incident_id: int, body: TeamIn, request: Request, db: Session = Depends(get_db), user: User = Depends(require_actor)):
    inc = _get(db, user, incident_id)
    if inc.status == "resolved":
        raise HTTPException(400, "This ticket is already resolved.")
    team = None
    if body.team_id is not None:
        team = db.get(TicketTeam, body.team_id)
        if team is None:
            raise HTTPException(400, "Pick an existing team.")
    inc.team_id = team.id if team else None
    msg = f"Moved to team {team.name}." if team else "Removed from its team."
    if team and body.pick:
        members = rules.team_member_ids(db, team.id)
        if inc.assigned_to not in members:
            pick = rules.pick_member(db, team)
            inc.assigned_to = pick
            msg += f" Assigned to {_names(db, [pick]).get(pick)}." if pick else " Waiting for someone in the team to pick it up."
    _add_event(db, inc, "assigned", user, msg)
    db.flush()
    if team:
        rules.notify(db, inc, "assigned", user.id, f"{msg} (by {user.username})", tk.public_base(request), to_requester=False)
    return _out(inc, _names(db, _who(inc)), teams=_teams(db))


@router.post("/{incident_id}/status")
def change_status(incident_id: int, body: StatusIn, request: Request, db: Session = Depends(get_db),
                  user: User = Depends(require_actor)):
    inc = _get(db, user, incident_id)
    before = tk.display_status(inc)
    try:
        msg = tk.set_status(db, inc, body.status, user.id, _now(), body.note.strip())
    except tk.WorkflowError as e:
        raise HTTPException(400, str(e))
    if msg:
        _add_event(db, inc, "status", user, msg)
    db.flush()
    after = tk.display_status(inc)
    base = tk.public_base(request)
    note = body.note.strip()
    change = f"{tk.STATUS_LABELS[before]} → {tk.STATUS_LABELS[after]} by {user.username}"
    if after == "resolved" or (after == "closed" and before != "resolved"):
        rules.notify(db, inc, "resolved", user.id, f"Resolved by {user.username}", base, inc.resolution or "",
                     requester_what="Your ticket has been resolved.")
    elif before in ("resolved",):
        rules.notify(db, inc, "reopened", user.id, f"Reopened by {user.username}", base, note,
                     requester_what=f"Your ticket is now {tk.STATUS_LABELS[after].lower()}.")
    elif after != "closed":
        rules.notify(db, inc, "status", user.id, change, base, note,
                     requester_what=f"Your ticket is now {tk.STATUS_LABELS[after].lower()}.",
                     to_requester=after in ("pending", "on_hold", "in_progress"))
    return _out(inc, _names(db, _who(inc)), teams=_teams(db))


@router.post("/{incident_id}/note")
def add_note(incident_id: int, body: NoteIn, request: Request, db: Session = Depends(get_db), user: User = Depends(require_actor)):
    inc = _get(db, user, incident_id)
    _add_event(db, inc, "note", user, body.message.strip())
    db.flush()
    rules.notify(db, inc, "note", user.id, f"Internal note from {user.username}", tk.public_base(request), body.message.strip(),
                 to_requester=False)
    return {"ok": True}


@router.post("/{incident_id}/reply")
def reply(incident_id: int, body: NoteIn, request: Request, db: Session = Depends(get_db), user: User = Depends(require_actor)):
    inc = _get(db, user, incident_id)
    _editable(inc)
    if not inc.requester_email:
        raise HTTPException(400, "This ticket has no requester email. Add one, or use an internal note.")
    now = _now()
    if inc.first_response_at is None:
        inc.first_response_at = now
    _add_event(db, inc, "reply", user, body.message.strip())
    db.flush()
    base = tk.public_base(request)
    rules.notify(db, inc, "reply", user.id, f"{user.username} replied to the requester", base, body.message.strip(),
                 requester_what=f"New reply from {user.username}")
    return {"ok": True}


@router.post("/{incident_id}/resolve")
def resolve(incident_id: int, body: ResolveIn, request: Request, db: Session = Depends(get_db), user: User = Depends(require_actor)):
    inc = _get(db, user, incident_id)
    if inc.status == "resolved":
        raise HTTPException(400, "This ticket is already resolved.")
    tk.mark_resolved(db, inc, _now(), body.note.strip() or f"Resolved by {user.username}.", user.id)
    db.flush()
    base = tk.public_base(request)
    rules.notify(db, inc, "resolved", user.id, f"Resolved by {user.username}", base, inc.resolution or "",
                 requester_what="Your ticket has been resolved.")
    return _out(inc, _names(db, _who(inc)), teams=_teams(db))


@router.post("/{incident_id}/approval")
def approval(incident_id: int, body: ApprovalIn, request: Request, db: Session = Depends(get_db),
             user: User = Depends(require_actor)):
    inc = _get(db, user, incident_id)
    _editable(inc)
    if inc.ticket_type != "change":
        raise HTTPException(400, "Only changes need approval.")
    note = body.note.strip()
    if body.decision == "request":
        if inc.approval == "approved":
            raise HTTPException(400, "This change is already approved.")
        inc.approval, inc.approved_by, inc.approved_at = "pending", None, None
        _add_event(db, inc, "approval", user, "Approval requested." + (f" {note}" if note else ""))
    elif body.decision in ("approve", "reject"):
        if not user.is_admin:
            raise HTTPException(403, "Only admins approve or reject changes.")
        if inc.approval != "pending":
            raise HTTPException(400, "This change isn't waiting for approval.")
        inc.approval = "approved" if body.decision == "approve" else "rejected"
        inc.approved_by, inc.approved_at = user.id, _now()
        _add_event(db, inc, "approval", user, ("Approved." if body.decision == "approve" else "Rejected.") + (f" {note}" if note else ""))
    else:
        raise HTTPException(400, "Decision must be request, approve or reject.")
    db.flush()
    what = "Approval requested" if inc.approval == "pending" else f"Change {inc.approval}"
    rules.notify(db, inc, "approval", user.id, f"{what} by {user.username}", tk.public_base(request), note, to_requester=False)
    return _out(inc, _names(db, _who(inc)), teams=_teams(db))


@router.post("/{incident_id}/watch")
def watch(incident_id: int, body: WatchIn, db: Session = Depends(get_db), user: User = Depends(require_actor)):
    inc = _get(db, user, incident_id)
    uid = body.user_id or user.id
    if uid != user.id:
        _active_user(db, uid)
    existing = db.get(TicketWatcher, (inc.id, uid))
    if body.watching and existing is None:
        db.add(TicketWatcher(incident_id=inc.id, user_id=uid))
    elif not body.watching and existing is not None:
        db.delete(existing)
    db.flush()
    return {"ok": True}


@router.post("/{incident_id}/links", status_code=201)
def add_link(incident_id: int, body: LinkIn, db: Session = Depends(get_db), user: User = Depends(require_actor)):
    inc = _get(db, user, incident_id)
    if body.kind not in LINK_KINDS:
        raise HTTPException(400, f"Link type must be one of {', '.join(LINK_KINDS)}")
    if body.other_id == inc.id:
        raise HTTPException(400, "A ticket can't be linked to itself.")
    other = _get(db, user, body.other_id)
    if body.kind == "caused_by" and other.ticket_type != "problem":
        raise HTTPException(400, f"#{other.id} isn't a problem. 'Caused by' links a ticket to the problem behind it.")
    dup = db.scalars(select(TicketLink).where(or_(
        and_(TicketLink.incident_id == inc.id, TicketLink.other_id == other.id),
        and_(TicketLink.incident_id == other.id, TicketLink.other_id == inc.id)))).first()
    if dup is not None:
        raise HTTPException(409, f"#{inc.id} and #{other.id} are already linked.")
    db.add(TicketLink(incident_id=inc.id, other_id=other.id, kind=body.kind, created_by=user.id, created_at=_now()))
    _add_event(db, inc, "linked", user, f"{LINK_LABEL[body.kind]} #{other.id}.")
    _add_event(db, other, "linked", user, f"{LINK_LABEL_BACK[body.kind]} #{inc.id}.")
    db.flush()
    return {"ok": True}


@router.delete("/{incident_id}/links/{link_id}", status_code=204)
def remove_link(incident_id: int, link_id: int, db: Session = Depends(get_db), user: User = Depends(require_actor)):
    inc = _get(db, user, incident_id)
    link = db.get(TicketLink, link_id)
    if link is None or inc.id not in (link.incident_id, link.other_id):
        raise HTTPException(404, "Link not found")
    other = link.other_id if link.incident_id == inc.id else link.incident_id
    db.delete(link)
    _add_event(db, inc, "linked", user, f"Link to #{other} removed.")
    return Response(status_code=204)


def _merge(db: Session, user: User, inc: Incident, target: Incident) -> None:
    if inc.id == target.id:
        raise HTTPException(400, "A ticket can't be merged into itself.")
    if target.closed_at is not None:
        raise HTTPException(400, f"#{target.id} is closed.")
    if inc.status == "resolved":
        raise HTTPException(400, f"#{inc.id} is already resolved.")
    now = _now()
    tk.mark_resolved(db, inc, now, f"Merged into #{target.id}.", user.id)
    inc.csat_token = None                                  # the requester rates the ticket that carries on
    inc.merged_into = target.id
    if not db.scalars(select(TicketLink).where(TicketLink.incident_id == inc.id, TicketLink.other_id == target.id)).first():
        db.add(TicketLink(incident_id=inc.id, other_id=target.id, kind="duplicate", created_by=user.id, created_at=now))
    for w in db.scalars(select(TicketWatcher).where(TicketWatcher.incident_id == inc.id)).all():
        if db.get(TicketWatcher, (target.id, w.user_id)) is None:
            db.add(TicketWatcher(incident_id=target.id, user_id=w.user_id))
    if inc.requester_email and not target.requester_email:
        target.requester_name, target.requester_email = inc.requester_name, inc.requester_email
    _add_event(db, target, "merged", user, f"#{inc.id} merged in: {inc.title}" + (f"\n\n{inc.detail}" if inc.detail else ""))


@router.post("/{incident_id}/merge")
def merge(incident_id: int, body: MergeIn, db: Session = Depends(get_db), user: User = Depends(require_actor)):
    inc = _get(db, user, incident_id)
    target = _get(db, user, body.into_id)
    _merge(db, user, inc, target)
    db.flush()
    return _out(inc, _names(db, _who(inc)), teams=_teams(db))


# ── tasks & time ─────────────────────────────────────────────────────────────

@router.post("/{incident_id}/tasks", status_code=201)
def add_task(incident_id: int, body: TaskIn, db: Session = Depends(get_db), user: User = Depends(require_actor)):
    inc = _get(db, user, incident_id)
    _editable(inc)
    if body.assignee_id is not None:
        _active_user(db, body.assignee_id)
    n = db.scalar(select(func.count()).select_from(TicketTask).where(TicketTask.incident_id == inc.id))
    if n >= 100:
        raise HTTPException(400, "A ticket can hold up to 100 tasks.")
    t = TicketTask(incident_id=inc.id, title=body.title.strip(), assignee_id=body.assignee_id, position=n, done=False)
    db.add(t)
    _add_event(db, inc, "task", user, f"Task added: {t.title}")
    db.flush()
    return {"id": t.id}


def _task(db: Session, user: User, tid: int) -> tuple[TicketTask, Incident]:
    t = db.get(TicketTask, tid)
    if t is None:
        raise HTTPException(404, "Task not found")
    inc = _get(db, user, t.incident_id)
    _editable(inc)
    return t, inc


@router.patch("/tasks/{tid}")
def edit_task(tid: int, body: TaskPatch, db: Session = Depends(get_db), user: User = Depends(require_actor)):
    t, inc = _task(db, user, tid)
    data = body.model_dump(exclude_unset=True)
    if data.get("title"):
        t.title = data["title"].strip()
    if "assignee_id" in data:
        if data["assignee_id"] is not None:
            _active_user(db, data["assignee_id"])
        t.assignee_id = data["assignee_id"]
    if data.get("done") is not None and data["done"] != t.done:
        t.done = data["done"]
        t.done_by, t.done_at = (user.id, _now()) if t.done else (None, None)
        _add_event(db, inc, "task", user, f"Task {'done' if t.done else 'reopened'}: {t.title}")
    return {"ok": True}


@router.delete("/tasks/{tid}", status_code=204)
def delete_task(tid: int, db: Session = Depends(get_db), user: User = Depends(require_actor)):
    t, inc = _task(db, user, tid)
    _add_event(db, inc, "task", user, f"Task removed: {t.title}")
    db.delete(t)
    return Response(status_code=204)


@router.post("/{incident_id}/time", status_code=201)
def log_time(incident_id: int, body: TimeIn, db: Session = Depends(get_db), user: User = Depends(require_actor)):
    inc = _get(db, user, incident_id)
    _editable(inc)
    db.add(TicketTimeLog(incident_id=inc.id, user_id=user.id, minutes=body.minutes, note=body.note.strip(), at=_now()))
    inc.time_spent = (inc.time_spent or 0) + body.minutes
    _add_event(db, inc, "time", user, f"Logged {body.minutes} min" + (f": {body.note.strip()}" if body.note.strip() else "."))
    db.flush()
    return {"time_spent": inc.time_spent}


@router.delete("/time/{lid}", status_code=204)
def delete_time(lid: int, db: Session = Depends(get_db), user: User = Depends(require_actor)):
    t = db.get(TicketTimeLog, lid)
    if t is None:
        raise HTTPException(404, "Time entry not found")
    inc = _get(db, user, t.incident_id)
    _editable(inc)
    if not (user.is_admin or t.user_id == user.id):
        raise HTTPException(403, "Only the person who logged it (or an admin) can remove it.")
    inc.time_spent = max(0, (inc.time_spent or 0) - t.minutes)
    _add_event(db, inc, "time", user, f"Removed a {t.minutes} min time entry.")
    db.delete(t)
    return Response(status_code=204)


# ── attachments ──────────────────────────────────────────────────────────────

@router.post("/{incident_id}/attachments", status_code=201)
def upload(incident_id: int, body: AttachmentIn, db: Session = Depends(get_db), user: User = Depends(require_actor)):
    inc = _get(db, user, incident_id)
    _editable(inc)
    try:
        data = base64.b64decode(body.data, validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(400, "The file didn't arrive intact; try again.")
    if not data:
        raise HTTPException(400, "The file is empty.")
    if len(data) > MAX_ATTACHMENT:
        raise HTTPException(413, f"Files can be up to {MAX_ATTACHMENT // (1024 * 1024)} MB.")
    n = db.scalar(select(func.count()).select_from(TicketAttachment).where(TicketAttachment.incident_id == inc.id))
    if n >= MAX_ATTACHMENTS_PER_TICKET:
        raise HTTPException(400, f"A ticket can hold up to {MAX_ATTACHMENTS_PER_TICKET} files.")
    name = re.sub(r"[\\/\x00-\x1f]", "_", body.filename.strip())[:255] or "file"
    a = TicketAttachment(incident_id=inc.id, filename=name, content_type=body.content_type or "application/octet-stream",
                         size=len(data), data=data, uploaded_by=user.id, uploaded_at=_now())
    db.add(a)
    _add_event(db, inc, "attachment", user, f"Attached {name} ({len(data) / 1024:.0f} KB).")
    db.flush()
    return {"id": a.id, "filename": a.filename, "size": a.size}


def _attachment(db: Session, user: User, aid: int) -> TicketAttachment:
    a = db.get(TicketAttachment, aid)
    if a is None:
        raise HTTPException(404, "File not found")
    _get(db, user, a.incident_id)                            # same visibility as its ticket
    return a


@router.get("/attachments/{aid}")
def download(aid: int, db: Session = Depends(get_db), user: User = Depends(current_user)):
    a = _attachment(db, user, aid)
    safe = re.sub(r'["\r\n]', "_", a.filename)
    # Always a download, never rendered in the app's origin (an uploaded .html or .svg can't run here).
    return Response(a.data, media_type="application/octet-stream",
                    headers={"Content-Disposition": f'attachment; filename="{safe}"', "X-Content-Type-Options": "nosniff"})


@router.delete("/attachments/{aid}", status_code=204)
def delete_attachment(aid: int, db: Session = Depends(get_db), user: User = Depends(require_actor)):
    a = _attachment(db, user, aid)
    if not (user.is_admin or a.uploaded_by == user.id):
        raise HTTPException(403, "Only the person who attached it (or an admin) can remove a file.")
    inc = db.get(Incident, a.incident_id)
    _editable(inc)
    _add_event(db, inc, "attachment", user, f"Removed {a.filename}.")
    db.delete(a)
    return Response(status_code=204)


# ── bulk ─────────────────────────────────────────────────────────────────────

BULK_ACTIONS = ("assign", "status", "priority", "category", "add_tag", "type", "merge", "team")


@router.post("/bulk")
def bulk(body: BulkIn, request: Request, db: Session = Depends(get_db), user: User = Depends(require_actor)):
    if body.action not in BULK_ACTIONS:
        raise HTTPException(400, f"Action must be one of {', '.join(BULK_ACTIONS)}")
    rows = db.scalars(_scoped(db, user, select(Incident).where(Incident.id.in_(body.ids)))).all()
    if not rows:
        raise HTTPException(404, "None of those tickets were found.")
    v = body.value
    done, skipped = 0, []
    now = _now()
    base = tk.public_base(request)
    if body.action == "assign" and v not in (None, "", 0):
        _active_user(db, int(v))
    if body.action == "priority" and v not in SEVERITIES:
        raise HTTPException(400, "Pick a priority.")
    if body.action == "type" and v not in TICKET_TYPES:
        raise HTTPException(400, "Pick a type.")
    team = None
    if body.action == "team" and v not in (None, "", 0):
        team = db.get(TicketTeam, int(v))
        if team is None:
            raise HTTPException(400, "Pick an existing team.")
    target = None
    if body.action == "merge":
        if not v:
            raise HTTPException(400, "Pick the ticket to merge into.")
        target = _get(db, user, int(v))
    for inc in rows:
        try:
            if body.action == "merge":
                if inc.id == target.id:
                    continue
                _merge(db, user, inc, target)
            elif inc.closed_at is not None:
                skipped.append(f"#{inc.id} is closed")
                continue
            elif body.action == "assign":
                if inc.status == "resolved":
                    skipped.append(f"#{inc.id} is resolved")
                    continue
                inc.assigned_to = int(v) if v else None
                _add_event(db, inc, "assigned", user, f"Assigned to {_names(db, [inc.assigned_to]).get(inc.assigned_to)}."
                           if inc.assigned_to else "Unassigned.")
            elif body.action == "status":
                before = tk.display_status(inc)
                msg = tk.set_status(db, inc, str(v), user.id, now)
                if msg:
                    _add_event(db, inc, "status", user, msg)
                if tk.display_status(inc) in ("resolved", "closed") and before not in ("resolved", "closed"):
                    rules.notify(db, inc, "resolved", user.id, f"Resolved by {user.username}", base, inc.resolution or "",
                                 requester_what="Your ticket has been resolved.")
            elif body.action == "team":
                if inc.status == "resolved":
                    skipped.append(f"#{inc.id} is resolved")
                    continue
                inc.team_id = team.id if team else None
                if team and not inc.assigned_to:
                    inc.assigned_to = rules.pick_member(db, team)
                _add_event(db, inc, "assigned", user, f"Moved to team {team.name}." if team else "Removed from its team.")
            elif body.action == "priority":
                if inc.severity != v:
                    old, inc.severity = inc.severity, v
                    tk.reprioritise(db, inc, old)
                    _add_event(db, inc, "updated", user, "Changed priority.")
            elif body.action == "category":
                inc.category = str(v or "").strip()[:80]
                _add_event(db, inc, "updated", user, "Changed category.")
            elif body.action == "add_tag":
                t = _clean_tags(v)
                if t:
                    inc.tags = _clean_tags((inc.tags or "").split(",") + t.split(","))
                    _add_event(db, inc, "updated", user, f"Tagged {t}.")
            elif body.action == "type":
                if inc.ticket_type != v:
                    inc.ticket_type = v
                    if v == "change" and not inc.approval:
                        inc.approval = "pending"
                    _add_event(db, inc, "updated", user, "Changed type.")
            done += 1
        except (tk.WorkflowError, HTTPException) as e:
            skipped.append(f"#{inc.id}: {getattr(e, 'detail', None) or e}")
    db.flush()
    return {"done": done, "skipped": skipped}
