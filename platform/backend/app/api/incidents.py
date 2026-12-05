"""
Incidents API (M1).

  GET  /api/incidents                 list (?status=active|open|acknowledged|resolved|all &severity &source &q)
  GET  /api/incidents/summary         counts, MTTA / MTTR (30 days)
  GET  /api/incidents/assignees       users an incident can be assigned to
  GET  /api/incidents/{id}            incident + timeline + deliveries
  POST /api/incidents/{id}/ack
  POST /api/incidents/{id}/assign     {user_id | null}
  POST /api/incidents/{id}/note       {message}
  POST /api/incidents/{id}/resolve    {note}

Visibility follows the rest of the app: server incidents need the Servers
permission and access to that server, DVR incidents the DVR permission and
access to that hospital, DB Monitor incidents the DB Monitor permission.
Anyone who can see an incident can work on it.
"""
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import and_, case, false, func, or_, select, text
from sqlalchemy.orm import Session

from app.api.deps import current_user
from app.core.access import require_actor
from app.core.db import get_db
from app.models.incident import RULE_LABELS, SEVERITIES, SEVERITY_RANK, Incident, IncidentEvent, NotificationLog
from app.models.user import User
from app.services.incident_engine import resolve as engine_resolve

router = APIRouter(prefix="/incidents", tags=["incidents"])


class AssignIn(BaseModel):
    user_id: int | None = None


class NoteIn(BaseModel):
    message: str = Field(min_length=1, max_length=4000)


class ResolveIn(BaseModel):
    note: str = Field(default="", max_length=4000)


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
    parts = []
    if user.can_view_servers:
        tables = [r[0] for r in db.execute(text("SELECT table_name FROM user_server_access WHERE user_id = :u"), {"u": user.id})]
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


def _out(i: Incident, names: dict[int, str]) -> dict:
    return {
        "id": i.id, "key": i.key, "rule": i.rule, "rule_label": RULE_LABELS.get(i.rule, i.rule), "source": i.source,
        "severity": i.severity, "status": i.status, "title": i.title, "detail": i.detail,
        "server_table": i.server_table, "hospital_id": i.hospital_id, "watch_id": i.watch_id,
        "opened_at": _iso(i.opened_at), "last_seen_at": _iso(i.last_seen_at),
        "acknowledged_at": _iso(i.acknowledged_at), "acknowledged_by": names.get(i.acknowledged_by),
        "assigned_to": i.assigned_to, "assignee": names.get(i.assigned_to),
        "resolved_at": _iso(i.resolved_at), "resolved_by": names.get(i.resolved_by),
        "auto_resolved": i.status == "resolved" and i.resolved_by is None,
        "resolution": i.resolution, "suppressed": i.suppressed, "notified_at": _iso(i.notified_at),
        "escalated_at": _iso(i.escalated_at), "peak_value": i.peak_value, "group_id": i.group_id,
    }


def _get(db: Session, user: User, incident_id: int) -> Incident:
    inc = db.scalars(_scoped(db, user, select(Incident).where(Incident.id == incident_id))).first()
    if inc is None:
        raise HTTPException(404, "Incident not found")
    return inc


@router.get("")
def list_incidents(
    status: str = Query("active"), severity: str | None = None, source: str | None = None,
    q: str | None = Query(None, max_length=200), limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
    db: Session = Depends(get_db), user: User = Depends(current_user),
):
    query = _scoped(db, user, select(Incident))
    if status == "active":
        query = query.where(Incident.status != "resolved")
    elif status in ("open", "acknowledged", "resolved"):
        query = query.where(Incident.status == status)
    if severity in SEVERITIES:
        query = query.where(Incident.severity == severity)
    if source in ("server", "dvr", "dbmon", "check", "cloud", "backup", "security", "database", "network", "virtualization", "slo", "asset"):
        query = query.where(Incident.source == source)
    if q and q.strip():
        like = f"%{q.strip().lower()}%"
        query = query.where(or_(func.lower(Incident.title).like(like), func.lower(Incident.detail).like(like)))
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    # Unresolved first, then most severe, then newest.
    rank = case(SEVERITY_RANK, value=Incident.severity, else_=9)
    resolved_last = case((Incident.status == "resolved", 1), else_=0)
    rows = db.scalars(query.order_by(resolved_last, rank, Incident.opened_at.desc()).limit(limit).offset(offset)).all()
    names = _names(db, [x for i in rows for x in (i.acknowledged_by, i.assigned_to, i.resolved_by)])
    return {"total": total, "items": [_out(i, names) for i in rows]}


