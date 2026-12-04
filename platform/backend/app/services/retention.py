"""
Data purge, ported from the legacy db.purge_old_data so both apps behave the
same: batched deletes (short locks), and the same advisory lock id so the
legacy checker's scheduled purge and a "Purge now" here never overlap.
"""
import logging
import re
from datetime import datetime, timezone

from psycopg2 import sql
from psycopg2.extras import RealDictCursor

from app.core.db import get_engine
from app.services.app_settings import RETENTION_MAX_DAYS, RETENTION_MIN_DAYS

log = logging.getLogger(__name__)

PURGE_LOCK_ID = 74210301  # must match legacy db._PURGE_LOCK_ID
PURGE_BATCH = 20000


def _batched_delete(conn, table: str, ts_col: str, days: int) -> int:
    q = sql.SQL("""
        DELETE FROM {t} WHERE ctid IN (
            SELECT ctid FROM {t} WHERE {c} < NOW() - make_interval(days => %s) LIMIT %s
        )
    """).format(t=sql.Identifier(table), c=sql.Identifier(ts_col))
    removed = 0
    while True:
        cur = conn.cursor()
        cur.execute(q, (days, PURGE_BATCH))
        n = cur.rowcount or 0
        conn.commit()
        removed += n
        if n < PURGE_BATCH:
            return removed


def purge_old_data() -> dict:
    conn = get_engine().raw_connection()
    result = {"days": 0, "metric_rows": 0, "alert_rows": 0, "tables": 0, "errors": 0, "skipped": False}
    try:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute("SELECT value FROM app_settings WHERE key = 'data_retention_days'")
        row = cur.fetchone()
        try:
            days = int(row["value"]) if row else 7
        except (TypeError, ValueError):
            days = 7
        days = result["days"] = max(RETENTION_MIN_DAYS, min(RETENTION_MAX_DAYS, days))
        cur.execute("SELECT table_name FROM machine_registry")
        tables = [r["table_name"] for r in cur.fetchall()
                  if re.fullmatch(r"[a-z0-9_]{1,63}", r["table_name"] or "")]
        cur.execute("SELECT pg_try_advisory_lock(%s) AS ok", (PURGE_LOCK_ID,))
        if not cur.fetchone()["ok"]:
            conn.rollback()
            result["skipped"] = True
            return result
        conn.commit()
        try:
            for tbl in tables:
                try:
                    result["metric_rows"] += _batched_delete(conn, tbl, "ts", days)
                    result["tables"] += 1
                except Exception as e:
                    conn.rollback()
                    result["errors"] += 1
                    log.warning("purge: skipped table %s: %s", tbl, e)
            for extra in ("db_samples", "snmp_samples"):      # database-health / SNMP trend samples
                try:
                    result["metric_rows"] += _batched_delete(conn, extra, "ts", days)
                except Exception as e:
                    conn.rollback()
                    log.warning("purge: %s skipped: %s", extra, e)
            try:
                result["alert_rows"] = _batched_delete(conn, "alert_log", "sent_at", days)
            except Exception as e:
                conn.rollback()
                result["errors"] += 1
                log.warning("purge: alert_log skipped: %s", e)

            now = datetime.now(timezone.utc).isoformat(timespec="seconds")
            cur = conn.cursor()
            for k, v in (("last_purge_at", now),
                         ("last_purge_rows", str(result["metric_rows"] + result["alert_rows"])),
                         ("last_purge_errors", str(result["errors"]))):
                cur.execute("""INSERT INTO app_settings (key, value) VALUES (%s, %s)
                               ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value""", (k, v))
            conn.commit()
        finally:
            cur = conn.cursor()
            cur.execute("SELECT pg_advisory_unlock(%s)", (PURGE_LOCK_ID,))
            conn.commit()
    finally:
        conn.close()
    log.info("purge: removed %d metric rows from %d tables + %d alert rows (retention=%d days)",
             result["metric_rows"], result["tables"], result["alert_rows"], result["days"])
    return result
