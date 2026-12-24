"""Monitoring checks ported from the legacy offline_checker (app/services/monitor.py)."""
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from sqlalchemy import text

from app.services import monitor
from tests.conftest import HDR

NOW = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)


def _on(Session):
    with Session() as db:
        db.execute(text("INSERT INTO app_settings VALUES ('platform_runs_checks', '1')"))
        db.commit()


# ── servers ──

def test_machine_status_follows_last_seen(db_session):
    with db_session() as db:
        db.execute(text("DELETE FROM machine_registry"))
        db.execute(text("""INSERT INTO machine_registry (table_name, system_name, location, status, last_seen) VALUES
            ('m_fresh', 'a', 's', 'offline', :fresh), ('m_stale', 'b', 's', 'online', :stale),
            ('m_never', 'c', 's', 'online', NULL)"""),
                   {"fresh": (NOW - timedelta(seconds=10)).replace(tzinfo=None),
                    "stale": (NOW - timedelta(minutes=10)).replace(tzinfo=None)})
        assert monitor.update_machine_statuses(db, NOW) == 2
        st = dict(db.execute(text("SELECT table_name, status FROM machine_registry")).all())
    assert st == {"m_fresh": "online", "m_stale": "offline", "m_never": "online"}


# ── DVR ──

def test_dvr_needs_two_failed_pings_then_recovers():
    s1 = monitor.next_dvr_state("online", 0, None, False, NOW, fails_needed=2)
    assert s1 == {"fail_count": 1, "status": "online", "went_offline": None}
    s2 = monitor.next_dvr_state("online", 1, None, False, NOW, fails_needed=2)
    assert s2["status"] == "offline" and s2["went_offline"] == NOW and s2["alert_sent"] is False
    s3 = monitor.next_dvr_state("offline", 2, NOW, False, NOW + timedelta(minutes=1), fails_needed=2)
    assert s3["went_offline"] == NOW and "alert_sent" not in s3          # stays offline, keeps the time
    s4 = monitor.next_dvr_state("offline", 3, NOW, True, NOW, fails_needed=2)
    assert s4 == {"status": "online", "last_seen": NOW, "went_offline": None, "fail_count": 0, "alert_sent": False}


def test_check_dvr_stores_result(db_session):
    assert monitor.check_dvr(db_session, 701, ping=lambda ip, port: True, now=NOW) == "online"
    for _ in range(monitor.DVR_OFFLINE_AFTER_FAILS):
        status = monitor.check_dvr(db_session, 700, ping=lambda ip, port: False, now=NOW)
    assert status == "offline"
    with db_session() as db:
        rows = {r["id"]: r for r in db.execute(text("SELECT id, status, fail_count FROM dvr_devices")).mappings()}
    assert rows[701]["status"] == "online" and rows[701]["fail_count"] == 0
    assert rows[700]["status"] == "offline"
    assert monitor.check_dvr(db_session, 9999, ping=lambda ip, port: True) is None


def test_ping_interval_is_clamped():
    assert monitor.clean_ping_interval("5") == 10
    assert monitor.clean_ping_interval("99999") == 3600
    assert monitor.clean_ping_interval("abc") == 30


# ── DB Monitor ──

def test_pick_columns_follows_legacy_rules():
    cols = [{"column_name": "id", "data_type": "integer"},
            {"column_name": "updated_at", "data_type": "timestamp without time zone"},
            {"column_name": "Observation_Time", "data_type": "timestamp with time zone"},
            {"column_name": "Hospital_Location", "data_type": "text"},
            {"column_name": "Area", "data_type": "text"}]
    assert monitor.pick_columns(cols) == ("Observation_Time", "Hospital_Location", "Area")
    assert monitor.pick_columns([{"column_name": "x", "data_type": "integer"}]) == (None, None, None)
    assert monitor.pick_columns([{"column_name": "d", "data_type": "date"},
                                 {"column_name": "site", "data_type": "text"}]) == ("d", "site", None)


def test_quoting_cannot_break_out():
    assert monitor._qi('x"; DROP TABLE y; --') == '"x""; DROP TABLE y; --"'


