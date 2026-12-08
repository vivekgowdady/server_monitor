"""
Automation: requests, approvals, recovery rules and approval notifications.

Nothing here runs anything. The flow is:
  request (a user, or a rule's proposal)  →  admin approves  →  the machine's
  agent picks it up via the ingest API (only if that machine opted in to the
  action)  →  the agent reports the result.  Every step is an audit event.
"""
import logging
import re
from datetime import datetime, timedelta, timezone

from psycopg2 import sql
from psycopg2.extras import RealDictCursor
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.models.automation import (ACTION_LABELS, ACTIONS, OPEN_STATUSES, REPEATS, TARGET_KEY, AutomationAction, AutomationEvent,
                                   AutomationRule, AutomationSchedule)
from app.models.incident import SEVERITY_RANK, NotificationChannel, NotificationLog
from app.services import app_settings as settings_store
from app.services import metrics as m
from app.services import notify, oncall

log = logging.getLogger("automation")
TARGET_RE = re.compile(r"^[A-Za-z0-9_.@:+\\-][A-Za-z0-9 _.@:+\\-]{0,199}$")
STALE = timedelta(minutes=5)


class AutomationError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _aware(v):
    return v if v is None or v.tzinfo else v.replace(tzinfo=timezone.utc)


def two_person(db: Session) -> bool:
    return settings_store.get(db, "automation_two_person", "0") == "1"


def event(db: Session, act: AutomationAction, kind: str, user_id: int | None = None, message: str = "") -> None:
    db.add(AutomationEvent(action_id=act.id, at=utcnow(), kind=kind, user_id=user_id, message=message[:2000]))


def describe(act_or_rule) -> str:  # action, rule or schedule
    t = act_or_rule.target or {}
    what = t.get(TARGET_KEY.get(act_or_rule.action, ""), "?")
    user = f" (PM2 user {t['user']})" if act_or_rule.action == "pm2_restart" and t.get("user") else ""
    return f"{ACTION_LABELS.get(act_or_rule.action, act_or_rule.action)} '{what}'{user}"


# ── what a machine allows, and what is on it ─────────────────────────────────

def allowed_actions(db: Session, table: str) -> tuple[list[str], datetime | None]:
    try:
        with db.begin_nested():
            row = db.execute(text("SELECT actions_allowed, actions_seen_at FROM machine_registry WHERE table_name = :t"),
                             {"t": table}).first()
    except Exception:                       # column not there yet (old database)
        return [], None
    if not row:
        return [], None
    return [a for a in (row[0] or "").split(",") if a in ACTIONS], _aware(row[1])


def snapshot(cur, table: str) -> dict:
    """Latest PM2 / services / containers of one machine, plus whether the data is fresh."""
    out = {"pm2": [], "services": [], "containers": [], "fresh": False}
    cur.execute(sql.SQL("SELECT ts, to_jsonb(t)->'pm2_processes' AS pm2 FROM {} t ORDER BY ts DESC LIMIT 1")
                .format(sql.Identifier(table)))
    row = cur.fetchone()
    if row:
        out["fresh"] = row["ts"] is not None and utcnow() - _aware(row["ts"]) <= STALE
        out["pm2"] = [{"name": p["name"], "user": p["user"], "status": p["status"]} for p in m.parse_pm2(row["pm2"])]
    cur.execute("""SELECT column_name FROM information_schema.columns
                   WHERE table_name = %s AND column_name IN ('docker_info', 'services_info')""", (table,))
    if len(cur.fetchall()) == 2:
        cur.execute(sql.SQL("""SELECT docker_info, services_info FROM {} WHERE ts > NOW() - INTERVAL '15 minutes'
                               AND (docker_info IS NOT NULL OR services_info IS NOT NULL) ORDER BY ts DESC LIMIT 1""")
                    .format(sql.Identifier(table)))
        r = cur.fetchone()
        if r:
            svc = m.as_json(r["services_info"]) or {}
            dk = m.as_json(r["docker_info"]) or {}
            out["services"] = [{"name": u.get("name"), "state": u.get("state"), "manager": svc.get("manager")}
                               for u in (svc.get("units") or []) if isinstance(u, dict)]
            out["containers"] = [{"name": c.get("name"), "state": c.get("state"), "health": c.get("health")}
                                 for c in (dk.get("containers") or []) if isinstance(c, dict)]
    return out


