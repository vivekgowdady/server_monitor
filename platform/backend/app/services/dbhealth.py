"""
Database health checks: PostgreSQL, MySQL / MariaDB, MongoDB, Redis, Microsoft SQL Server and
Oracle internals, read with a read-only account (PostgreSQL: grant pg_monitor; MySQL: PROCESS,
REPLICATION CLIENT and SELECT on performance_schema / sys; MongoDB: the clusterMonitor role;
Redis: an ACL user allowed +info +ping +slowlog|get +config|get; SQL Server: VIEW SERVER STATE,
via python-tds; Oracle: SELECT_CATALOG_ROLE, via python-oracledb thin mode). SQL Server and Oracle
are built from the documentation and unit-tested with fakes: not yet verified on real servers.

Each check opens one short connection in read-only mode with tight timeouts and
collects: connections (vs. the limit), long-running and blocked queries, the
slowest statements (pg_stat_statements / performance_schema digests), replication
role and lag, cache hit ratio, database sizes, deadlocks and (PostgreSQL)
transaction-ID wraparound age.

Every check also turns the engine's counters into per-second graph metrics
(see derive_metrics): operations, reads / writes, disk and network I/O, CPU
(MongoDB / Redis report their own process CPU), cache hit over the interval,
average statement latency, memory. They are stored per sample for the graphs.

Query text is NOT kept unless the target's collect_queries is on; even then it is
normalised (string and number literals replaced by ?), so values such as patient
names or tokens in WHERE clauses are not stored.
"""
import logging
import re
import threading
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import lock_connection
from app.models.dbhealth import DbSample, DbTarget
from app.services import notify

log = logging.getLogger("dbhealth")
RUNNER_LOCK_ID = 74210431
TICK_SECS = 15
LONG_SECS = 30              # a query counts as long-running after this long
CONNECT_TIMEOUT = 5
STATEMENT_TIMEOUT_MS = 5000


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _aware(v):
    return v if v is None or v.tzinfo else v.replace(tzinfo=timezone.utc)


def normalise(q) -> str | None:
    """Literals out, whitespace squashed, at most 500 chars."""
    if q is None:
        return None
    q = str(q)
    q = re.sub(r"'(?:[^'\\]|\\.|'')*'", "?", q)
    q = re.sub(r"(?<![\w$])-?\d+(?:\.\d+)?\b", "?", q)
    return re.sub(r"\s+", " ", q).strip()[:500]


def password_of(t: DbTarget) -> str:
    return notify.decrypt_config(t.secret).get("password", "") if t.secret else ""


def _opt(t: DbTarget) -> dict:
    return t.options or {}


def connect_mongo(t: DbTarget, pw: str):
    from urllib.parse import quote_plus

    from pymongo import MongoClient
    kw: dict = {"serverSelectionTimeoutMS": CONNECT_TIMEOUT * 1000, "connectTimeoutMS": CONNECT_TIMEOUT * 1000,
                "socketTimeoutMS": 15000, "appname": "InfraPulse"}
    if _opt(t).get("srv"):                          # Atlas-style DNS seed list: mongodb+srv://host
        cred = f"{quote_plus(t.username)}:{quote_plus(pw)}@" if t.username else ""
        uri = f"mongodb+srv://{cred}{t.host}/?authSource={quote_plus(_opt(t).get('auth_source') or 'admin')}"
        client = MongoClient(uri, **kw)
    else:
        kw.update(host=t.host, port=t.port, directConnection=True)   # this member, not whichever is primary
        if t.username:
            kw.update(username=t.username, password=pw, authSource=_opt(t).get("auth_source") or "admin")
        mode = t.ssl or "prefer"
        if mode == "disable":
            client = MongoClient(**kw)
        elif mode == "prefer":
            client = MongoClient(tls=True, tlsAllowInvalidCertificates=True, **kw)
            try:
                client.admin.command("ping")
                return client
            except Exception:
                client.close()
                client = MongoClient(**kw)
        else:
            client = MongoClient(tls=True, tlsAllowInvalidCertificates=mode != "verify-full", **kw)
    client.admin.command("ping")
    return client


def connect_redis(t: DbTarget, pw: str):
    import redis
    kw = {"host": t.host, "port": t.port, "username": t.username or None, "password": pw or None,
          "db": int(_opt(t).get("db") or 0), "socket_timeout": 15, "socket_connect_timeout": CONNECT_TIMEOUT,
          "client_name": "InfraPulse"}
    mode = t.ssl or "prefer"

    def open_(ssl: bool, verify: bool = False):
        r = redis.Redis(ssl=True, ssl_cert_reqs="required" if verify else None, **kw) if ssl else redis.Redis(**kw)
        r.ping()
        return r
    if mode == "disable":
        return open_(False)
    if mode == "prefer":
        try:
            return open_(True)
        except redis.exceptions.AuthenticationError:
            raise
        except Exception:
            return open_(False)
    return open_(True, mode == "verify-full")


PYTDS_NO_VERIFY = "<infrapulse:no-verify>"     # cafile marker: encrypt without checking the certificate
_pytds_patched = False


def _pytds_tls() -> bool:
    """TLS for python-tds needs pyOpenSSL. pytds always checks the certificate against a CA file; for
    "require" (as with the other engines: encrypted, certificate not checked) its context factory learns a marker."""
    global _pytds_patched
    from pytds import tls
    if not tls.OPENSSL_AVAILABLE:
        return False
    if not _pytds_patched:
        orig = tls.create_context

        def create_context(cafile):
            if cafile != PYTDS_NO_VERIFY:
                return orig(cafile)
            import OpenSSL.SSL
            ctx = OpenSSL.SSL.Context(getattr(OpenSSL.SSL, "TLS_CLIENT_METHOD", OpenSSL.SSL.TLSv1_2_METHOD))
            ctx.set_verify(OpenSSL.SSL.VERIFY_NONE, lambda *a: True)
            return ctx
        tls.create_context = create_context
        _pytds_patched = True
    return True


def connect_mssql(t: DbTarget, pw: str):
    import pytds
    kw = {"dsn": t.host, "port": t.port, "database": t.dbname or "master", "user": t.username, "password": pw,
          "login_timeout": CONNECT_TIMEOUT, "timeout": 15, "appname": "InfraPulse", "autocommit": True}

    def open_(tls_mode: str | None):
        extra: dict = {}
        if tls_mode == "verify":
            import certifi
            extra = {"cafile": certifi.where(), "validate_host": True}
        elif tls_mode == "noverify":
            extra = {"cafile": PYTDS_NO_VERIFY, "validate_host": False}
        try:
            return pytds.connect(**kw, **extra)
        except Exception as e:
            if str(e).strip():
                raise
            raise ConnectionError(f"No answer from {t.host}:{t.port} ({type(e).__name__}).") from e
    mode = t.ssl or "prefer"
    if mode == "disable":
        conn = open_(None)
    elif mode == "prefer":
        if _pytds_tls():
            try:
                conn = open_("noverify")
            except (pytds.LoginError, ConnectionError):  # wrong password / no answer: plain won't help
                raise
            except Exception:
                conn = open_(None)
        else:
            conn = open_(None)
    else:
        if not _pytds_tls():
            raise RuntimeError("TLS to SQL Server needs the pyOpenSSL package on the InfraPulse server.")
        conn = open_("verify" if mode == "verify-full" else "noverify")
    cur = conn.cursor()
    for stmt in ("SET LOCK_TIMEOUT 5000", "SET DEADLOCK_PRIORITY LOW", "SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED"):
        try:
            cur.execute(stmt)
        except Exception:
            pass
    return conn


def connect_oracle(t: DbTarget, pw: str):
    import oracledb                                 # thin mode: no Oracle Client libraries needed
    kw = {"user": t.username, "password": pw, "host": t.host, "port": t.port, "service_name": t.dbname or None,
          "tcp_connect_timeout": CONNECT_TIMEOUT, "retry_count": 0, "program": "InfraPulse"}

    def open_(tls: bool, verify: bool = False):
        extra: dict = {}
        if tls:
            extra = {"protocol": "tcps", "ssl_server_dn_match": verify}
            if not verify:
                import ssl
                ctx = ssl.create_default_context()
                ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
                extra["ssl_context"] = ctx
        c = oracledb.connect(**kw, **extra)
        c.call_timeout = 15000                      # ms, per round trip
        return c
    mode = t.ssl or "prefer"
    if mode == "disable":
        conn = open_(False)
    elif mode == "prefer":
        try:
            conn = open_(True)
        except Exception as e:
            if any(code in str(e) for code in ("ORA-01017", "ORA-28000", "ORA-01045")):   # bad login / locked: don't retry
                raise
            conn = open_(False)
    else:
        conn = open_(True, mode == "verify-full")
    try:
        conn.cursor().execute("SET TRANSACTION READ ONLY")
    except Exception:
        pass
    return conn