class FakeCursor:
    """Answers the queries check_watch sends, in order."""

    def __init__(self, columns, recent):
        self.columns, self.recent, self._rows = columns, recent, []

    def execute(self, q, params=None):
        if "information_schema.columns" in q:
            self._rows = self.columns
        elif "reltuples" in q:
            self._rows = [{"est": 5000}]
        elif "MAX(" in q and "GROUP BY" not in q:
            self._rows = [{"last_t": datetime(2026, 12, 5, 15, 29)}]
        elif "cnt5" in q:
            n = sum(r["recent_cnt"] for r in self.recent)
            self._rows = [{"cnt5": n, "cnt1": n // 2}]
        elif "GROUP BY" in q:
            self._rows = self.recent
        else:
            raise AssertionError(q)

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return self._rows


class FakeConn:
    def __init__(self, cur):
        self.cur, self.closed = cur, False

    def cursor(self):
        return self.cur

    def close(self):
        self.closed = True


def _unique_indexes(Session):
    with Session() as db:
        db.execute(text("CREATE UNIQUE INDEX ux_loc ON dbmon_watch_locations (watch_id, location_value)"))
        db.execute(text("CREATE UNIQUE INDEX ux_area ON dbmon_watch_areas (watch_id, location_value, area_value)"))
        db.commit()


def test_check_watch_stores_status_and_locations(db_session):
    _unique_indexes(db_session)
    monitor._cols_cache.clear()
    columns = [{"column_name": "ts", "data_type": "timestamp without time zone"},
               {"column_name": "Location", "data_type": "text"},
               {"column_name": "Area", "data_type": "text"}]
    t = datetime(2026, 12, 5, 15, 29)
    recent = [{"loc": "Vatika", "area": "Reception", "last_t": t, "recent_cnt": 7},
              {"loc": "Vatika", "area": "OPD", "last_t": t, "recent_cnt": 3},
              {"loc": "Whitefield", "area": None, "last_t": t, "recent_cnt": 0}]
    conn = FakeConn(FakeCursor(columns, recent))
    result = monitor.check_watch(db_session, 10, connect=lambda w: conn)
    assert result["is_dead"] is False and result["rows_last_5min"] == 10 and result["total_rows"] == 5000
    assert conn.closed
    with db_session() as db:
        stored = json.loads(db.execute(text("SELECT last_check FROM dbmon_watches WHERE id = 10")).scalar())
        locs = dict(db.execute(text("SELECT location_value, recent_rows FROM dbmon_watch_locations WHERE watch_id = 10")).all())
        areas = {(a, b): n for a, b, n in db.execute(text(
            "SELECT location_value, area_value, recent_rows FROM dbmon_watch_areas WHERE watch_id = 10")).all()}
    assert stored["location_col"] == "Location"
    # Vatika: 7 + 3; JP Nagar sent nothing in 24h → 0; Whitefield is new
    assert locs == {"Vatika": 10, "JP Nagar": 0, "Whitefield": 0}
    assert areas[("Vatika", "OPD")] == 3 and areas[("Whitefield", "(blank)")] == 0


def test_check_watch_records_errors(db_session):
    def boom(_w):
        raise RuntimeError("could not connect to server")
    assert monitor.check_watch(db_session, 11, connect=boom) == {"error": "could not connect to server"}
    with db_session() as db:
        assert "could not connect" in db.execute(text("SELECT last_check FROM dbmon_watches WHERE id = 11")).scalar()


def test_missing_table_is_reported(db_session):
    monitor._cols_cache.clear()
    conn = FakeConn(FakeCursor([], []))
    assert monitor.check_watch(db_session, 11, connect=lambda w: conn) == {"error": "Table public.billing not found"}


# ── runner + switch ──

def test_tick_does_nothing_until_switched_on(db_session):
    calls = []
    with ThreadPoolExecutor(2) as pool:
        assert monitor.tick(db_session, pool, monitor.Schedule(), ping=lambda *a: calls.append(a) or True,
                            purge=lambda: calls.append("purge")) is False
    assert calls == []


def test_tick_runs_everything_when_on(db_session):
    _on(db_session)
    pinged, purged, checked = [], [], []
    # One worker: the tests share a single in-memory SQLite connection, which threads can't use at the same time.
    with ThreadPoolExecutor(1) as pool:
        assert monitor.tick(db_session, pool, monitor.Schedule(),
                            ping=lambda ip, port: pinged.append(ip) or True,
                            connect=lambda w: checked.append(w["id"]) or (_ for _ in ()).throw(RuntimeError("x")),
                            purge=lambda: purged.append(1) or {})
    assert sorted(pinged) == ["10.1.1.5", "10.1.1.6"]
    assert sorted(checked) == [10, 11]
    assert purged == [1]
    with db_session() as db:
        assert db.execute(text("SELECT value FROM app_settings WHERE key = 'platform_checks_last_run'")).scalar()


def test_switch_in_delivery_settings(client, db_session):
    client.post("/api/auth/login", json={"username": "admin", "password": "Admin@123"}, headers=HDR)
    d = client.get("/api/alerts/delivery").json()
    assert d["platform_runs_checks"] is False and d["checks_last_run"] is None
    d["platform_runs_checks"] = True
    r = client.put("/api/alerts/delivery", json=d, headers=HDR)
    assert r.status_code == 200 and r.json()["platform_runs_checks"] is True
    with db_session() as db:
        assert monitor.enabled(db)
