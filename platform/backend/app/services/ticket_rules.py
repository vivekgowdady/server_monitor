"""
Ticketing, part 2 (migration 0033): who a ticket goes to and who hears about it.

  routing       teams (members, lead, mailbox) and assignment rules: the first enabled
                rule that matches a new ticket sets its team and/or person; a team then
                picks a member round-robin or least-busy (or leaves it to the team)
  notifications per event (created, assigned, status, reply, note, resolved, reopened,
                approval, sla_breach) a list of recipient tokens:
                  requester  assignee  team  team_lead  watchers  creator
                  role:<role>  team:<id>  user:<id>  email:<address>
                internal notes never go to the requester
  escalations   response / resolve: fire `offset_minutes` from the SLA due time
                (negative = a warning before it); idle: nothing happened on the ticket
                for that long (a reminder, repeated after each new period of silence).
                Each can email recipients, move the ticket to another team and raise
                its priority one step
  templates     prefill new tickets (fields, custom values, a task checklist); with a
                repeat they open a ticket by themselves (recurring tickets)
  custom fields per type: text, number, select, date, checkbox; optionally required
"""
import json
import logging
import re
import uuid
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.access import ROLES
from app.models.incident import (ESCALATION_TRIGGERS, FIELD_KINDS, NOTIFY_DEFAULTS, NOTIFY_EVENTS, PRIORITIES, TYPE_LABELS,
                                 Incident, IncidentEvent, TicketAssignRule, TicketEscalation, TicketEscalationHit, TicketField,
                                 TicketNotifyRule, TicketTask, TicketTeam, TicketTeamMember, TicketTemplate, TicketWatcher)
from app.models.user import User
from app.services import tickets as tk

log = logging.getLogger("tickets")

FIXED_TOKENS = ("requester", "assignee", "team", "team_lead", "watchers", "creator")
TOKEN_LABELS = {"requester": "Requester", "assignee": "Assignee", "team": "Assigned team", "team_lead": "Team lead",
                "watchers": "Watchers", "creator": "Who created it"}
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
QUIET_KINDS = ("escalated", "emailed", "email_failed", "sla_breached", "notified", "reminder", "escalation", "csat")


class RuleError(ValueError):
    pass


# ── recipients ───────────────────────────────────────────────────────────────

def clean_recipients(tokens) -> list[str]:
    out = []
    for t in tokens or []:
        t = str(t).strip()
        if not t:
            continue
        kind, _, val = t.partition(":")
        if t in FIXED_TOKENS:
            pass
        elif kind == "role" and val in ROLES:
            pass
        elif kind in ("team", "user") and val.isdigit():
            pass
        elif kind == "email" and EMAIL_RE.match(val):
            t = f"email:{val.lower()}"
        else:
            raise RuleError(f"Unknown recipient '{t}'.")
        if t not in out:
            out.append(t)
    return out[:40]


def team_member_ids(db: Session, team_id: int | None) -> list[int]:
    if not team_id:
        return []
    ids = [m.user_id for m in db.scalars(select(TicketTeamMember).where(TicketTeamMember.team_id == team_id))]
    if not ids:
        return []
    return [u.id for u in db.scalars(select(User).where(User.id.in_(ids), User.is_active.is_(True)).order_by(User.id))]


