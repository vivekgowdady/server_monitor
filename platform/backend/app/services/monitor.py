"""
Monitoring checks, ported from the legacy offline_checker.py so the old app
can be retired.

Off by default. When an admin turns on Alerts → Delivery → "Run checks in this
app" (app_settings.platform_runs_checks = "1"), this runner takes over, and the
legacy checker sees the same setting and stands down:

  • machine_registry.status   online / offline from last_seen, every cycle
  • DVR pings                 TCP connect; offline after N failed pings in a row
  • DB Monitor watches        live / dead, row counts, per-location and per-area state
  • data retention            purge old metric rows every few hours

It only records state. Notifications come from the incident engine, which reads
the same columns, so the legacy emails stop along with the legacy checker. The
legacy-only email bookkeeping (alert_sent, was_dead, last_alert_sent) is left
alone.

One runner per deployment (Postgres advisory lock), like the other runners.
"""
from __future__ import annotations

import logging
import os
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.db import lock_connection
from app.services import app_settings as settings_store

log = logging.getLogger("monitor")

SWITCH_KEY = "platform_runs_checks"
HEARTBEAT_KEY = "platform_checks_last_run"
RUNNER_LOCK_ID = 74210501

from app.services.metrics import offline_after  # noqa: E402  (per server: follows its report interval)
CYCLE_SECS = int(os.getenv("CHECK_INTERVAL_SECS", "15"))
DBMON_EVERY = int(os.getenv("DBMON_CHECK_INTERVAL_SECS", "60"))
PURGE_EVERY = float(os.getenv("PURGE_INTERVAL_HOURS", "6")) * 3600
DVR_OFFLINE_AFTER_FAILS = int(os.getenv("DVR_OFFLINE_AFTER_FAILS", "2"))
DVR_CONCURRENCY = int(os.getenv("DVR_CONCURRENCY", "16"))
DBMON_CONCURRENCY = int(os.getenv("DBMON_CONCURRENCY", "4"))

# Same as the legacy DB Monitor
DEAD_THRESHOLD_MINUTES = 5
MAX_LOCATION_ROWS = 500
COLS_CACHE_TTL = 300
# The app DB session runs in Asia/Kolkata, so naive external timestamps are IST.
APP_DB_TZ = timezone(timedelta(hours=5, minutes=30))


def enabled(db: Session) -> bool:
    return settings_store.get(db, SWITCH_KEY, "0") == "1"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(dt):
    if dt is None:
        return None
    if isinstance(dt, str):
        try:
            dt = datetime.fromisoformat(dt)
        except ValueError:
            return None
    if not isinstance(dt, datetime):
        if hasattr(dt, "toordinal"):       # a plain date column → midnight
            return datetime(dt.year, dt.month, dt.day, tzinfo=APP_DB_TZ)
        return None
    return dt.replace(tzinfo=APP_DB_TZ) if dt.tzinfo is None else dt


def _is_pg(db: Session) -> bool:
    return db.get_bind().dialect.name == "postgresql"


# ═══════════════════════ servers ═══════════════════════

def update_machine_statuses(db: Session, now: datetime | None = None) -> int:
    """Write online / offline to machine_registry.status. Machines that never
    reported keep their status, as before. Returns how many changed."""
    now = now or _now()
    changed = 0
    rows = db.execute(text("SELECT table_name, status, last_seen, report_interval FROM machine_registry")).mappings().all()
    for r in rows:
        seen = r["last_seen"]
        if isinstance(seen, str):
            try:
                seen = datetime.fromisoformat(seen)
            except ValueError:
                seen = None
        if seen is None:
            continue
        if seen.tzinfo is None:          # as the legacy checker: naive = UTC
            seen = seen.replace(tzinfo=timezone.utc)
        new = "offline" if (now - seen).total_seconds() > offline_after(r.get("report_interval")) else "online"
        if r["status"] != new:
            db.execute(text("UPDATE machine_registry SET status = :s WHERE table_name = :t"),
                       {"s": new, "t": r["table_name"]})
            changed += 1
    return changed


