"""
Database health checks: PostgreSQL and MySQL / MariaDB internals, read with a
read-only account (PostgreSQL: grant pg_monitor; MySQL: PROCESS, REPLICATION
CLIENT and SELECT on performance_schema / sys).

Each check opens one short connection in read-only mode with tight timeouts and
collects: connections (vs. the limit), long-running and blocked queries, the
slowest statements (pg_stat_statements / performance_schema digests), replication
role and lag, cache hit ratio, database sizes, deadlocks and (PostgreSQL)
transaction-ID wraparound age.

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


def connect(t: DbTarget, password: str | None = None):
    pw = password_of(t) if password is None else password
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
    c = q.rows("""SELECT sum(xact_commit), sum(xact_rollback), sum(deadlocks), sum(blks_hit), sum(blks_read)
                  FROM pg_stat_database WHERE datname IS NOT NULL""")[0]
    snap["counters"] = {"transactions": int((c[0] or 0) + (c[1] or 0)), "rollbacks": int(c[1] or 0), "deadlocks": int(c[2] or 0)}
    hit, read = int(c[3] or 0), int(c[4] or 0)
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
    if snap["slow_statements"] is None:
        snap["slow_statements_note"] = "Install the pg_stat_statements extension to see the slowest statements."
    return snap


# ═══════════════════════ MySQL / MariaDB ═══════════════════════

def collect_mysql(conn, collect_queries: bool) -> dict:
    q = _Q(conn)
    qt = (lambda s: normalise(s)) if collect_queries else (lambda s: None)
    st = {k: v for k, v in q.rows("SHOW GLOBAL STATUS")}
    var = {k.lower(): v for k, v in q.rows("SHOW GLOBAL VARIABLES WHERE Variable_name IN ('max_connections', 'version', 'read_only')")}
    num = lambda k: int(st[k]) if str(st.get(k, "")).lstrip("-").isdigit() else None  # noqa: E731
    max_conn = int(var.get("max_connections") or 0)
    total = num("Threads_connected") or 0
    snap: dict = {"engine": "mysql", "version": var.get("version"), "uptime_secs": _f(num("Uptime")), "rate_label": "queries/s"}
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
    snap["counters"] = {"transactions": num("Questions"), "rollbacks": num("Com_rollback"), "deadlocks": num("Innodb_deadlocks"),
                        "slow_queries": num("Slow_queries")}
    reqs, reads = num("Innodb_buffer_pool_read_requests") or 0, num("Innodb_buffer_pool_reads") or 0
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
        snap["slow_statements_note"] = "Grant SELECT on performance_schema to see the slowest statements."
    return snap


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
            snap = (collect_pg if t.engine == "postgresql" else collect_mysql)(conn, bool(t.collect_queries))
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
    t.snapshot, t.status, t.last_error, t.last_check_at, t.last_ok_at = snap, "ok", "", now, now
    c = snap.get("connections") or {}
    db.add(DbSample(target_id=t.id, ts=now, up=True, connections=c.get("total"), max_connections=c.get("max"),
                    active=c.get("active"), blocked=len(snap.get("blocked") or []), long_running=len(snap.get("long_running") or []),
                    tps=snap["rate"], cache_hit=snap.get("cache_hit"), replication_lag=(snap.get("replication") or {}).get("lag_secs"),
                    size_bytes=snap.get("size_bytes"), deadlocks=snap["deadlocks_new"], slow_queries=snap["slow_queries_new"]))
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