def target_health(snap: dict, action: str, target: dict) -> tuple[bool, bool, str]:
    """(exists, healthy, state text) of the action's target in a snapshot."""
    if action == "pm2_restart":
        for p in snap["pm2"]:
            if p["name"] == target.get("name") and (not target.get("user") or p["user"] == target.get("user")):
                return True, p["status"] == "online", p["status"]
    elif action == "service_restart":
        unit = str(target.get("unit") or "")
        for s in snap["services"]:
            if s["name"] in (unit, f"{unit}.service"):
                return True, s["state"] == "active", s["state"] or "?"
    elif action == "docker_restart":
        for c in snap["containers"]:
            if c["name"] == target.get("container"):
                return True, c["state"] == "running" and c.get("health") != "unhealthy", f"{c['state']}{' · ' + c['health'] if c.get('health') else ''}"
    return False, False, "not found"


def clean_target(action: str, target: dict) -> dict:
    if action not in ACTIONS:
        raise AutomationError(f"Unknown action '{action}'.")
    key = TARGET_KEY[action]
    value = str((target or {}).get(key) or "").strip()
    if not TARGET_RE.match(value):
        raise AutomationError(f"Enter a valid {key}.")
    out = {key: value}
    if action == "pm2_restart" and (target or {}).get("user"):
        user = str(target["user"]).strip()
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", user):
            raise AutomationError("Enter a valid PM2 user.")
        out["user"] = user
    return out


# ── requests and decisions ───────────────────────────────────────────────────

def request(db: Session, table: str, action: str, target: dict, reason: str, user_id: int | None,
            source: str = "manual", rule_id: int | None = None, schedule_id: int | None = None) -> AutomationAction:
    if not m.TABLE_RE.match(table or ""):
        raise AutomationError("Server not found", 404)
    target = clean_target(action, target)
    allowed, _ = allowed_actions(db, table)
    if action not in allowed:
        raise AutomationError(f"This server hasn't opted in to '{ACTIONS[action]}'. It is switched on when installing "
                              "the agent (Linux: --allow-actions; Windows: setup, Recovery actions).", 409)
    for a in db.scalars(select(AutomationAction).where(AutomationAction.table_name == table, AutomationAction.action == action,
                                                       AutomationAction.status.in_(OPEN_STATUSES))):
        if a.target == target:
            raise AutomationError(f"The same action is already {a.status} (#{a.id}).", 409)
    act = AutomationAction(table_name=table, action=action, target=target, reason=(reason or "").strip()[:2000], source=source,
                           rule_id=rule_id, schedule_id=schedule_id, status="pending", requested_by=user_id, requested_at=utcnow(), output="")
    db.add(act)
    db.flush()
    event(db, act, "requested", user_id, act.reason or {"rule": "Proposed by a recovery rule.",
                                                         "schedule": "Started by a schedule."}.get(source, ""))
    return act


def approve(db: Session, act: AutomationAction, admin_id: int | None,
            note: str = "Approved; the agent picks it up within about 15 seconds.") -> None:
    if act.status != "pending":
        raise AutomationError(f"This action is {act.status}, not waiting for approval.", 409)
    if two_person(db) and admin_id is not None and act.requested_by == admin_id:
        raise AutomationError("Two-person rule is on: another admin has to approve an action you requested.", 403)
    allowed, _ = allowed_actions(db, act.table_name)
    if act.action not in allowed:
        raise AutomationError("The server no longer allows this action (its agent opted out).", 409)
    from app.services import policy  # noqa: PLC0415
    if not policy.flag(db, "automation_enabled", True):
        raise AutomationError("Automation is stopped (Settings → Security → emergency stop). Nothing can be approved.", 423)
    cap = policy.int_setting(db, "automation_max_per_hour", 0)
    if cap:
        recent = db.scalar(select(func.count()).select_from(AutomationAction).where(
            AutomationAction.table_name == act.table_name, AutomationAction.approved_at >= utcnow() - timedelta(hours=1)))
        if recent >= cap:
            raise AutomationError(f"This server already had {recent} recovery action(s) approved in the last hour "
                                  f"(limit {cap}). Wait, or raise the limit in Settings → Security.", 429)
    act.status, act.approved_by, act.approved_at = "approved", admin_id, utcnow()
    event(db, act, "approved", admin_id, note)


