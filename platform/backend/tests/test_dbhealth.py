"""Database health: MySQL collector (scripted connection), checks and rates, API, incident conditions."""
from datetime import datetime, timedelta, timezone

import pytest
from cryptography.fernet import Fernet

from app.models.dbhealth import DbSample, DbTarget
from app.models.user import User
from app.services import dbhealth as svc
from app.services import incident_engine as eng
from tests.conftest import HDR
from tests.test_auth import login
from tests.test_secscan import FakeCur

NOW = datetime(2026, 12, 4, 10, tzinfo=timezone.utc)


class FakeMyCursor:
    def __init__(self, script, dict_mode=False):
        self.script, self.dict_mode, self.out = script, dict_mode, []

    def execute(self, sql, args=None):
        for key, val in self.script.items():
            if key in sql:
                if isinstance(val, Exception):
                    raise val
                self.out = val
                return
        self.out = []

    def fetchall(self):
        return self.out

    def fetchone(self):
        return self.out[0] if self.out else None


class FakeMyConn:
    def __init__(self, script):
        self.script = script

    def cursor(self, kind=None):
        return FakeMyCursor(self.script, kind is not None)

    def close(self):
        pass


def mysql_script(questions=1000, slow=3, lag=12):
    return {
        "SHOW GLOBAL STATUS": [("Threads_connected", "45"), ("Threads_running", "4"), ("Uptime", "86400"), ("Questions", str(questions)),
                               ("Com_rollback", "2"), ("Slow_queries", str(slow)), ("Innodb_buffer_pool_read_requests", "10000"),
                               ("Innodb_buffer_pool_reads", "100")],
        "SHOW GLOBAL VARIABLES": [("max_connections", "50"), ("version", "8.0.36"), ("read_only", "OFF")],
        "PROCESSLIST": [(17, "app", "shop", "10.0.0.9:51234", "Query", "Sending data", 2400,
                         "SELECT * FROM patients WHERE name = 'Asha Rao' AND id = 42")],
        "sys.innodb_lock_waits": [(21, 17, 30, "UPDATE orders SET paid = 1 WHERE id = 7"), (22, 17, 5, "UPDATE orders SET x = 2")],
        "SHOW REPLICA STATUS": [{"Seconds_Behind_Source": lag, "Replica_IO_Running": "Yes", "Replica_SQL_Running": "Yes",
                                 "Last_Error": ""}],
        "events_statements_summary_by_digest": [(500, 12.5, 6250.0, 900, "SELECT * FROM `orders` WHERE `id` = ?")],
        "information_schema.tables": [("shop", 1024 ** 3)],
    }


def test_collect_mysql_and_redaction():
    s = svc.collect_mysql(FakeMyConn(mysql_script()), collect_queries=False)
    assert s["connections"] == {"total": 45, "max": 50, "active": 4, "idle": None, "idle_in_tx": None, "pct": 90.0}
    assert s["long_running"][0]["seconds"] == 2400 and s["long_running"][0]["client"] == "10.0.0.9"
    assert s["long_running"][0]["query"] is None                      # off by default: no query text at all
    assert s["blocked"][0]["blocked_by"] == [17] and len(s["blocked"]) == 2
    assert s["replication"]["role"] == "replica" and s["replication"]["lag_secs"] == 12.0
    assert s["cache_hit"] == 99.0 and s["size_bytes"] == 1024 ** 3
    on = svc.collect_mysql(FakeMyConn(mysql_script()), collect_queries=True)
    assert on["long_running"][0]["query"] == "SELECT * FROM patients WHERE name = ? AND id = ?"   # literals gone


def test_normalise():
    assert svc.normalise("select 'it''s', 3.5, x1 from t where a=-2") == "select ?, ?, x1 from t where a=?"
    assert svc.normalise(None) is None


@pytest.fixture
def key(monkeypatch):
    monkeypatch.setenv("SETTINGS_ENCRYPTION_KEY", Fernet.generate_key().decode())


def _target(s, **kw):
    from app.services import notify
    t = DbTarget(name="shop", engine="mysql", host="db1", port=3306, username="mon", secret=notify.encrypt_config({"password": "pw!"}),
                 created_at=NOW, snapshot={}, interval_secs=60, enabled=True, alerts_enabled=True, status="unknown", **kw)
    s.add(t)
    s.flush()
    return t