def connect(t: DbTarget, password: str | None = None):
    pw = password_of(t) if password is None else password
    if t.engine == "mongodb":
        return connect_mongo(t, pw)
    if t.engine == "redis":
        return connect_redis(t, pw)
    if t.engine == "mssql":
        return connect_mssql(t, pw)
    if t.engine == "oracle":
        return connect_oracle(t, pw)
    if t.engine == "postgresql":
        import psycopg2
        conn = psycopg2.connect(host=t.host, port=t.port, dbname=t.dbname or "postgres", user=t.username, password=pw,
                                connect_timeout=CONNECT_TIMEOUT, sslmode=t.ssl or "prefer", application_name="InfraPulse",
                                options=f"-c statement_timeout={STATEMENT_TIMEOUT_MS} -c default_transaction_read_only=on")
        conn.autocommit = True                      # one failing view doesn't abort the rest
        return conn
    import pymysql

    def open_(ssl):
        return pymysql.connect(host=t.host, port=t.port, user=t.username, password=pw, database=t.dbname or None,
                               connect_timeout=CONNECT_TIMEOUT, read_timeout=15, write_timeout=15, ssl=ssl, autocommit=True)
    mode = t.ssl or "prefer"
    if mode == "disable":
        conn = open_(None)
    elif mode == "prefer":
        try:
            conn = open_({"verify_mode": "none"})
        except pymysql.err.OperationalError:
            conn = open_(None)
    else:
        conn = open_({"verify_mode": "required" if mode == "verify-full" else "none"})
    cur = conn.cursor()
    for stmt in ("SET SESSION TRANSACTION READ ONLY", f"SET SESSION max_execution_time = {STATEMENT_TIMEOUT_MS}"):
        try:
            cur.execute(stmt)
        except Exception:                           # MariaDB has no max_execution_time
            pass
    return conn


class _Q:
    """Small cursor wrapper: failures of optional views become None, not errors."""

    def __init__(self, conn):
        self.conn = conn

    def rows(self, sql, args=None):
        cur = self.conn.cursor()
        cur.execute(sql, args)
        return cur.fetchall()

    def one(self, sql, args=None):
        r = self.rows(sql, args)
        return r[0][0] if r else None

    def try_rows(self, sql, args=None):
        try:
            return self.rows(sql, args)
        except Exception as e:
            log.debug("optional query failed: %s", e)
            return None


def _f(v):
    return float(v) if v is not None else None


# ═══════════════════════ PostgreSQL ═══════════════════════

def collect_pg(conn, collect_queries: bool) -> dict:
    q = _Q(conn)
    qt = (lambda s: normalise(s)) if collect_queries else (lambda s: None)
    snap: dict = {"engine": "postgresql", "version": q.one("SHOW server_version"),
                  "uptime_secs": _f(q.one("SELECT EXTRACT(EPOCH FROM now() - pg_postmaster_start_time())")),
                  "is_replica": bool(q.one("SELECT pg_is_in_recovery()")), "rate_label": "transactions/s"}
    max_conn = int(q.one("SHOW max_connections"))
    states = dict(q.rows("""SELECT COALESCE(state, 'unknown'), count(*) FROM pg_stat_activity
                            WHERE backend_type = 'client backend' GROUP BY 1"""))
    total = sum(states.values())
    snap["connections"] = {"total": total, "max": max_conn, "active": states.get("active", 0), "idle": states.get("idle", 0),
                           "idle_in_tx": states.get("idle in transaction", 0) + states.get("idle in transaction (aborted)", 0),
                           "pct": round(total * 100 / max_conn, 1) if max_conn else None}
    snap["long_running"] = [
        {"pid": r[0], "user": r[1], "db": r[2], "app": r[3], "client": r[4], "state": r[5], "seconds": round(r[6] or 0),
         "wait": r[7], "query": qt(r[8])}
        for r in q.rows("""SELECT pid, usename, datname, application_name, host(client_addr), state,
                                  EXTRACT(EPOCH FROM now() - COALESCE(xact_start, query_start))::float, wait_event_type, left(query, 2000)
                           FROM pg_stat_activity
                           WHERE backend_type = 'client backend' AND state <> 'idle' AND pid <> pg_backend_pid()
                             AND now() - COALESCE(xact_start, query_start) > make_interval(secs => %s)
                           ORDER BY 7 DESC LIMIT 20""", (LONG_SECS,))]
    snap["blocked"] = [
        {"pid": r[0], "blocked_by": list(r[1] or []), "user": r[2], "seconds": round(r[3] or 0), "wait": r[4], "query": qt(r[5])}
        for r in q.rows("""SELECT pid, pg_blocking_pids(pid), usename, EXTRACT(EPOCH FROM now() - query_start)::float,
                                  wait_event_type, left(query, 2000)
                           FROM pg_stat_activity WHERE cardinality(pg_blocking_pids(pid)) > 0 ORDER BY 4 DESC LIMIT 50""")]
    c = q.rows("""SELECT sum(xact_commit), sum(xact_rollback), sum(deadlocks), sum(blks_hit), sum(blks_read),
                         sum(tup_returned), sum(tup_inserted) + sum(tup_updated) + sum(tup_deleted), sum(temp_bytes)
                  FROM pg_stat_database WHERE datname IS NOT NULL""")[0]
    hit, read = int(c[3] or 0), int(c[4] or 0)
    snap["counters"] = {"transactions": int((c[0] or 0) + (c[1] or 0)), "rollbacks": int(c[1] or 0), "deadlocks": int(c[2] or 0),
                        "cache_hits": hit, "cache_misses": read, "disk_reads": read, "rows_read": int(c[5] or 0),
                        "rows_written": int(c[6] or 0), "temp_bytes": int(c[7] or 0)}
    if not snap["is_replica"]:
        wal = q.try_rows("SELECT pg_wal_lsn_diff(pg_current_wal_lsn(), '0/0')")
        if wal and wal[0][0] is not None:
            snap["counters"]["wal_bytes"] = int(wal[0][0])
    snap["cache_hit"] = round(hit * 100 / (hit + read), 2) if hit + read else None
    dbs = q.try_rows("""SELECT datname, pg_database_size(datname) FROM pg_database
                        WHERE datallowconn AND NOT datistemplate AND has_database_privilege(datname, 'CONNECT')
                        ORDER BY 2 DESC LIMIT 20""") or []
    snap["databases"] = [{"name": r[0], "size_bytes": int(r[1])} for r in dbs]
    snap["size_bytes"] = sum(d["size_bytes"] for d in snap["databases"]) or None
    snap["xid_age"] = q.one("SELECT max(age(datfrozenxid)) FROM pg_database")
    if snap["is_replica"]:
        lag = q.one("""SELECT CASE WHEN pg_last_wal_receive_lsn() = pg_last_wal_replay_lsn() THEN 0
                       ELSE EXTRACT(EPOCH FROM now() - pg_last_xact_replay_timestamp()) END""")
        snap["replication"] = {"role": "replica", "lag_secs": _f(lag)}
    else:
        reps = q.try_rows("""SELECT host(client_addr), application_name, state, EXTRACT(EPOCH FROM replay_lag)::float
                             FROM pg_stat_replication""") or []
        snap["replication"] = {"role": "primary", "replicas": [{"client": r[0], "name": r[1], "state": r[2], "lag_secs": _f(r[3])}
                                                               for r in reps],
                               "lag_secs": max((_f(r[3]) or 0 for r in reps), default=None)}
    snap["slow_statements"] = None
    if q.try_rows("SELECT 1 FROM pg_extension WHERE extname = 'pg_stat_statements'"):
        rows = (q.try_rows("""SELECT calls, mean_exec_time, total_exec_time, rows, left(query, 2000) FROM pg_stat_statements
                              ORDER BY total_exec_time DESC LIMIT 10""")
                or q.try_rows("""SELECT calls, mean_time, total_time, rows, left(query, 2000) FROM pg_stat_statements
                                 ORDER BY total_time DESC LIMIT 10"""))
        if rows is not None:
            snap["slow_statements"] = [{"calls": int(r[0]), "mean_ms": round(float(r[1]), 2), "total_ms": round(float(r[2])),
                                        "rows": int(r[3]), "query": qt(r[4])} for r in rows]
        tot = q.try_rows("SELECT sum(calls), sum(total_exec_time) FROM pg_stat_statements") \
            or q.try_rows("SELECT sum(calls), sum(total_time) FROM pg_stat_statements")
        if tot and tot[0][0] is not None:
            snap["counters"].update(stmt_calls=int(tot[0][0]), stmt_ms=float(tot[0][1] or 0))
    if snap["slow_statements"] is None:
        snap["slow_statements_note"] = "Install the pg_stat_statements extension to see the slowest statements and query latency."
    cn = snap["connections"]
    snap["gauges"] = {"connections": cn["total"], "max_connections": max_conn, "active": cn["active"], "idle": cn["idle"],
                      "idle_in_tx": cn["idle_in_tx"], "blocked": len(snap["blocked"]), "long_running": len(snap["long_running"]),
                      "size_bytes": snap["size_bytes"]}
    return snap


