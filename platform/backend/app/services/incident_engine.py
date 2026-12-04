"""
Incident engine (M1).

Every cycle (ENGINE_INTERVAL seconds):

  1. collect()   reads current state the legacy checker keeps up to date
                 (server last_seen, dvr_devices.status, dbmon last_check)
                 plus each server's latest metrics, and turns it into
                 Conditions: key → active True / False / None (unknown).
  2. run_cycle() opens incidents for conditions that stayed active for the
                 rule's for_minutes, keeps one incident per key (dedup),
                 auto-resolves when the condition clears, and schedules
                 reminders / escalations. Pure DB logic, unit-tested on SQLite.
  3. dispatch()  sends the scheduled notifications after the transaction
                 commits, and records every delivery.

Only one engine runs at a time (Postgres advisory lock), so several backend
workers never double-notify.
"""
import logging
import os
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from psycopg2 import sql
from psycopg2.extras import RealDictCursor
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.models.incident import (
    SEVERITY_RANK, Incident, IncidentCondition, IncidentEvent, IncidentRule, MaintenanceWindow,
    NotificationChannel, NotificationLog, RULE_LABELS,
)
from app.services import app_settings as settings_store
from app.services import forecast as fc
from app.services import notify, oncall
from app.services.metrics import as_json, effective_status, json_list, num as _num

log = logging.getLogger("incident_engine")

ENGINE_INTERVAL = int(os.getenv("INCIDENT_ENGINE_INTERVAL", "30"))
ENGINE_LOCK_ID = 74210402
HYSTERESIS = 5.0          # a metric incident clears this many points below its threshold
STALE_AFTER = timedelta(minutes=5)
FORECAST_EVERY = 600      # seconds between disk forecasts per server (they read days of data)
FORECAST_MIN_R2 = 0.5     # only alert on a reasonably straight trend
_forecast_cache: dict[str, tuple[float, list]] = {}
_SKIP_MOUNTS = ("/snap/", "/proc", "/sys", "/dev", "/run")


@dataclass
class Condition:
    key: str
    rule: str
    source: str
    title: str
    detail: str = ""
    active: bool | None = False        # None = unknown right now: leave things as they are
    muted: bool = False                # alerts turned off for this item
    value: float | None = None
    server_table: str | None = None
    hospital_id: int | None = None
    watch_id: int | None = None


@dataclass
class Outbox:
    incident_id: int
    kind: str                          # opened | resolved | reminder | escalation


@dataclass
class EngineSettings:
    master_enabled: bool = True
    renotify_minutes: int = 60
    escalate_minutes: int = 0
    public_url: str = ""
    windows: list = field(default_factory=list)


def num(v):
    v = _num(v)
    return None if v is None else round(v, 1)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _aware(dt):
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)   # SQLite returns naive values
    return dt


# ═══════════════════════ decision logic (portable) ═══════════════════════

def load_settings(db: Session, now: datetime) -> EngineSettings:
    def int_setting(k, d):
        try:
            return max(0, int(settings_store.get(db, k, str(d))))
        except ValueError:
            return d
    windows = db.scalars(select(MaintenanceWindow)).all()
    return EngineSettings(
        master_enabled=settings_store.get(db, "alerts_master_enabled", "1") == "1",
        renotify_minutes=int_setting("incident_renotify_minutes", 60),
        escalate_minutes=int_setting("incident_escalate_minutes", 0),
        public_url=os.getenv("PLATFORM_PUBLIC_URL", "").rstrip("/"),
        windows=[w for w in windows if _aware(w.starts_at) <= now < _aware(w.ends_at)],
    )


def in_maintenance(windows, server_table=None, hospital_id=None, watch_id=None) -> bool:
    for w in windows:
        if (w.scope == "all"
                or (w.scope == "server" and server_table and w.server_table == server_table)
                or (w.scope == "hospital" and hospital_id is not None and w.hospital_id == hospital_id)
                or (w.scope == "watch" and watch_id is not None and w.watch_id == watch_id)):
            return True
    return False


def suppression(item, muted: bool, s: EngineSettings) -> str | None:
    if not s.master_enabled:
        return "master_off"
    if muted:
        return "muted"
    if in_maintenance(s.windows, item.server_table, item.hospital_id, item.watch_id):
        return "maintenance"
    return None


def _event(db: Session, inc: Incident, kind: str, now: datetime, message: str = "", user_id: int | None = None):
    db.add(IncidentEvent(incident_id=inc.id, at=now, kind=kind, message=message, user_id=user_id))


def resolve(db: Session, inc: Incident, now: datetime, reason: str, user_id: int | None = None):
    inc.status, inc.resolved_at, inc.resolved_by, inc.resolution = "resolved", now, user_id, reason
    _event(db, inc, "resolved", now, reason, user_id)


