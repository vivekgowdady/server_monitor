"""
Show what is holding or waiting on the database tables the apps share, and end the
sessions that block everyone else, e.g. when startup hangs or times out on
machine_registry / webapp_users:

    python platform/db_sessions.py            # list
    python platform/db_sessions.py --kill     # end the blocking sessions (asks first)

A session left "idle in transaction" (a program stopped mid-way, or one that never
commits) keeps its tables locked; a change to a table's structure then waits for it,
and every other query on that table queues behind that change.
Uses the database in the repo .env.
"""
import pathlib
import sys

REPO = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
try:
    from dotenv import load_dotenv
    load_dotenv(REPO / ".env")
except ImportError:
    pass

import db  # noqa: E402

SQL = """
SELECT a.pid, coalesce(nullif(a.application_name, ''), '?') AS app, coalesce(host(a.client_addr), 'local') AS client,
       a.usename AS db_user, a.state, a.wait_event_type = 'Lock' AS waiting,
       pg_blocking_pids(a.pid) AS blocked_by,
       date_trunc('second', now() - coalesce(a.xact_start, a.query_start)) AS age,
       left(regexp_replace(a.query, '\\s+', ' ', 'g'), 70) AS query,
       array(SELECT DISTINCT c.relname FROM pg_locks l JOIN pg_class c ON c.oid = l.relation
             WHERE l.pid = a.pid AND c.relkind = 'r') AS tables
FROM pg_stat_activity a
WHERE a.datname = current_database() AND a.pid <> pg_backend_pid() AND a.backend_type = 'client backend'
ORDER BY a.xact_start NULLS LAST
"""


SHARED = {"webapp_users", "app_settings", "machine_registry", "alert_config", "alert_log", "user_server_access"}
STALE = 60          # seconds a transaction may sit idle before startup calls it stuck


def startup(cur, rows) -> int:
    """Run by run_dev.py before it starts anything: sessions idle in a transaction for over a
    minute while holding shared tables would make the ingest API and sign-in hang. Offer to end them."""
    # Idle in a transaction, or waiting for a lock (e.g. an earlier run's startup ALTER TABLE still
    # queued; everything else on that table queues behind it), for over a minute.
    stuck = [r for r in rows if ((r["state"] or "").startswith("idle in transaction") or r["waiting"])
             and r["age"].total_seconds() > STALE and SHARED & set(r["tables"])]
    if not stuck:
        return 0
    print("[run_dev] These database sessions have been stuck for over a minute (idle in a transaction, or")
    print("[run_dev] waiting for a lock) on tables the apps need, so the ingest API and sign-in would wait too:")
    for r in stuck:
        print(f"[run_dev]   pid {r['pid']}  {r['app']}  from {r['client']}  idle {r['age']}  ({','.join(r['tables'][:4])})")
        print(f"[run_dev]     last query: {r['query']}")
    try:
        ok = input("[run_dev] End them? Their programs lose that connection and reconnect. [Y/n] ").strip().lower() in ("", "y", "yes")
    except EOFError:
        ok = False
    if not ok:
        print("[run_dev] Left as they are; sign-in may hang until they end.")
        return 0
    for r in stuck:
        cur.execute("SELECT pg_terminate_backend(%s) AS ok", (r["pid"],))
        print(f"[run_dev]   pid {r['pid']}: {'ended' if cur.fetchone()['ok'] else 'could not end (owned by another database user)'}")
    return 0


def main(argv: list[str]) -> int:
    with db.get_db() as conn:
        cur = conn.cursor()
        cur.execute(SQL)
        rows = cur.fetchall()
        if "--startup" in argv:
            return startup(cur, rows)
        blockers = {p for r in rows for p in r["blocked_by"]}
        print(f"Database {db.DB_CONFIG['dbname']} on {db.DB_CONFIG['host']}: {len(rows)} other sessions")
        for r in rows:
            flag = "BLOCKING" if r["pid"] in blockers else ("WAITING " if r["waiting"] else "        ")
            print(f"{flag} pid {r['pid']:<7} {r['app'][:22]:<22} {r['client']:<15} {r['state'] or '':<20} {str(r['age']):>9}"
                  f"  {','.join(r['tables'][:4])}")
            print(f"{'':9}{r['query']}" + (f"   (waits for {r['blocked_by']})" if r["blocked_by"] else ""))
        if not blockers:
            print("Nothing is blocking anything.")
            return 0
        # The root of each chain: blocking others while not waiting itself. Ending only those lets the
        # sessions queued behind them (a startup's ALTER TABLE, a sign-in) carry on.
        roots = sorted(r["pid"] for r in rows if r["pid"] in blockers and not r["blocked_by"])
        print(f"\nRoot of the blocking: {roots}  ({', '.join(r['app'] for r in rows if r['pid'] in roots)})")
        if "--kill" not in argv:
            print("Run with --kill to end them, or stop the program they belong to.")
            return 0
        if input(f"End sessions {roots}? Their programs lose the connection. [y/N] ").strip().lower() != "y":
            return 0
        for pid in roots:
            cur.execute("SELECT pg_terminate_backend(%s) AS ok", (pid,))
            print(f"pid {pid}: {'ended' if cur.fetchone()['ok'] else 'could not end (another database user? run as a superuser)'}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