# ═══════════════════════ MySQL / MariaDB ═══════════════════════

def collect_mysql(conn, collect_queries: bool, engine: str = "mysql") -> dict:
    q = _Q(conn)
    qt = (lambda s: normalise(s)) if collect_queries else (lambda s: None)
    st = {k: v for k, v in q.rows("SHOW GLOBAL STATUS")}
    var = {k.lower(): v for k, v in q.rows("SHOW GLOBAL VARIABLES WHERE Variable_name IN ('max_connections', 'version', 'read_only')")}
    num = lambda k: int(st[k]) if str(st.get(k, "")).lstrip("-").isdigit() else None  # noqa: E731
    max_conn = int(var.get("max_connections") or 0)
    total = num("Threads_connected") or 0
    version = var.get("version") or ""
    snap: dict = {"engine": "mariadb" if engine == "mariadb" or "mariadb" in version.lower() else "mysql", "version": version or None,
                  "uptime_secs": _f(num("Uptime")), "rate_label": "queries/s"}
    snap["connections"] = {"total": total, "max": max_conn, "active": num("Threads_running"), "idle": None, "idle_in_tx": None,
                           "pct": round(total * 100 / max_conn, 1) if max_conn else None}
    snap["long_running"] = [
        {"pid": r[0], "user": r[1], "db": r[2], "app": None, "client": (r[3] or "").split(":")[0], "state": r[5] or r[4],
         "seconds": int(r[6] or 0), "wait": None, "query": qt(r[7])}
        for r in q.rows("""SELECT ID, USER, DB, HOST, COMMAND, STATE, TIME, LEFT(INFO, 2000) FROM information_schema.PROCESSLIST
                           WHERE COMMAND NOT IN ('Sleep', 'Daemon', 'Binlog Dump', 'Binlog Dump GTID', 'Connect')
                             AND TIME > %s AND ID <> CONNECTION_ID() ORDER BY TIME DESC LIMIT 20""", (LONG_SECS,))]
    waits = (q.try_rows("SELECT waiting_pid, blocking_pid, wait_age_secs, waiting_query FROM sys.innodb_lock_waits LIMIT 100")
             or q.try_rows("""SELECT r.trx_mysql_thread_id, b.trx_mysql_thread_id, TIMESTAMPDIFF(SECOND, r.trx_wait_started, NOW()),
                                     r.trx_query
                              FROM information_schema.innodb_lock_waits w
                              JOIN information_schema.innodb_trx b ON b.trx_id = w.blocking_trx_id
                              JOIN information_schema.innodb_trx r ON r.trx_id = w.requesting_trx_id LIMIT 100""") or [])
    blocked: dict = {}
    for w in waits:
        b = blocked.setdefault(w[0], {"pid": w[0], "blocked_by": [], "user": None, "seconds": int(w[2] or 0), "wait": "lock",
                                      "query": qt(w[3])})
        b["blocked_by"].append(w[1])
    snap["blocked"] = list(blocked.values())
    reqs, reads = num("Innodb_buffer_pool_read_requests") or 0, num("Innodb_buffer_pool_reads") or 0
    written = [num(k) for k in ("Innodb_rows_inserted", "Innodb_rows_updated", "Innodb_rows_deleted")]
    snap["counters"] = {k: v for k, v in {
        "transactions": num("Questions"), "rollbacks": num("Com_rollback"), "deadlocks": num("Innodb_deadlocks"),
        "slow_queries": num("Slow_queries"), "rows_read": num("Innodb_rows_read"),
        "rows_written": sum(written) if all(w is not None for w in written) else None,
        "disk_reads": num("Innodb_data_reads"), "disk_writes": num("Innodb_data_writes"), "net_in": num("Bytes_received"),
        "net_out": num("Bytes_sent"), "tmp_disk_tables": num("Created_tmp_disk_tables"), "row_lock_waits": num("Innodb_row_lock_waits"),
        "aborted_connects": num("Aborted_connects"), "cache_hits": max(reqs - reads, 0) if reqs else None, "cache_misses": reads if reqs else None,
    }.items() if v is not None}
    snap["cache_hit"] = round((1 - reads / reqs) * 100, 2) if reqs else None
    dbs = q.try_rows("""SELECT table_schema, SUM(data_length + index_length) FROM information_schema.tables
                        WHERE table_schema NOT IN ('information_schema', 'performance_schema', 'sys', 'mysql')
                        GROUP BY table_schema ORDER BY 2 DESC LIMIT 20""") or []
    snap["databases"] = [{"name": r[0], "size_bytes": int(r[1] or 0)} for r in dbs]
    snap["size_bytes"] = sum(d["size_bytes"] for d in snap["databases"]) or None
    snap["replication"] = {"role": "primary", "lag_secs": None}
    import pymysql.cursors
    for stmt in ("SHOW REPLICA STATUS", "SHOW SLAVE STATUS"):
        try:
            cur = conn.cursor(pymysql.cursors.DictCursor)
            cur.execute(stmt)
            r = cur.fetchone()
        except Exception:
            continue
        if r:
            lag = r.get("Seconds_Behind_Source", r.get("Seconds_Behind_Master"))
            snap["replication"] = {"role": "replica", "lag_secs": _f(lag),
                                   "io_running": r.get("Replica_IO_Running", r.get("Slave_IO_Running")),
                                   "sql_running": r.get("Replica_SQL_Running", r.get("Slave_SQL_Running")),
                                   "error": (r.get("Last_Error") or r.get("Last_IO_Error") or "")[:300]}
        break
    rows = q.try_rows("""SELECT COUNT_STAR, AVG_TIMER_WAIT / 1e9, SUM_TIMER_WAIT / 1e9, SUM_ROWS_SENT, LEFT(DIGEST_TEXT, 2000)
                         FROM performance_schema.events_statements_summary_by_digest WHERE DIGEST_TEXT IS NOT NULL
                         ORDER BY SUM_TIMER_WAIT DESC LIMIT 10""")
    snap["slow_statements"] = None if rows is None else [
        {"calls": int(r[0]), "mean_ms": round(float(r[1]), 2), "total_ms": round(float(r[2])), "rows": int(r[3] or 0),
         "query": qt(r[4])} for r in rows]
    if rows is None:
        snap["slow_statements_note"] = "Grant SELECT on performance_schema to see the slowest statements and query latency."
    tot = q.try_rows("""SELECT SUM(COUNT_STAR), SUM(SUM_TIMER_WAIT) / 1e9
                        FROM performance_schema.events_statements_summary_global_by_event_name""")
    if tot and tot[0] and tot[0][0] is not None:
        snap["counters"].update(stmt_calls=int(tot[0][0]), stmt_ms=float(tot[0][1] or 0))
    cn = snap["connections"]
    snap["gauges"] = {"connections": cn["total"], "max_connections": max_conn, "active": cn["active"], "blocked": len(snap["blocked"]),
                      "long_running": len(snap["long_running"]), "size_bytes": snap["size_bytes"],
                      "mem_bytes": num("Innodb_buffer_pool_bytes_data")}
    return snap


# ═══════════════════════ MongoDB ═══════════════════════

def _shape(v, depth=0):
    """A command's structure with every value replaced by ? (field names only)."""
    if depth > 4:
        return "?"
    if isinstance(v, dict):
        return {str(k): _shape(x, depth + 1) for k, x in list(v.items())[:12] if not str(k).startswith("$db") and k != "lsid"}
    if isinstance(v, (list, tuple)):
        return [_shape(v[0], depth + 1)] if v else []
    return "?"


def _mongo_query(op: dict, collect_queries: bool) -> str | None:
    if not collect_queries:
        return None
    import json
    return json.dumps(_shape(op.get("command") or {}), separators=(",", ":"))[:500]


def _ts(v):
    """BSON Timestamp / datetime → epoch seconds."""
    if v is None:
        return None
    if isinstance(v, datetime):
        return _aware(v).timestamp()
    if hasattr(v, "inc") and hasattr(v, "time"):      # bson.Timestamp
        return float(v.time)
    return None