@router.get("/summary")
def summary(db: Session = Depends(get_db), user: User = Depends(current_user)):
    # Polled by every open tab: read only the columns counted below, not whole rows
    # (detail text) or ORM objects.
    active = db.execute(_scoped(db, user, select(Incident.status, Incident.severity, Incident.source, Incident.assigned_to)
                                .where(Incident.status != "resolved"))).all()
    since = _now() - timedelta(days=30)
    recent = db.execute(_scoped(db, user, select(Incident.opened_at, Incident.acknowledged_at, Incident.resolved_at)
                                .where(Incident.opened_at >= since))).all()

    def minutes(pairs):
        vals = [(b if b.tzinfo else b.replace(tzinfo=timezone.utc)) - (a if a.tzinfo else a.replace(tzinfo=timezone.utc))
                for a, b in pairs if a and b]
        return round(sum(v.total_seconds() for v in vals) / len(vals) / 60, 1) if vals else None

    day_ago = _now() - timedelta(days=1)
    return {
        "open": sum(1 for i in active if i.status == "open"),
        "acknowledged": sum(1 for i in active if i.status == "acknowledged"),
        "by_severity": {s: sum(1 for i in active if i.severity == s) for s in SEVERITIES},
        "by_source": {s: sum(1 for i in active if i.source == s) for s in ("server", "dvr", "dbmon", "check", "cloud", "backup", "security", "database", "network", "virtualization", "slo", "asset")},
        "unassigned": sum(1 for i in active if i.assigned_to is None),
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


@router.get("/{incident_id}")
def get_incident(incident_id: int, db: Session = Depends(get_db), user: User = Depends(current_user)):
    inc = _get(db, user, incident_id)
    events = db.scalars(select(IncidentEvent).where(IncidentEvent.incident_id == inc.id).order_by(IncidentEvent.at, IncidentEvent.id)).all()
    deliveries = db.scalars(select(NotificationLog).where(NotificationLog.incident_id == inc.id).order_by(NotificationLog.at)).all()
    names = _names(db, [inc.acknowledged_by, inc.assigned_to, inc.resolved_by, *[e.user_id for e in events]])
    related = []
    if inc.group_id is not None:        # only the ones this user may see
        related = db.scalars(_scoped(db, user, select(Incident).where(
            Incident.group_id == inc.group_id, Incident.id != inc.id).order_by(Incident.opened_at).limit(50))).all()
    return {
        "incident": _out(inc, names),
        "related": [{"id": r.id, "title": r.title, "severity": r.severity, "status": r.status, "source": r.source,
                     "opened_at": _iso(r.opened_at)} for r in related],
        "events": [{"at": _iso(e.at), "kind": e.kind, "message": e.message, "user": names.get(e.user_id)} for e in events],
        "deliveries": [{"at": _iso(d.at), "channel": d.channel_name, "kind": d.kind, "success": d.success,
                        "error": d.error if user.is_admin else (None if d.success else "Delivery failed")} for d in deliveries],
    }


def _add_event(db, inc, kind, user, message=""):
    db.add(IncidentEvent(incident_id=inc.id, at=_now(), kind=kind, user_id=user.id, message=message))


@router.post("/{incident_id}/ack")
def acknowledge(incident_id: int, db: Session = Depends(get_db), user: User = Depends(require_actor)):
    inc = _get(db, user, incident_id)
    if inc.status != "open":
        raise HTTPException(400, "Only open incidents can be acknowledged.")
    inc.status, inc.acknowledged_at, inc.acknowledged_by = "acknowledged", _now(), user.id
    if inc.assigned_to is None:
        inc.assigned_to = user.id   # whoever acknowledges owns it unless someone else is assigned
    _add_event(db, inc, "acknowledged", user, "Acknowledged; reminders and escalation stop.")
    db.flush()
    return _out(inc, _names(db, [inc.acknowledged_by, inc.assigned_to]))


@router.post("/{incident_id}/assign")
def assign(incident_id: int, body: AssignIn, db: Session = Depends(get_db), user: User = Depends(require_actor)):
    inc = _get(db, user, incident_id)
    if inc.status == "resolved":
        raise HTTPException(400, "This incident is already resolved.")
    if body.user_id is not None:
        target = db.get(User, body.user_id)
        if target is None or not target.is_active:
            raise HTTPException(400, "Pick an active user.")
        msg = f"Assigned to {target.username}."
    else:
        msg = "Unassigned."
    inc.assigned_to = body.user_id
    _add_event(db, inc, "assigned", user, msg)
    db.flush()
    return _out(inc, _names(db, [inc.acknowledged_by, inc.assigned_to]))


@router.post("/{incident_id}/note")
def add_note(incident_id: int, body: NoteIn, db: Session = Depends(get_db), user: User = Depends(require_actor)):
    inc = _get(db, user, incident_id)
    _add_event(db, inc, "note", user, body.message.strip())
    return {"ok": True}


@router.post("/{incident_id}/resolve")
def resolve(incident_id: int, body: ResolveIn, db: Session = Depends(get_db), user: User = Depends(require_actor)):
    inc = _get(db, user, incident_id)
    if inc.status == "resolved":
        raise HTTPException(400, "This incident is already resolved.")
    engine_resolve(db, inc, _now(), body.note.strip() or f"Resolved by {user.username}.", user.id)
    db.flush()
    return _out(inc, _names(db, [inc.acknowledged_by, inc.assigned_to, inc.resolved_by]))
