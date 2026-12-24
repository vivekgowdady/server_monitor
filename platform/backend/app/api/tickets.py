"""
Ticket settings, saved views, reports and the satisfaction (CSAT) page.

  GET    /api/tickets/meta                types, priorities, statuses, categories, SLA, canned responses, views, settings
  PUT    /api/tickets/sla                 [{priority, response_minutes, resolve_minutes}]     (admin)
  POST   /api/tickets/categories          {name, ticket_type, default_assignee}               (admin)
  DELETE /api/tickets/categories/{id}                                                          (admin)
  POST   /api/tickets/canned              {title, body}                                        (admin)
  DELETE /api/tickets/canned/{id}                                                              (admin)
  PUT    /api/tickets/settings            {autoclose_days}                                     (admin)
  POST   /api/tickets/views               {name, filters, shared};  DELETE /api/tickets/views/{id}
  PUT    /api/tickets/hours               business hours {enabled, tz, days, start, end, holidays}  (admin)
  POST/PUT/DELETE /api/tickets/teams[/{id}]          teams: members, lead, mailbox, assign mode (admin)
  POST/PUT/DELETE /api/tickets/assign-rules[/{id}]   auto-assignment rules, first match wins   (admin)
  PUT    /api/tickets/notify              {event: {recipients, enabled}}: who gets which email      (admin)
  POST/PUT/DELETE /api/tickets/escalations[/{id}]    escalations and reminders                 (admin)
  POST/PUT/DELETE /api/tickets/templates[/{id}]      templates and recurring tickets           (admin)
  POST   /api/tickets/templates/{id}/run  open a ticket from a template now                       (admin)
  POST/PUT/DELETE /api/tickets/fields[/{id}]         custom fields                             (admin)
  GET    /api/tickets/report?days=30      volumes, SLA compliance, response / resolution times, satisfaction
  GET    /api/tickets/stats?days=14       charts: per day opened by type, resolved, backlog, SLA met %, median resolve;
                                          now: active by status / priority / team / SLA state
  GET    /api/tickets/csat/{token}        public: the ticket being rated (no login)
  POST   /api/tickets/csat/{token}        public: {score 1-5, comment}
"""
import json
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import current_user, require_admin
from app.api.incidents import _scoped, _teams
from app.core.access import ROLES
from app.core.access import require_actor, require_page
from app.core.db import get_db
from app.models.incident import (ASSIGN_MODES, ESCALATION_TRIGGERS, FIELD_KINDS, LINK_KINDS, NOTIFY_EVENTS, PRIORITIES,
                                 SEVERITIES, TEMPLATE_REPEATS, TICKET_TYPES, TYPE_LABELS, Incident, IncidentEvent,
                                 TicketAssignRule, TicketCanned, TicketCategory, TicketEscalation, TicketField,
                                 TicketNotifyRule, TicketSla, TicketTeam, TicketTeamMember, TicketTemplate, TicketView)
from app.models.user import User
from app.services import app_settings as settings_store
from app.services import ticket_rules as rules
from app.services import tickets as tk

router = APIRouter(prefix="/tickets", tags=["tickets"], dependencies=[Depends(require_page("incidents"))])
# The requester's rating link (no sign-in; the token is the key).
public_router = APIRouter(prefix="/tickets", tags=["tickets"])


class SlaRow(BaseModel):
    priority: str
    response_minutes: int | None = Field(default=None, ge=1, le=60 * 24 * 90)
    resolve_minutes: int | None = Field(default=None, ge=1, le=60 * 24 * 365)
    business_hours: bool = False

    @field_validator("priority")
    @classmethod
    def _p(cls, v):
        if v not in SEVERITIES:
            raise ValueError("Unknown priority")
        return v


class CategoryIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    ticket_type: str = ""
    default_assignee: int | None = None

    @field_validator("ticket_type")
    @classmethod
    def _t(cls, v):
        if v and v not in TICKET_TYPES:
            raise ValueError("Unknown type")
        return v