def run_cycle(db: Session, conditions: dict[str, Condition], ok_sources: set[str],
              now: datetime, s: EngineSettings) -> list[Outbox]:
    rules = {r.rule: r for r in db.scalars(select(IncidentRule))}
    open_by_key = {i.key: i for i in db.scalars(select(Incident).where(Incident.status != "resolved"))}
    keys = set(conditions) | set(open_by_key)
    states = {c.key: c for c in db.scalars(select(IncidentCondition).where(IncidentCondition.key.in_(keys)))} if keys else {}
    out: list[Outbox] = []

    for key, c in conditions.items():
        if c.active is None:
            continue
        st = states.get(key)
        if st is None:
            st = states[key] = IncidentCondition(key=key, active=False)
            db.add(st)
        inc = open_by_key.get(key)

        if not c.active:
            if st.active:
                st.active, st.since, st.incident_id = False, None, None
            if inc:
                resolve(db, inc, now, "Recovered: the condition cleared.")
                if inc.notified_at:
                    out.append(Outbox(inc.id, "resolved"))
            continue

        if not st.active:
            st.active, st.since, st.incident_id = True, now, None
        if inc:                                   # still going: keep the incident current
            inc.last_seen_at, inc.detail = now, c.detail
            if c.value is not None and (inc.peak_value is None or c.value > inc.peak_value):
                inc.peak_value = c.value
            continue
        if st.incident_id is not None:            # already raised for this streak (resolved by hand)
            continue
        rule = rules.get(c.rule)
        if rule is None or not rule.enabled:
            continue
        if now - _aware(st.since) < timedelta(minutes=rule.for_minutes or 0):
            continue                              # must hold for for_minutes first

        inc = Incident(key=key, rule=c.rule, source=c.source, severity=rule.severity, status="open",
                       title=c.title, detail=c.detail, server_table=c.server_table, hospital_id=c.hospital_id,
                       watch_id=c.watch_id, opened_at=now, last_seen_at=now, peak_value=c.value)
        inc.suppressed = suppression(inc, c.muted, s)
        db.add(inc)
        db.flush()
        st.incident_id = inc.id
        open_by_key[key] = inc
        held = f" (held for {rule.for_minutes} min)" if rule.for_minutes else ""
        _event(db, inc, "opened", now, f"{RULE_LABELS.get(c.rule, c.rule)}{held}."
               + (f" Notifications suppressed: {inc.suppressed.replace('_', ' ')}." if inc.suppressed else ""))
        if not inc.suppressed:
            out.append(Outbox(inc.id, "opened"))

    # Open incidents whose subject is gone (server deleted, rule off, monitoring paused).
    for key, inc in open_by_key.items():
        if key not in conditions and inc.source in ok_sources and inc.status != "resolved":
            resolve(db, inc, now, "Closed: no longer monitored (removed, paused or rule turned off).")
            if inc.notified_at:
                out.append(Outbox(inc.id, "resolved"))
            if key in states:
                db.delete(states[key])

    # Late notification, reminders and escalation for incidents still open.
    for key, inc in open_by_key.items():
        if inc.status == "resolved":
            continue
        c = conditions.get(key)
        if inc.suppressed:
            now_supp = suppression(inc, c.muted if c else inc.suppressed == "muted", s)
            if now_supp is None:                  # maintenance over / unmuted, still a problem
                inc.suppressed = None
                _event(db, inc, "unsuppressed", now, "Suppression ended while the incident is still open.")
                out.append(Outbox(inc.id, "opened"))
            continue
        if inc.status != "open" or not inc.notified_at:
            continue                              # acknowledged, or first notice still pending
        age = now - _aware(inc.opened_at)
        if s.escalate_minutes and inc.escalated_at is None and age >= timedelta(minutes=s.escalate_minutes):
            inc.escalated_at = now
            _event(db, inc, "escalated", now, f"Not acknowledged within {s.escalate_minutes} min.")
            out.append(Outbox(inc.id, "escalation"))
        last = _aware(inc.last_reminder_at or inc.notified_at)
        if (s.renotify_minutes and SEVERITY_RANK.get(inc.severity, 9) <= SEVERITY_RANK["high"]
                and now - last >= timedelta(minutes=s.renotify_minutes)):
            inc.last_reminder_at = now
            out.append(Outbox(inc.id, "reminder"))
    return out


def channels_for(db: Session, inc: Incident, kind: str) -> list[NotificationChannel]:
    purpose = "escalation" if kind == "escalation" else "primary"
    rank = SEVERITY_RANK.get(inc.severity, 9)
    out = []
    for ch in db.scalars(select(NotificationChannel).where(NotificationChannel.enabled.is_(True)).order_by(NotificationChannel.id)):
        if ch.purpose != purpose or rank > SEVERITY_RANK.get(ch.min_severity, 0):
            continue
        if kind == "resolved" and not ch.notify_resolved:
            continue
        out.append(ch)
    return out


def message_for(inc: Incident, kind: str, public_url: str = "") -> notify.Message:
    return notify.Message(kind=kind, incident_id=inc.id, severity=inc.severity, title=inc.title,
                          detail=inc.detail + (f"\n\nResolution: {inc.resolution}" if kind == "resolved" and inc.resolution else ""),
                          status=inc.status, opened_at=_aware(inc.opened_at).astimezone().strftime("%d %b %Y %H:%M"),
                          link=f"{public_url}/incidents/{inc.id}" if public_url else None)