def collect_mongo(client, collect_queries: bool) -> dict:
    a = client.admin
    ss = a.command("serverStatus")
    snap: dict = {"engine": "mongodb", "version": ss.get("version"), "uptime_secs": _f(ss.get("uptime")), "rate_label": "operations/s"}
    cn = ss.get("connections") or {}
    total, avail = int(cn.get("current") or 0), int(cn.get("available") or 0)
    max_conn = total + avail
    snap["connections"] = {"total": total, "max": max_conn, "active": cn.get("active"), "idle": None, "idle_in_tx": None,
                           "pct": round(total * 100 / max_conn, 1) if max_conn else None}
    op = ss.get("opcounters") or {}
    o = {k: int(op.get(k) or 0) for k in ("insert", "query", "update", "delete", "getmore", "command")}
    net, mem, xi = ss.get("network") or {}, ss.get("mem") or {}, ss.get("extra_info") or {}
    wt = (ss.get("wiredTiger") or {}).get("cache") or {}
    req, into = wt.get("pages requested from the cache"), wt.get("pages read into cache")
    lat = ss.get("opLatencies") or {}
    counters = {"transactions": sum(o.values()), "rows_read": o["query"] + o["getmore"], "rows_written": o["insert"] + o["update"] + o["delete"],
                "net_in": net.get("bytesIn"), "net_out": net.get("bytesOut"), "page_faults": xi.get("page_faults"),
                "read_lat_us": (lat.get("reads") or {}).get("latency"), "read_ops": (lat.get("reads") or {}).get("ops"),
                "write_lat_us": (lat.get("writes") or {}).get("latency"), "write_ops": (lat.get("writes") or {}).get("ops")}
    if xi.get("user_time_us") is not None:
        counters["cpu_secs"] = (int(xi.get("user_time_us") or 0) + int(xi.get("system_time_us") or 0)) / 1e6
    if req is not None and into is not None:
        counters["cache_hits"], counters["cache_misses"] = max(int(req) - int(into), 0), int(into)
        snap["cache_hit"] = round((1 - int(into) / int(req)) * 100, 2) if req else None
    else:
        snap["cache_hit"] = None
    snap["counters"] = {k: (int(v) if isinstance(v, (int, float)) and k != "cpu_secs" else v) for k, v in counters.items() if v is not None}
    snap["opcounters"] = o
    queue = (ss.get("globalLock") or {}).get("currentQueue") or {}

    # Operations running longer than LONG_SECS, and those waiting for a lock.
    def ops(filter_: dict) -> list:
        try:
            return a.command({"currentOp": 1, **filter_}).get("inprog") or []
        except Exception as e:
            log.debug("currentOp failed: %s", e)
            return []
    snap["long_running"] = [
        {"pid": x.get("opid"), "user": ((x.get("effectiveUsers") or [{}])[0] or {}).get("user"), "db": x.get("ns"), "app": x.get("appName"),
         "client": (x.get("client") or "").rsplit(":", 1)[0] or None, "state": x.get("op"), "seconds": int(x.get("secs_running") or 0),
         "wait": "lock" if x.get("waitingForLock") else None, "query": _mongo_query(x, collect_queries)}
        for x in sorted(ops({"active": True, "secs_running": {"$gte": LONG_SECS}}), key=lambda x: -(x.get("secs_running") or 0))[:20]]
    snap["blocked"] = [
        {"pid": x.get("opid"), "blocked_by": [], "user": ((x.get("effectiveUsers") or [{}])[0] or {}).get("user"),
         "seconds": int(x.get("secs_running") or 0), "wait": "lock", "query": _mongo_query(x, collect_queries)}
        for x in ops({"waitingForLock": True})[:50]]

    try:
        dbs = a.command("listDatabases")
        snap["databases"] = sorted(({"name": d["name"], "size_bytes": int(d.get("sizeOnDisk") or 0)} for d in dbs.get("databases") or []),
                                   key=lambda d: -d["size_bytes"])[:20]
        snap["size_bytes"] = int(dbs.get("totalSize") or 0) or None
    except Exception:
        snap["databases"], snap["size_bytes"] = [], None

    try:
        hello = a.command("hello")
    except Exception:
        hello = a.command("isMaster")
    if hello.get("setName"):
        primary = bool(hello.get("isWritablePrimary", hello.get("ismaster")))
        rep: dict = {"role": "primary" if primary else "replica", "set": hello.get("setName"), "lag_secs": None, "replicas": []}
        try:
            st = a.command("replSetGetStatus")
            members = st.get("members") or []
            p_ts = next((_ts(m.get("optimeDate")) for m in members if m.get("stateStr") == "PRIMARY"), None)
            for m in members:
                lag = round(p_ts - _ts(m.get("optimeDate")), 1) if p_ts is not None and _ts(m.get("optimeDate")) is not None else None
                if m.get("self"):
                    if not primary:
                        rep["lag_secs"] = lag
                        if m.get("health") == 0 or m.get("stateStr") not in ("SECONDARY", "PRIMARY", "ARBITER"):
                            rep["io_running"], rep["error"] = "No", f"Member state is {m.get('stateStr')}."
                elif m.get("stateStr") != "ARBITER":
                    rep["replicas"].append({"client": m.get("name"), "name": m.get("stateStr"), "state": "healthy" if m.get("health") else "down",
                                            "lag_secs": lag})
            if primary:
                rep["lag_secs"] = max((r["lag_secs"] or 0 for r in rep["replicas"]), default=None)
        except Exception as e:
            log.debug("replSetGetStatus failed: %s", e)
        snap["replication"] = rep
    else:
        snap["replication"] = {"role": "standalone", "lag_secs": None}

    snap["slow_statements"] = None
    snap["slow_statements_note"] = "MongoDB: per-operation statistics come from the profiler (db.setProfilingLevel(1)); read and write latency are graphed above."
    snap["gauges"] = {"connections": total, "max_connections": max_conn, "active": cn.get("active"), "blocked": len(snap["blocked"]),
                      "long_running": len(snap["long_running"]), "size_bytes": snap["size_bytes"],
                      "mem_bytes": int(mem["resident"]) * 1024 * 1024 if mem.get("resident") is not None else None,
                      "cache_bytes": wt.get("bytes currently in the cache"), "cache_max": wt.get("maximum bytes configured"),
                      "queue": (int(queue.get("readers") or 0) + int(queue.get("writers") or 0)) if queue else None}
    return snap


# ═══════════════════════ Redis ═══════════════════════

# Commands that change data (for "writes per second"); everything else counts as a read or admin.
REDIS_WRITES = {
    "set", "setex", "psetex", "setnx", "mset", "msetnx", "getset", "getdel", "getex", "append", "setrange", "incr", "incrby", "incrbyfloat",
    "decr", "decrby", "del", "unlink", "expire", "pexpire", "expireat", "pexpireat", "persist", "rename", "renamenx", "copy", "move",
    "hset", "hsetnx", "hmset", "hdel", "hincrby", "hincrbyfloat", "lpush", "rpush", "lpushx", "rpushx", "lpop", "rpop", "lset",
    "linsert", "lrem", "ltrim", "lmove", "blmove", "rpoplpush", "brpoplpush", "blpop", "brpop", "lmpop", "blmpop", "sadd", "srem",
    "spop", "smove", "sinterstore", "sunionstore", "sdiffstore", "zadd", "zrem", "zincrby", "zpopmin", "zpopmax", "bzpopmin",
    "bzpopmax", "zmpop", "bzmpop", "zremrangebyscore", "zremrangebyrank", "zremrangebylex", "zunionstore", "zinterstore",
    "zdiffstore", "zrangestore", "xadd", "xdel", "xtrim", "xack", "xclaim", "xautoclaim", "xgroup", "pfadd", "pfmerge", "setbit",
    "bitop", "bitfield", "geoadd", "georadius", "georadiusbymember", "geosearchstore", "restore", "flushdb", "flushall", "eval",
    "evalsha", "fcall", "publish", "spublish",
}


