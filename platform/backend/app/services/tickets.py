"""
Ticketing on top of incidents (migration 0031).

Status shown to people (`display_status`):
  new          status "open": nobody has picked it up
  open         acknowledged, no stage
  in_progress  acknowledged, stage in_progress
  pending      acknowledged, stage pending   (waiting on the requester / a vendor: SLA clock paused)
  on_hold      acknowledged, stage on_hold   (SLA clock paused)
  resolved     status "resolved"
  closed       resolved and closed_at set (no more changes; reopening needs a new ticket)

The engine keeps using `status` exactly as before (anything not "resolved" is active),
so monitoring incidents, reminders and escalation are unchanged.

SLA: per priority (ticket_sla), a response target (first reply or acknowledgement) and
a resolution target, counted from when the ticket was opened: 24×7, or only within
business hours (Settings → General) for priorities marked so. Pending / on hold pause
the resolution clock: the due time moves later by the time spent paused.
`sla_cycle` (run by the engine) marks breaches once, logs them on the timeline and
notifies the escalation channels (or the primary ones when there are none). It also
closes tickets left resolved for `ticket_autoclose_days` (default 3; 0 = never).

Requester emails (status, replies, resolution with a satisfaction link) and staff
emails (assignee, watchers) are sent in the background; each send is logged on the
ticket's timeline.
"""
import json
import logging
import os
import secrets
import threading
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.incident import Incident, IncidentEvent, TicketSla, TicketWatcher, TYPE_LABELS
from app.services import app_settings as settings_store

log = logging.getLogger("tickets")

DISPLAY_STATUSES = ("new", "open", "in_progress", "pending", "on_hold", "resolved", "closed")
STATUS_LABELS = {"new": "New", "open": "Open", "in_progress": "In progress", "pending": "Pending", "on_hold": "On hold",
                 "resolved": "Resolved", "closed": "Closed"}
PAUSED = ("pending", "on_hold")
DUE_SOON = timedelta(hours=1)
AUTOCLOSE_KEY = "ticket_autoclose_days"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def aware(dt: datetime | None) -> datetime | None:
    return dt if dt is None or dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def display_status(i: Incident) -> str:
    if i.status == "resolved":
        return "closed" if i.closed_at else "resolved"
    if i.status == "open":
        return "new"
    return i.stage if i.stage in ("in_progress", "pending", "on_hold") else "open"


def event(db: Session, inc: Incident, kind: str, now: datetime, message: str = "", user_id: int | None = None) -> None:
    db.add(IncidentEvent(incident_id=inc.id, at=now, kind=kind, message=message, user_id=user_id))


# ── business hours ───────────────────────────────────────────────────────────

HOURS_KEY = "ticket_business_hours"
DEFAULT_HOURS = {"enabled": False, "tz": "Asia/Kolkata", "days": [0, 1, 2, 3, 4], "start": "09:00", "end": "18:00",
                 "holidays": []}


def hours(db: Session) -> dict:
    try:
        saved = json.loads(settings_store.get(db, HOURS_KEY, "") or "{}")
    except ValueError:
        saved = {}
    return {**DEFAULT_HOURS, **(saved if isinstance(saved, dict) else {})}


def _hm(v: str) -> time:
    h, m = (int(x) for x in str(v).split(":"))
    return time(h, m)


def _zone(cal: dict):
    try:
        return ZoneInfo(cal.get("tz") or "UTC")
    except Exception:
        return timezone.utc


def _windows(cal: dict, start: datetime):
    """Working periods (open, close) from the day of `start` on, in the calendar's zone."""
    tz = _zone(cal)
    days, holidays = set(cal.get("days") or []), set(cal.get("holidays") or [])
    t0, t1 = _hm(cal.get("start", "09:00")), _hm(cal.get("end", "18:00"))
    day: date = start.astimezone(tz).date()
    for _ in range(800):
        if day.weekday() in days and day.isoformat() not in holidays:
            yield datetime.combine(day, t0, tz), datetime.combine(day, t1, tz)
        day += timedelta(days=1)


def calendar_usable(cal: dict | None) -> bool:
    try:
        return bool(cal and cal.get("enabled") and cal.get("days") and _hm(cal["start"]) < _hm(cal["end"]))
    except (KeyError, ValueError):
        return False