def dispatch(db: Session, outbox: list[Outbox], public_url: str = "", sender=notify.deliver) -> None:
    """Send what run_cycle scheduled. Called after commit; each delivery is logged."""
    if not outbox:
        return
    smtp = None
    for item in outbox:
        inc = db.get(Incident, item.incident_id)
        if inc is None:
            continue
        chans = channels_for(db, inc, item.kind)
        now = utcnow()
        if not chans:
            if item.kind == "opened":
                _event(db, inc, "notified", now, "No notification channel matches this severity.")
            continue
        sent = []
        for ch in chans:
            try:
                cfg = notify.decrypt_config(ch.config_enc)
                if ch.type == "email" and smtp is None:
                    smtp = notify.smtp_settings(db)
                err = oncall.deliver_via(db, ch.type, cfg, message_for(inc, item.kind, public_url), smtp, sender)
            except notify.ChannelConfigError as e:
                err = str(e)
            db.add(NotificationLog(at=now, incident_id=inc.id, channel_id=ch.id, channel_name=ch.name,
                                   kind=item.kind, success=err is None, error=err))
            if err is None:
                sent.append(ch.name)
            else:
                _event(db, inc, "notify_failed", now, f"{ch.name}: {err}")
        if sent:
            if item.kind == "opened" and inc.notified_at is None:
                inc.notified_at = now
            _event(db, inc, "notified", now, f"{item.kind.capitalize()} notice sent to {', '.join(sent)}.")
        db.commit()


# ═══════════════════════ collectors (PostgreSQL) ═══════════════════════

def _cursor(db: Session):
    return db.connection().connection.cursor(cursor_factory=RealDictCursor)


def collect(db: Session) -> tuple[dict[str, Condition], set[str]]:
    rules = {r.rule: r for r in db.scalars(select(IncidentRule)) if r.enabled}
    open_keys = set(db.scalars(select(Incident.key).where(Incident.status != "resolved")))
    conds: dict[str, Condition] = {}
    ok: set[str] = set()
    for source, fn in (("server", _collect_servers), ("dvr", _collect_dvr), ("dbmon", _collect_dbmon),
                       ("check", _collect_checks), ("logs", _collect_logs), ("cloud", _collect_cloud), ("backup", _collect_backups),
                       ("security", _collect_security), ("database", _collect_databases), ("network", _collect_network)):
        cur = _cursor(db)
        cur.execute("SAVEPOINT collect")
        try:
            for c in fn(cur, rules, open_keys):
                conds[c.key] = c
            cur.execute("RELEASE SAVEPOINT collect")
            ok.add(source)
        except Exception as e:   # one broken source never resolves the others' incidents
            cur.execute("ROLLBACK TO SAVEPOINT collect")
            log.warning("collector %s failed: %s", source, e)
    return conds, ok


def _metric(rule, key, open_keys, value):
    if value is None:
        return None
    limit = rule.threshold - HYSTERESIS if key in open_keys else rule.threshold
    return value >= limit


def _collect_servers(cur, rules, open_keys):
    cur.execute("SELECT table_name, alert_type FROM machine_alert_overrides WHERE NOT enabled")
    disabled = {(r["table_name"], r["alert_type"]) for r in cur.fetchall()}
    cur.execute("SELECT table_name, system_name, location, status, alerts_enabled, last_seen FROM machine_registry")
    now = utcnow()
    machines = [{**r, "status": effective_status(r["last_seen"], now)} for r in cur.fetchall()]
    for m in machines:
        t, name = m["table_name"], f"{m['system_name']} ({m['location']})"
        base = dict(source="server", server_table=t, muted=not m["alerts_enabled"])
        if m["last_seen"] is None:
            continue                                   # registered, never reported
        if "server_offline" in rules and (t, "offline") not in disabled:
            yield Condition(key=f"server:{t}:offline", rule="server_offline", title=f"Server offline: {name}",
                            detail=f"{name} stopped reporting. Last seen {_aware(m['last_seen']).astimezone():%d %b %H:%M}.",
                            active=m["status"] == "offline", **base)

        prefix = f"server:{t}:"
        metric_rules = [r for r in ("server_cpu", "server_ram", "server_disk", "server_temp", "disk_forecast")
                        if r in rules]
        row = None
        if m["status"] == "online" and metric_rules and t.startswith("machine_"):
            cur.execute("SAVEPOINT srv")
            try:
                cur.execute(sql.SQL("SELECT ts, cpu_percent, ram_percent, cpu_temp, disk_partitions "
                                    "FROM {} ORDER BY ts DESC LIMIT 1").format(sql.Identifier(t)))
                row = cur.fetchone()
                cur.execute("RELEASE SAVEPOINT srv")
            except Exception:
                cur.execute("ROLLBACK TO SAVEPOINT srv")
        if row is None or row["ts"] is None or now - _aware(row["ts"]) > STALE_AFTER:
            # Offline or stale: metric incidents stay as they are (unknown).
            for k in open_keys:
                if k.startswith(prefix) and not k.endswith(":offline"):
                    yield Condition(key=k, rule="", source="server", title="", active=None, server_table=t)
            continue

        for rule_id, col, label, unit, atype in (("server_cpu", "cpu_percent", "High CPU", "%", "cpu"),
                                                 ("server_ram", "ram_percent", "High memory", "%", "ram"),
                                                 ("server_temp", "cpu_temp", "High CPU temperature", "°C", "temp")):
            if rule_id not in rules or (t, atype) in disabled:
                continue
            v = num(row[col])
            if rule_id == "server_temp" and not v:
                continue                               # no sensor
            r = rules[rule_id]
            key = f"{prefix}{atype}"
            yield Condition(key=key, rule=rule_id, title=f"{label} on {name}", value=v,
                            detail=f"{label}: {v}{unit} (limit {r.threshold:g}{unit}).",
                            active=_metric(r, key, open_keys, v), **base)

        if "server_disk" in rules and (t, "disk") not in disabled:
            r = rules["server_disk"]
            for d in json_list(row["disk_partitions"]):
                mount = str(d.get("mountpoint") or "?")
                if d.get("fstype") == "squashfs" or mount.startswith(_SKIP_MOUNTS):
                    continue
                v = num(d.get("percent"))
                key = f"{prefix}disk:{mount}"
                free = num(d.get("free_gb"))
                yield Condition(key=key, rule="server_disk", title=f"Disk {mount} filling up on {name}", value=v,
                                detail=f"{mount} is {v}% full" + (f" ({free} GB free)" if free is not None else "")
                                + f". Limit {r.threshold:g}%.", active=_metric(r, key, open_keys, v), **base)

        if "disk_forecast" in rules and (t, "disk") not in disabled:
            yield from _forecast_conditions(cur, t, name, rules["disk_forecast"], open_keys, base)


