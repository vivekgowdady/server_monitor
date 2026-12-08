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
  GET    /api/tickets/report?days=30      volumes, SLA compliance, response / resolution times, satisfaction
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
from app.api.incidents import _scoped
from app.core.access import require_actor
from app.core.db import get_db
from app.models.incident import (LINK_KINDS, PRIORITIES, SEVERITIES, TICKET_TYPES, TYPE_LABELS, Incident, IncidentEvent,
                                 TicketCanned, TicketCategory, TicketSla, TicketView)
from app.models.user import User
from app.services import app_settings as settings_store
from app.services import tickets as tk

router = APIRouter(prefix="/tickets", tags=["tickets"])


class SlaRow(BaseModel):
    priority: str
    response_minutes: int | None = Field(default=None, ge=1, le=60 * 24 * 90)
    resolve_minutes: int | None = Field(default=None, ge=1, le=60 * 24 * 365)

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
                 "resolve_minutes": sla[p].resolve_minutes if p in sla else None} for p in PRIORITIES],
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
            db.add(TicketSla(priority=r.priority, response_minutes=r.response_minutes, resolve_minutes=r.resolve_minutes))
        else:
            cur.response_minutes, cur.resolve_minutes = r.response_minutes, r.resolve_minutes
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
    allowed = {"status", "type", "severity", "source", "category", "assignee", "tag", "sla", "q", "sort"}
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


# ── satisfaction (public, by token) ──────────────────────────────────────────

def _by_token(db: Session, token: str) -> Incident:
    if not token or len(token) > 64:
        raise HTTPException(404, "This rating link isn't valid.")
    inc = db.scalars(select(Incident).where(Incident.csat_token == token)).first()
    if inc is None:
        raise HTTPException(404, "This rating link isn't valid (anymore).")
    return inc


@router.get("/csat/{token}")
def csat_get(token: str, db: Session = Depends(get_db)):
    inc = _by_token(db, token)
    return {"id": inc.id, "title": inc.title, "score": inc.csat_score, "comment": inc.csat_comment or ""}


@router.post("/csat/{token}")
def csat_post(token: str, body: CsatIn, db: Session = Depends(get_db)):
    inc = _by_token(db, token)
    first = inc.csat_score is None
    inc.csat_score, inc.csat_comment, inc.csat_at = body.score, body.comment.strip(), datetime.now(timezone.utc)
    db.add(IncidentEvent(incident_id=inc.id, at=inc.csat_at, kind="csat",
                         message=f"Requester rated {body.score}/5" + ("" if first else " (changed)") +
                                 (f": {inc.csat_comment}" if inc.csat_comment else "")))
    return {"ok": True}