def add_business(start: datetime, minutes: float, cal: dict) -> datetime:
    """`minutes` of working time after `start`."""
    left = timedelta(minutes=minutes)
    for o, c in _windows(cal, start):
        if c <= start:
            continue
        t = max(o, start)
        if t + left <= c:
            return (t + left).astimezone(timezone.utc)
        left -= c - t
    return start + timedelta(minutes=minutes)


def business_minutes(a: datetime, b: datetime, cal: dict) -> float:
    """Working minutes between a and b."""
    total = timedelta(0)
    for o, c in _windows(cal, a):
        if o >= b:
            break
        lo, hi = max(o, a), min(c, b)
        if hi > lo:
            total += hi - lo
    return total.total_seconds() / 60


def calendar_for(db: Session, priority: str) -> dict | None:
    """The business-hours calendar if this priority's SLA counts working time only."""
    row = db.get(TicketSla, priority)
    if row is None or not row.business_hours:
        return None
    cal = hours(db)
    return cal if calendar_usable(cal) else None


def _due(start: datetime, minutes: int | None, cal: dict | None) -> datetime | None:
    if not minutes:
        return None
    return add_business(start, minutes, cal) if cal else start + timedelta(minutes=minutes)


# ── SLA ──────────────────────────────────────────────────────────────────────

def targets(db: Session) -> dict[str, tuple[int | None, int | None]]:
    return {r.priority: (r.response_minutes, r.resolve_minutes) for r in db.scalars(select(TicketSla))}


def apply_sla(db: Session, inc: Incident, now: datetime | None = None, table: dict | None = None) -> None:
    """Set the due times from the ticket's priority (on creation)."""
    t = (table if table is not None else targets(db)).get(inc.severity)
    opened = aware(inc.opened_at) or now or utcnow()
    resp, res = t if t else (None, None)
    cal = calendar_for(db, inc.severity) if (resp or res) else None
    inc.sla_response_due = _due(opened, resp, cal)
    inc.sla_resolve_due = _due(opened, res, cal)


def reprioritise(db: Session, inc: Incident, old: str) -> None:
    """Priority changed: new targets from the opening time, keeping time already added by pauses."""
    table = targets(db)
    opened = aware(inc.opened_at)
    old_t, new_t = table.get(old, (None, None)), table.get(inc.severity, (None, None))
    old_cal, cal = calendar_for(db, old), calendar_for(db, inc.severity)
    shift = timedelta(0)
    if inc.sla_resolve_due and old_t[1]:
        shift = max(timedelta(0), aware(inc.sla_resolve_due) - _due(opened, old_t[1], old_cal))
    inc.sla_response_due = _due(opened, new_t[0], cal)
    inc.sla_resolve_due = _due(opened, new_t[1], cal) + shift if new_t[1] else None
    # A breach under the old target stays recorded only if it still holds.
    now = utcnow()
    kept = [k for k in inc.sla_breached.split(",") if k and (
        (k == "response" and inc.sla_response_due and responded_at(inc) is None and now > aware(inc.sla_response_due)) or
        (k == "resolve" and inc.sla_resolve_due and now > aware(inc.sla_resolve_due)))]
    inc.sla_breached = ",".join(kept)


def responded_at(inc: Incident) -> datetime | None:
    return aware(inc.first_response_at) or aware(inc.acknowledged_at)


def pause(inc: Incident, now: datetime) -> None:
    if inc.sla_paused_at is None:
        inc.sla_paused_at = now


def resume(inc: Incident, now: datetime, cal: dict | None = None) -> None:
    if inc.sla_paused_at is not None:
        if inc.sla_resolve_due is not None:
            if cal:      # working time spent paused moves the due time by as much working time
                inc.sla_resolve_due = add_business(aware(inc.sla_resolve_due), business_minutes(aware(inc.sla_paused_at), now, cal), cal)
            else:
                inc.sla_resolve_due = aware(inc.sla_resolve_due) + (now - aware(inc.sla_paused_at))
        inc.sla_paused_at = None