def _forecast_conditions(cur, t, name, rule, open_keys, base):
    """Disk predicted to be full within rule.threshold days (cached per server)."""
    prefix = f"server:{t}:diskfc:"
    now = time.time()
    cached = _forecast_cache.get(t)
    if cached is None or now - cached[0] >= FORECAST_EVERY:
        cur.execute("SAVEPOINT fc")
        try:
            parts = fc.server_forecast(cur, t, now=now)
            cur.execute("RELEASE SAVEPOINT fc")
        except Exception:
            cur.execute("ROLLBACK TO SAVEPOINT fc")
            parts = None
        cached = _forecast_cache[t] = (now, parts)
    parts = cached[1]
    if parts is None:                                   # couldn't compute: leave open ones as they are
        for k in open_keys:
            if k.startswith(prefix):
                yield Condition(key=k, rule="", source="server", title="", active=None, server_table=t)
        return
    limit = rule.threshold or 7
    for p in parts:
        mount = p["mountpoint"]
        key = prefix + mount
        days = p["days_to_full"]
        if p["status"] == "learning":
            active = None
        elif days is None:
            active = False
        elif key in open_keys:                          # hysteresis: clear only well past the limit
            active = days <= limit * 1.5
        else:
            active = days <= limit and (p["r2"] or 0) >= FORECAST_MIN_R2
        when = "now" if days == 0 else f"in about {_days_text(days)}" if days is not None else ""
        detail = (f"{mount} on {name} is {p['percent']}% full ({p['free_gb']} GB free) and growing "
                  f"{p['growth_gb_per_day'] or 0:g} GB/day; at this rate it will be full {when}"
                  + (f" ({datetime.fromisoformat(p['full_at']).astimezone():%d %b %Y %H:%M})" if p["full_at"] else "")
                  + f". Alert when under {limit:g} days.")
        yield Condition(key=key, rule="disk_forecast", title=f"Disk {mount} predicted full on {name}",
                        detail=detail, active=active, value=days, **base)


def _days_text(days: float) -> str:
    if days < 1:
        return f"{max(1, round(days * 24))} h"
    return f"{days:.0f} day" + ("" if round(days) == 1 else "s")


def _collect_dvr(cur, rules, open_keys):
    if "dvr_offline" not in rules:
        return
    cur.execute("SELECT value FROM dvr_settings WHERE key = 'alerts_enabled'")
    row = cur.fetchone()
    muted = row is not None and row["value"] != "1"
    cur.execute("""
        SELECT d.id, d.name, d.ip, d.port, d.status, d.went_offline, l.name AS loc, h.id AS hid, h.name AS hosp
        FROM dvr_devices d JOIN dvr_locations l ON l.id = d.location_id JOIN dvr_hospitals h ON h.id = l.hospital_id
    """)
    for d in cur.fetchall():
        since = f" since {_aware(d['went_offline']).astimezone():%d %b %H:%M}" if d["went_offline"] else ""
        yield Condition(key=f"dvr:{d['id']}:offline", rule="dvr_offline", source="dvr", hospital_id=d["hid"],
                        title=f"DVR offline: {d['name']} at {d['hosp']} / {d['loc']}", muted=muted,
                        detail=f"{d['name']} ({d['ip']}:{d['port']}) at {d['hosp']}, {d['loc']} is not answering{since}.",
                        active=None if d["status"] == "unknown" else d["status"] == "offline")


