"""
On-call schedules. Anyone who can open Incidents sees who is on call; admins edit.

  GET    /api/oncall                             schedules, who's on now, next shifts, overrides, people
  POST   /api/oncall/schedules                   PUT / DELETE /api/oncall/schedules/{id}
  POST   /api/oncall/schedules/{id}/overrides    DELETE /api/oncall/overrides/{id}
  PUT    /api/oncall/users/{id}/phone            an admin sets someone's phone number
"""
from datetime import date, datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import require_admin
from app.api.profile import PhoneIn, clean_phone
from app.core.access import require_page
from app.core.db import get_db
from app.models.incident import NotificationChannel
from app.models.oncall import OnCallOverride, OnCallSchedule
from app.models.user import User
from app.services import audit, notify, oncall

router = APIRouter(prefix="/oncall", tags=["oncall"])


def _iso(v):
    return None if v is None else (v if v.tzinfo else v.replace(tzinfo=timezone.utc)).isoformat()


class ScheduleIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    timezone: str = "Asia/Kolkata"
    rotation: Literal["daily", "weekly"] = "weekly"
    handoff_hour: int = Field(9, ge=0, le=23)
    handoff_weekday: int = Field(0, ge=0, le=6)
    start_date: date
    members: list[int] = Field(default_factory=list, max_length=50)


class OverrideIn(BaseModel):
    user_id: int
    starts_at: datetime
    ends_at: datetime
    note: str = Field("", max_length=200)


def _schedule_out(db: Session, s: OnCallSchedule, now: datetime) -> dict:
    cur = oncall.on_call(db, s, now)
    ovs = db.scalars(select(OnCallOverride).where(OnCallOverride.schedule_id == s.id).order_by(OnCallOverride.starts_at))
    return {
        "id": s.id, "name": s.name, "timezone": s.timezone, "rotation": s.rotation, "handoff_hour": s.handoff_hour,
        "handoff_weekday": s.handoff_weekday, "start_date": s.start_date.isoformat(), "members": oncall._members(s),
        "primary": cur["primary"], "secondary": cur["secondary"], "shift_start": _iso(cur["shift_start"]),
        "shift_end": _iso(cur["shift_end"]), "override_id": cur["override"].id if cur["override"] else None,
        "upcoming": [{"user_id": x["user_id"], "starts_at": _iso(x["starts_at"]), "ends_at": _iso(x["ends_at"])}
                     for x in oncall.upcoming(s, now)],
        "overrides": [{"id": o.id, "user_id": o.user_id, "starts_at": _iso(o.starts_at), "ends_at": _iso(o.ends_at), "note": o.note}
                      for o in ovs if oncall._aware(o.ends_at) > now],
    }


@router.get("")
def overview(db: Session = Depends(get_db), user: User = Depends(require_page("incidents"))):
    now = datetime.now(timezone.utc)
    people = [{"id": u.id, "username": u.username, "active": bool(u.is_active), "has_phone": bool(u.phone),
               "phone": (u.phone or "") if user.is_admin else audit.mask_phone(u.phone),
               "email": u.email if user.is_admin else ""}
              for u in db.scalars(select(User).order_by(User.username))]
    return {"schedules": [_schedule_out(db, s, now) for s in db.scalars(select(OnCallSchedule).order_by(OnCallSchedule.name))],
            "people": people, "can_edit": user.is_admin}


def _schedule(db: Session, sid: int) -> OnCallSchedule:
    s = db.get(OnCallSchedule, sid)
    if s is None:
        raise HTTPException(404, "Schedule not found")
    return s


def _apply(db: Session, s: OnCallSchedule, body: ScheduleIn) -> None:
    if not oncall.valid_zone(body.timezone):
        raise HTTPException(422, "Unknown time zone (use a name like Asia/Kolkata or Europe/London).")
    members = list(dict.fromkeys(body.members))
    known = {u.id for u in db.scalars(select(User).where(User.id.in_(members)))} if members else set()
    if set(members) - known:
        raise HTTPException(422, "One of the members no longer exists.")
    s.name, s.timezone, s.rotation = body.name.strip(), body.timezone, body.rotation
    s.handoff_hour, s.handoff_weekday, s.start_date, s.members = body.handoff_hour, body.handoff_weekday, body.start_date, members


@router.post("/schedules", status_code=201)
def create_schedule(body: ScheduleIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    s = OnCallSchedule(created_at=datetime.now(timezone.utc))
    _apply(db, s, body)
    try:
        with db.begin_nested():
            db.add(s)
    except IntegrityError:
        raise HTTPException(409, "A schedule with that name already exists.")
    return _schedule_out(db, s, datetime.now(timezone.utc))


@router.put("/schedules/{sid}")
def update_schedule(sid: int, body: ScheduleIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    s = _schedule(db, sid)
    _apply(db, s, body)
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:
        raise HTTPException(409, "A schedule with that name already exists.")
    return _schedule_out(db, s, datetime.now(timezone.utc))


def channels_using(db: Session, sid: int) -> list[str]:
    out = []
    for ch in db.scalars(select(NotificationChannel).where(NotificationChannel.type == "oncall")):
        try:
            if notify.decrypt_config(ch.config_enc).get("schedule_id") == sid:
                out.append(ch.name)
        except notify.ChannelConfigError:
            pass
    return out


@router.delete("/schedules/{sid}", status_code=204)
def delete_schedule(sid: int, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    s = _schedule(db, sid)
    used = channels_using(db, sid)
    if used:
        raise HTTPException(409, f"The notification channel(s) {', '.join(used)} use this schedule. Change or delete them first.")
    db.query(OnCallOverride).filter(OnCallOverride.schedule_id == sid).delete()
    db.delete(s)


@router.post("/schedules/{sid}/overrides", status_code=201)
def add_override(sid: int, body: OverrideIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    s = _schedule(db, sid)
    a, b = oncall._aware(body.starts_at), oncall._aware(body.ends_at)
    if b <= a:
        raise HTTPException(422, "The override must end after it starts.")
    if (b - a).days > 62:
        raise HTTPException(422, "An override can last at most 62 days.")
    if db.get(User, body.user_id) is None:
        raise HTTPException(422, "That person no longer exists.")
    db.add(OnCallOverride(schedule_id=s.id, user_id=body.user_id, starts_at=a, ends_at=b, note=body.note.strip()))
    db.flush()
    return _schedule_out(db, s, datetime.now(timezone.utc))


@router.delete("/overrides/{oid}", status_code=204)
def delete_override(oid: int, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    o = db.get(OnCallOverride, oid)
    if o is None:
        raise HTTPException(404, "Override not found")
    db.delete(o)


@router.put("/users/{uid}/phone")
def set_phone(uid: int, body: PhoneIn, request: Request, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    u = db.get(User, uid)
    if u is None:
        raise HTTPException(404, "User not found")
    before = u.phone or ""
    u.phone = clean_phone(body.phone)
    audit.log(db, request, "user.phone", target=f"user:{u.id}",
              detail={"username": u.username, "changes": {"phone": [audit.mask_phone(before), audit.mask_phone(u.phone)]}})
    return {"id": u.id, "phone": u.phone or "", "has_phone": bool(u.phone)}