def resolve_recipients(db: Session, inc: Incident, tokens: list[str], exclude: int | None = None) -> list[str]:
    """Staff email addresses for the tokens (the requester is handled separately)."""
    ids: set[int] = set()
    extra: list[str] = []

    def team(team_id):
        t = db.get(TicketTeam, team_id) if team_id else None
        if t is None:
            return
        ids.update(team_member_ids(db, t.id))
        if t.email:
            extra.append(t.email)

    for tok in tokens:
        kind, _, val = tok.partition(":")
        if tok == "assignee" and inc.assigned_to:
            ids.add(inc.assigned_to)
        elif tok == "team":
            team(inc.team_id)
        elif tok == "team_lead" and inc.team_id:
            t = db.get(TicketTeam, inc.team_id)
            if t is not None and t.lead_id:
                ids.add(t.lead_id)
        elif tok == "watchers":
            ids.update(w.user_id for w in db.scalars(select(TicketWatcher).where(TicketWatcher.incident_id == inc.id)))
        elif tok == "creator" and inc.created_by:
            ids.add(inc.created_by)
        elif kind == "role":
            ids.update(u.id for u in db.scalars(select(User).where(User.role == val, User.is_active.is_(True))))
        elif kind == "team" and val.isdigit():
            team(int(val))
        elif kind == "user" and val.isdigit():
            ids.add(int(val))
        elif kind == "email":
            extra.append(val)
    ids.discard(exclude)
    emails = [u.email for u in db.scalars(select(User).where(User.id.in_(ids or {0}), User.is_active.is_(True)))
              if u.email and "@" in u.email]
    if exclude:
        me = db.get(User, exclude)
        extra = [e for e in extra if not (me and me.email and e.lower() == me.email.lower())]
    seen, out = set(), []
    for e in emails + extra:
        if e.lower() not in seen and e.lower() != (inc.requester_email or "").lower():
            seen.add(e.lower())
            out.append(e)
    return out


def notify_rules(db: Session) -> dict[str, dict]:
    saved = {r.event: r for r in db.scalars(select(TicketNotifyRule))}
    out = {}
    for e in NOTIFY_EVENTS:
        r = saved.get(e)
        if r is None:
            out[e] = {"recipients": list(NOTIFY_DEFAULTS[e]), "enabled": True}
        else:
            try:
                rec = json.loads(r.recipients or "[]")
            except ValueError:
                rec = []
            out[e] = {"recipients": rec if isinstance(rec, list) else [], "enabled": r.enabled}
    return out


def staff_body(inc: Incident, what: str, base: str, message: str = "") -> str:
    lines = [what]
    if message:
        lines += ["", message]
    lines += ["", f"Ticket: #{inc.id} {inc.title}", f"Type: {TYPE_LABELS.get(inc.ticket_type or 'incident')}",
              f"Priority: {inc.severity}", f"Status: {tk.STATUS_LABELS[tk.display_status(inc)]}"]
    if base:
        lines.append(f"{base}/incidents/{inc.id}")
    return "\n".join(lines)


def notify(db: Session, inc: Incident, event: str, actor: int | None, what: str, base: str, message: str = "",
           requester_what: str | None = None, to_requester: bool = True) -> None:
    """Email everyone the notification matrix lists for this event."""
    rule = notify_rules(db).get(event)
    if not rule or not rule["enabled"]:
        return
    tokens = rule["recipients"]
    if "requester" in tokens and to_requester and event != "note":
        tk.email_requester(inc, requester_what or what, base, message)
    staff = resolve_recipients(db, inc, [t for t in tokens if t != "requester"], actor)
    if staff:
        tk.send_later(inc.id, staff, f"{tk.ref(inc)}: {what}", staff_body(inc, what, base, message), f"Team ({event})")


# ── routing ──────────────────────────────────────────────────────────────────

def _rule_matches(r: TicketAssignRule, inc: Incident) -> bool:
    if r.match_type and r.match_type != (inc.ticket_type or "incident"):
        return False
    if r.match_category and r.match_category.lower() != (inc.category or "").lower():
        return False
    if r.match_priority and r.match_priority != inc.severity:
        return False
    if r.match_source:
        people = inc.source == "ticket"
        if r.match_source == "people" and not people:
            return False
        if r.match_source == "monitoring" and people:
            return False
        if r.match_source not in ("people", "monitoring") and r.match_source != inc.source:
            return False
    if r.match_keyword:
        words = [w.strip().lower() for w in r.match_keyword.split(",") if w.strip()]
        text_ = f"{inc.title}\n{inc.detail or ''}".lower()
        if words and not any(w in text_ for w in words):
            return False
    return True


def active_load(db: Session, user_ids: list[int]) -> dict[int, int]:
    rows = db.execute(select(Incident.assigned_to, func.count()).where(Incident.assigned_to.in_(user_ids or [0]),
                                                                       Incident.status != "resolved")
                      .group_by(Incident.assigned_to)).all()
    load = {uid: 0 for uid in user_ids}
    load.update({uid: n for uid, n in rows})
    return load