def collect_redis(r, collect_queries: bool) -> dict:
    i = r.info("all")
    snap: dict = {"engine": "redis", "version": i.get("redis_version"), "uptime_secs": _f(i.get("uptime_in_seconds")),
                  "rate_label": "commands/s"}
    total = int(i.get("connected_clients") or 0)
    max_conn = i.get("maxclients")
    if max_conn is None:
        try:
            max_conn = (r.config_get("maxclients") or {}).get("maxclients")
        except Exception:
            max_conn = None
    max_conn = int(max_conn) if max_conn not in (None, "") else None
    snap["connections"] = {"total": total, "max": max_conn, "active": None, "idle": None, "idle_in_tx": None,
                           "pct": round(total * 100 / max_conn, 1) if max_conn else None}
    calls = usec = writes = 0
    for k, v in i.items():
        if k.startswith("cmdstat_") and isinstance(v, dict):
            calls += int(v.get("calls") or 0)
            usec += int(v.get("usec") or 0)
            if k[8:].split("|")[0] in REDIS_WRITES:
                writes += int(v.get("calls") or 0)
    hits, misses = int(i.get("keyspace_hits") or 0), int(i.get("keyspace_misses") or 0)
    snap["counters"] = {"transactions": int(i.get("total_commands_processed") or 0), "cache_hits": hits, "cache_misses": misses,
                        "rows_read": hits + misses, "rows_written": writes, "net_in": int(i.get("total_net_input_bytes") or 0),
                        "net_out": int(i.get("total_net_output_bytes") or 0), "evicted": int(i.get("evicted_keys") or 0),
                        "expired": int(i.get("expired_keys") or 0), "aborted_connects": int(i.get("rejected_connections") or 0),
                        "cpu_secs": float(i.get("used_cpu_sys") or 0) + float(i.get("used_cpu_user") or 0),
                        "cmd_calls": calls, "cmd_usec": usec}
    snap["cache_hit"] = round(hits * 100 / (hits + misses), 2) if hits + misses else None
    keyspace = [(k, v) for k, v in i.items() if k.startswith("db") and k[2:].isdigit() and isinstance(v, dict)]
    snap["databases"] = [{"name": k, "size_bytes": None, "keys": int(v.get("keys") or 0)} for k, v in keyspace]
    snap["size_bytes"] = int(i.get("used_memory") or 0) or None
    if i.get("role") == "slave":
        up = i.get("master_link_status") == "up"
        snap["replication"] = {"role": "replica", "lag_secs": _f(i.get("master_last_io_seconds_ago")) if up else None,
                               "io_running": "Yes" if up else "No",
                               "error": "" if up else f"Link to primary {i.get('master_host')}:{i.get('master_port')} is down."}
    else:
        reps = [v for k, v in i.items() if k.startswith("slave") and k[5:].isdigit() and isinstance(v, dict)]
        snap["replication"] = {"role": "primary", "replicas": [{"client": f"{x.get('ip')}:{x.get('port')}", "name": "replica",
                                                                "state": x.get("state"), "lag_secs": _f(x.get("lag"))} for x in reps],
                               "lag_secs": max((_f(x.get("lag")) or 0 for x in reps), default=None)}
    snap["persistence"] = {"rdb_status": i.get("rdb_last_bgsave_status"), "rdb_changes": i.get("rdb_changes_since_last_save"),
                           "rdb_last_save": i.get("rdb_last_save_time"), "aof_enabled": bool(i.get("aof_enabled")),
                           "aof_status": i.get("aof_last_write_status") if i.get("aof_enabled") else None}
    snap["long_running"], snap["blocked"] = [], []
    try:
        slow = r.slowlog_get(10)
        snap["slow_statements"] = [
            {"calls": 1, "mean_ms": round((x.get("duration") or 0) / 1000, 2), "total_ms": round((x.get("duration") or 0) / 1000),
             "rows": 0, "query": _redis_cmd(x.get("command"), collect_queries)} for x in slow]
    except Exception:
        snap["slow_statements"] = None
        snap["slow_statements_note"] = "Allow SLOWLOG GET for the monitoring user to see slow commands."
    snap["gauges"] = {"connections": total, "max_connections": max_conn, "blocked_clients": int(i.get("blocked_clients") or 0),
                      "mem_bytes": int(i.get("used_memory") or 0), "mem_max": int(i.get("maxmemory") or 0) or None,
                      "keys": sum(int(v.get("keys") or 0) for _, v in keyspace), "frag": _f(i.get("mem_fragmentation_ratio")),
                      "size_bytes": snap["size_bytes"]}
    return snap


def _redis_cmd(cmd, collect_queries: bool) -> str:
    """Command name only; with query text on, each argument shows as ? (keys and values can be personal data)."""
    parts = (cmd.decode(errors="replace") if isinstance(cmd, bytes) else str(cmd or "")).split()
    if not parts:
        return ""
    return parts[0].upper() + ((" " + " ".join("?" * 1 for _ in parts[1:])) if collect_queries and len(parts) > 1 else "")


# ═══════════════════════ Microsoft SQL Server ═══════════════════════
# Needs VIEW SERVER STATE (VIEW ANY DEFINITION adds file sizes from sys.master_files). Built from the
# documentation and tested with fake connections only: not yet verified on a real SQL Server.

def _i(v):
    return int(v) if v is not None else None


MSSQL_COUNTERS = ("Batch Requests/sec", "Transactions/sec", "Page life expectancy", "Buffer cache hit ratio",
                  "Buffer cache hit ratio base", "Page reads/sec", "Page writes/sec", "Number of Deadlocks/sec", "Lock Waits/sec",
                  "Log Bytes Flushed/sec", "Total Server Memory (KB)", "Target Server Memory (KB)", "Data File(s) Size (KB)",
                  "Log File(s) Size (KB)", "Percent Log Used", "Errors/sec")
# waits that are normal for a long time (Service Broker, WAITFOR, diagnostics)
MSSQL_IDLE_WAITS = ("WAITFOR", "BROKER_RECEIVE_WAITFOR", "SP_SERVER_DIAGNOSTICS_SLEEP", "XE_LIVE_TARGET_TVF", "TRACEWRITE")


