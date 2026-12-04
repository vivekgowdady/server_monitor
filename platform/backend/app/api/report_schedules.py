"""
Scheduled reports (admins): emailed daily / weekly / monthly with a CSV.

  GET    /api/report-schedules             list + section / server choices
  POST   /api/report-schedules             PUT / DELETE /api/report-schedules/{id}
  POST   /api/report-schedules/{id}/send   send it now (doesn't move the next run)
  GET    /api/report-schedules/{id}/preview   the email's HTML, for a look before saving
"""
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import require_admin
from app.core.db import get_db
from app.models.oncall import ReportSchedule
from app.models.user import User
from app.services import oncall
from app.services import scheduled_reports as sr

router = APIRouter(prefix="/report-schedules", tags=["reports"], dependencies=[Depends(require_admin)])


def _iso(v):
    return None if v is None else (v if v.tzinfo else v.replace(tzinfo=timezone.utc)).isoformat()


class ScheduleIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    enabled: bool = True
    frequency: Literal["daily", "weekly", "monthly"] = "weekly"
    hour: int = Field(8, ge=0, le=23)
    weekday: int = Field(0, ge=0, le=6)
    monthday: int = Field(1, ge=1, le=28)
    timezone: str = "Asia/Kolkata"
    recipients: list[str] = Field(default_factory=list, max_length=50)
    table_names: list[str] = Field(default_factory=list, max_length=500)
    sections: list[str] = Field(default_factory=lambda: list(sr.SECTION_IDS))
    attach_csv: bool = True


def _out(s: ReportSchedule) -> dict:
    return {"id": s.id, "name": s.name, "enabled": s.enabled, "frequency": s.frequency, "hour": s.hour, "weekday": s.weekday,
            "monthday": s.monthday, "timezone": s.timezone, "recipients": s.recipients or [], "table_names": s.table_names or [],
            "sections": s.sections or [], "attach_csv": s.attach_csv, "next_run_at": _iso(s.next_run_at),
            "last_sent_at": _iso(s.last_sent_at), "last_status": s.last_status, "last_error": s.last_error}


def _apply(s: ReportSchedule, body: ScheduleIn) -> None:
    if not oncall.valid_zone(body.timezone):
        raise HTTPException(422, "Unknown time zone (use a name like Asia/Kolkata or Europe/London).")
    emails = sorted({e.strip().lower() for e in body.recipients if e.strip()})
    if not emails or any("@" not in e or " " in e or len(e) > 254 for e in emails):
        raise HTTPException(422, "Enter at least one valid email address.")
    sections = [x for x in sr.SECTION_IDS if x in body.sections]
    if not sections:
        raise HTTPException(422, "Pick at least one section.")
    s.name, s.enabled, s.frequency, s.hour = body.name.strip(), body.enabled, body.frequency, body.hour
    s.weekday, s.monthday, s.timezone, s.recipients = body.weekday, body.monthday, body.timezone, emails
    s.table_names, s.sections, s.attach_csv = sorted(set(body.table_names)), sections, body.attach_csv
    s.next_run_at = sr.next_run(s, datetime.now(timezone.utc)) if s.enabled else None


@router.get("")
def list_schedules(db: Session = Depends(get_db)):
    return {"schedules": [_out(s) for s in db.scalars(select(ReportSchedule).order_by(ReportSchedule.name))],
            "sections": [{"id": k, "label": v} for k, v in sr.SECTIONS]}


def _get(db: Session, rid: int) -> ReportSchedule:
    s = db.get(ReportSchedule, rid)
    if s is None:
        raise HTTPException(404, "Report schedule not found")
    return s


@router.post("", status_code=201)
def create(body: ScheduleIn, db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    s = ReportSchedule(created_by=admin.id, created_at=datetime.now(timezone.utc), last_status="", last_error="")
    _apply(s, body)
    try:
        with db.begin_nested():
            db.add(s)
    except IntegrityError:
        raise HTTPException(409, "A scheduled report with that name already exists.")
    return _out(s)


@router.put("/{rid}")
def update(rid: int, body: ScheduleIn, db: Session = Depends(get_db)):
    s = _get(db, rid)
    _apply(s, body)
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:
        raise HTTPException(409, "A scheduled report with that name already exists.")
    return _out(s)


@router.delete("/{rid}", status_code=204)
def delete(rid: int, db: Session = Depends(get_db)):
    db.delete(_get(db, rid))


@router.post("/{rid}/send")
def send_now(rid: int, db: Session = Depends(get_db)):
    s = _get(db, rid)
    err = sr.run_one(db, s)
    return {"ok": err is None, "error": err, "schedule": _out(s)}


@router.get("/{rid}/preview", response_class=HTMLResponse)
def preview(rid: int, db: Session = Depends(get_db)):
    s = _get(db, rid)
    _, _, body = sr.render(sr.build(db, s, datetime.now(timezone.utc)))
    return HTMLResponse(body, headers={"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'"})