# ═══════════════════════ DVR ═══════════════════════

def tcp_ping(ip: str, port, timeout: float = 3) -> bool:
    try:
        with socket.create_connection((ip, int(port)), timeout=timeout):
            return True
    except (OSError, ValueError):
        return False


def clean_ping_interval(value, default: int = 30) -> int:
    try:
        return max(10, min(3600, int(str(value).strip())))
    except (TypeError, ValueError):
        return default


def dvr_interval(db: Session) -> int:
    v = db.execute(text("SELECT value FROM dvr_settings WHERE key = 'ping_interval_sec'")).scalar()
    return clean_ping_interval(v)


def next_dvr_state(status: str, fail_count: int, went_offline, online: bool, now: datetime,
                   fails_needed: int = DVR_OFFLINE_AFTER_FAILS) -> dict:
    """The legacy transition rules: one good ping → online and counters reset;
    offline only after `fails_needed` failed pings in a row."""
    if online:
        return {"status": "online", "last_seen": now, "went_offline": None, "fail_count": 0, "alert_sent": False}
    fails = (fail_count or 0) + 1
    out = {"fail_count": fails, "status": status, "went_offline": went_offline}
    if fails >= fails_needed:
        out["status"] = "offline"
        if status != "offline":
            out["went_offline"] = now
            out["alert_sent"] = False
    return out


def check_dvr(session_factory, device_id: int, ping=tcp_ping, now: datetime | None = None) -> str | None:
    """Ping one DVR and store the result. Returns the new status, or None if it's gone."""
    with session_factory() as db:
        dev = db.execute(text("SELECT ip, port FROM dvr_devices WHERE id = :i"), {"i": device_id}).mappings().first()
    if not dev:
        return None
    online = ping(dev["ip"], dev["port"])        # no DB connection held while pinging
    now = now or _now()
    with session_factory() as db:
        lock = " FOR UPDATE" if _is_pg(db) else ""
        row = db.execute(text(f"SELECT status, fail_count, went_offline FROM dvr_devices WHERE id = :i{lock}"),
                         {"i": device_id}).mappings().first()
        if not row:
            return None
        new = next_dvr_state(row["status"], row["fail_count"], row["went_offline"], online, now)
        sets = ", ".join(f"{k} = :{k}" for k in new)
        db.execute(text(f"UPDATE dvr_devices SET {sets} WHERE id = :id"), {**new, "id": device_id})
        db.commit()
        return new["status"]


# ═══════════════════════ DB Monitor ═══════════════════════

def _qi(name) -> str:
    """Quote an identifier; embedded double quotes are doubled."""
    return '"' + str(name).replace('"', '""') + '"'


def external_connect(watch: dict):
    import psycopg2  # noqa: PLC0415
    from psycopg2.extras import RealDictCursor  # noqa: PLC0415
    return psycopg2.connect(host=watch["host"], port=watch["port"], dbname=watch["dbname"],
                            user=watch["username"], password=watch["password"], connect_timeout=5,
                            options="-c statement_timeout=15000", cursor_factory=RealDictCursor)


_TIME_TYPES = ("timestamp with time zone", "timestamp without time zone", "date",
               "time with time zone", "time without time zone")
_PREFERRED_TIME = ("observation_time", "created_at", "inserted_at", "recorded_at", "ts", "timestamp", "time",
                   "updated_at", "date", "event_time", "log_time", "report_time")


def pick_columns(columns: list[dict]) -> tuple[str | None, str | None, str | None]:
    """(time, location, area) columns from information_schema rows
    [{column_name, data_type}] in ordinal order — the legacy detection rules."""
    time_rows = [c for c in columns if c["data_type"] in _TIME_TYPES]
    time_col = None
    by_lower = {c["column_name"].lower(): c for c in time_rows}
    for p in _PREFERRED_TIME:
        if p in by_lower:
            time_col = by_lower[p]["column_name"]
            break
    if time_col is None:
        for t in _TIME_TYPES:
            m = next((c for c in time_rows if c["data_type"] == t), None)
            if m:
                time_col = m["column_name"]
                break
    if time_col is None:
        return None, None, None
    names = [c["column_name"] for c in columns]
    lower = {n.lower(): n for n in names}
    loc = next((lower[e] for e in ("location", "site", "branch", "hospital", "clinic") if e in lower), None)
    if loc is None:
        loc = next((n for n in names if "location" in n.lower()), None)
    area = next((lower[e] for e in ("area", "room", "zone") if e in lower), None) if loc else None
    return time_col, loc, area