def collect_mssql(conn, collect_queries: bool) -> dict:
    q = _Q(conn)
    qt = (lambda s: normalise(s)) if collect_queries else (lambda s: None)
    v = (q.try_rows("""SELECT CAST(SERVERPROPERTY('ProductVersion') AS nvarchar(128)), CAST(SERVERPROPERTY('Edition') AS nvarchar(128))""")
         or [(None, None)])[0]
    snap: dict = {"engine": "mssql", "version": " ".join(str(x) for x in v if x) or None, "rate_label": "batch requests/s"}
    info = (q.try_rows("SELECT DATEDIFF(SECOND, sqlserver_start_time, SYSDATETIME()), cpu_count FROM sys.dm_os_sys_info") or [(None, None)])[0]
    snap["uptime_secs"], cpu_count = _f(info[0]), _i(info[1]) or 1

    pc: dict = {}
    names = ", ".join(f"N'{n}'" for n in MSSQL_COUNTERS)
    for obj, name, inst, val in q.rows(f"""SELECT RTRIM(object_name), RTRIM(counter_name), RTRIM(instance_name), cntr_value
                                          FROM sys.dm_os_performance_counters WHERE counter_name IN ({names})"""):
        pc[(str(obj).split(":", 1)[-1].strip(), str(name).strip(), str(inst or "").strip())] = int(val or 0)

    def ctr(obj, name, inst=""):
        return pc.get((obj, name, inst))

    max_conn = _i(q.one("SELECT @@MAX_CONNECTIONS"))
    c = q.rows("""SELECT COUNT(*),
                         (SELECT COUNT(*) FROM sys.dm_exec_requests r JOIN sys.dm_exec_sessions s2 ON s2.session_id = r.session_id
                          WHERE s2.is_user_process = 1 AND r.session_id <> @@SPID),
                         SUM(CASE WHEN status = 'sleeping' AND open_transaction_count > 0 THEN 1 ELSE 0 END)
                  FROM sys.dm_exec_sessions WHERE is_user_process = 1""")[0]
    total, active = int(c[0] or 0), int(c[1] or 0)
    snap["connections"] = {"total": total, "max": max_conn, "active": active, "idle": max(total - active, 0), "idle_in_tx": int(c[2] or 0),
                           "pct": round(total * 100 / max_conn, 1) if max_conn else None}
    idle = ", ".join(f"'{w}'" for w in MSSQL_IDLE_WAITS)
    snap["long_running"] = [
        {"pid": _i(r[0]), "user": r[1], "db": r[2], "app": r[3], "client": r[4], "state": r[5], "seconds": round(_f(r[6]) or 0),
         "wait": r[7], "query": qt(r[8])}
        for r in q.rows(f"""SELECT TOP 20 r.session_id, s.login_name, DB_NAME(r.database_id), s.program_name, s.host_name, r.status,
                                   r.total_elapsed_time / 1000.0, r.wait_type, SUBSTRING(t.text, 1, 2000)
                            FROM sys.dm_exec_requests r JOIN sys.dm_exec_sessions s ON s.session_id = r.session_id
                            OUTER APPLY sys.dm_exec_sql_text(r.sql_handle) t
                            WHERE s.is_user_process = 1 AND r.session_id <> @@SPID AND r.total_elapsed_time > {LONG_SECS * 1000}
                              AND ISNULL(r.wait_type, '') NOT IN ({idle}) AND r.command NOT LIKE 'WAITFOR%'
                            ORDER BY r.total_elapsed_time DESC""")]
    snap["blocked"] = [
        {"pid": _i(r[0]), "blocked_by": [_i(r[1])], "user": r[2], "seconds": round(_f(r[3]) or 0), "wait": r[4], "query": qt(r[5])}
        for r in q.rows("""SELECT TOP 50 r.session_id, r.blocking_session_id, s.login_name, r.wait_time / 1000.0, r.wait_type,
                                  SUBSTRING(t.text, 1, 2000)
                           FROM sys.dm_exec_requests r JOIN sys.dm_exec_sessions s ON s.session_id = r.session_id
                           OUTER APPLY sys.dm_exec_sql_text(r.sql_handle) t
                           WHERE r.blocking_session_id <> 0 ORDER BY r.wait_time DESC""")]

    ratio, base = ctr("Buffer Manager", "Buffer cache hit ratio"), ctr("Buffer Manager", "Buffer cache hit ratio base")
    snap["cache_hit"] = round(min(ratio * 100 / base, 100), 2) if ratio is not None and base else None
    snap["counters"] = {k: x for k, x in {
        "transactions": ctr("SQL Statistics", "Batch Requests/sec"), "tx": ctr("Databases", "Transactions/sec", "_Total"),
        "disk_reads": ctr("Buffer Manager", "Page reads/sec"), "disk_writes": ctr("Buffer Manager", "Page writes/sec"),
        "deadlocks": ctr("Locks", "Number of Deadlocks/sec", "_Total"), "row_lock_waits": ctr("Locks", "Lock Waits/sec", "_Total"),
        "wal_bytes": ctr("Databases", "Log Bytes Flushed/sec", "_Total"), "errors": ctr("SQL Errors", "Errors/sec", "_Total"),
    }.items() if x is not None}

    tot = q.try_rows("SELECT SUM(execution_count), SUM(total_elapsed_time) / 1000.0 FROM sys.dm_exec_query_stats")
    if tot and tot[0][0] is not None:
        snap["counters"].update(stmt_calls=int(tot[0][0]), stmt_ms=float(tot[0][1] or 0))
    rows = q.try_rows("""SELECT TOP 10 qs.execution_count, qs.total_elapsed_time / 1000.0 / NULLIF(qs.execution_count, 0),
                                qs.total_elapsed_time / 1000.0, qs.total_rows,
                                SUBSTRING(st.text, qs.statement_start_offset / 2 + 1,
                                          (CASE qs.statement_end_offset WHEN -1 THEN DATALENGTH(st.text) ELSE qs.statement_end_offset END
                                           - qs.statement_start_offset) / 2 + 1)
                         FROM sys.dm_exec_query_stats qs CROSS APPLY sys.dm_exec_sql_text(qs.sql_handle) st
                         ORDER BY qs.total_elapsed_time DESC""")
    snap["slow_statements"] = None if rows is None else [
        {"calls": int(r[0] or 0), "mean_ms": round(_f(r[1]) or 0, 2), "total_ms": round(_f(r[2]) or 0), "rows": int(r[3] or 0),
         "query": qt(str(r[4] or "")[:2000])} for r in rows]
    if rows is None:
        snap["slow_statements_note"] = "Grant VIEW SERVER STATE to see the statements using the most time."

    # Sizes: sys.master_files (VIEW ANY DEFINITION), else the per-database performance counters. Log use from the counters.
    log_pct = {inst: x for (obj, name, inst), x in pc.items() if obj == "Databases" and name == "Percent Log Used" and inst != "_Total"}
    files = q.try_rows("""SELECT DB_NAME(database_id), SUM(CAST(size AS bigint)) * 8192 FROM sys.master_files
                          GROUP BY database_id ORDER BY 2 DESC""")
    if not files:
        sizes: dict = {}
        for (obj, name, inst), x in pc.items():
            if obj == "Databases" and inst != "_Total" and name in ("Data File(s) Size (KB)", "Log File(s) Size (KB)"):
                sizes[inst] = sizes.get(inst, 0) + x * 1024
        files = sorted(sizes.items(), key=lambda kv: -kv[1])
    snap["databases"] = [{"name": str(r[0]), "size_bytes": _i(r[1]), "log_used_pct": log_pct.get(str(r[0]))} for r in files[:20] if r[0]]
    snap["size_bytes"] = sum(d["size_bytes"] or 0 for d in snap["databases"]) or None

    # CPU: the scheduler monitor's last minute, SQL Server's share of the machine, shown as % of one core like the others.
    cpu = q.try_rows("""SELECT TOP 1 x.record.value('(./Record/SchedulerMonitorEvent/SystemHealth/ProcessUtilization)[1]', 'int')
                        FROM (SELECT timestamp, CONVERT(xml, record) AS record FROM sys.dm_os_ring_buffers
                              WHERE ring_buffer_type = N'RING_BUFFER_SCHEDULER_MONITOR' AND record LIKE N'%<SystemHealth>%') x
                        ORDER BY x.timestamp DESC""")
    cpu_pct = _f(cpu[0][0]) if cpu and cpu[0][0] is not None else None
    snap["replication"] = _mssql_replication(q)
    pages_kb = ctr("Memory Manager", "Total Server Memory (KB)")
    target_kb = ctr("Memory Manager", "Target Server Memory (KB)")
    cn = snap["connections"]
    snap["gauges"] = {"connections": total, "max_connections": max_conn, "active": active, "idle": cn["idle"], "idle_in_tx": cn["idle_in_tx"],
                      "blocked": len(snap["blocked"]), "long_running": len(snap["long_running"]), "size_bytes": snap["size_bytes"],
                      "ple": ctr("Buffer Manager", "Page life expectancy"),
                      "cpu": round(cpu_pct * cpu_count, 1) if cpu_pct is not None else None,
                      "mem_bytes": pages_kb * 1024 if pages_kb is not None else None,
                      "mem_max": target_kb * 1024 if target_kb is not None else None,
                      "log_used_pct": max(log_pct.values(), default=None)}
    return snap


def _mssql_replication(q: _Q) -> dict:
    """Always On availability groups (lag from last commit times, or secondary_lag_seconds), else database mirroring."""
    cols = """ar.replica_server_name, DB_NAME(drs.database_id), drs.is_local, drs.is_primary_replica, drs.synchronization_state_desc,
              drs.synchronization_health_desc, drs.last_commit_time"""
    src = """FROM sys.dm_hadr_database_replica_states drs JOIN sys.availability_replicas ar ON ar.replica_id = drs.replica_id"""
    rows = q.try_rows(f"SELECT {cols}, drs.secondary_lag_seconds {src}")
    if rows is None:
        rows = q.try_rows(f"SELECT {cols}, NULL {src}")
    if rows:
        primary_ct = {r[1]: r[6] for r in rows if r[3]}
        local_primary = any(r[2] and r[3] for r in rows)
        replicas, own_lags, broken = [], [], []
        for server, dbn, is_local, is_primary, state, health, ct, lag2 in rows:
            if is_primary:
                continue
            lag = _f(lag2)
            p = primary_ct.get(dbn)
            if lag is None and p is not None and ct is not None:
                lag = max((p - ct).total_seconds(), 0.0)
            if state not in ("SYNCHRONIZED", "SYNCHRONIZING") or health == "NOT_HEALTHY":
                broken.append(f"{dbn} on {server} is {str(state).lower().replace('_', ' ')}")
            if is_local:
                own_lags.append(lag)
            else:
                replicas.append({"client": server, "name": dbn, "state": str(state).lower(), "lag_secs": lag})
        if local_primary:
            return {"role": "primary", "replicas": replicas, "lag_secs": max((r["lag_secs"] or 0 for r in replicas), default=None),
                    **({"error": "; ".join(broken)[:300]} if broken else {})}
        return {"role": "replica", "lag_secs": max((x for x in own_lags if x is not None), default=None),
                "io_running": "No" if broken else "Yes", "error": "; ".join(broken)[:300]}
    mir = q.try_rows("""SELECT DB_NAME(database_id), mirroring_role_desc, mirroring_state_desc, mirroring_partner_name
                        FROM sys.database_mirroring WHERE mirroring_guid IS NOT NULL""")
    if mir:
        broken = [f"{r[0]} is {str(r[2]).lower()}" for r in mir if r[2] not in ("SYNCHRONIZED", "SYNCHRONIZING")]
        role = "replica" if all(r[1] == "MIRROR" for r in mir) else "primary"
        rep: dict = {"role": role, "lag_secs": None, "replicas": [] if role == "replica" else
                     [{"client": r[3], "name": r[0], "state": str(r[2]).lower(), "lag_secs": None} for r in mir]}
        if role == "replica":
            rep["io_running"] = "No" if broken else "Yes"
        if broken:
            rep["error"] = "Mirroring: " + "; ".join(broken)[:280]
        return rep
    return {"role": "primary", "replicas": [], "lag_secs": None}


# ═══════════════════════ Oracle ═══════════════════════
# Needs SELECT_CATALOG_ROLE (or SELECT ANY DICTIONARY). Built from the documentation and tested with fake
# connections only: not yet verified on a real Oracle database.

ORACLE_STATS = ("execute count", "user commits", "user rollbacks", "session logical reads", "db block changes", "physical reads",
                "physical writes", "redo size", "bytes received via SQL*Net from client", "bytes sent via SQL*Net to client",
                "enqueue deadlocks", "consistent gets from cache", "db block gets from cache", "physical reads cache")


