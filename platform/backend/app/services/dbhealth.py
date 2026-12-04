"""
Database health checks: PostgreSQL, MySQL / MariaDB, MongoDB and Redis internals,
read with a read-only account (PostgreSQL: grant pg_monitor; MySQL: PROCESS,
REPLICATION CLIENT and SELECT on performance_schema / sys; MongoDB: the
clusterMonitor role; Redis: an ACL user allowed +info +ping +slowlog|get +config|get).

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


def connect(t: DbTarget, password: str | None = None):
    pw = password_of(t) if password is None else password
    if t.engine == "mongodb":
        return connect_mongo(t, pw)
    if t.engine == "redis":
        return connect_redis(t, pw)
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


# ═══════════════════════ metrics for graphs ═══════════════════════

# counter → per-second graph metric
RATES = {"transactions": "ops", "rows_read": "reads", "rows_written": "writes", "disk_reads": "disk_reads", "disk_writes": "disk_writes",
         "net_in": "net_in", "net_out": "net_out", "rollbacks": "rollbacks", "wal_bytes": "wal", "temp_bytes": "temp",
         "tmp_disk_tables": "tmp_disk", "evicted": "evicted", "expired": "expired", "page_faults": "page_faults",
         "row_lock_waits": "lock_waits", "aborted_connects": "failed_conns", "deadlocks": "deadlocks", "slow_queries": "slow"}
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
              "mongodb": collect_mongo, "redis": collect_redis}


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
                    lock_conn = self.engine.raw_connection()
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