def test_check_target_rates_and_failure(db_session, key):
    with db_session() as s:
        t = _target(s)
        seen = {}

        def conn_ok(target, pw):
            seen["pw"] = pw
            return FakeMyConn(mysql_script(questions=1000, slow=3))
        svc.check_target(s, t, NOW, conn_ok)
        assert seen["pw"] == "pw!" and t.status == "ok" and t.snapshot["rate"] is None
        svc.check_target(s, t, NOW + timedelta(seconds=60), lambda *_: FakeMyConn(mysql_script(questions=7000, slow=5)))
        assert t.snapshot["rate"] == 100.0 and t.snapshot["slow_queries_new"] == 2

        def boom(target, pw):
            raise RuntimeError(f"Access denied for user 'mon' (using password: {pw})")
        svc.check_target(s, t, NOW + timedelta(seconds=120), boom)
        assert t.status == "down" and "pw!" not in t.last_error and "•••" in t.last_error
        s.commit()
        ups = [x.up for x in s.query(DbSample).order_by(DbSample.ts)]
        assert ups == [True, True, False]
        assert svc.due(s, NOW + timedelta(seconds=150)) == [] and svc.due(s, NOW + timedelta(seconds=181)) == [t.id]


def test_api_crud_secret_and_access(client, db_session, key):
    login(client, "admin", "Admin@123")
    body = {"name": "orders-db", "engine": "postgresql", "host": "10.0.0.5", "port": 5432, "dbname": "orders",
            "username": "monitor", "password": "", "ssl": "require"}
    assert client.post("/api/db-health", json=body, headers=HDR).status_code == 422          # password required
    r = client.post("/api/db-health", json={**body, "password": "Sup3r"}, headers=HDR)
    assert r.status_code == 201
    tid = r.json()["id"]
    assert "Sup3r" not in client.get("/api/db-health").text and "secret" not in client.get(f"/api/db-health/{tid}").json()
    with db_session() as s:
        t = s.get(DbTarget, tid)
        assert t.secret and "Sup3r" not in t.secret and svc.password_of(t) == "Sup3r"
    assert client.put(f"/api/db-health/{tid}", json={**body, "name": "orders"}, headers=HDR).status_code == 200
    with db_session() as s:
        assert svc.password_of(s.get(DbTarget, tid)) == "Sup3r"                              # blank = keep
    assert client.post("/api/db-health", json={**body, "name": "orders", "password": "x"}, headers=HDR).status_code == 409
    assert client.post("/api/db-health", json={**body, "name": "bad", "host": "a;b", "password": "x"}, headers=HDR).status_code == 422

    login(client, "viewer", "Viewer@123")
    assert client.get("/api/db-health").status_code == 403                                  # no DB Monitor page
    with db_session() as s:
        s.get(User, 2).can_view_dbmon = True
        s.commit()
    d = client.get("/api/db-health").json()
    assert d["can_manage"] is False and "host" not in d["targets"][0]
    assert client.delete(f"/api/db-health/{tid}", headers=HDR).status_code == 403


def test_db_incident_conditions():
    class R:
        def __init__(self, t):
            self.threshold = t
    snap = {"connections": {"total": 90, "max": 100, "pct": 90.0}, "blocked": [{}] * 6,
            "long_running": [{"seconds": 2000}], "replication": {"role": "replica", "lag_secs": 400.0, "io_running": "Yes", "sql_running": "Yes"}}
    rows = [{"id": 1, "name": "orders", "engine": "postgresql", "enabled": True, "alerts_enabled": True, "interval_secs": 60,
             "status": "ok", "last_error": "", "last_check_at": eng.utcnow(), "snapshot": snap},
            {"id": 2, "name": "crm", "engine": "mysql", "enabled": True, "alerts_enabled": True, "interval_secs": 60,
             "status": "down", "last_error": "timeout", "last_check_at": eng.utcnow(), "snapshot": snap},
            {"id": 3, "name": "old", "engine": "mysql", "enabled": False, "alerts_enabled": True, "interval_secs": 60,
             "status": "ok", "last_error": "", "last_check_at": eng.utcnow(), "snapshot": snap}]
    rules = {"db_down": R(None), "db_connections": R(85.0), "db_replication_lag": R(300.0), "db_blocked": R(5.0), "db_long_query": R(1800.0)}
    c = {x.key: x for x in eng._collect_databases(FakeCur({"db_targets": rows}), rules, set())}
    assert c["db:1:down"].active is False and c["db:2:down"].active is True and "timeout" in c["db:2:down"].detail
    assert all(c[f"db:1:{k}"].active for k in ("conn", "lag", "blocked", "long"))
    assert c["db:2:conn"].active is None                       # unreachable: metrics unknown, leave as is
    assert not any(k.startswith("db:3:") for k in c)           # paused