def _interval_secs(v) -> float | None:
    """v$dataguard_stats values: '+00 00:00:05' (day to second)."""
    if v is None:
        return None
    m = re.match(r"\s*([+-])?(\d+) (\d+):(\d+):(\d+(?:\.\d+)?)", str(v))
    if not m:
        return None
    s = int(m.group(2)) * 86400 + int(m.group(3)) * 3600 + int(m.group(4)) * 60 + float(m.group(5))
    return -s if m.group(1) == "-" else s


def wait_key(cls: str) -> str:
    return "w_" + re.sub(r"\W+", "_", str(cls).lower().replace("/", "")).strip("_")     # "User I/O" -> w_user_io


def collect_oracle(conn, collect_queries: bool) -> dict:
    q = _Q(conn)
    qt = (lambda s: normalise(s)) if collect_queries else (lambda s: None)
    inst = q.rows("SELECT version, (SYSDATE - startup_time) * 86400, instance_name FROM v$instance")[0]
    full = q.try_rows("SELECT version_full FROM v$instance")      # 18c+
    banner = q.try_rows("SELECT banner FROM v$version WHERE banner LIKE 'Oracle%'") or []
    ed = re.search(r"(\w+ Edition)", str(banner[0][0])) if banner else None
    version = (full[0][0] if full and full[0][0] else inst[0]) or ""
    snap: dict = {"engine": "oracle", "version": f"{version} {ed.group(1)}".strip() if ed else (version or None),
                  "uptime_secs": round(_f(inst[1]) or 0), "rate_label": "executions/s", "instance": inst[2]}
    db_role = (q.try_rows("SELECT database_role, open_mode FROM v$database") or [(None, None)])[0]

    limits = {str(r[0]): r for r in q.try_rows("""SELECT resource_name, current_utilization, limit_value FROM v$resource_limit
                                                  WHERE resource_name IN ('processes', 'sessions')""") or []}

    def limit(name):
        x = str((limits.get(name) or (None, None, ""))[2] or "").strip()
        return int(x) if x.isdigit() else None
    max_conn = limit("processes")
    c = q.rows("""SELECT COUNT(*), SUM(CASE WHEN status = 'ACTIVE' THEN 1 ELSE 0 END),
                         SUM(CASE WHEN status = 'INACTIVE' AND taddr IS NOT NULL THEN 1 ELSE 0 END)
                  FROM v$session WHERE type = 'USER'""")[0]
    total, active = int(c[0] or 0), int(c[1] or 0)
    snap["connections"] = {"total": total, "max": max_conn, "active": active, "idle": max(total - active, 0), "idle_in_tx": int(c[2] or 0),
                           "pct": round(total * 100 / max_conn, 1) if max_conn else None}

    longops = {_i(r[0]): r for r in q.try_rows("""SELECT sid, opname, sofar, totalwork FROM v$session_longops
                                                  WHERE time_remaining > 0 AND totalwork > 0""") or []}

    def state(sid, status):
        lo = longops.get(_i(sid))
        return f"{lo[1]} {round(_f(lo[2]) * 100 / _f(lo[3]))}%" if lo else str(status or "").lower()
    snap["long_running"] = [
        {"pid": _i(r[0]), "user": r[1], "db": r[2], "app": r[3], "client": r[4], "state": state(r[0], r[5]), "seconds": int(r[6] or 0),
         "wait": r[7], "query": qt(r[8])}
        for r in q.rows(f"""SELECT * FROM (
                              SELECT s.sid, s.username, s.schemaname, s.program, s.machine, s.status, s.last_call_et, s.event,
                                     SUBSTR(a.sql_text, 1, 2000)
                              FROM v$session s LEFT JOIN v$sqlarea a ON a.sql_id = s.sql_id
                              WHERE s.type = 'USER' AND s.status = 'ACTIVE' AND s.last_call_et > {LONG_SECS}
                                AND s.sid <> SYS_CONTEXT('USERENV', 'SID')
                              ORDER BY s.last_call_et DESC) WHERE ROWNUM <= 20""")]
    snap["blocked"] = [
        {"pid": _i(r[0]), "blocked_by": [_i(r[1])], "user": r[2], "seconds": int(r[3] or 0), "wait": r[4], "query": qt(r[5])}
        for r in q.rows("""SELECT * FROM (
                             SELECT s.sid, s.blocking_session, s.username, s.last_call_et, s.event, SUBSTR(a.sql_text, 1, 2000)
                             FROM v$session s LEFT JOIN v$sqlarea a ON a.sql_id = s.sql_id
                             WHERE s.blocking_session IS NOT NULL ORDER BY s.last_call_et DESC) WHERE ROWNUM <= 50""")]

    names = ", ".join(f"'{n}'" for n in ORACLE_STATS)
    st = {str(r[0]): int(r[1] or 0) for r in q.rows(f"SELECT name, value FROM v$sysstat WHERE name IN ({names})")}
    tm = {str(r[0]): int(r[1] or 0) for r in q.try_rows("""SELECT stat_name, value FROM v$sys_time_model
                                                            WHERE stat_name IN ('DB CPU', 'background cpu time', 'DB time')""") or []}
    gets = (st.get("consistent gets from cache") or 0) + (st.get("db block gets from cache") or 0)
    phys = st.get("physical reads cache")
    snap["cache_hit"] = round(max(1 - phys / gets, 0) * 100, 2) if gets and phys is not None else None
    counters = {"transactions": st.get("execute count"),
                "tx": (st["user commits"] + st.get("user rollbacks", 0)) if "user commits" in st else None,
                "rollbacks": st.get("user rollbacks"), "rows_read": st.get("session logical reads"), "rows_written": st.get("db block changes"),
                "disk_reads": st.get("physical reads"), "disk_writes": st.get("physical writes"), "wal_bytes": st.get("redo size"),
                "net_in": st.get("bytes received via SQL*Net from client"), "net_out": st.get("bytes sent via SQL*Net to client"),
                "deadlocks": st.get("enqueue deadlocks"),
                "cache_hits": max(gets - phys, 0) if gets and phys is not None else None, "cache_misses": phys if gets else None}
    if "DB CPU" in tm:
        counters["cpu_secs"] = (tm["DB CPU"] + tm.get("background cpu time", 0)) / 1e6
    if "DB time" in tm and st.get("execute count") is not None:
        counters.update(stmt_ms=tm["DB time"] / 1000, stmt_calls=st["execute count"])
    waits = q.try_rows("SELECT wait_class, total_waits, time_waited_micro FROM v$system_wait_class WHERE wait_class <> 'Idle'") or []
    snap["wait_classes"] = sorted(({"name": str(r[0]), "waits": int(r[1] or 0), "secs": round((_f(r[2]) or 0) / 1e6, 1)} for r in waits),
                                  key=lambda w: -w["secs"])
    for w in snap["wait_classes"]:
        counters["wait:" + wait_key(w["name"])] = w["secs"]
    snap["counters"] = {k: x for k, x in counters.items() if x is not None}

    rows = q.try_rows("""SELECT * FROM (
                           SELECT executions, elapsed_time / 1000 / GREATEST(executions, 1), elapsed_time / 1000, rows_processed,
                                  SUBSTR(sql_text, 1, 2000)
                           FROM v$sqlstats ORDER BY elapsed_time DESC) WHERE ROWNUM <= 10""")
    snap["slow_statements"] = None if rows is None else [
        {"calls": int(r[0] or 0), "mean_ms": round(_f(r[1]) or 0, 2), "total_ms": round(_f(r[2]) or 0), "rows": int(r[3] or 0),
         "query": qt(r[4])} for r in rows]
    if rows is None:
        snap["slow_statements_note"] = "Grant SELECT_CATALOG_ROLE to see the SQL using the most time."

    tbs = q.try_rows("""SELECT m.tablespace_name, m.used_space * t.block_size, m.tablespace_size * t.block_size, m.used_percent
                        FROM dba_tablespace_usage_metrics m JOIN dba_tablespaces t ON t.tablespace_name = m.tablespace_name
                        ORDER BY m.used_percent DESC""")
    if tbs is None:
        snap["tablespaces_note"] = "Grant SELECT_CATALOG_ROLE (or SELECT ANY DICTIONARY) to see tablespace use."
    snap["databases"] = [{"name": str(r[0]), "size_bytes": _i(r[1]), "max_bytes": _i(r[2]), "used_pct": round(_f(r[3]) or 0, 1)}
                         for r in (tbs or [])[:20]]
    size = q.try_rows("SELECT SUM(bytes) FROM v$datafile")
    snap["size_bytes"] = (_i(size[0][0]) if size and size[0][0] is not None else None) or \
        (sum(d["size_bytes"] or 0 for d in snap["databases"]) or None)

    role = str(db_role[0] or "PRIMARY").upper()
    if "STANDBY" in role:
        dg = {str(r[0]): r[1] for r in q.try_rows("SELECT name, value FROM v$dataguard_stats WHERE name IN ('apply lag', 'transport lag')") or []}
        snap["replication"] = {"role": "replica", "lag_secs": _interval_secs(dg.get("apply lag")), "transport_lag_secs": _interval_secs(dg.get("transport lag")),
                               "set": role.title()}
    else:
        dests = q.try_rows("""SELECT dest_id, destination, status, error FROM v$archive_dest
                              WHERE target = 'STANDBY' AND status <> 'INACTIVE' AND destination IS NOT NULL""") or []
        rep: dict = {"role": "primary", "replicas": [{"client": str(r[1]), "name": f"dest {r[0]}", "state": str(r[2]).lower(), "lag_secs": None}
                                                     for r in dests], "lag_secs": None}
        bad = [f"{r[1]}: {r[3] or r[2]}" for r in dests if str(r[2]).upper() in ("ERROR", "BAD PARAM", "DISABLED")]
        if bad:
            rep["error"] = ("Data Guard destination " + "; ".join(bad))[:300]
        snap["replication"] = rep

    mem = q.try_rows("SELECT (SELECT SUM(value) FROM v$sga), (SELECT value FROM v$pgastat WHERE name = 'total PGA allocated') FROM dual")
    sga, pga = (mem[0] if mem else (None, None))
    cn = snap["connections"]
    snap["gauges"] = {"connections": total, "max_connections": max_conn, "active": active, "idle": cn["idle"], "idle_in_tx": cn["idle_in_tx"],
                      "blocked": len(snap["blocked"]), "long_running": len(snap["long_running"]), "size_bytes": snap["size_bytes"],
                      "sessions_max": limit("sessions"),
                      "mem_bytes": (_i(sga) or 0) + (_i(pga) or 0) if sga is not None or pga is not None else None,
                      "tbs_max_pct": max((d["used_pct"] for d in snap["databases"]), default=None)}
    return snap