def pick_member(db: Session, team: TicketTeam) -> int | None:
    members = team_member_ids(db, team.id)
    if not members or team.assign_mode not in ("round_robin", "least_busy"):
        return None
    if team.assign_mode == "least_busy":
        load = active_load(db, members)
        return min(members, key=lambda u: (load[u], u))
    after = [u for u in members if team.last_assigned_id is not None and u > team.last_assigned_id]
    choice = after[0] if after else members[0]
    team.last_assigned_id = choice
    return choice


def _active_user(db: Session, uid: int | None) -> int | None:
    if not uid:
        return None
    u = db.get(User, uid)
    return u.id if u is not None and u.is_active else None


def route(db: Session, inc: Incident) -> str:
    """Fill in team / assignee from the assignment rules and the team's mode. Returns what happened ('' = nothing)."""
    said = []
    if not (inc.team_id and inc.assigned_to):
        for r in db.scalars(select(TicketAssignRule).where(TicketAssignRule.enabled.is_(True))
                            .order_by(TicketAssignRule.position, TicketAssignRule.id)):
            if not _rule_matches(r, inc):
                continue
            if r.team_id and not inc.team_id and db.get(TicketTeam, r.team_id) is not None:
                inc.team_id = r.team_id
            if r.assignee_id and not inc.assigned_to and _active_user(db, r.assignee_id):
                inc.assigned_to = r.assignee_id
            said.append(f"rule '{r.name}'")
            break
    if inc.team_id and not inc.assigned_to:
        team = db.get(TicketTeam, inc.team_id)
        if team is not None:
            pick = pick_member(db, team)
            if pick:
                inc.assigned_to = pick
                said.append(f"{team.name} {'round-robin' if team.assign_mode == 'round_robin' else 'least busy'}")
    return ", ".join(said)


def describe_owner(db: Session, inc: Incident) -> str:
    parts = []
    if inc.team_id:
        t = db.get(TicketTeam, inc.team_id)
        if t is not None:
            parts.append(f"team {t.name}")
    if inc.assigned_to:
        u = db.get(User, inc.assigned_to)
        if u is not None:
            parts.append(u.username)
    return " / ".join(parts)


# ── custom fields ────────────────────────────────────────────────────────────

def fields_for(db: Session, ticket_type: str) -> list[TicketField]:
    return [f for f in db.scalars(select(TicketField).order_by(TicketField.position, TicketField.id))
            if not f.ticket_type or f.ticket_type == ticket_type]


def clean_custom(db: Session, ticket_type: str, values: dict | None, current: dict | None = None,
                 check_required: bool = True) -> dict:
    """Validated custom values for a ticket of this type (unknown keys dropped)."""
    values = values or {}
    out = dict(current or {})
    for f in fields_for(db, ticket_type):
        if f.key not in values:
            continue
        v = values[f.key]
        if v in (None, ""):
            out.pop(f.key, None)
            continue
        if f.kind == "number":
            try:
                v = float(v)
                v = int(v) if v.is_integer() else v
            except (TypeError, ValueError):
                raise RuleError(f"{f.label} must be a number.") from None
        elif f.kind == "checkbox":
            v = bool(v) and str(v).lower() not in ("false", "0", "no")
        elif f.kind == "date":
            v = str(v)[:10]
            try:
                datetime.strptime(v, "%Y-%m-%d")
            except ValueError:
                raise RuleError(f"{f.label} must be a date.") from None
        elif f.kind == "select":
            opts = [o.strip() for o in f.options.split(",") if o.strip()]
            v = str(v).strip()
            if v not in opts:
                raise RuleError(f"{f.label}: pick one of {', '.join(opts)}.")
        else:
            v = str(v).strip()[:2000]
        out[f.key] = v
    if check_required:
        missing = [f.label for f in fields_for(db, ticket_type) if f.required and out.get(f.key) in (None, "", False)
                   and f.kind != "checkbox"]
        if missing:
            raise RuleError(f"Fill in: {', '.join(missing)}.")
    return out


def custom_of(inc) -> dict:
    try:
        v = json.loads(inc.custom or "{}")
    except (TypeError, ValueError):
        return {}
    return v if isinstance(v, dict) else {}