def auto_approve(db: Session, act: AutomationAction, by: int | None, why: str) -> bool:
    """Approve on behalf of the admin who set up the rule / schedule. False (left pending) if a safeguard says no."""
    try:
        with db.begin_nested():
            approve(db, act, by, f"Approved automatically ({why}); the agent runs it within about 15 seconds.")
        return True
    except AutomationError as e:
        event(db, act, "held", None, f"Could not run automatically: {e} An admin has to approve it.")
        return False


def decide(db: Session, act: AutomationAction, user_id: int, kind: str, note: str = "") -> None:
    """reject (admin, pending) or cancel (requester or admin, pending / approved)."""
    if kind == "rejected" and act.status != "pending":
        raise AutomationError(f"This action is {act.status}; only pending actions can be rejected.", 409)
    if kind == "cancelled" and act.status not in ("pending", "approved"):
        raise AutomationError(f"This action is {act.status}; it can no longer be cancelled.", 409)
    act.status, act.decided_by, act.finished_at = kind, user_id, utcnow()
    event(db, act, kind, user_id, note.strip()[:2000])


# ── recovery rules ───────────────────────────────────────────────────────────

def _db_snapshot(db: Session):
    cur = db.connection().connection.cursor(cursor_factory=RealDictCursor)

    def get(table: str) -> dict | None:
        cur.execute("SAVEPOINT auto")
        try:
            out = snapshot(cur, table)
            cur.execute("RELEASE SAVEPOINT auto")
            return out
        except Exception:
            cur.execute("ROLLBACK TO SAVEPOINT auto")
            return None
    return get


def evaluate_rules(db: Session, now: datetime | None = None, snapshot_of=None) -> list[int]:
    """Propose actions for rules whose target has been down long enough. Returns new action ids."""
    now = now or utcnow()
    rules = db.scalars(select(AutomationRule).where(AutomationRule.enabled.is_(True))).all()
    if not rules:
        return []
    snapshot_of = snapshot_of or _db_snapshot(db)
    snaps: dict[str, dict | None] = {}
    proposed = []
    for r in rules:
        if r.table_name not in snaps:
            snaps[r.table_name] = snapshot_of(r.table_name)
        snap = snaps[r.table_name]
        if not snap or not snap["fresh"]:
            continue                                   # server offline / no data: don't judge
        exists, healthy, state = target_health(snap, r.action, r.target or {})
        r.last_state = state[:80]
        if healthy or not exists:                      # gone (deleted / renamed): nothing to restart
            r.down_since = None
            continue
        if r.down_since is None:
            r.down_since = now
            continue
        if now - _aware(r.down_since) < timedelta(minutes=r.for_minutes or 0):
            continue
        if r.last_proposed_at and now - _aware(r.last_proposed_at) < timedelta(minutes=r.cooldown_minutes or 0):
            continue
        try:
            with db.begin_nested():
                act = request(db, r.table_name, r.action, r.target or {},
                              f"Rule '{r.name}': {describe(r)} has been {state} since {_aware(r.down_since):%d %b %H:%M} UTC.",
                              None, source="rule", rule_id=r.id)
        except AutomationError as e:
            log.info("rule %s: %s", r.name, e)
            continue
        r.last_proposed_at = now
        if r.auto_run:
            auto_approve(db, act, r.created_by, f"rule '{r.name}'")
        proposed.append(act.id)
    return proposed


# ── schedules ────────────────────────────────────────────────────────────────

def _add_months(v: datetime, n: int) -> datetime:
    import calendar  # noqa: PLC0415
    y, mth = divmod(v.month - 1 + n, 12)
    y, mth = v.year + y, mth + 1
    return v.replace(year=y, month=mth, day=min(v.day, calendar.monthrange(y, mth)[1]))