def _collect_dbmon(cur, rules, open_keys):
    want_watch, want_loc = "dbmon_stopped" in rules, "dbmon_location_stopped" in rules
    if not (want_watch or want_loc):
        return
    cur.execute("""SELECT id, schema_name, table_name, display_name, alerts_enabled, last_check
                   FROM dbmon_watches WHERE monitoring""")
    for w in cur.fetchall():
        name = w["display_name"] or f"{w['schema_name']}.{w['table_name']}"
        chk = as_json(w["last_check"]) or None
        base = dict(source="dbmon", watch_id=w["id"])
        dead = None if not chk else bool(chk.get("error")) or bool(chk.get("is_dead"))
        if want_watch:
            if chk and chk.get("error"):
                detail = f"DB Monitor can't check {name}: {str(chk['error'])[:300]}"
            else:
                last = (chk or {}).get("last_row_time")
                detail = f"No new rows in {w['schema_name']}.{w['table_name']} for 5+ minutes." + (f" Last row: {last}." if last else "")
            yield Condition(key=f"dbmon:{w['id']}:stopped", rule="dbmon_stopped", title=f"Data stopped: {name}",
                            detail=detail, active=dead, muted=not w["alerts_enabled"], **base)
        if want_loc and chk and chk.get("location_col"):
            cur.execute("""SELECT id, location_value, alerts_enabled, recent_rows, last_seen
                           FROM dbmon_watch_locations WHERE watch_id = %s AND monitoring""", (w["id"],))
            for loc in cur.fetchall():
                # A whole-table stop is one incident, not one per location.
                active = None if dead else (loc["recent_rows"] or 0) == 0
                seen = f" Last row {_aware(loc['last_seen']).astimezone():%d %b %H:%M}." if loc["last_seen"] else ""
                yield Condition(key=f"dbmon:{w['id']}:loc:{loc['id']}", rule="dbmon_location_stopped",
                                title=f"{loc['location_value']} stopped sending data ({name})",
                                detail=f"No rows from {loc['location_value']} in {name} for 5+ minutes; other locations are still live.{seen}",
                                active=active, muted=not (w["alerts_enabled"] and loc["alerts_enabled"]), **base)


_KIND_LABEL = {"tcp": "TCP", "rtsp": "RTSP", "http": "HTTP", "ssl": "SSL", "ping": "Ping"}


def _collect_checks(cur, rules, open_keys):
    want_down, want_cert = "check_down" in rules, "cert_expiring" in rules
    if not (want_down or want_cert):
        return
    cur.execute("""SELECT id, name, kind, target, enabled, alerts_enabled, status, last_message, cert_expires_at
                   FROM endpoint_checks""")
    now = utcnow()
    for c in cur.fetchall():
        base = dict(source="check", muted=not c["alerts_enabled"])
        label = f"{_KIND_LABEL.get(c['kind'], c['kind'])} {c['target']}"
        if want_down:
            active = False if not c["enabled"] else (None if c["status"] == "pending" else c["status"] == "down")
            yield Condition(key=f"check:{c['id']}:down", rule="check_down", title=f"Check failing: {c['name']}",
                            detail=f"{label}: {c['last_message'] or 'no answer'}", active=active, **base)
        if want_cert:
            exp = _aware(c["cert_expires_at"])
            days = (exp - now).total_seconds() / 86400 if exp else None
            limit = rules["cert_expiring"].threshold or 14
            active = False if not c["enabled"] else (None if days is None else days <= limit)
            when = "has expired" if days is not None and days < 0 else f"expires in {int(days)} days" if days is not None else ""
            yield Condition(key=f"check:{c['id']}:cert", rule="cert_expiring", title=f"Certificate expiring: {c['name']}",
                            detail=f"The certificate for {label} {when} ({exp:%d %b %Y})." if exp else label,
                            active=active, value=round(days, 1) if days is not None else None, **base)


LOG_WINDOW_MINUTES = 5
_ERROR_LEVELS = ("emergency", "alert", "critical", "error")


def _collect_logs(cur, rules, open_keys):
    """Error burst: at least `threshold` error-or-worse log entries from one server in 5 minutes."""
    if "log_errors" not in rules:
        return
    limit = rules["log_errors"].threshold or 50
    cur.execute("SELECT table_name, system_name, location, alerts_enabled FROM machine_registry")
    machines = {r["table_name"]: r for r in cur.fetchall()}
    cur.execute("""SELECT server_table, COUNT(*) AS n, MAX(app) AS app FROM log_entries
                   WHERE ts > NOW() - make_interval(mins => %s) AND level = ANY(%s)
                   GROUP BY server_table""", (LOG_WINDOW_MINUTES, list(_ERROR_LEVELS)))
    counts = {r["server_table"]: r for r in cur.fetchall()}
    cur.execute("""SELECT DISTINCT ON (server_table) server_table, app, message FROM log_entries
                   WHERE ts > NOW() - make_interval(mins => %s) AND level = ANY(%s)
                   ORDER BY server_table, ts DESC""", (LOG_WINDOW_MINUTES, list(_ERROR_LEVELS)))
    latest = {r["server_table"]: r for r in cur.fetchall()}
    for t, m in machines.items():
        key = f"server:{t}:logerrors"
        n = int(counts[t]["n"]) if t in counts else 0
        if n == 0 and key not in open_keys:
            continue
        name = f"{m['system_name']} ({m['location']})"
        active = n >= (limit / 2 if key in open_keys else limit)
        last = latest.get(t)
        sample = f" Latest: {(last['app'] + ': ') if last and last['app'] else ''}{str(last['message'])[:300]}" if last else ""
        yield Condition(key=key, rule="log_errors", source="server", server_table=t, muted=not m["alerts_enabled"],
                        title=f"Error burst in logs on {name}", value=float(n),
                        detail=f"{n} error log entries in the last {LOG_WINDOW_MINUTES} minutes (limit {limit:g}).{sample}",
                        active=active)


