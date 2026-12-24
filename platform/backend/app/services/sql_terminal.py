"""
Read-only SQL terminal over the metric tables (legacy blueprints/terminal.py).

The legacy version relied on a keyword filter alone. Here every query also:
  * runs on its own connection in a READ ONLY transaction with a statement
    timeout;
  * runs as TERMINAL_ROLE, a NOLOGIN role that may only SELECT the machine_*
    tables and log_entries, so other tables (users, settings, keys) and
    privileged functions (pg_read_file, …) fail with "permission denied",
    including through functions that run SQL text (query_to_xml, …);
  * is a single SELECT / WITH, read through a server-side cursor (at most
    MAX_ROWS rows leave the database).
If the database user can't create the role, the terminal refuses to run
rather than falling back to the weaker filter.
"""
import re
import time

from psycopg2 import sql
from psycopg2.extras import RealDictCursor

from app.core.db import get_engine

TERMINAL_ROLE = "infrapulse_terminal"
MAX_ROWS = 500
TIMEOUT_MS = 15000
MAX_SQL = 10000

_BLOCKED = re.compile(
    r"\b(DELETE|UPDATE|INSERT|DROP|CREATE|ALTER|TRUNCATE|GRANT|REVOKE|COPY|VACUUM|EXECUTE|CALL|DO|SET|RESET|"
    r"LOCK|LISTEN|NOTIFY|PREPARE|DEALLOCATE|DISCARD|REFRESH|CLUSTER|REINDEX|COMMENT|SECURITY|INTO|"
    r"pg_read_file|pg_read_binary_file|pg_ls_dir|pg_stat_file|lo_import|lo_export|dblink\w*|pg_sleep\w*|"
    r"set_config|pg_terminate_backend|pg_cancel_backend|pg_reload_conf|"
    # Functions that run SQL given as text: the text is a string literal, which the checks below can't see into.
    r"query_to_xml\w*|cursor_to_xml\w*|query_to_xmlschema)\b",
    re.IGNORECASE,
)


class TerminalError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _strip_comments(q: str) -> str:
    q = re.sub(r"/\*.*?\*/", " ", q, flags=re.S)
    return re.sub(r"--[^\n]*", " ", q)


def check(query: str) -> str:
    """Normalised query, or TerminalError (first line of defence; the role is the real guard)."""
    q = (query or "").strip()
    if not q:
        raise TerminalError("Empty query.")
    if len(q) > MAX_SQL:
        raise TerminalError(f"Query is longer than {MAX_SQL} characters.")
    q = q.rstrip().rstrip(";").rstrip()
    bare = _strip_comments(q)
    # Quoted text can't hide a statement separator or keyword from us: drop it before checking.
    unquoted = re.sub(r"'(?:[^']|'')*'", "''", bare)
    # U&"..." / U&'...' spell names with escapes (U&"\0073et_config" is set_config): never needed here.
    if re.search(r"\bU&[\"']", unquoted, re.IGNORECASE):
        raise TerminalError('Unicode-escaped names (U&"...") are not allowed in the terminal.', 403)
    # A quoted name is still that name: "set_config" must be caught like set_config.
    unquoted = unquoted.replace('"', " ")
    if ";" in unquoted:
        raise TerminalError("Run one statement at a time.")
    if not re.match(r"^\s*(SELECT|WITH)\b", unquoted, re.IGNORECASE):
        raise TerminalError("Only SELECT queries are allowed.", 403)
    m = _BLOCKED.search(unquoted)
    if m:
        raise TerminalError(f"'{m.group(0)}' is not allowed in the terminal.", 403)
    return q


_role_ready = {"ok": False}


def ensure_role(conn) -> None:
    """Create TERMINAL_ROLE once and grant it SELECT on the current metric tables."""
    cur = conn.cursor()
    try:
        cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (TERMINAL_ROLE,))
        if not cur.fetchone():
            cur.execute(sql.SQL("CREATE ROLE {} NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT")
                        .format(sql.Identifier(TERMINAL_ROLE)))
        cur.execute("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")
        if not cur.fetchone()[0]:
            cur.execute(sql.SQL("GRANT {} TO CURRENT_USER").format(sql.Identifier(TERMINAL_ROLE)))
        cur.execute("""SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                       WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'v')
                         AND (c.relname LIKE 'machine\\_%%' OR c.relname = 'log_entries')
                         AND c.relname <> 'machine_registry' AND c.relname <> 'machine_alert_overrides'
                         AND NOT has_table_privilege(%s, c.oid, 'SELECT')""", (TERMINAL_ROLE,))
        for (name,) in cur.fetchall():
            cur.execute(sql.SQL("GRANT SELECT ON {} TO {}").format(sql.Identifier(name), sql.Identifier(TERMINAL_ROLE)))
        cur.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(sql.Identifier(TERMINAL_ROLE)))
        conn.commit()
    except Exception as e:
        conn.rollback()
        raise TerminalError(f"The terminal can't set up its read-only database role: {e}".strip(), 503)


def run(query: str) -> dict:
    q = check(query)
    conn = get_engine().raw_connection()
    try:
        ensure_role(conn)              # cheap: only grants tables that are new since last time
        cur = conn.cursor()
        cur.execute("SET TRANSACTION READ ONLY")
        cur.execute("SET LOCAL statement_timeout = %s", (TIMEOUT_MS,))
        cur.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(TERMINAL_ROLE)))
        t0 = time.perf_counter()
        named = conn.cursor(name="terminal", cursor_factory=RealDictCursor)
        try:
            named.execute(q)
            rows = named.fetchmany(MAX_ROWS + 1)
            columns = [d[0] for d in named.description] if named.description else []
        except Exception as e:
            msg = str(e).strip().split("\n")[0]
            if "permission denied" in msg:
                msg += " — the terminal can only read machine_* tables and log_entries."
            raise TerminalError(msg)
        ms = round((time.perf_counter() - t0) * 1000, 1)
        return {"columns": columns, "rows": [[_cell(r[c]) for c in columns] for r in rows[:MAX_ROWS]],
                "count": min(len(rows), MAX_ROWS), "truncated": len(rows) > MAX_ROWS, "ms": ms, "sql": q}
    finally:
        try:
            conn.rollback()
        finally:
            conn.close()


def _cell(v):
    if v is None or isinstance(v, (int, float, str, bool)):
        return v
    if hasattr(v, "isoformat"):
        return v.isoformat()
    if isinstance(v, (list, dict)):
        return v
    return str(v)