_cols_cache: dict[int, tuple[float, tuple, tuple]] = {}
_cols_lock = threading.Lock()


def _columns(cur, watch_id: int, sig: tuple, schema: str, table: str):
    with _cols_lock:
        hit = _cols_cache.get(watch_id)
        if hit and hit[0] > time.monotonic() and hit[1] == sig:
            return hit[2], True
    cur.execute("""SELECT column_name, data_type FROM information_schema.columns
                   WHERE table_schema = %s AND table_name = %s ORDER BY ordinal_position""", (schema, table))
    rows = [dict(r) for r in cur.fetchall()]
    cols = pick_columns(rows)
    if rows and cols[0]:
        with _cols_lock:
            _cols_cache[watch_id] = (time.monotonic() + COLS_CACHE_TTL, sig, cols)
    return cols, bool(rows)


def roll_up(raw_rows, has_area: bool) -> dict:
    """Group (loc, area, last_t, recent_cnt) rows into locations with nested areas."""
    locs: dict = {}
    for r in raw_rows:
        lv = r["loc"] if r["loc"] is not None else "(blank)"
        recent = r["recent_cnt"] or 0
        last_t = r["last_t"]
        e = locs.setdefault(str(lv), {"last_t": None, "recent_cnt": 0, "areas": {}})
        e["recent_cnt"] += recent
        if last_t and (e["last_t"] is None or _aware(last_t) > _aware(e["last_t"])):
            e["last_t"] = last_t
        if has_area:
            av = r["area"] if r["area"] is not None else "(blank)"
            e["areas"][str(av)] = {"last_t": last_t, "recent_cnt": recent}
    return locs


def _sync_items(db: Session, watch_id: int, locs: dict, has_area: bool) -> None:
    """Upsert newly seen locations / areas and store last_seen + recent_rows for each."""
    for lv in locs:
        db.execute(text("""INSERT INTO dbmon_watch_locations (watch_id, location_value) VALUES (:w, :l)
                           ON CONFLICT (watch_id, location_value) DO NOTHING"""), {"w": watch_id, "l": lv})
        if has_area:
            for av in locs[lv]["areas"]:
                db.execute(text("""INSERT INTO dbmon_watch_areas (watch_id, location_value, area_value)
                                   VALUES (:w, :l, :a) ON CONFLICT (watch_id, location_value, area_value) DO NOTHING"""),
                           {"w": watch_id, "l": lv, "a": av})

    def store(table: str, row, data) -> None:
        recent = (data["recent_cnt"] or 0) if data else 0
        last_t = data["last_t"] if data else None
        newer = last_t is not None and _aware(last_t) != _aware(row["last_seen"])
        if newer or row["recent_rows"] != recent:
            db.execute(text(f"UPDATE {table} SET last_seen = COALESCE(:s, last_seen), recent_rows = :r WHERE id = :i"),
                       {"s": _aware(last_t) if newer else None, "r": recent, "i": row["id"]})

    for loc in db.execute(text("SELECT id, location_value, last_seen, recent_rows FROM dbmon_watch_locations "
                               "WHERE watch_id = :w"), {"w": watch_id}).mappings().all():
        store("dbmon_watch_locations", loc, locs.get(loc["location_value"]))
    if has_area:
        for a in db.execute(text("SELECT id, location_value, area_value, last_seen, recent_rows FROM dbmon_watch_areas "
                                 "WHERE watch_id = :w"), {"w": watch_id}).mappings().all():
            ld = locs.get(a["location_value"])
            store("dbmon_watch_areas", a, ld["areas"].get(a["area_value"]) if ld else None)