_CLOUD_LABEL = {"ec2": "EC2 instance", "rds": "RDS database", "s3": "S3 bucket"}


def _collect_cloud(cur, rules, open_keys):
    """Cloud resources: unhealthy (failed status checks, broken RDS state) and high CPU."""
    want_health, want_cpu = "cloud_unhealthy" in rules, "cloud_cpu" in rules
    if not (want_health or want_cpu):
        return
    cur.execute("SELECT id, name, enabled, alerts_enabled, sync_secs, last_sync_at FROM cloud_accounts")
    accounts = {r["id"]: r for r in cur.fetchall()}
    cur.execute("""SELECT id, account_id, kind, region, resource_id, name, state, health, health_detail, cpu_percent
                   FROM cloud_resources""")
    now = utcnow()
    for r in cur.fetchall():
        a = accounts.get(r["account_id"])
        if a is None:
            continue
        label = f"{_CLOUD_LABEL.get(r['kind'], r['kind'])} {r['name']}"
        where = f"{a['name']} · {r['region']}"
        base = dict(source="cloud", muted=not a["alerts_enabled"])
        last = _aware(a["last_sync_at"])
        stale = not a["enabled"] or last is None or now - last > timedelta(seconds=3 * (a["sync_secs"] or 300) + 120)
        if want_health:
            key = f"cloud:{r['id']}:health"
            yield Condition(key=key, rule="cloud_unhealthy", title=f"Cloud resource unhealthy: {label}",
                            detail=f"{label} ({where}): {r['health_detail'] or r['state']}",
                            active=None if stale else r["health"] == "impaired", **base)
        if want_cpu and r["kind"] in ("ec2", "rds"):
            key = f"cloud:{r['id']}:cpu"
            v = num(r["cpu_percent"])
            rule = rules["cloud_cpu"]
            if v is None and key not in open_keys:
                continue
            yield Condition(key=key, rule="cloud_cpu", title=f"High CPU on {label}", value=v,
                            detail=f"{label} ({where}) CPU {v}% (limit {rule.threshold:g}%).",
                            active=None if stale or v is None else _metric(rule, key, open_keys, v), **base)


def _collect_backups(cur, rules, open_keys):
    """Backup jobs that missed their schedule or reported a failure."""
    want_missed, want_failed = "backup_missed" in rules, "backup_failed" in rules
    if not (want_missed or want_failed):
        return
    cur.execute("""SELECT id, name, group_name, enabled, alerts_enabled, every_hours, grace_minutes, created_at,
                          last_ok_at, last_ping_at, last_status, last_message FROM backup_jobs""")
    now = utcnow()
    for j in cur.fetchall():
        base = dict(source="backup", muted=not j["alerts_enabled"])
        name = j["name"] + (f" ({j['group_name']})" if j["group_name"] else "")
        last_ok = _aware(j["last_ok_at"])
        due = (last_ok or _aware(j["created_at"]) or now) + timedelta(hours=j["every_hours"] or 24, minutes=j["grace_minutes"] or 0)
        if want_missed:
            since = f"last success {last_ok.astimezone():%d %b %H:%M}" if last_ok else "it has never reported success"
            yield Condition(key=f"backup:{j['id']}:missed", rule="backup_missed", title=f"Backup didn't run: {name}",
                            detail=f"No successful run of {name} within {j['every_hours']:g} h + {j['grace_minutes']} min grace ({since}).",
                            active=bool(j["enabled"]) and now > due and j["last_status"] != "fail", **base)
        if want_failed:
            yield Condition(key=f"backup:{j['id']}:failed", rule="backup_failed", title=f"Backup failed: {name}",
                            detail=f"{name} reported a failure" + (f": {str(j['last_message'])[:300]}" if j["last_message"] else "."),
                            active=bool(j["enabled"]) and j["last_status"] == "fail", **base)