# ═══════════════════════ metrics for graphs ═══════════════════════

# counter → per-second graph metric
RATES = {"transactions": "ops", "rows_read": "reads", "rows_written": "writes", "disk_reads": "disk_reads", "disk_writes": "disk_writes",
         "net_in": "net_in", "net_out": "net_out", "rollbacks": "rollbacks", "wal_bytes": "wal", "temp_bytes": "temp",
         "tmp_disk_tables": "tmp_disk", "evicted": "evicted", "expired": "expired", "page_faults": "page_faults",
         "row_lock_waits": "lock_waits", "aborted_connects": "failed_conns", "deadlocks": "deadlocks", "slow_queries": "slow",
         "tx": "tx", "errors": "errors"}
# (time counter, count counter, metric, divisor to get milliseconds)
LATENCIES = (("stmt_ms", "stmt_calls", "avg_ms", 1), ("cmd_usec", "cmd_calls", "avg_ms", 1000),
             ("read_lat_us", "read_ops", "read_ms", 1000), ("write_lat_us", "write_ops", "write_ms", 1000))


def derive_metrics(prev: dict, snap: dict, secs: float) -> dict:
    """Graph values for one check: the gauges as they are, counters as per-second rates since the last check."""
    m = {k: v for k, v in (snap.get("gauges") or {}).items() if v is not None}
    if secs > 0:
        for counter, name in RATES.items():
            v = _rate(prev, snap, counter, secs)
            if v is not None:
                m[name] = v
        for counter in (snap.get("counters") or {}):
            if counter.startswith("wait:"):                      # Oracle wait classes: seconds waited per second
                v = _rate(prev, snap, counter, secs)
                if v is not None:
                    m[counter[5:]] = v
        cpu = _rate(prev, snap, "cpu_secs", secs)
        if cpu is not None:
            m["cpu"] = round(cpu * 100, 1)                       # % of one core
        dh, dm = _delta(prev, snap, "cache_hits"), _delta(prev, snap, "cache_misses")
        if dh is not None and dm is not None and dh + dm > 0:
            m["cache_hit"] = round(dh * 100 / (dh + dm), 2)
        for tk, ck, name, div in LATENCIES:
            dt, dc = _delta(prev, snap, tk), _delta(prev, snap, ck)
            if dt is not None and dc:
                m[name] = round(dt / dc / div, 3)
    if "cache_hit" not in m and snap.get("cache_hit") is not None:
        m["cache_hit"] = snap["cache_hit"]
    lag = (snap.get("replication") or {}).get("lag_secs")
    if lag is not None:
        m["replication_lag"] = lag
    return m


COLLECTORS = {"postgresql": collect_pg, "mysql": collect_mysql, "mariadb": lambda c, q: collect_mysql(c, q, "mariadb"),
              "mongodb": collect_mongo, "redis": collect_redis, "mssql": collect_mssql, "oracle": collect_oracle}


def collect(t: DbTarget, conn, collect_queries: bool) -> dict:
    return COLLECTORS[t.engine](conn, collect_queries)


# ═══════════════════════ checks ═══════════════════════

def _rate(prev: dict, snap: dict, key: str, secs: float) -> float | None:
    a, b = (prev.get("counters") or {}).get(key), (snap.get("counters") or {}).get(key)
    if a is None or b is None or secs <= 0 or b < a:      # restarted: counters reset
        return None
    return round((b - a) / secs, 2)


def _delta(prev: dict, snap: dict, key: str) -> int | None:
    a, b = (prev.get("counters") or {}).get(key), (snap.get("counters") or {}).get(key)
    return b - a if a is not None and b is not None and b >= a else None


def clean_error(e: Exception, password: str = "") -> str:
    msg = str(e).strip().splitlines()[0] if str(e).strip() else type(e).__name__
    if password:
        msg = msg.replace(password, "•••")
    return msg[:500]


def check_target(db: Session, t: DbTarget, now: datetime, connector=connect) -> DbTarget:
    prev = t.snapshot or {}
    pw = ""
    try:
        pw = password_of(t)
        conn = connector(t, pw)
        try:
            snap = collect(t, conn, bool(t.collect_queries))
        finally:
            conn.close()
    except Exception as e:
        t.status, t.last_error, t.last_check_at = "down", clean_error(e, pw), now
        db.add(DbSample(target_id=t.id, ts=now, up=False))
        return t
    snap["checked_at"] = now.isoformat()
    last = _aware(t.last_ok_at)
    secs = (now - last).total_seconds() if last and t.status == "ok" else 0
    snap["rate"] = _rate(prev, snap, "transactions", secs)
    snap["deadlocks_new"] = _delta(prev, snap, "deadlocks") if secs else None
    snap["slow_queries_new"] = _delta(prev, snap, "slow_queries") if secs else None
    metrics = derive_metrics(prev, snap, secs)
    snap["metrics"] = metrics
    t.snapshot, t.status, t.last_error, t.last_check_at, t.last_ok_at = snap, "ok", "", now, now
    c = snap.get("connections") or {}
    db.add(DbSample(target_id=t.id, ts=now, up=True, connections=c.get("total"), max_connections=c.get("max"),
                    active=c.get("active"), blocked=len(snap.get("blocked") or []), long_running=len(snap.get("long_running") or []),
                    tps=snap["rate"], cache_hit=snap.get("cache_hit"), replication_lag=(snap.get("replication") or {}).get("lag_secs"),
                    size_bytes=snap.get("size_bytes"), deadlocks=snap["deadlocks_new"], slow_queries=snap["slow_queries_new"],
                    metrics=metrics))
    return t


def due(db: Session, now: datetime) -> list[int]:
    out = []
    for t in db.scalars(select(DbTarget).where(DbTarget.enabled.is_(True))):
        last = _aware(t.last_check_at)
        if last is None or (now - last).total_seconds() >= (t.interval_secs or 60):
            out.append(t.id)
    return out


def tick(session_factory) -> int:
    with session_factory() as db:
        ids = due(db, utcnow())
    for tid in ids:
        with session_factory() as db:
            t = db.get(DbTarget, tid)
            if t is not None:
                check_target(db, t, utcnow())
                db.commit()
    return len(ids)


class DbHealthRunner(threading.Thread):
    """Background loop; holds a Postgres advisory lock so only one runs."""

    def __init__(self, engine, session_factory):
        super().__init__(name="dbhealth", daemon=True)
        self.engine, self.session_factory = engine, session_factory
        self.stop_event = threading.Event()

    def run(self):
        lock_conn = None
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
                    log.info("Database health checks started")
                tick(self.session_factory)
            except Exception:
                log.exception("Database health cycle failed")
                if lock_conn is not None:
                    try:
                        lock_conn.close()
                    except Exception:
                        pass
                    lock_conn = None
            self.stop_event.wait(TICK_SECS)
        if lock_conn is not None:
            lock_conn.close()