def _store_check(db: Session, watch_id: int, result: dict) -> None:
    import json  # noqa: PLC0415
    db.execute(text("UPDATE dbmon_watches SET last_check = :c, last_checked_at = :t WHERE id = :i"),
               {"c": json.dumps(result, default=str), "t": _now(), "i": watch_id})


def check_watch(session_factory, watch_id: int, connect=external_connect) -> dict | None:
    """Evaluate one watched table on its external PostgreSQL and store the
    result where the DB Monitor page and the incident engine read it."""
    with session_factory() as db:
        w = db.execute(text("""
            SELECT w.id, w.conn_id, w.schema_name, w.table_name, w.monitoring,
                   c.host, c.port, c.dbname, c.username, c.password
            FROM dbmon_watches w JOIN dbmon_connections c ON c.id = w.conn_id WHERE w.id = :i
        """), {"i": watch_id}).mappings().first()
    if not w or not w["monitoring"]:
        return None
    w = dict(w)
    schema, table = w["schema_name"], w["table_name"]
    ext = None
    try:
        ext = connect(w)
        cur = ext.cursor()
        (time_col, loc_col, area_col), exists = _columns(cur, watch_id, (w["conn_id"], schema, table), schema, table)
        if not exists:
            result = {"error": f"Table {schema}.{table} not found"}
            with session_factory() as db:
                _store_check(db, watch_id, result)
                db.commit()
            return result

        cur.execute("""SELECT reltuples::BIGINT AS est FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                       WHERE n.nspname = %s AND c.relname = %s""", (schema, table))
        est = cur.fetchone()
        total_rows = int(est["est"]) if est and est["est"] is not None and est["est"] >= 0 else None

        last_row_time, rows5, rows1, raw = None, 0, 0, []
        if time_col:
            tbl, tc = f"{_qi(schema)}.{_qi(table)}", _qi(time_col)
            cur.execute(f"SELECT MAX({tc}) AS last_t FROM {tbl}")
            r = cur.fetchone()
            if r and r["last_t"]:
                last_row_time = r["last_t"].isoformat()
            cur.execute(f"SELECT COUNT(*) AS cnt5, COUNT(*) FILTER (WHERE {tc} > NOW() - INTERVAL '1 minute') AS cnt1 "
                        f"FROM {tbl} WHERE {tc} > NOW() - INTERVAL '{DEAD_THRESHOLD_MINUTES} minutes'")
            r = cur.fetchone()
            rows5, rows1 = r["cnt5"], r["cnt1"]
            if loc_col:
                area_sel = f", {_qi(area_col)} AS area" if area_col else ", NULL AS area"
                group = f"{_qi(loc_col)}, {_qi(area_col)}" if area_col else _qi(loc_col)
                cur.execute(f"""
                    SELECT {_qi(loc_col)} AS loc {area_sel}, MAX({tc}) AS last_t,
                           COUNT(*) FILTER (WHERE {tc} > NOW() - INTERVAL '{DEAD_THRESHOLD_MINUTES} minutes') AS recent_cnt
                    FROM {tbl} WHERE {tc} > NOW() - INTERVAL '1 day'
                    GROUP BY {group} ORDER BY last_t DESC LIMIT {MAX_LOCATION_ROWS}""")
                raw = cur.fetchall()
        ext.close()

        result = {"is_dead": rows5 == 0, "total_rows": total_rows, "last_row_time": last_row_time,
                  "rows_last_5min": rows5, "rows_last_1min": rows1,
                  "time_col": time_col, "location_col": loc_col, "area_col": area_col}
        with session_factory() as db:
            _store_check(db, watch_id, result)
            if loc_col:
                _sync_items(db, watch_id, roll_up(raw, bool(area_col)), bool(area_col))
            db.commit()
        return result
    except Exception as e:  # stored for the admin, like the legacy checker
        log.warning("DB Monitor check for watch %s failed: %s", watch_id, e)
        result = {"error": str(e).strip()[:500]}
        try:
            with session_factory() as db:
                _store_check(db, watch_id, result)
                db.commit()
        except Exception:
            log.exception("Could not store the DB Monitor error for watch %s", watch_id)
        return result
    finally:
        if ext is not None and not getattr(ext, "closed", True):
            ext.close()