# ── opening tickets (form, templates, recurring) ─────────────────────────────

def add_tasks(db: Session, inc: Incident, titles: list[str]) -> None:
    for n, title in enumerate(t for t in titles if str(t).strip()):
        db.add(TicketTask(incident_id=inc.id, title=str(title).strip()[:300], position=n))


def template_tasks(t: TicketTemplate) -> list[str]:
    try:
        v = json.loads(t.tasks or "[]")
    except ValueError:
        return []
    return [str(x) for x in v if str(x).strip()] if isinstance(v, list) else []


def open_from_template(db: Session, t: TicketTemplate, now: datetime) -> Incident:
    """A recurring template's ticket (created in the name of whoever set the template up)."""
    title = (t.title or t.name).replace("{date}", now.strftime("%d %b %Y"))
    inc = Incident(key=f"ticket:{uuid.uuid4().hex}", rule="ticket", source="ticket", severity=t.severity or "medium",
                   status="open", title=title[:300], detail=t.detail or "", opened_at=now, last_seen_at=now,
                   ticket_type=t.ticket_type or "service_request", category=t.category or "", tags=t.tags or "",
                   requester_name="", requester_email="", created_by=t.created_by, team_id=t.team_id,
                   assigned_to=_active_user(db, t.assignee_id), custom=t.custom or "{}", time_spent=0,
                   approval="pending" if t.ticket_type == "change" else "", sla_breached="", root_cause="", workaround="")
    how = route(db, inc)
    tk.apply_sla(db, inc, now)
    db.add(inc)
    db.flush()
    owner = describe_owner(db, inc)
    db.add(IncidentEvent(incident_id=inc.id, at=now, kind="opened", user_id=None,
                         message=f"Opened by the recurring template '{t.name}' ({t.repeat})."
                                 + (f" Assigned to {owner}" + (f" ({how})." if how else ".") if owner else "")))
    add_tasks(db, inc, template_tasks(t))
    return inc


def advance(dt: datetime, repeat: str) -> datetime:
    if repeat == "daily":
        return dt + timedelta(days=1)
    if repeat == "weekly":
        return dt + timedelta(weeks=1)
    from app.services.automation import _add_months  # noqa: PLC0415
    return _add_months(dt, 1)


def template_cycle(db: Session, now: datetime, base: str = "") -> list[int]:
    """Open tickets for recurring templates that are due. Returns the new ticket ids."""
    out = []
    for t in db.scalars(select(TicketTemplate).where(TicketTemplate.repeat != "none", TicketTemplate.next_run_at.is_not(None),
                                                     TicketTemplate.next_run_at <= now)).all():
        try:
            with db.begin_nested():
                inc = open_from_template(db, t, now)
        except Exception:
            log.exception("recurring ticket '%s' failed", t.name)
            inc = None
        nxt = tk.aware(t.next_run_at)
        while nxt <= now:                              # missed runs are not replayed
            nxt = advance(nxt, t.repeat)
        t.next_run_at = nxt
        if inc is not None:
            t.last_ticket_id = inc.id
            out.append(inc.id)
            notify(db, inc, "created", None, f"New {TYPE_LABELS.get(inc.ticket_type, 'ticket').lower()} (recurring)",
                   base, inc.detail, to_requester=False)
    return out


# ── escalations & reminders ──────────────────────────────────────────────────

def _last_activity(db: Session, ids: list[int]) -> dict[int, datetime]:
    if not ids:
        return {}
    rows = db.execute(select(IncidentEvent.incident_id, func.max(IncidentEvent.at))
                      .where(IncidentEvent.incident_id.in_(ids), IncidentEvent.kind.not_in(QUIET_KINDS))
                      .group_by(IncidentEvent.incident_id)).all()
    return {i: tk.aware(at) for i, at in rows}


def _fire_at(e: TicketEscalation, inc: Incident, last: datetime | None) -> datetime | None:
    off = timedelta(minutes=e.offset_minutes or 0)
    if e.trigger == "response":
        if tk.responded_at(inc) is not None or inc.sla_response_due is None:
            return None
        return tk.aware(inc.sla_response_due) + off
    if e.trigger == "resolve":
        if inc.sla_paused_at is not None or inc.sla_resolve_due is None:
            return None
        return tk.aware(inc.sla_resolve_due) + off
    return (last or tk.aware(inc.opened_at)) + timedelta(minutes=max(e.offset_minutes or 0, 5))


