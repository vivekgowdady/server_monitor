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


def main(argv: list[str]) -> int:
    with db.get_db() as conn:
        cur = conn.cursor()
        cur.execute(SQL)
        rows = cur.fetchall()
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