def sla_state(inc: Incident, now: datetime | None = None) -> dict:
    """What the ticket page shows for each target: due, met / breached / running, minutes left."""
    now = now or utcnow()

    def one(due, done_at, paused=False):
        due = aware(due)
        if due is None:
            return None
        if done_at is not None:
            return {"due": due.isoformat(), "state": "met" if done_at <= due else "breached", "minutes_left": None}
        if paused:
            left = (due - aware(inc.sla_paused_at)).total_seconds() / 60
            return {"due": due.isoformat(), "state": "paused", "minutes_left": round(left, 1)}
        left = (due - now).total_seconds() / 60
        state = "breached" if left < 0 else "due_soon" if left <= DUE_SOON.total_seconds() / 60 else "running"
        return {"due": due.isoformat(), "state": state, "minutes_left": round(left, 1)}

    return {"response": one(inc.sla_response_due, responded_at(inc)),
            "resolve": one(inc.sla_resolve_due, aware(inc.resolved_at), inc.sla_paused_at is not None),
            "breached": [k for k in inc.sla_breached.split(",") if k]}


@dataclass
class Breach:
    incident_id: int
    kind: str                     # response | resolve


def sla_cycle(db: Session, now: datetime) -> list[Breach]:
    """Mark new breaches (once each) and auto-close old resolved tickets. Returns the breaches to notify."""
    out: list[Breach] = []
    active = db.scalars(select(Incident).where(Incident.status != "resolved",
                                               (Incident.sla_response_due.is_not(None)) | (Incident.sla_resolve_due.is_not(None)))).all()
    for inc in active:
        had = [k for k in inc.sla_breached.split(",") if k]
        new = []
        if "response" not in had and inc.sla_response_due and responded_at(inc) is None and now > aware(inc.sla_response_due):
            new.append("response")
        if "resolve" not in had and inc.sla_resolve_due and inc.sla_paused_at is None and now > aware(inc.sla_resolve_due):
            new.append("resolve")
        for k in new:
            event(db, inc, "sla_breached", now,
                  "No response within the response target." if k == "response" else "Not resolved within the resolution target.")
            out.append(Breach(inc.id, k))
        if new:
            inc.sla_breached = ",".join(had + new)
    try:
        days = int(settings_store.get(db, AUTOCLOSE_KEY, "3") or 0)
    except ValueError:
        days = 3
    if days > 0:
        for inc in db.scalars(select(Incident).where(Incident.status == "resolved", Incident.closed_at.is_(None),
                                                     Incident.resolved_at < now - timedelta(days=days)).limit(500)):
            inc.closed_at = now
            event(db, inc, "closed", now, f"Closed automatically {days} day{'s' if days != 1 else ''} after it was resolved.")
    return out


# ── workflow ─────────────────────────────────────────────────────────────────

class WorkflowError(ValueError):
    pass


def acknowledge(inc: Incident, user_id: int, now: datetime) -> None:
    inc.status, inc.acknowledged_at, inc.acknowledged_by = "acknowledged", now, user_id
    if inc.assigned_to is None:
        inc.assigned_to = user_id
    if inc.first_response_at is None:
        inc.first_response_at = now


def mark_resolved(db: Session, inc: Incident, now: datetime, note: str, user_id: int | None) -> None:
    resume(inc, now, calendar_for(db, inc.severity))     # business-hours SLA: paused time counts in working hours
    inc.stage = None
    inc.status, inc.resolved_at, inc.resolved_by, inc.resolution = "resolved", now, user_id, note
    if inc.requester_email and not inc.csat_token:
        inc.csat_token = secrets.token_urlsafe(24)
    event(db, inc, "resolved", now, note, user_id)


def set_status(db: Session, inc: Incident, target: str, user_id: int, now: datetime, note: str = "") -> str:
    """Move a ticket to a display status. Returns the event message."""
    current = display_status(inc)
    if target not in DISPLAY_STATUSES or target == "new":
        raise WorkflowError("Pick a status: open, in progress, pending, on hold, resolved or closed.")
    if current == "closed":
        raise WorkflowError("This ticket is closed. Create a new ticket (and link it) instead.")
    if target == current:
        raise WorkflowError(f"The ticket is already {STATUS_LABELS[target].lower()}.")
    if inc.ticket_type == "change" and target == "in_progress" and inc.approval != "approved":
        raise WorkflowError("This change needs approval before work starts.")
    if target == "closed":
        if inc.status != "resolved":
            mark_resolved(db, inc, now, note or "Resolved and closed.", user_id)
        inc.closed_at = now
        return "Closed." + (f" {note}" if note else "")
    if target == "resolved":
        mark_resolved(db, inc, now, note or "Resolved.", user_id)
        return ""
    # open / in_progress / pending / on_hold
    if inc.status == "resolved":
        if inc.created_by is None:
            raise WorkflowError("Monitoring incidents reopen by themselves if the problem comes back.")
        inc.status, inc.resolved_at, inc.resolved_by, inc.resolution, inc.closed_at = "acknowledged", None, None, None, None
    elif inc.status == "open":
        acknowledge(inc, user_id, now)
    inc.stage = None if target == "open" else target
    if target in PAUSED:
        pause(inc, now)
    else:
        resume(inc, now, calendar_for(db, inc.severity))
    return f"Status: {STATUS_LABELS[current]} → {STATUS_LABELS[target]}." + (f" {note}" if note else "")