def _collect_security(cur, rules, open_keys):
    """Unacknowledged changes to critical files, and vulnerabilities at or above the score threshold."""
    want_fim, want_vuln = "file_changed" in rules, "vuln_critical" in rules
    if not (want_fim or want_vuln):
        return
    cur.execute("SELECT table_name, system_name, location, alerts_enabled FROM machine_registry")
    machines = {r["table_name"]: r for r in cur.fetchall()}
    if want_fim:
        cur.execute("""SELECT table_name, COUNT(*) AS n, MIN(path) AS path FROM fim_events
                       WHERE acknowledged_at IS NULL AND severity = 'high' GROUP BY table_name""")
        fim = {r["table_name"]: r for r in cur.fetchall()}
        for t, m in machines.items():
            key = f"server:{t}:fim"
            f = fim.get(t)
            if f is None and key not in open_keys:
                continue
            n = int(f["n"]) if f else 0
            yield Condition(key=key, rule="file_changed", source="security", server_table=t, muted=not m["alerts_enabled"],
                            title=f"Critical file changed on {m['system_name']} ({m['location']})", value=float(n),
                            detail=(f"{n} unacknowledged change(s) to security-critical files, e.g. {f['path']}. "
                                    "Check it was expected, then acknowledge it on the Security page.") if f else "",
                            active=n > 0)
    if want_vuln:
        limit = rules["vuln_critical"].threshold or 9.0
        cur.execute("""SELECT f.table_name, COUNT(DISTINCT f.vuln_id) AS n, MAX(a.score) AS top
                       FROM vuln_findings f JOIN vuln_advisories a ON a.id = f.vuln_id
                       WHERE a.score >= %s OR (a.score IS NULL AND a.severity = 'critical')
                       GROUP BY f.table_name""", (limit,))
        vul = {r["table_name"]: r for r in cur.fetchall()}
        for t, m in machines.items():
            key = f"server:{t}:vulns"
            v = vul.get(t)
            if v is None and key not in open_keys:
                continue
            n = int(v["n"]) if v else 0
            yield Condition(key=key, rule="vuln_critical", source="security", server_table=t, muted=not m["alerts_enabled"],
                            title=f"Critical vulnerabilities on {m['system_name']} ({m['location']})", value=float(n),
                            detail=f"{n} known vulnerabilit{'y' if n == 1 else 'ies'} scoring {limit:g}+ in installed packages. "
                                   "Install the security updates (Security page lists them).", active=n > 0)


ENGINE_LABEL = {"postgresql": "PostgreSQL", "mysql": "MySQL", "mariadb": "MariaDB", "mongodb": "MongoDB", "redis": "Redis"}


def _collect_databases(cur, rules, open_keys):
    """Database health targets: unreachable, connections near the limit, replication lag, blocked sessions, long queries."""
    names = ("db_down", "db_connections", "db_replication_lag", "db_blocked", "db_long_query")
    if not any(n in rules for n in names):
        return
    cur.execute("""SELECT id, name, engine, enabled, alerts_enabled, interval_secs, status, last_error, last_check_at, snapshot
                   FROM db_targets""")
    now = utcnow()
    for t in cur.fetchall():
        if not t["enabled"]:
            continue                                   # paused: open incidents close as "no longer monitored"
        base = dict(source="database", muted=not t["alerts_enabled"])
        label = f"{t['name']} ({ENGINE_LABEL.get(t['engine'], t['engine'])})"
        last = _aware(t["last_check_at"])
        stale = last is None or now - last > timedelta(seconds=3 * (t["interval_secs"] or 60) + 120)
        down = t["status"] == "down"
        if "db_down" in rules:
            yield Condition(key=f"db:{t['id']}:down", rule="db_down", title=f"Database unreachable: {label}",
                            detail=f"{label} can't be reached: {t['last_error'] or 'no answer'}",
                            active=None if stale or t["status"] == "unknown" else down, **base)
        snap = t["snapshot"] if isinstance(t["snapshot"], dict) else {}
        known = not (stale or down or not snap)
        conn = snap.get("connections") or {}
        if "db_connections" in rules:
            r, key, v = rules["db_connections"], f"db:{t['id']}:conn", num(conn.get("pct"))
            yield Condition(key=key, rule="db_connections", title=f"Connections near the limit on {label}", value=v,
                            detail=f"{conn.get('total')} of {conn.get('max')} connections in use ({v}%, limit {r.threshold:g}%).",
                            active=_metric(r, key, open_keys, v) if known else None, **base)
        if "db_replication_lag" in rules:
            r, key = rules["db_replication_lag"], f"db:{t['id']}:lag"
            rep = snap.get("replication") or {}
            v = num(rep.get("lag_secs"))
            broken = rep.get("role") == "replica" and (rep.get("io_running") == "No" or rep.get("sql_running") == "No")
            yield Condition(key=key, rule="db_replication_lag", title=f"Replication lag on {label}", value=v,
                            detail=(f"Replication stopped: {rep.get('error') or 'replica threads not running'}." if broken
                                    else f"Replica is {v:g} s behind (limit {r.threshold:g} s)." if v is not None else ""),
                            active=(broken or (v is not None and v >= r.threshold)) if known else None, **base)
        if "db_blocked" in rules:
            r, key = rules["db_blocked"], f"db:{t['id']}:blocked"
            n = len(snap.get("blocked") or [])
            yield Condition(key=key, rule="db_blocked", title=f"Blocked sessions on {label}", value=float(n),
                            detail=f"{n} session(s) waiting on locks held by others (limit {r.threshold:g}).",
                            active=n >= r.threshold if known else None, **base)
        if "db_long_query" in rules:
            r, key = rules["db_long_query"], f"db:{t['id']}:long"
            longest = max((x.get("seconds") or 0 for x in snap.get("long_running") or []), default=0)
            yield Condition(key=key, rule="db_long_query", title=f"Long-running query on {label}", value=float(longest),
                            detail=f"A query or transaction has been running {longest // 60} min (limit {r.threshold / 60:g} min).",
                            active=longest >= r.threshold if known else None, **base)