def escalation_text(e: TicketEscalation) -> str:
    m = abs(e.offset_minutes or 0)
    span = f"{m // 60} h {m % 60} min" if m >= 60 else f"{m} min"
    if e.trigger == "idle":
        return f"No activity for {span}."
    target = "response" if e.trigger == "response" else "resolution"
    if not e.offset_minutes:
        return f"The {target} target was just missed."
    return f"The {target} target is due in {span}." if e.offset_minutes < 0 else f"The {target} target was missed {span} ago."


def escalation_cycle(db: Session, now: datetime, base: str = "") -> int:
    """Run due escalations / reminders. Returns how many fired."""
    escs = db.scalars(select(TicketEscalation).where(TicketEscalation.enabled.is_(True))).all()
    if not escs:
        return 0
    active = db.scalars(select(Incident).where(Incident.status != "resolved", Incident.merged_into.is_(None))).all()
    if not active:
        return 0
    ids = [i.id for i in active]
    hits = {(h.incident_id, h.escalation_id): h for h in db.scalars(select(TicketEscalationHit)
                                                                     .where(TicketEscalationHit.incident_id.in_(ids)))}
    last = _last_activity(db, ids) if any(e.trigger == "idle" for e in escs) else {}
    fired = 0
    for inc in active:
        for e in escs:
            if e.match_priority and e.match_priority != inc.severity:
                continue
            if e.match_type and e.match_type != (inc.ticket_type or "incident"):
                continue
            hit = hits.get((inc.id, e.id))
            act = last.get(inc.id) or tk.aware(inc.opened_at)
            if hit is not None and (e.trigger != "idle" or tk.aware(hit.at) >= act):
                continue
            at = _fire_at(e, inc, act)
            if at is None or now < at:
                continue
            _fire(db, inc, e, now, base)
            if hit is None:
                hits[(inc.id, e.id)] = h = TicketEscalationHit(incident_id=inc.id, escalation_id=e.id, at=now)
                db.add(h)
            else:
                hit.at = now
            fired += 1
    return fired


def _fire(db: Session, inc: Incident, e: TicketEscalation, now: datetime, base: str) -> None:
    why = escalation_text(e)
    did = []
    if e.raise_priority and inc.severity in PRIORITIES and PRIORITIES.index(inc.severity) > 0:
        old = inc.severity
        inc.severity = PRIORITIES[PRIORITIES.index(old) - 1]
        tk.reprioritise(db, inc, old)
        did.append(f"priority {old} → {inc.severity}")
    if e.reassign_team_id and e.reassign_team_id != inc.team_id:
        team = db.get(TicketTeam, e.reassign_team_id)
        if team is not None:
            inc.team_id = team.id
            pick = pick_member(db, team)
            inc.assigned_to = pick if pick else inc.assigned_to
            did.append(f"moved to team {team.name}" + (f", assigned to {db.get(User, pick).username}" if pick else ""))
    msg = f"{e.name}: {why}" + (f" ({'; '.join(did)})" if did else "")
    db.add(IncidentEvent(incident_id=inc.id, at=now, kind="escalated", user_id=None, message=msg))
    try:
        tokens = json.loads(e.recipients or "[]")
    except ValueError:
        tokens = []
    staff = resolve_recipients(db, inc, [t for t in tokens if t != "requester"])
    if staff:
        label = "Reminder" if e.trigger == "idle" else "Escalation"
        tk.send_later(inc.id, staff, f"{tk.ref(inc)}: {label}: {e.name}", staff_body(inc, msg, base), label)


def validate_escalation(trigger: str) -> None:
    if trigger not in ESCALATION_TRIGGERS:
        raise RuleError("Trigger must be response, resolve or idle.")


def validate_field_kind(kind: str) -> None:
    if kind not in FIELD_KINDS:
        raise RuleError(f"Field type must be one of {', '.join(FIELD_KINDS)}.")