# ═══════════════════════ runner ═══════════════════════

class Schedule:
    """When each part last ran (monotonic seconds)."""

    def __init__(self):
        self.dvr = self.dbmon = self.purge = float("-inf")
        self.dvr_every = 30


def tick(session_factory, pool: ThreadPoolExecutor, sched: Schedule, clock=time.monotonic,
         ping=tcp_ping, connect=external_connect, purge=None) -> bool:
    """One cycle. Returns False (and does nothing) while the switch is off."""
    with session_factory() as db:
        if not enabled(db):
            return False
        update_machine_statuses(db)
        settings_store.put(db, HEARTBEAT_KEY, _now().isoformat(timespec="seconds"))
        dvr_ids = dbmon_ids = []
        t = clock()
        if t - sched.dvr >= sched.dvr_every:
            sched.dvr, sched.dvr_every = t, dvr_interval(db)
            dvr_ids = list(db.execute(text("SELECT id FROM dvr_devices ORDER BY id")).scalars())
        if t - sched.dbmon >= DBMON_EVERY:
            sched.dbmon = t
            dbmon_ids = list(db.execute(text("SELECT id FROM dbmon_watches WHERE monitoring ORDER BY id")).scalars())
        db.commit()

    futures = [pool.submit(check_dvr, session_factory, i, ping) for i in dvr_ids]
    # DB Monitor queries can be heavy on the external databases: fewer at once.
    sem = threading.BoundedSemaphore(DBMON_CONCURRENCY)

    def one_watch(i):
        with sem:
            return check_watch(session_factory, i, connect)
    futures += [pool.submit(one_watch, i) for i in dbmon_ids]
    for f in futures:
        try:
            f.result(timeout=120)
        except Exception:
            log.exception("A check failed")

    if PURGE_EVERY > 0 and clock() - sched.purge >= PURGE_EVERY:
        sched.purge = clock()
        try:
            if purge is None:
                from app.services.retention import purge_old_data as purge  # noqa: PLC0415
            removed = purge()
            log.info("Retention purge done: %s", removed)
        except Exception:
            log.exception("Retention purge failed")
    return True


class MonitorRunner(threading.Thread):
    def __init__(self, engine, session_factory):
        super().__init__(name="monitor-checks", daemon=True)
        self.engine, self.session_factory = engine, session_factory
        self.stop_event = threading.Event()

    def run(self):
        lock_conn, sched, was_on = None, Schedule(), None
        with ThreadPoolExecutor(max_workers=DVR_CONCURRENCY + DBMON_CONCURRENCY, thread_name_prefix="monitor") as pool:
            while not self.stop_event.is_set():
                try:
                    if lock_conn is None:
                        lock_conn = lock_connection(self.engine)
                        cur = lock_conn.cursor()
                        cur.execute("SELECT pg_try_advisory_lock(%s)", (RUNNER_LOCK_ID,))
                        got = cur.fetchone()[0]
                        lock_conn.commit()
                        if not got:
                            lock_conn.close()
                            lock_conn = None
                            self.stop_event.wait(60)
                            continue
                    on = tick(self.session_factory, pool, sched)
                    if on != was_on:
                        log.info("Monitoring checks %s", "running in this app" if on
                                 else "left to the legacy checker (Alerts → Delivery to switch)")
                        was_on = on
                except Exception:
                    log.exception("Monitoring cycle failed")
                    if lock_conn is not None:
                        try:
                            lock_conn.close()
                        except Exception:
                            pass
                        lock_conn = None
                self.stop_event.wait(CYCLE_SECS)
        if lock_conn is not None:
            lock_conn.close()