def _collect_network(cur, rules, open_keys):
    """SNMP devices: not answering; watched interfaces down or saturated."""
    if not any(n in rules for n in ("snmp_down", "net_if_down", "net_if_util")):
        return
    cur.execute("""SELECT id, name, host, enabled, alerts_enabled, interval_secs, status, last_error, last_poll_at,
                          watch_ifaces, snapshot FROM snmp_devices""")
    now = utcnow()
    for d in cur.fetchall():
        if not d["enabled"]:
            continue
        base = dict(source="network", muted=not d["alerts_enabled"])
        label = f"{d['name']} ({d['host']})"
        last = _aware(d["last_poll_at"])
        stale = last is None or now - last > timedelta(seconds=3 * (d["interval_secs"] or 300) + 120)
        down = d["status"] == "down"
        if "snmp_down" in rules:
            yield Condition(key=f"snmp:{d['id']}:down", rule="snmp_down", title=f"Network device not answering: {label}",
                            detail=f"{label} doesn't answer SNMP: {d['last_error'] or 'no reply'}",
                            active=None if stale or d["status"] == "unknown" else down, **base)
        snap = as_json(d["snapshot"]) or {}
        known = not (stale or down or not snap)
        watched = {int(x) for x in (as_json(d["watch_ifaces"]) or []) if str(x).isdigit()}
        for i in snap.get("interfaces") or []:
            if i.get("index") not in watched:
                continue
            nm = i.get("name") or i.get("index")
            nice = f"{nm}{' (' + i['alias'] + ')' if i.get('alias') else ''} on {d['name']}"
            if "net_if_down" in rules:
                yield Condition(key=f"snmp:{d['id']}:if{i['index']}:down", rule="net_if_down", title=f"Interface down: {nice}",
                                detail=f"{nice} is {i.get('oper')} (administratively {i.get('admin')}).",
                                active=(i.get("oper") != "up" and i.get("admin") != "down") if known else None, **base)
            if "net_if_util" in rules:
                r, key, v = rules["net_if_util"], f"snmp:{d['id']}:if{i['index']}:util", num(i.get("util_pct"))
                yield Condition(key=key, rule="net_if_util", title=f"Interface saturated: {nice}", value=v,
                                detail=f"{v}% of {i.get('speed_mbps')} Mbit/s in use (limit {r.threshold:g}%).",
                                active=_metric(r, key, open_keys, v) if known else None, **base)


# ═══════════════════════ runner ═══════════════════════

def tick(session_factory) -> int:
    """One full cycle. Returns how many notifications were scheduled."""
    now = utcnow()
    with session_factory() as db:
        conds, ok = collect(db)
        s = load_settings(db, now)
        outbox = run_cycle(db, conds, ok, now, s)
        db.commit()
        dispatch(db, outbox, s.public_url)
    _recovery_rules(session_factory, s.public_url)
    return len(outbox)


def _recovery_rules(session_factory, public_url: str) -> None:
    """Automation: propose restarts for recovery rules whose target stayed down (an admin still approves)."""
    from app.services import automation  # noqa: PLC0415
    try:
        with session_factory() as db:
            new_ids = automation.evaluate_rules(db)
            db.commit()
            for aid in new_ids:
                from app.models.automation import AutomationAction  # noqa: PLC0415
                act = db.get(AutomationAction, aid)
                cur = _cursor(db)
                cur.execute("SELECT system_name FROM machine_registry WHERE table_name = %s", (act.table_name,))
                row = cur.fetchone()
                automation.notify_approval(db, act, row["system_name"] if row else act.table_name, public_url)
                db.commit()
    except Exception as e:                      # never break the incident engine
        log.warning("recovery rules: %s", e)


class EngineThread(threading.Thread):
    """Background loop; holds a Postgres advisory lock so only one runs."""

    def __init__(self, engine, session_factory):
        super().__init__(name="incident-engine", daemon=True)
        self.engine, self.session_factory = engine, session_factory
        self.stop_event = threading.Event()

    def run(self):
        lock_conn = None
        while not self.stop_event.is_set():
            try:
                if lock_conn is None:
                    lock_conn = self.engine.raw_connection()
                    cur = lock_conn.cursor()
                    cur.execute("SELECT pg_try_advisory_lock(%s)", (ENGINE_LOCK_ID,))
                    got = cur.fetchone()[0]
                    lock_conn.commit()
                    if not got:
                        lock_conn.close()
                        lock_conn = None
                        self.stop_event.wait(60)     # another worker runs the engine
                        continue
                    log.info("Incident engine started (every %ss)", ENGINE_INTERVAL)
                tick(self.session_factory)
            except Exception:
                log.exception("Incident engine cycle failed")
                if lock_conn is not None:
                    try:
                        lock_conn.close()
                    except Exception:
                        pass
                    lock_conn = None
            self.stop_event.wait(ENGINE_INTERVAL)
        if lock_conn is not None:
            lock_conn.close()
