"""
Create the tables the platform shares with the legacy app (users, settings, machines,
DB Monitor, DVR) and the first admin, the way the legacy app does when it starts.
Run by run_dev.py before the migrations; safe to run again.

Its ALTER TABLE statements need a moment with no other open transaction on those tables.
If another program (the legacy app, an earlier run_dev.py) holds them, this waits at most
LOCK_TIMEOUT, says who is holding them, and carries on when the tables already exist.

Exit codes: 0 ready, 1 failed, 2 skipped (tables exist, but they're locked by another program).
"""
import logging
import os
import pathlib
import sys

REPO = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
LOCK_TIMEOUT = os.getenv("PLATFORM_LOCK_TIMEOUT", "15s")
SHARED = ("webapp_users", "app_settings", "machine_registry")


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="[run_dev] %(message)s")
    import psycopg2

    import db
    db.DB_CONFIG["options"] = f"{db.DB_CONFIG.get('options', '')} -c lock_timeout={LOCK_TIMEOUT}".strip()
    try:
        db.init_db()
        from blueprints.dbmonitor import init_dbmonitor_tables
        init_dbmonitor_tables()
        from blueprints.dvr import init_dvr_tables
        init_dvr_tables()
        return 0
    except (psycopg2.errors.LockNotAvailable, psycopg2.errors.InFailedSqlTransaction):
        pass        # the legacy setup swallows some errors, so a lock timeout can surface as the second one
    print(f"[run_dev] The shared tables are in use by another program (waited {LOCK_TIMEOUT}):")
    with db.get_db() as conn:
        cur = conn.cursor()
        cur.execute("""
            SELECT DISTINCT a.pid, a.application_name, a.client_addr, a.state,
                   now() - a.xact_start AS open_for, left(a.query, 80) AS query
            FROM pg_locks l JOIN pg_class c ON c.oid = l.relation
            JOIN pg_stat_activity a ON a.pid = l.pid
            WHERE c.relname = ANY(%s) AND a.pid <> pg_backend_pid()""", (list(SHARED),))
        for r in cur.fetchall():
            print(f"[run_dev]   pid {r['pid']}  {r['application_name'] or '?'}  from {r['client_addr'] or 'local'}  "
                  f"{r['state']}, open {r['open_for']}  ({r['query']})")
        cur.execute("SELECT count(*) AS n FROM unnest(%s::text[]) t WHERE to_regclass(t) IS NOT NULL", (list(SHARED),))
        have = cur.fetchone()["n"] == len(SHARED)
    print("[run_dev]   Stop that program (another run_dev.py, run_all.py or the Docker containers), or end the "
          "session in Postgres: SELECT pg_terminate_backend(<pid>);")
    if have:
        print("[run_dev] The tables already exist, so carrying on.")
        return 2
    return 1


if __name__ == "__main__":
    sys.exit(main())
