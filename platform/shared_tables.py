"""
Create the tables the platform shares with the legacy app (users, settings, machines,
DB Monitor, DVR) and the first admin, the way the legacy app does when it starts.
Run by run_dev.py before the migrations.

Each part runs only when its tables are missing, i.e. on a new database. Where they
already exist the legacy app keeps them up to date itself, and touching them here would
wait behind every program using them (its ALTER TABLE needs the table to itself).
If a part does have to run and another program holds those tables, it waits at most
LOCK_TIMEOUT and says who is holding them.

Exit codes: 0 ready, 1 failed.
"""
import logging
import os
import pathlib
import sys

REPO = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
LOCK_TIMEOUT = os.getenv("PLATFORM_LOCK_TIMEOUT", "15s")

# (name, tables it creates, setup function)
PARTS = (
    ("users, settings and machines", ("webapp_users", "app_settings", "machine_registry", "alert_config",
                                      "alert_log", "alert_recipients", "user_server_access"), "db:init_db"),
    ("DB Monitor", ("dbmon_connections", "dbmon_watches"), "blueprints.dbmonitor:init_dbmonitor_tables"),
    ("DVR", ("dvr_hospitals", "dvr_locations", "dvr_devices", "dvr_settings"), "blueprints.dvr:init_dvr_tables"),
)


def missing(cur, tables) -> list[str]:
    cur.execute("SELECT t FROM unnest(%s::text[]) t WHERE to_regclass(t) IS NULL", (list(tables),))
    return [r["t"] for r in cur.fetchall()]


def holders(cur, tables) -> list[dict]:
    cur.execute("""
        SELECT DISTINCT a.pid, a.application_name, a.client_addr, a.state,
               now() - a.xact_start AS open_for, left(a.query, 80) AS query
        FROM pg_locks l JOIN pg_class c ON c.oid = l.relation
        JOIN pg_stat_activity a ON a.pid = l.pid
        WHERE c.relname = ANY(%s) AND a.pid <> pg_backend_pid()""", (list(tables),))
    return cur.fetchall()


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="[run_dev] %(message)s")
    import importlib

    import psycopg2

    import db
    db.DB_CONFIG["application_name"] = "infrapulse-shared_tables"
    db.DB_CONFIG["options"] = f"{db.DB_CONFIG.get('options', '')} -c lock_timeout={LOCK_TIMEOUT}".strip()
    for name, tables, target in PARTS:
        with db.get_db() as conn:
            todo = missing(conn.cursor(), tables)
        if not todo:
            continue
        print(f"[run_dev] Creating the {name} tables ({', '.join(todo)})...")
        mod, fn = target.split(":")
        try:
            getattr(importlib.import_module(mod), fn)()
        except (psycopg2.errors.LockNotAvailable, psycopg2.errors.InFailedSqlTransaction):
            # The legacy setup swallows some errors, so a lock timeout can surface as the second one.
            print(f"[run_dev] The {name} tables are in use by another program (waited {LOCK_TIMEOUT}):")
            with db.get_db() as conn:
                for r in holders(conn.cursor(), tables):
                    print(f"[run_dev]   pid {r['pid']}  {r['application_name'] or '?'}  from {r['client_addr'] or 'local'}"
                          f"  {r['state']}, open {r['open_for']}  ({r['query']})")
            print("[run_dev]   Stop that program (another run_dev.py, run_all.py or the Docker containers), or end the "
                  "session in Postgres: SELECT pg_terminate_backend(<pid>);")
            return 1
    print("[run_dev] Shared tables ready.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
