"""Database health for Microsoft SQL Server and Oracle: collectors on scripted fake connections (no real server here),
graph metrics from counters, connection options, API validation, incident conditions."""
from datetime import datetime, timedelta, timezone

import pytest
from cryptography.fernet import Fernet

from app.models.dbhealth import DbSample, DbTarget
from app.services import dbhealth as svc
from app.services import incident_engine as eng
from tests.conftest import HDR
from tests.test_auth import login
from tests.test_secscan import FakeCur

NOW = datetime(2026, 12, 4, 10, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def key(monkeypatch):
    monkeypatch.setenv("SETTINGS_ENCRYPTION_KEY", Fernet.generate_key().decode())


class FakeCursor:
    """Answers with the rows of the first script key found in the SQL; an Exception value is raised (no permission)."""

    def __init__(self, script, log):
        self.script, self.log, self.out = script, log, []

    def execute(self, sql, args=None):
        self.log.append(sql)
        for k, val in self.script.items():
            if k in sql:
                if isinstance(val, Exception):
                    raise val
                self.out = val
                return
        self.out = []

    def fetchall(self):
        return self.out


class FakeConn:
    def __init__(self, script):
        self.script, self.log, self.closed = script, [], False

    def cursor(self):
        return FakeCursor(self.script, self.log)

    def close(self):
        self.closed = True


# ─────────────── SQL Server ───────────────

def mssql_script(batches=10_000, tx=2_000, reads=500, log_bytes=1_000_000, calls=1000, ms=5000.0, hadr=None, files=True):
    pc = [("SQLServer:SQL Statistics", "Batch Requests/sec", "", batches),
          ("SQLServer:Databases", "Transactions/sec", "_Total", tx),
          ("SQLServer:Databases", "Log Bytes Flushed/sec", "_Total", log_bytes),
          ("SQLServer:Databases", "Percent Log Used", "orders", 42), ("SQLServer:Databases", "Percent Log Used", "_Total", 10),
          ("SQLServer:Databases", "Data File(s) Size (KB)", "orders", 2048), ("SQLServer:Databases", "Log File(s) Size (KB)", "orders", 1024),
          ("SQLServer:Buffer Manager", "Page life expectancy", "", 3600), ("SQLServer:Buffer Manager", "Buffer cache hit ratio", "", 990),
          ("SQLServer:Buffer Manager", "Buffer cache hit ratio base", "", 1000), ("SQLServer:Buffer Manager", "Page reads/sec", "", reads),
          ("SQLServer:Buffer Manager", "Page writes/sec", "", 100), ("SQLServer:Locks", "Number of Deadlocks/sec", "_Total", 1),
          ("SQLServer:Locks", "Lock Waits/sec", "_Total", 7), ("SQLServer:Memory Manager", "Total Server Memory (KB)", "", 4096),
          ("SQLServer:Memory Manager", "Target Server Memory (KB)", "", 8192)]
    s = {
        "SERVERPROPERTY": [("16.0.4135.4", "Developer Edition (64-bit)")],
        "dm_os_sys_info": [(86400, 4)],
        "dm_os_performance_counters": pc,
        "@@MAX_CONNECTIONS": [(32767,)],
        "blocking_session_id <> 0": [(61, 55, "app", 12.5, "LCK_M_X", "UPDATE orders SET paid = 1 WHERE patient = 'Asha Rao'")],
        "total_elapsed_time >": [(55, "app", "orders", "OrdersApi", "web1", "running", 95.0, "PAGEIOLATCH_SH",
                                  "SELECT * FROM patients WHERE name = N'Asha Rao' AND id = 42")],
        "SUM(execution_count)": [(calls, ms)],
        "dm_exec_query_stats qs": [(500, 12.5, 6250.0, 900, "SELECT * FROM orders WHERE id = 7")],
        "master_files": [("master", 8_388_608), ("orders", 3_145_728)] if files else PermissionError("VIEW ANY DEFINITION"),
        "dm_os_ring_buffers": [(25,)],
        "dm_exec_sessions WHERE is_user_process = 1": [(40, 3, 2)],
        "secondary_lag_seconds": PermissionError("old version") if hadr is None else hadr,
        "dm_hadr_database_replica_states": [],
        "database_mirroring": [],
    }
    return s


def test_collect_mssql():
    conn = FakeConn(mssql_script())
    s = svc.collect_mssql(conn, collect_queries=False)
    assert s["engine"] == "mssql" and s["version"] == "16.0.4135.4 Developer Edition (64-bit)" and s["uptime_secs"] == 86400
    assert s["connections"] == {"total": 40, "max": 32767, "active": 3, "idle": 37, "idle_in_tx": 2, "pct": 0.1}
    assert s["cache_hit"] == 99.0 and s["gauges"]["ple"] == 3600 and s["gauges"]["cpu"] == 100.0   # 25 % of 4 cores
    assert s["gauges"]["mem_bytes"] == 4096 * 1024 and s["gauges"]["mem_max"] == 8192 * 1024 and s["gauges"]["log_used_pct"] == 42
    assert s["counters"]["transactions"] == 10_000 and s["counters"]["tx"] == 2000 and s["counters"]["wal_bytes"] == 1_000_000
    assert s["counters"]["deadlocks"] == 1 and s["counters"]["stmt_calls"] == 1000
    assert s["long_running"][0]["seconds"] == 95 and s["long_running"][0]["query"] is None and s["long_running"][0]["wait"] == "PAGEIOLATCH_SH"
    assert s["blocked"][0]["blocked_by"] == [55] and s["blocked"][0]["seconds"] == 12
    assert s["slow_statements"][0]["calls"] == 500 and s["slow_statements"][0]["query"] is None
    assert s["databases"] == [{"name": "master", "size_bytes": 8_388_608, "log_used_pct": None},
                              {"name": "orders", "size_bytes": 3_145_728, "log_used_pct": 42}]
    assert s["size_bytes"] == 3_145_728 + 8_388_608
    assert s["replication"] == {"role": "primary", "replicas": [], "lag_secs": None}
    on = svc.collect_mssql(FakeConn(mssql_script()), collect_queries=True)
    assert "Asha" not in on["long_running"][0]["query"] and "N?" in on["long_running"][0]["query"] and "= ?" in on["long_running"][0]["query"]
    assert "Asha" not in on["blocked"][0]["query"]
    # No VIEW ANY DEFINITION: sizes from the performance counters instead.
    nf = svc.collect_mssql(FakeConn(mssql_script(files=False)), collect_queries=False)
    assert nf["databases"] == [{"name": "orders", "size_bytes": 3072 * 1024, "log_used_pct": 42}]


def test_mssql_always_on():
    p, s1 = datetime(2026, 12, 4, 10, 0, 30), datetime(2026, 12, 4, 10, 0, 0)
    prim = [("sql1", "orders", True, True, "SYNCHRONIZED", "HEALTHY", p, None),
            ("sql2", "orders", False, False, "SYNCHRONIZING", "HEALTHY", s1, None)]
    r = svc.collect_mssql(FakeConn(mssql_script(hadr=prim)), False)["replication"]
    assert r["role"] == "primary" and r["lag_secs"] == 30.0 and r["replicas"][0]["client"] == "sql2" and "error" not in r
    sec = [("sql2", "orders", True, False, "NOT_SYNCHRONIZING", "NOT_HEALTHY", s1, 120)]
    r = svc.collect_mssql(FakeConn(mssql_script(hadr=sec)), False)["replication"]
    assert r["role"] == "replica" and r["lag_secs"] == 120.0 and r["io_running"] == "No" and "not synchronizing" in r["error"]
    # Without the DMV permission or Always On: falls back to mirroring, then plain primary.
    sc = mssql_script()
    sc["dm_hadr_database_replica_states"] = PermissionError("denied")
    sc["database_mirroring"] = [("orders", "MIRROR", "SUSPENDED", "TCP://sql1:5022")]
    r = svc.collect_mssql(FakeConn(sc), False)["replication"]
    assert r["role"] == "replica" and r["io_running"] == "No" and "suspended" in r["error"]


def test_mssql_optional_views_missing():
    sc = mssql_script()
    for k in ("dm_os_ring_buffers", "dm_exec_query_stats qs", "SUM(execution_count)", "SERVERPROPERTY"):
        sc[k] = PermissionError("denied")
    s = svc.collect_mssql(FakeConn(sc), False)
    assert s["slow_statements"] is None and "VIEW SERVER STATE" in s["slow_statements_note"]
    assert s["gauges"]["cpu"] is None and s["version"] is None and "stmt_calls" not in s["counters"]


# ─────────────── Oracle ───────────────

def oracle_script(execs=50_000, commits=900, cpu_us=10_000_000, user_io_us=4_000_000, role="PRIMARY", dg=None, tbs=True):
    return {
        "version_full FROM v$instance": [("19.22.0.0.0",)],
        "FROM v$instance": [("19.0.0.0.0", 7200.4, "ORCL")],
        "v$version": [("Oracle Database 19c Enterprise Edition Release 19.0.0.0.0 - Production",)],
        "v$database": [(role, "READ WRITE")],
        "v$resource_limit": [("processes", 120, "300"), ("sessions", 130, "  472")],
        "v$session_longops": [(77, "RMAN: full datafile backup", 30, 120)],
        "s.last_call_et >": [(77, "APP", "APP", "sqlplus@web1", "web1", "ACTIVE", 2400, "db file sequential read",
                              "SELECT * FROM patients WHERE name = 'Asha Rao'")],
        "blocking_session IS NOT NULL": [(81, 77, "APP", 40, "enq: TX - row lock contention", "UPDATE orders SET paid = 1 WHERE id = 9")],
        "FROM v$session WHERE type": [(60, 6, 2)],
        "v$sysstat": [("execute count", execs), ("user commits", commits), ("user rollbacks", 100), ("session logical reads", 100_000),
                      ("db block changes", 5000), ("physical reads", 400), ("physical writes", 300), ("redo size", 2_000_000),
                      ("bytes received via SQL*Net from client", 1000), ("bytes sent via SQL*Net to client", 9000),
                      ("enqueue deadlocks", 0), ("consistent gets from cache", 9000), ("db block gets from cache", 1000),
                      ("physical reads cache", 200)],
        "v$sys_time_model": [("DB CPU", cpu_us), ("background cpu time", 0), ("DB time", 20_000_000)],
        "v$system_wait_class": [("User I/O", 100, user_io_us), ("Commit", 10, 500_000)],
        "v$sqlstats": [(300, 20.0, 6000.0, 1200, "SELECT * FROM orders WHERE id = 5")],
        "dba_tablespace_usage_metrics": [("USERS", 900 * 8192, 1000 * 8192, 90.0), ("SYSTEM", 10 * 8192, 100 * 8192, 10.0)] if tbs
        else PermissionError("ORA-00942: table or view does not exist"),
        "v$datafile": [(10_000_000,)],
        "v$dataguard_stats": dg or [],
        "v$archive_dest": [(2, "standby_db", "VALID", None)],
        "v$sga": [(800_000_000, 200_000_000)],
    }


def test_collect_oracle():
    s = svc.collect_oracle(FakeConn(oracle_script()), collect_queries=False)
    assert s["engine"] == "oracle" and s["version"] == "19.22.0.0.0 Enterprise Edition" and s["uptime_secs"] == 7200
    assert s["connections"] == {"total": 60, "max": 300, "active": 6, "idle": 54, "idle_in_tx": 2, "pct": 20.0}
    assert s["gauges"]["sessions_max"] == 472 and s["gauges"]["mem_bytes"] == 1_000_000_000 and s["gauges"]["tbs_max_pct"] == 90.0
    assert s["cache_hit"] == 98.0                                       # 200 physical of 10 000 gets
    c = s["counters"]
    assert c["transactions"] == 50_000 and c["tx"] == 1000 and c["cpu_secs"] == 10.0 and c["wal_bytes"] == 2_000_000
    assert c["stmt_ms"] == 20_000 and c["wait:w_user_io"] == 4.0
    assert s["long_running"][0]["state"] == "RMAN: full datafile backup 25%" and s["long_running"][0]["query"] is None
    assert s["blocked"][0]["blocked_by"] == [77] and s["blocked"][0]["wait"].startswith("enq: TX")
    assert s["slow_statements"][0]["calls"] == 300 and s["slow_statements"][0]["mean_ms"] == 20.0
    assert s["databases"][0] == {"name": "USERS", "size_bytes": 900 * 8192, "max_bytes": 1000 * 8192, "used_pct": 90.0}
    assert s["size_bytes"] == 10_000_000 and s["wait_classes"][0]["name"] == "User I/O"
    assert s["replication"]["role"] == "primary" and s["replication"]["replicas"][0]["client"] == "standby_db"
    on = svc.collect_oracle(FakeConn(oracle_script()), collect_queries=True)
    assert on["long_running"][0]["query"] == "SELECT * FROM patients WHERE name = ?"
    nt = svc.collect_oracle(FakeConn(oracle_script(tbs=False)), False)
    assert nt["databases"] == [] and "SELECT_CATALOG_ROLE" in nt["tablespaces_note"] and nt["size_bytes"] == 10_000_000


def test_oracle_standby_lag():
    s = svc.collect_oracle(FakeConn(oracle_script(role="PHYSICAL STANDBY",
                                                  dg=[("apply lag", "+00 00:05:30"), ("transport lag", "+00 00:00:02")])), False)
    assert s["replication"]["role"] == "replica" and s["replication"]["lag_secs"] == 330.0 and s["replication"]["transport_lag_secs"] == 2.0
    assert svc._interval_secs("+01 02:00:00.5") == 93600.5 and svc._interval_secs(None) is None


def _target(s, engine, **kw):
    t = DbTarget(name=f"t-{engine}", engine=engine, host="db1", port=1, username="mon", secret="", created_at=NOW, snapshot={},
                 interval_secs=60, enabled=True, alerts_enabled=True, status="unknown", options={}, **kw)
    s.add(t)
    s.flush()
    return t


def test_metrics_from_counters(db_session):
    with db_session() as s:
        t = _target(s, "mssql")
        svc.check_target(s, t, NOW, lambda *_: FakeConn(mssql_script()))
        svc.check_target(s, t, NOW + timedelta(seconds=10),
                         lambda *_: FakeConn(mssql_script(batches=12_000, tx=2_500, reads=1_500, log_bytes=3_000_000, calls=1100, ms=6000.0)))
        m = t.snapshot["metrics"]
        assert m["ops"] == 200.0 and m["tx"] == 50.0 and m["disk_reads"] == 100.0 and m["wal"] == 200_000.0
        assert m["avg_ms"] == 10.0 and m["ple"] == 3600 and m["cpu"] == 100.0 and m["cache_hit"] == 99.0
        assert t.snapshot["rate"] == 200.0 and t.snapshot["rate_label"] == "batch requests/s"

        o = _target(s, "oracle", dbname="ORCLPDB1")
        svc.check_target(s, o, NOW, lambda *_: FakeConn(oracle_script()))
        svc.check_target(s, o, NOW + timedelta(seconds=20),
                         lambda *_: FakeConn(oracle_script(execs=52_000, commits=1300, cpu_us=14_000_000, user_io_us=6_000_000)))
        m = o.snapshot["metrics"]
        assert m["ops"] == 100.0 and m["tx"] == 20.0 and m["cpu"] == 20.0 and m["w_user_io"] == 0.1 and m["w_commit"] == 0.0
        s.commit()
        last = s.query(DbSample).filter(DbSample.target_id == o.id).order_by(DbSample.ts.desc()).first()
        assert last.up and last.tps == 100.0 and last.blocked == 1


def test_connection_failure_hides_password(db_session):
    with db_session() as s:
        t = _target(s, "oracle", dbname="ORCL")

        def boom(*_):
            raise RuntimeError("ORA-01017: invalid username/password; logon denied")
        svc.check_target(s, t, NOW, boom)
        assert t.status == "down" and "ORA-01017" in t.last_error


def test_connect_options(monkeypatch):
    """The drivers get the right arguments (fake modules: no server needed); TLS 'prefer' falls back to plain."""
    import sys
    import types
    calls = []

    class Conn(FakeConn):
        call_timeout = 0

    ora = types.ModuleType("oracledb")

    def ora_connect(**kw):
        calls.append(kw)
        if kw.get("protocol") == "tcps":
            raise ConnectionError("DPY-6005: cannot connect (TLS)")
        return Conn({})
    ora.connect = ora_connect
    monkeypatch.setitem(sys.modules, "oracledb", ora)
    t = DbTarget(engine="oracle", host="ora1", port=1521, dbname="ORCLPDB1", username="mon", ssl="prefer", options={})
    c = svc.connect(t, "pw")
    assert c.call_timeout == 15000 and calls[0]["protocol"] == "tcps" and "protocol" not in calls[1]
    assert calls[1]["service_name"] == "ORCLPDB1" and calls[1]["tcp_connect_timeout"] == svc.CONNECT_TIMEOUT

    tds = types.ModuleType("pytds")
    tds.LoginError = type("LoginError", (Exception,), {})
    got = []
    tds.connect = lambda **kw: got.append(kw) or Conn({})
    monkeypatch.setitem(sys.modules, "pytds", tds)
    monkeypatch.setattr(svc, "_pytds_tls", lambda: False)
    t = DbTarget(engine="mssql", host="sql1", port=1433, dbname="", username="mon", ssl="prefer", options={})
    svc.connect(t, "pw")
    assert got[0]["dsn"] == "sql1" and got[0]["database"] == "master" and "cafile" not in got[0]
    t.ssl = "require"
    with pytest.raises(RuntimeError, match="pyOpenSSL"):
        svc.connect(t, "pw")


def test_real_drivers_import():
    """The pure-Python drivers are installed (lazy imports inside connect)."""
    pytest.importorskip("pytds")
    pytest.importorskip("oracledb")
    from pytds import tls
    if tls.OPENSSL_AVAILABLE:
        assert svc._pytds_tls() and tls.create_context(svc.PYTDS_NO_VERIFY) is not None


def test_api_and_incidents(client, db_session):
    login(client, "admin", "Admin@123")
    base = {"host": "sql1.internal", "port": 1433, "username": "mon", "password": "pw", "ssl": "prefer"}
    r = client.post("/api/db-health", json={**base, "name": "erp", "engine": "mssql"}, headers=HDR)
    assert r.status_code == 201, r.text
    assert "password" not in r.json() and "secret" not in r.json()
    assert client.post("/api/db-health", json={**base, "name": "o1", "engine": "oracle", "port": 1521}, headers=HDR).status_code == 422
    r = client.post("/api/db-health", json={**base, "name": "o2", "engine": "oracle", "port": 1521, "dbname": "ORCLPDB1"}, headers=HDR)
    assert r.status_code == 201 and r.json()["engine"] == "oracle"
    oid = r.json()["id"]
    assert client.post("/api/db-health", json={**base, "name": "o3", "engine": "oracle", "port": 1521, "dbname": "X", "username": ""},
                       headers=HDR).status_code == 422
    with db_session() as s:
        t = s.get(DbTarget, oid)
        svc.check_target(s, t, datetime.now(timezone.utc),
                         lambda *_: FakeConn(oracle_script(role="PHYSICAL STANDBY", dg=[("apply lag", "+00 00:10:00")])))
        s.commit()
        snap, last = t.snapshot, t.last_check_at
    d = client.get(f"/api/db-health/{oid}").json()
    assert d["role"] == "replica" and d["replication_lag"] == 600.0 and d["snapshot"]["engine"] == "oracle"

    class R:
        def __init__(self, th):
            self.threshold = th
    rows = [{"id": oid, "name": "o2", "engine": "oracle", "enabled": True, "alerts_enabled": True, "interval_secs": 60,
             "status": "ok", "last_error": "", "last_check_at": eng.utcnow(), "snapshot": snap},
            {"id": 99, "name": "erp", "engine": "mssql", "enabled": True, "alerts_enabled": True, "interval_secs": 60,
             "status": "down", "last_error": "Login failed for user 'mon'.", "last_check_at": eng.utcnow(), "snapshot": {}}]
    rules = {"db_down": R(None), "db_connections": R(85.0), "db_replication_lag": R(300.0), "db_blocked": R(1.0), "db_long_query": R(1800.0)}
    c = {x.key: x for x in eng._collect_databases(FakeCur({"db_targets": rows}), rules, set())}
    assert c[f"db:{oid}:lag"].active is True and "(Oracle)" in c[f"db:{oid}:lag"].title and c[f"db:{oid}:lag"].value == 600.0
    assert c[f"db:{oid}:blocked"].active is True and c[f"db:{oid}:long"].active is True     # 2400 s session
    assert c["db:99:down"].active is True and "(SQL Server)" in c["db:99:down"].title
    assert last is not None