def next_run(sc: AutomationSchedule, after: datetime) -> datetime | None:
    """First run time strictly after `after` (or run_at itself if that is still ahead). None when a one-off is done."""
    first = _aware(sc.run_at)
    if first > after:
        return first
    if sc.repeat not in REPEATS or sc.repeat == "once":
        return None
    if sc.repeat == "monthly":
        n = (after.year - first.year) * 12 + after.month - first.month
        t = _add_months(first, max(n, 0))
        while t <= after:
            n += 1
            t = _add_months(first, n)
        return t
    step = {"hourly": timedelta(hours=1), "daily": timedelta(days=1), "weekly": timedelta(weeks=1)}[sc.repeat]
    k = int((after - first) / step) + 1
    return first + step * k


def run_schedule(db: Session, sc: AutomationSchedule, now: datetime, manual_by: int | None = None) -> AutomationAction | None:
    """Start one run of a schedule. Records the outcome on the schedule; never raises AutomationError."""
    try:
        with db.begin_nested():
            act = request(db, sc.table_name, sc.action, sc.target or {},
                          f"Schedule '{sc.name}'" + (" (run now)" if manual_by else f" ({sc.repeat})") + f": {describe(sc)}.",
                          manual_by, source="schedule", schedule_id=sc.id)
    except AutomationError as e:
        sc.last_run_at, sc.last_result = now, f"Not started: {e}"[:2000]
        return None
    ran = bool(sc.auto_run or manual_by) and auto_approve(db, act, manual_by or sc.created_by, f"schedule '{sc.name}'")
    sc.last_run_at, sc.last_action_id = now, act.id
    sc.last_result = f"#{act.id} " + ("sent to the agent" if ran else "waiting for approval")
    return act


def run_schedules(db: Session, now: datetime | None = None) -> list[int]:
    """Run every schedule that is due. Returns ids of actions left waiting for approval (to notify)."""
    now = now or utcnow()
    due = db.scalars(select(AutomationSchedule).where(AutomationSchedule.enabled.is_(True),
                                                      AutomationSchedule.next_run_at.is_not(None),
                                                      AutomationSchedule.next_run_at <= now)).all()
    waiting = []
    for sc in due:
        act = run_schedule(db, sc, now)
        if act is not None and act.status == "pending":
            waiting.append(act.id)
        sc.next_run_at = next_run(sc, now)          # missed runs (engine was down) are not replayed
        if sc.next_run_at is None:
            sc.enabled = False
    return waiting


# ── approval notifications ───────────────────────────────────────────────────

def notify_approval(db: Session, act: AutomationAction, server_name: str, public_url: str = "", sender=notify.deliver) -> int:
    """Tell the primary channels (high severity and up) an action is waiting. Returns deliveries made."""
    chans = [c for c in db.scalars(select(NotificationChannel).where(NotificationChannel.enabled.is_(True)))
             if c.purpose == "primary" and SEVERITY_RANK["high"] <= SEVERITY_RANK.get(c.min_severity, 0)]
    if not chans:
        return 0
    msg = notify.Message(kind="approval", incident_id=None, severity="high",
                         title=f"Approval needed: {describe(act)} on {server_name}",
                         detail=(act.reason or "") + "\n\nApprove or reject it in InfraPulse → Automation.",
                         status="pending", opened_at=_aware(act.requested_at).astimezone().strftime("%d %b %Y %H:%M"),
                         link=f"{public_url}/automation" if public_url else None)
    smtp, sent = None, 0
    for ch in chans:
        try:
            cfg = notify.decrypt_config(ch.config_enc)
            if ch.type == "email" and smtp is None:
                smtp = notify.smtp_settings(db)
            err = oncall.deliver_via(db, ch.type, cfg, msg, smtp, sender)
        except notify.ChannelConfigError as e:
            err = str(e)
        db.add(NotificationLog(at=utcnow(), incident_id=None, channel_id=ch.id, channel_name=ch.name, kind="approval",
                               success=err is None, error=err))
        sent += err is None
    return sent