# ── email ────────────────────────────────────────────────────────────────────

def public_base(request=None) -> str:
    """Where links in emails point: PLATFORM_PUBLIC_URL, else the address the browser used."""
    env = os.getenv("PLATFORM_PUBLIC_URL", "").rstrip("/")
    if env or request is None:
        return env
    origin = request.headers.get("origin")
    if origin and origin != "null":
        return origin.rstrip("/")
    host = request.headers.get("x-forwarded-host") or request.headers.get("host", "")
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme
    return f"{proto}://{host}" if host else ""


def ref(inc: Incident) -> str:
    return f"[#{inc.id}] {inc.title}"


def requester_text(inc: Incident, what: str, base: str, message: str = "") -> tuple[str, str]:
    """(subject, body) for an email to the requester."""
    hello = f"Hello {inc.requester_name}," if inc.requester_name else "Hello,"
    lines = [hello, "", what]
    if message:
        lines += ["", message]
    lines += ["", f"Ticket: #{inc.id} {inc.title}", f"Type: {TYPE_LABELS.get(inc.ticket_type, inc.ticket_type)}",
              f"Status: {STATUS_LABELS[display_status(inc)]}"]
    if inc.status == "resolved" and inc.csat_token and inc.csat_score is None and base:
        lines += ["", "How did we do? Rate this ticket (one click, no login):", f"{base}/csat/{inc.csat_token}"]
    lines += ["", "Please quote the ticket number if you contact us about it.", "", "IT support"]
    return f"{ref(inc)}: {what}", "\n".join(lines)


def staff_emails(db: Session, inc: Incident, exclude: int | None) -> list[str]:
    from app.models.user import User  # noqa: PLC0415
    ids = {w.user_id for w in db.scalars(select(TicketWatcher).where(TicketWatcher.incident_id == inc.id))}
    if inc.assigned_to:
        ids.add(inc.assigned_to)
    ids.discard(exclude)
    if not ids:
        return []
    return [u.email for u in db.scalars(select(User).where(User.id.in_(ids), User.is_active.is_(True))) if u.email and "@" in u.email]


def send_later(incident_id: int, to: list[str], subject: str, body: str, label: str) -> None:
    """Send in the background (SMTP can take seconds) and log the result on the ticket."""
    to = [t for t in dict.fromkeys(a.strip() for a in to) if t]
    if not to:
        return

    def run():
        from app.core.db import session_factory  # noqa: PLC0415
        from app.services import notify  # noqa: PLC0415
        try:
            with session_factory() as db:
                err = notify.send_plain_email(notify.smtp_settings(db), to, subject, body)
                inc = db.get(Incident, incident_id)
                if inc is not None:
                    event(db, inc, "emailed" if err is None else "email_failed", utcnow(),
                          f"{label} → {', '.join(to)}" + (f": {err}" if err else ""))
                db.commit()
        except Exception:  # never let a mail problem surface in the request
            log.exception("Ticket email failed")

    if os.getenv("TICKET_EMAIL_SYNC") == "1":       # tests
        run()
    else:
        threading.Thread(target=run, name="ticket-email", daemon=True).start()


def email_requester(inc: Incident, what: str, base: str, message: str = "") -> None:
    if inc.requester_email:
        subject, body = requester_text(inc, what, base, message)
        send_later(inc.id, [inc.requester_email], subject, body, "Requester")


def email_staff(db: Session, inc: Incident, actor: int | None, what: str, base: str, message: str = "") -> None:
    to = staff_emails(db, inc, actor)
    if to:
        body = "\n".join([what, *([""] + [message] if message else []), "",
                          f"Ticket: #{inc.id} {inc.title}", f"Status: {STATUS_LABELS[display_status(inc)]}",
                          *([f"{base}/incidents/{inc.id}"] if base else [])])
        send_later(inc.id, to, f"{ref(inc)}: {what}", body, "Team")