class CannedIn(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    body: str = Field(min_length=1, max_length=8000)


class SettingsIn(BaseModel):
    autoclose_days: int = Field(ge=0, le=90)


class ViewIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    filters: dict
    shared: bool = False


class CsatIn(BaseModel):
    score: int = Field(ge=1, le=5)
    comment: str = Field(default="", max_length=2000)


def _iso(v):
    if v is None:
        return None
    return (v if v.tzinfo else v.replace(tzinfo=timezone.utc)).isoformat()


@router.get("/meta")
def meta(db: Session = Depends(get_db), user: User = Depends(current_user)):
    sla = {r.priority: r for r in db.scalars(select(TicketSla))}
    views = db.scalars(select(TicketView).where(or_(TicketView.user_id == user.id, TicketView.shared.is_(True)))
                       .order_by(TicketView.name)).all()
    try:
        autoclose = int(settings_store.get(db, tk.AUTOCLOSE_KEY, "3") or 0)
    except ValueError:
        autoclose = 3
    return {
        "types": [{"key": t, "label": TYPE_LABELS[t]} for t in TICKET_TYPES],
        "priorities": list(PRIORITIES),
        "statuses": [{"key": s, "label": tk.STATUS_LABELS[s]} for s in tk.DISPLAY_STATUSES],
        "link_kinds": list(LINK_KINDS),
        "categories": [{"id": c.id, "name": c.name, "ticket_type": c.ticket_type, "default_assignee": c.default_assignee}
                       for c in db.scalars(select(TicketCategory).order_by(TicketCategory.name))],
        "sla": [{"priority": p, "response_minutes": sla[p].response_minutes if p in sla else None,
                 "resolve_minutes": sla[p].resolve_minutes if p in sla else None,
                 "business_hours": bool(sla[p].business_hours) if p in sla else False} for p in PRIORITIES],
        "hours": tk.hours(db),
        "teams": _team_list(db),
        "templates": [_template_out(t) for t in db.scalars(select(TicketTemplate).order_by(TicketTemplate.name))],
        "fields": [_field_out(f) for f in db.scalars(select(TicketField).order_by(TicketField.position, TicketField.id))],
        "assign_rules": [_rule_out(r) for r in db.scalars(select(TicketAssignRule)
                                                          .order_by(TicketAssignRule.position, TicketAssignRule.id))],
        "notify": rules.notify_rules(db),
        "notify_events": list(NOTIFY_EVENTS),
        "escalations": [_esc_out(e) for e in db.scalars(select(TicketEscalation).order_by(TicketEscalation.id))],
        "recipient_tokens": [{"token": t, "label": rules.TOKEN_LABELS[t]} for t in rules.FIXED_TOKENS],
        "roles": [{"key": k, "label": v[0]} for k, v in ROLES.items()],
        "users": [{"id": u.id, "username": u.username, "role": u.role}
                  for u in db.scalars(select(User).where(User.is_active.is_(True)).order_by(User.username))],
        "canned": [{"id": c.id, "title": c.title, "body": c.body} for c in db.scalars(select(TicketCanned).order_by(TicketCanned.title))],
        "views": [{"id": v.id, "name": v.name, "filters": json.loads(v.filters), "shared": v.shared, "mine": v.user_id == user.id}
                  for v in views],
        "autoclose_days": autoclose,
        "can_manage": user.is_admin,
    }


@router.put("/sla")
def put_sla(rows: list[SlaRow], db: Session = Depends(get_db), _: User = Depends(require_admin)):
    for r in rows:
        cur = db.get(TicketSla, r.priority)
        if cur is None:
            db.add(TicketSla(priority=r.priority, response_minutes=r.response_minutes, resolve_minutes=r.resolve_minutes,
                             business_hours=r.business_hours))
        else:
            cur.response_minutes, cur.resolve_minutes, cur.business_hours = r.response_minutes, r.resolve_minutes, r.business_hours
    return {"ok": True, "note": "New targets apply to tickets opened from now on."}


@router.post("/categories", status_code=201)
def add_category(body: CategoryIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    if body.default_assignee is not None:
        u = db.get(User, body.default_assignee)
        if u is None or not u.is_active:
            raise HTTPException(400, "Pick an active user.")
    c = TicketCategory(name=body.name.strip(), ticket_type=body.ticket_type, default_assignee=body.default_assignee)
    try:
        with db.begin_nested():
            db.add(c)
            db.flush()
    except IntegrityError:
        raise HTTPException(409, "That category already exists.")
    return {"id": c.id}


@router.delete("/categories/{cid}", status_code=204)
def delete_category(cid: int, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    c = db.get(TicketCategory, cid)
    if c is None:
        raise HTTPException(404, "Category not found")
    db.delete(c)
    return Response(status_code=204)


@router.post("/canned", status_code=201)
def add_canned(body: CannedIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    c = TicketCanned(title=body.title.strip(), body=body.body.strip(), created_by=user.id)
    try:
        with db.begin_nested():
            db.add(c)
            db.flush()
    except IntegrityError:
        raise HTTPException(409, "A canned response with that title exists.")
    return {"id": c.id}


@router.delete("/canned/{cid}", status_code=204)
def delete_canned(cid: int, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    c = db.get(TicketCanned, cid)
    if c is None:
        raise HTTPException(404, "Canned response not found")
    db.delete(c)
    return Response(status_code=204)


@router.put("/settings")
def put_settings(body: SettingsIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    settings_store.put(db, tk.AUTOCLOSE_KEY, str(body.autoclose_days))
    return {"ok": True}


@router.post("/views", status_code=201)
def add_view(body: ViewIn, db: Session = Depends(get_db), user: User = Depends(require_actor)):
    allowed = {"status", "type", "severity", "source", "category", "assignee", "team", "tag", "sla", "q", "sort"}
    filters = {k: str(v)[:200] for k, v in body.filters.items() if k in allowed and v not in (None, "")}
    v = TicketView(user_id=user.id, name=body.name.strip(), filters=json.dumps(filters), shared=body.shared and user.is_admin)
    db.add(v)
    db.flush()
    return {"id": v.id}


@router.delete("/views/{vid}", status_code=204)
def delete_view(vid: int, db: Session = Depends(get_db), user: User = Depends(require_actor)):
    v = db.get(TicketView, vid)
    if v is None or (v.user_id != user.id and not user.is_admin):
        raise HTTPException(404, "View not found")
    db.delete(v)
    return Response(status_code=204)


# ── part 2: hours, teams, rules, notifications, escalations, templates, fields ─

def _bad(e: Exception):
    raise HTTPException(400, str(e))


def _save(db: Session, obj, what: str) -> None:
    try:
        with db.begin_nested():
            db.add(obj)
            db.flush()
    except IntegrityError:
        raise HTTPException(409, f"A {what} with that name already exists.")


def _user_ok(db: Session, uid: int | None) -> None:
    if uid is not None:
        u = db.get(User, uid)
        if u is None or not u.is_active:
            raise HTTPException(400, "Pick an active user.")


def _team_ok(db: Session, tid: int | None) -> None:
    if tid is not None and db.get(TicketTeam, tid) is None:
        raise HTTPException(400, "Pick an existing team.")


class HoursIn(BaseModel):
    enabled: bool = False
    tz: str = Field(default="Asia/Kolkata", max_length=60)
    days: list[int] = Field(default_factory=lambda: [0, 1, 2, 3, 4])
    start: str = Field(default="09:00", pattern=r"^\d{2}:\d{2}$")
    end: str = Field(default="18:00", pattern=r"^\d{2}:\d{2}$")
    holidays: list[str] = Field(default_factory=list, max_length=100)


@router.put("/hours")
def put_hours(body: HoursIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    from zoneinfo import ZoneInfo  # noqa: PLC0415
    try:
        ZoneInfo(body.tz)
    except Exception:
        raise HTTPException(400, f"Unknown time zone '{body.tz}' (e.g. Asia/Kolkata).")
    days = sorted({d for d in body.days if 0 <= d <= 6})
    holidays = sorted({h for h in body.holidays if len(h) == 10})
    cal = {"enabled": body.enabled, "tz": body.tz, "days": days, "start": body.start, "end": body.end, "holidays": holidays}
    if body.enabled and not tk.calendar_usable(cal):
        raise HTTPException(400, "Pick at least one working day and an end time after the start time.")
    settings_store.put(db, tk.HOURS_KEY, json.dumps(cal))
    return cal


class TeamIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=2000)
    email: str = Field(default="", max_length=200)
    lead_id: int | None = None
    assign_mode: str = "none"
    members: list[int] = Field(default_factory=list, max_length=200)


def _team_list(db: Session) -> list[dict]:
    members: dict[int, list[int]] = defaultdict(list)
    for m in db.scalars(select(TicketTeamMember)):
        members[m.team_id].append(m.user_id)
    names = {u.id: u.username for u in db.scalars(select(User))}
    out = []
    for t in db.scalars(select(TicketTeam).order_by(TicketTeam.name)):
        ids = sorted(members.get(t.id, []), key=lambda u: names.get(u, ""))
        out.append({"id": t.id, "name": t.name, "description": t.description, "email": t.email, "lead_id": t.lead_id,
                    "lead": names.get(t.lead_id), "assign_mode": t.assign_mode,
                    "members": [{"id": u, "username": names.get(u, "?")} for u in ids]})
    return out


def _apply_team(db: Session, t: TicketTeam, body: TeamIn) -> None:
    if body.assign_mode not in ASSIGN_MODES:
        raise HTTPException(400, f"Assign mode must be one of {', '.join(ASSIGN_MODES)}")
    if body.email and not rules.EMAIL_RE.match(body.email.strip()):
        raise HTTPException(400, "The team email doesn't look like an email address.")
    _user_ok(db, body.lead_id)
    for u in body.members:
        _user_ok(db, u)
    t.name, t.description, t.email = body.name.strip(), body.description.strip(), body.email.strip()
    t.lead_id, t.assign_mode = body.lead_id, body.assign_mode


def _set_members(db: Session, t: TicketTeam, ids: list[int]) -> None:
    for m in db.scalars(select(TicketTeamMember).where(TicketTeamMember.team_id == t.id)).all():
        db.delete(m)
    db.flush()
    for u in dict.fromkeys(ids):
        db.add(TicketTeamMember(team_id=t.id, user_id=u))


@router.post("/teams", status_code=201)
def add_team(body: TeamIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    t = TicketTeam(created_at=datetime.now(timezone.utc))
    _apply_team(db, t, body)
    _save(db, t, "team")
    _set_members(db, t, body.members)
    return {"id": t.id}


@router.put("/teams/{tid}")
def edit_team(tid: int, body: TeamIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    t = db.get(TicketTeam, tid)
    if t is None:
        raise HTTPException(404, "Team not found")
    _apply_team(db, t, body)
    _save(db, t, "team")
    _set_members(db, t, body.members)
    return {"id": t.id}


@router.delete("/teams/{tid}", status_code=204)
def delete_team(tid: int, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    t = db.get(TicketTeam, tid)
    if t is None:
        raise HTTPException(404, "Team not found")
    for inc in db.scalars(select(Incident).where(Incident.team_id == tid)):
        inc.team_id = None
    db.delete(t)
    return Response(status_code=204)


class AssignRuleIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    position: int = Field(default=0, ge=0, le=10000)
    enabled: bool = True
    match_type: str = ""
    match_category: str = Field(default="", max_length=80)
    match_priority: str = ""
    match_source: str = Field(default="", max_length=20)
    match_keyword: str = Field(default="", max_length=120)
    team_id: int | None = None
    assignee_id: int | None = None


def _rule_out(r: TicketAssignRule) -> dict:
    return {k: getattr(r, k) for k in ("id", "name", "position", "enabled", "match_type", "match_category", "match_priority",
                                        "match_source", "match_keyword", "team_id", "assignee_id")}


def _apply_rule(db: Session, r: TicketAssignRule, body: AssignRuleIn) -> None:
    if body.match_type and body.match_type not in TICKET_TYPES:
        raise HTTPException(400, "Unknown type")
    if body.match_priority and body.match_priority not in SEVERITIES:
        raise HTTPException(400, "Unknown priority")
    if body.team_id is None and body.assignee_id is None:
        raise HTTPException(400, "A rule has to send the ticket to a team, a person, or both.")
    _team_ok(db, body.team_id)
    _user_ok(db, body.assignee_id)
    for k, v in body.model_dump().items():
        setattr(r, k, v.strip() if isinstance(v, str) else v)


@router.post("/assign-rules", status_code=201)
def add_assign_rule(body: AssignRuleIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    r = TicketAssignRule()
    _apply_rule(db, r, body)
    db.add(r)
    db.flush()
    return {"id": r.id}


@router.put("/assign-rules/{rid}")
def edit_assign_rule(rid: int, body: AssignRuleIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    r = db.get(TicketAssignRule, rid)
    if r is None:
        raise HTTPException(404, "Rule not found")
    _apply_rule(db, r, body)
    return {"id": r.id}


@router.delete("/assign-rules/{rid}", status_code=204)
def delete_assign_rule(rid: int, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    r = db.get(TicketAssignRule, rid)
    if r is None:
        raise HTTPException(404, "Rule not found")
    db.delete(r)
    return Response(status_code=204)


class NotifyRow(BaseModel):
    recipients: list[str] = Field(default_factory=list, max_length=40)
    enabled: bool = True


@router.put("/notify")
def put_notify(body: dict[str, NotifyRow], db: Session = Depends(get_db), _: User = Depends(require_admin)):
    for event, row in body.items():
        if event not in NOTIFY_EVENTS:
            raise HTTPException(400, f"Unknown event '{event}'")
        try:
            rec = rules.clean_recipients(row.recipients)
        except rules.RuleError as e:
            _bad(e)
        cur = db.get(TicketNotifyRule, event)
        if cur is None:
            db.add(TicketNotifyRule(event=event, recipients=json.dumps(rec), enabled=row.enabled))
        else:
            cur.recipients, cur.enabled = json.dumps(rec), row.enabled
    db.flush()
    return rules.notify_rules(db)


class EscalationIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    enabled: bool = True
    match_priority: str = ""
    match_type: str = ""
    trigger: str
    offset_minutes: int = Field(default=0, ge=-60 * 24 * 30, le=60 * 24 * 30)
    recipients: list[str] = Field(default_factory=list, max_length=40)
    reassign_team_id: int | None = None
    raise_priority: bool = False


def _esc_out(e: TicketEscalation) -> dict:
    try:
        rec = json.loads(e.recipients or "[]")
    except ValueError:
        rec = []
    return {"id": e.id, "name": e.name, "enabled": e.enabled, "match_priority": e.match_priority, "match_type": e.match_type,
            "trigger": e.trigger, "offset_minutes": e.offset_minutes, "recipients": rec,
            "reassign_team_id": e.reassign_team_id, "raise_priority": e.raise_priority, "describe": rules.escalation_text(e)}


def _apply_esc(db: Session, e: TicketEscalation, body: EscalationIn) -> None:
    if body.trigger not in ESCALATION_TRIGGERS:
        raise HTTPException(400, "Trigger must be response, resolve or idle.")
    if body.trigger == "idle" and body.offset_minutes < 5:
        raise HTTPException(400, "A reminder needs at least 5 minutes of no activity.")
    if body.match_priority and body.match_priority not in SEVERITIES:
        raise HTTPException(400, "Unknown priority")
    if body.match_type and body.match_type not in TICKET_TYPES:
        raise HTTPException(400, "Unknown type")
    _team_ok(db, body.reassign_team_id)
    try:
        rec = rules.clean_recipients(body.recipients)
    except rules.RuleError as ex:
        _bad(ex)
    if not rec and not body.reassign_team_id and not body.raise_priority:
        raise HTTPException(400, "Pick who to email, a team to move it to, or raise the priority.")
    e.name, e.enabled, e.match_priority, e.match_type = body.name.strip(), body.enabled, body.match_priority, body.match_type
    e.trigger, e.offset_minutes, e.recipients = body.trigger, body.offset_minutes, json.dumps(rec)
    e.reassign_team_id, e.raise_priority = body.reassign_team_id, body.raise_priority


@router.post("/escalations", status_code=201)
def add_escalation(body: EscalationIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    e = TicketEscalation()
    _apply_esc(db, e, body)
    db.add(e)
    db.flush()
    return _esc_out(e)


@router.put("/escalations/{eid}")
def edit_escalation(eid: int, body: EscalationIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    e = db.get(TicketEscalation, eid)
    if e is None:
        raise HTTPException(404, "Escalation not found")
    _apply_esc(db, e, body)
    return _esc_out(e)


@router.delete("/escalations/{eid}", status_code=204)
def delete_escalation(eid: int, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    e = db.get(TicketEscalation, eid)
    if e is None:
        raise HTTPException(404, "Escalation not found")
    db.delete(e)
    return Response(status_code=204)


class TemplateIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    ticket_type: str = "service_request"
    title: str = Field(default="", max_length=300)
    detail: str = Field(default="", max_length=20000)
    severity: str = "medium"
    category: str = Field(default="", max_length=80)
    tags: str = Field(default="", max_length=400)
    team_id: int | None = None
    assignee_id: int | None = None
    custom: dict = Field(default_factory=dict)
    tasks: list[str] = Field(default_factory=list, max_length=50)
    repeat: str = "none"
    next_run_at: datetime | None = None


def _template_out(t: TicketTemplate) -> dict:
    return {"id": t.id, "name": t.name, "ticket_type": t.ticket_type, "title": t.title, "detail": t.detail,
            "severity": t.severity, "category": t.category, "tags": t.tags, "team_id": t.team_id,
            "assignee_id": t.assignee_id, "custom": json.loads(t.custom or "{}"), "tasks": rules.template_tasks(t),
            "repeat": t.repeat, "next_run_at": _iso(t.next_run_at), "last_ticket_id": t.last_ticket_id}


def _apply_template(db: Session, t: TicketTemplate, body: TemplateIn) -> None:
    if body.ticket_type not in TICKET_TYPES:
        raise HTTPException(400, "Unknown type")
    if body.severity not in SEVERITIES:
        raise HTTPException(400, "Unknown priority")
    if body.repeat not in TEMPLATE_REPEATS:
        raise HTTPException(400, f"Repeat must be one of {', '.join(TEMPLATE_REPEATS)}")
    if body.repeat != "none" and not (body.title or "").strip():
        raise HTTPException(400, "A recurring template needs a ticket title.")
    if body.repeat != "none" and body.next_run_at is None:
        raise HTTPException(400, "Pick when the first recurring ticket opens.")
    _team_ok(db, body.team_id)
    _user_ok(db, body.assignee_id)
    try:
        custom = rules.clean_custom(db, body.ticket_type, body.custom, check_required=False)
    except rules.RuleError as e:
        _bad(e)
    nxt = body.next_run_at
    if nxt is not None and nxt.tzinfo is None:
        nxt = nxt.replace(tzinfo=timezone.utc)
    t.name, t.ticket_type, t.title, t.detail = body.name.strip(), body.ticket_type, body.title.strip(), body.detail.strip()
    t.severity, t.category, t.tags = body.severity, body.category.strip(), ",".join(
        x.strip().lower() for x in body.tags.split(",") if x.strip())[:400]
    t.team_id, t.assignee_id, t.custom = body.team_id, body.assignee_id, json.dumps(custom)
    t.tasks = json.dumps([x.strip()[:300] for x in body.tasks if x.strip()])
    t.repeat, t.next_run_at = body.repeat, (nxt if body.repeat != "none" else None)


@router.post("/templates", status_code=201)
def add_template(body: TemplateIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    t = TicketTemplate(created_by=user.id, created_at=datetime.now(timezone.utc))
    _apply_template(db, t, body)
    _save(db, t, "template")
    return _template_out(t)


@router.put("/templates/{tid}")
def edit_template(tid: int, body: TemplateIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    t = db.get(TicketTemplate, tid)
    if t is None:
        raise HTTPException(404, "Template not found")
    _apply_template(db, t, body)
    _save(db, t, "template")
    return _template_out(t)


@router.delete("/templates/{tid}", status_code=204)
def delete_template(tid: int, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    t = db.get(TicketTemplate, tid)
    if t is None:
        raise HTTPException(404, "Template not found")
    db.delete(t)
    return Response(status_code=204)


@router.post("/templates/{tid}/run")
def run_template(tid: int, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    t = db.get(TicketTemplate, tid)
    if t is None:
        raise HTTPException(404, "Template not found")
    if not (t.title or "").strip():
        raise HTTPException(400, "Give the template a ticket title first.")
    inc = rules.open_from_template(db, t, datetime.now(timezone.utc))
    inc.created_by = user.id
    t.last_ticket_id = inc.id
    db.flush()
    rules.notify(db, inc, "created", user.id, f"New {TYPE_LABELS.get(inc.ticket_type, 'ticket').lower()}",
                 tk.public_base(None), inc.detail, to_requester=False)
    return {"id": inc.id}


class FieldIn(BaseModel):
    key: str = Field(min_length=1, max_length=40, pattern=r"^[a-z][a-z0-9_]*$")
    label: str = Field(min_length=1, max_length=80)
    kind: str = "text"
    options: str = Field(default="", max_length=2000)
    ticket_type: str = ""
    required: bool = False
    position: int = Field(default=0, ge=0, le=1000)


def _field_out(f: TicketField) -> dict:
    return {"id": f.id, "key": f.key, "label": f.label, "kind": f.kind, "ticket_type": f.ticket_type, "required": f.required,
            "position": f.position, "options": [o.strip() for o in f.options.split(",") if o.strip()]}


def _apply_field(f: TicketField, body: FieldIn) -> None:
    if body.kind not in FIELD_KINDS:
        raise HTTPException(400, f"Field type must be one of {', '.join(FIELD_KINDS)}")
    if body.ticket_type and body.ticket_type not in TICKET_TYPES:
        raise HTTPException(400, "Unknown type")
    opts = [o.strip() for o in body.options.split(",") if o.strip()]
    if body.kind == "select" and len(opts) < 2:
        raise HTTPException(400, "A list field needs at least two options (comma-separated).")
    f.key, f.label, f.kind, f.options = body.key, body.label.strip(), body.kind, ",".join(opts)
    f.ticket_type, f.required, f.position = body.ticket_type, body.required, body.position


@router.post("/fields", status_code=201)
def add_field(body: FieldIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    f = TicketField()
    _apply_field(f, body)
    _save(db, f, "field")
    return _field_out(f)


@router.put("/fields/{fid}")
def edit_field(fid: int, body: FieldIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    f = db.get(TicketField, fid)
    if f is None:
        raise HTTPException(404, "Field not found")
    _apply_field(f, body)
    _save(db, f, "field")
    return _field_out(f)


@router.delete("/fields/{fid}", status_code=204)
def delete_field(fid: int, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    f = db.get(TicketField, fid)
    if f is None:
        raise HTTPException(404, "Field not found")
    db.delete(f)
    return Response(status_code=204)


# ── report ───────────────────────────────────────────────────────────────────

def _minutes(a, b):
    a, b = tk.aware(a), tk.aware(b)
    return (b - a).total_seconds() / 60 if a and b else None


def _avg(vals):
    vals = [v for v in vals if v is not None]
    return round(sum(vals) / len(vals), 1) if vals else None


def _median(vals):
    vals = sorted(v for v in vals if v is not None)
    if not vals:
        return None
    m = len(vals) // 2
    return round(vals[m] if len(vals) % 2 else (vals[m - 1] + vals[m]) / 2, 1)


@router.get("/report")
def report(days: int = Query(30, ge=1, le=365), type: str | None = Query(None, alias="type"), source: str | None = None,
           db: Session = Depends(get_db), user: User = Depends(current_user)):
    now = datetime.now(timezone.utc)
    since = now - timedelta(days=days)
    q = _scoped(db, user, select(Incident).where(Incident.opened_at >= since))
    if type in TICKET_TYPES:
        q = q.where(Incident.ticket_type == type)
    if source == "people":
        q = q.where(Incident.source == "ticket")
    elif source == "monitoring":
        q = q.where(Incident.source != "ticket")
    rows = db.scalars(q).all()
    names = {u.id: u.username for u in db.scalars(select(User))}

    # Per day: opened, resolved (of the tickets opened in the window).
    per_day = defaultdict(lambda: {"opened": 0, "resolved": 0})
    for i in rows:
        per_day[tk.aware(i.opened_at).date().isoformat()]["opened"] += 1
        if i.resolved_at and tk.aware(i.resolved_at) >= since:
            per_day[tk.aware(i.resolved_at).date().isoformat()]["resolved"] += 1
    series = []
    for d in range(days, -1, -1):
        day = (now - timedelta(days=d)).date().isoformat()
        series.append({"day": day, **per_day.get(day, {"opened": 0, "resolved": 0})})

    def sla_pct(kind):
        has = [i for i in rows if (i.sla_response_due if kind == "response" else i.sla_resolve_due)]
        done = [i for i in has if (tk.responded_at(i) if kind == "response" else i.resolved_at) or kind in i.sla_breached]
        if not done:
            return None, 0
        ok = sum(1 for i in done if kind not in i.sla_breached)
        return round(ok * 100 / len(done), 1), len(done)

    resp_pct, resp_n = sla_pct("response")
    res_pct, res_n = sla_pct("resolve")
    resolved = [i for i in rows if i.resolved_at]
    by_assignee = defaultdict(lambda: {"assigned": 0, "resolved": 0, "open": 0, "resolve_minutes": []})
    for i in rows:
        a = by_assignee[names.get(i.assigned_to, "Unassigned") if i.assigned_to else "Unassigned"]
        a["assigned"] += 1
        if i.resolved_at:
            a["resolved"] += 1
            a["resolve_minutes"].append(_minutes(i.opened_at, i.resolved_at))
        else:
            a["open"] += 1
    by_type = []
    for t in TICKET_TYPES:
        ts = [i for i in rows if (i.ticket_type or "incident") == t]
        by_type.append({"type": t, "label": TYPE_LABELS[t], "opened": len(ts), "resolved": sum(1 for i in ts if i.resolved_at),
                        "median_response_minutes": _median(_minutes(i.opened_at, tk.responded_at(i)) for i in ts),
                        "median_resolve_minutes": _median(_minutes(i.opened_at, i.resolved_at) for i in ts)})
    rated = [i for i in rows if i.csat_score]
    teams = _teams(db)
    by_team = defaultdict(lambda: {"assigned": 0, "resolved": 0, "open": 0, "breached": 0})
    for i in rows:
        t = by_team[teams.get(i.team_id, "No team") if i.team_id else "No team"]
        t["assigned"] += 1
        t["resolved" if i.resolved_at else "open"] += 1
        t["breached"] += 1 if i.sla_breached else 0
    time_by = defaultdict(int)
    for i in rows:
        if i.time_spent:
            time_by[names.get(i.assigned_to, "Unassigned") if i.assigned_to else "Unassigned"] += i.time_spent
    return {
        "days": days, "total": len(rows), "resolved": len(resolved),
        "open_now": sum(1 for i in rows if i.status != "resolved"),
        "series": series,
        "by_type": by_type,
        "by_priority": [{"priority": s, "count": sum(1 for i in rows if i.severity == s)} for s in SEVERITIES],
        "by_status": [{"status": s, "label": tk.STATUS_LABELS[s], "count": c}
                      for s, c in Counter(tk.display_status(i) for i in rows).most_common()],
        "by_category": [{"category": c or "(none)", "count": n} for c, n in Counter(i.category for i in rows).most_common(15)],
        "by_assignee": sorted([{"assignee": k, "assigned": v["assigned"], "resolved": v["resolved"], "open": v["open"],
                                "median_resolve_minutes": _median(v["resolve_minutes"])} for k, v in by_assignee.items()],
                              key=lambda r: -r["assigned"]),
        "by_team": sorted([{"team": k, **v} for k, v in by_team.items()], key=lambda r: -r["assigned"]),
        "time": {"total_minutes": sum(i.time_spent or 0 for i in rows),
                 "by_assignee": sorted([{"assignee": k, "minutes": v} for k, v in time_by.items()], key=lambda r: -r["minutes"])},
        "sla": {"response_pct": resp_pct, "response_n": resp_n, "resolve_pct": res_pct, "resolve_n": res_n,
                "breached_open": sum(1 for i in rows if i.status != "resolved" and i.sla_breached)},
        "median_response_minutes": _median(_minutes(i.opened_at, tk.responded_at(i)) for i in rows),
        "median_resolve_minutes": _median(_minutes(i.opened_at, i.resolved_at) for i in resolved),
        "avg_resolve_minutes": _avg(_minutes(i.opened_at, i.resolved_at) for i in resolved),
        "csat": {"avg": _avg(i.csat_score for i in rated), "count": len(rated),
                 "sent": sum(1 for i in rows if i.csat_token),
                 "distribution": [sum(1 for i in rated if i.csat_score == s) for s in range(1, 6)],
                 "recent": [{"id": i.id, "title": i.title, "score": i.csat_score, "comment": i.csat_comment or "",
                             "at": _iso(i.csat_at)} for i in sorted(rated, key=lambda x: tk.aware(x.csat_at), reverse=True)[:10]]},
    }


# ── chart data ───────────────────────────────────────────────────────────────

@router.get("/stats")
def stats(days: int = Query(14, ge=1, le=365), type: str | None = Query(None, alias="type"), source: str | None = None,
          db: Session = Depends(get_db), user: User = Depends(current_user)):
    now = datetime.now(timezone.utc)
    start = (now - timedelta(days=days)).replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    q = _scoped(db, user, select(Incident.id, Incident.opened_at, Incident.resolved_at, Incident.ticket_type, Incident.severity,
                                 Incident.status, Incident.stage, Incident.team_id, Incident.sla_breached, Incident.sla_resolve_due,
                                 Incident.sla_response_due, Incident.sla_paused_at, Incident.first_response_at,
                                 Incident.acknowledged_at, Incident.source, Incident.assigned_to)
                .where(or_(Incident.resolved_at.is_(None), Incident.resolved_at >= start)))
    if type in TICKET_TYPES:
        q = q.where(Incident.ticket_type == type)
    if source == "people":
        q = q.where(Incident.source == "ticket")
    elif source == "monitoring":
        q = q.where(Incident.source != "ticket")
    rows = db.execute(q).all()
    day_list = [(start + timedelta(days=d)).date() for d in range(days)]
    idx = {d: n for n, d in enumerate(day_list)}
    opened = {t: [0] * days for t in TICKET_TYPES}
    resolved = [0] * days
    met, judged = [0] * days, [0] * days
    res_minutes: list[list[float]] = [[] for _ in range(days)]
    for r in rows:
        o, c = tk.aware(r.opened_at), tk.aware(r.resolved_at)
        if o and o.date() in idx:
            opened[r.ticket_type if r.ticket_type in opened else "incident"][idx[o.date()]] += 1
        if c and c.date() in idx:
            n = idx[c.date()]
            resolved[n] += 1
            res_minutes[n].append((c - o).total_seconds() / 60)
            if r.sla_resolve_due:
                judged[n] += 1
                met[n] += 0 if "resolve" in (r.sla_breached or "") else 1
    backlog = []
    for d in day_list:
        end = datetime.combine(d, datetime.max.time(), timezone.utc)
        end = min(end, now)
        backlog.append(sum(1 for r in rows if tk.aware(r.opened_at) <= end and (r.resolved_at is None or tk.aware(r.resolved_at) > end)))
    active = [r for r in rows if r.status != "resolved"]
    teams = _teams(db)
    soon = now + tk.DUE_SOON

    def sla_now(r):
        if r.sla_breached:
            return "breached"
        if r.sla_paused_at is not None:
            return "paused"
        due = [x for x in (tk.aware(r.sla_response_due) if not (r.first_response_at or r.acknowledged_at) else None,
                           tk.aware(r.sla_resolve_due)) if x]
        if not due:
            return "none"
        return "due_soon" if min(due) <= soon else "on_track"

    def status_of(r):
        return "new" if r.status == "open" else (r.stage or "open")

    return {
        "days": [d.isoformat() for d in day_list],
        "opened_by_type": {t: v for t, v in opened.items() if any(v)},
        "resolved": resolved,
        "backlog": backlog,
        "sla_met_pct": [round(m * 100 / j, 1) if j else None for m, j in zip(met, judged)],
        "median_resolve_hours": [round(_median(v) / 60, 1) if v else None for v in res_minutes],
        "active": {
            "total": len(active),
            "by_status": dict(Counter(status_of(r) for r in active)),
            "by_priority": dict(Counter(r.severity for r in active)),
            "by_type": dict(Counter(r.ticket_type or "incident" for r in active)),
            "by_team": dict(Counter(teams.get(r.team_id, "No team") if r.team_id else "No team" for r in active)),
            "by_sla": dict(Counter(sla_now(r) for r in active)),
            "unassigned": sum(1 for r in active if r.assigned_to is None),
            "people": sum(1 for r in active if r.source == "ticket"),
        },
    }


# ── satisfaction (public, by token) ──────────────────────────────────────────

def _by_token(db: Session, token: str) -> Incident:
    if not token or len(token) > 64:
        raise HTTPException(404, "This rating link isn't valid.")
    inc = db.scalars(select(Incident).where(Incident.csat_token == token)).first()
    if inc is None:
        raise HTTPException(404, "This rating link isn't valid (anymore).")
    return inc


@public_router.get("/csat/{token}")
def csat_get(token: str, db: Session = Depends(get_db)):
    inc = _by_token(db, token)
    return {"id": inc.id, "title": inc.title, "score": inc.csat_score, "comment": inc.csat_comment or ""}


@public_router.post("/csat/{token}")
def csat_post(token: str, body: CsatIn, db: Session = Depends(get_db)):
    inc = _by_token(db, token)
    first = inc.csat_score is None
    inc.csat_score, inc.csat_comment, inc.csat_at = body.score, body.comment.strip(), datetime.now(timezone.utc)
    db.add(IncidentEvent(incident_id=inc.id, at=inc.csat_at, kind="csat",
                         message=f"Requester rated {body.score}/5" + ("" if first else " (changed)") +
                                 (f": {inc.csat_comment}" if inc.csat_comment else "")))
    return {"ok": True}
