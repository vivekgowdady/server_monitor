"""
On-call: who is on call right now, and how to reach them.

A schedule lists members in order. Shifts hand over daily or weekly at a set local
time (weekly on a set weekday); the member after the primary is the secondary.
An override puts someone else on as primary from / to a time (holiday swaps).

An "oncall" notification channel points at a schedule and says how to reach the
person: by email (SMTP), and/or by SMS / WhatsApp through one of the SMS / WhatsApp
channels' provider credentials, sent to the person's own phone (Profile → Phone).
"""
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.incident import NotificationChannel
from app.models.oncall import OnCallOverride, OnCallSchedule
from app.models.user import User
from app.services import notify


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


def valid_zone(name: str) -> bool:
    try:
        ZoneInfo(name)
        return True
    except (ZoneInfoNotFoundError, ValueError):
        return False


def _period(s: OnCallSchedule) -> timedelta:
    return timedelta(days=1 if s.rotation == "daily" else 7)


def _anchor(s: OnCallSchedule) -> datetime:
    """Local (naive) time the first shift starts: start date at the hand-over hour;
    weekly rotations move back to the hand-over weekday."""
    d: date = s.start_date
    if s.rotation != "daily":
        d = d - timedelta(days=(d.weekday() - (s.handoff_weekday or 0)) % 7)
    return datetime.combine(d, time(hour=max(0, min(23, s.handoff_hour or 0))))


def _local(s: OnCallSchedule, at: datetime) -> datetime:
    return _aware(at).astimezone(zone(s.timezone)).replace(tzinfo=None)


def _to_utc(s: OnCallSchedule, local: datetime) -> datetime:
    return local.replace(tzinfo=zone(s.timezone)).astimezone(timezone.utc)


def shift_index(s: OnCallSchedule, at: datetime) -> int:
    """Which shift (0, 1, 2…; negative before the start) covers `at`. Wall-clock based,
    so a hand-over stays at 09:00 local across daylight-saving changes."""
    return (_local(s, at) - _anchor(s)) // _period(s)


def shift_bounds(s: OnCallSchedule, idx: int) -> tuple[datetime, datetime]:
    start = _anchor(s) + _period(s) * idx
    return _to_utc(s, start), _to_utc(s, start + _period(s))


def _members(s: OnCallSchedule) -> list[int]:
    return [int(m) for m in (s.members or []) if str(m).lstrip("-").isdigit()]


def override_at(db: Session, s: OnCallSchedule, at: datetime) -> OnCallOverride | None:
    at = _aware(at)
    for o in db.scalars(select(OnCallOverride).where(OnCallOverride.schedule_id == s.id).order_by(OnCallOverride.id.desc())):
        if _aware(o.starts_at) <= at < _aware(o.ends_at):
            return o
    return None


def on_call(db: Session, s: OnCallSchedule, at: datetime | None = None) -> dict:
    """{"primary": user_id|None, "secondary": user_id|None, "override": OnCallOverride|None,
    "shift_start", "shift_end"} at the given time (default now)."""
    at = at or datetime.now(timezone.utc)
    members = _members(s)
    if not members:
        return {"primary": None, "secondary": None, "override": None, "shift_start": None, "shift_end": None}
    idx = shift_index(s, at)
    scheduled = members[idx % len(members)]
    nxt = members[(idx + 1) % len(members)] if len(members) > 1 else None
    ov = override_at(db, s, at)
    primary = ov.user_id if ov else scheduled
    secondary = nxt
    if ov and secondary == primary:
        secondary = scheduled if scheduled != primary else None
    start, end = shift_bounds(s, idx)
    return {"primary": primary, "secondary": secondary, "override": ov, "shift_start": start, "shift_end": end}


def upcoming(s: OnCallSchedule, at: datetime | None = None, count: int = 6) -> list[dict]:
    """The next shifts as scheduled (overrides are listed separately)."""
    members = _members(s)
    if not members:
        return []
    at = at or datetime.now(timezone.utc)
    idx = shift_index(s, at)
    out = []
    for i in range(idx, idx + count):
        a, b = shift_bounds(s, i)
        out.append({"user_id": members[i % len(members)], "starts_at": a, "ends_at": b})
    return out


# ── delivery ──

def _provider(db: Session, cid: int | None, ctype: str) -> tuple[dict | None, str | None]:
    if not cid:
        return None, None
    ch = db.get(NotificationChannel, cid)
    if ch is None or ch.type != ctype:
        return None, f"The {ctype.upper() if ctype == 'sms' else 'WhatsApp'} channel this on-call channel uses was deleted."
    try:
        return notify.decrypt_config(ch.config_enc), None
    except notify.ChannelConfigError as e:
        return None, str(e)


def deliver_on_call(db: Session, cfg: dict, m: notify.Message, smtp: dict | None, sender=notify.deliver) -> str | None:
    """Reach whoever is on call on cfg's schedule. None if at least one way worked."""
    s = db.get(OnCallSchedule, cfg.get("schedule_id"))
    if s is None:
        return "The on-call schedule this channel points at was deleted."
    now = on_call(db, s)
    uid = now["secondary"] if cfg.get("who") == "secondary" else now["primary"]
    u = db.get(User, uid) if uid else None
    if u is None or not u.is_active:
        return f"Nobody is on call on '{s.name}' right now ({'no secondary' if cfg.get('who') == 'secondary' else 'no members'})."
    tries: list[str | None] = []
    if cfg.get("email"):
        if u.email:
            tries.append(sender("email", {"recipients": [u.email]}, m, smtp if smtp is not None else notify.smtp_settings(db)))
        else:
            tries.append(f"{u.username} has no email address.")
    for ctype in ("sms", "whatsapp"):
        pcfg, err = _provider(db, cfg.get(f"{ctype}_channel_id"), ctype)
        if err:
            tries.append(err)
        elif pcfg is not None:
            tries.append(sender(ctype, {**pcfg, "recipients": [u.phone]}, m, None) if u.phone
                         else f"{u.username} has no phone number (Profile → Phone).")
    if not tries:
        return "This on-call channel has no way to reach anyone."
    if any(t is None for t in tries):
        return None
    return f"{u.username}: " + " · ".join(t for t in tries if t)


def deliver_via(db: Session, ctype: str, cfg: dict, m: notify.Message, smtp: dict | None, sender=notify.deliver) -> str | None:
    """notify.deliver, plus on-call channels (which need the database to find the person)."""
    if ctype == "oncall":
        return deliver_on_call(db, cfg, m, smtp, sender)
    if ctype == "push":
        return deliver_push(db, cfg, m)
    return sender(ctype, cfg, m, smtp)


def deliver_push(db: Session, cfg: dict, m: notify.Message, sender=None) -> str | None:
    """Browser push to the devices of the people on the channel."""
    from app.services import push  # noqa: PLC0415
    ids = None if cfg.get("user_ids") in (None, "all") else list(cfg["user_ids"])
    url = f"/incidents/{m.incident_id}" if m.incident_id else "/incidents"
    try:
        kw = {"sender": sender} if sender else {}
        ok, errors = push.send_to_users(db, ids, m.subject, (m.detail or "").strip()[:300], url,
                                        tag=f"incident-{m.incident_id}" if m.incident_id else "", **kw)
    except Exception as e:
        return str(e)[:500] or e.__class__.__name__
    if ok == 0:
        return "; ".join(errors[:3]) if errors else "Nobody on this channel has turned on notifications on a device yet."
    return None
