"""
SQL terminal (admin only): read-only queries over the metric tables.

  GET  /api/terminal/tables            machines and their metric tables
  GET  /api/terminal/schema/{table}    columns + row count / oldest / newest
  POST /api/terminal/query             {"sql": "..."} → columns, rows (max 500)
  POST /api/terminal/ask               {"question": "...", "table": optional} → the AI's SQL + its result

Safety lives in app/services/sql_terminal.py (read-only role, read-only
transaction, timeout, single SELECT).
"""
from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from psycopg2 import sql
from sqlalchemy.orm import Session

from app.api.deps import require_admin
from app.api.servers import raw_cursor
from app.core.db import get_db
from app.models.user import User
from app.services import metrics as m
from app.services import ai_review, nl_query, sql_terminal

router = APIRouter(prefix="/terminal", tags=["terminal"])


class QueryIn(BaseModel):
    sql: str = Field(max_length=sql_terminal.MAX_SQL)


@router.get("/tables")
def tables(db: Session = Depends(get_db), _: User = Depends(require_admin)):
    cur = raw_cursor(db)
    cur.execute("SELECT table_name, system_name, location, last_seen FROM machine_registry ORDER BY system_name, location")
    return [{"table_name": r["table_name"], "system_name": r["system_name"], "location": r["location"],
             "status": m.effective_status(r["last_seen"])} for r in cur.fetchall() if m.TABLE_RE.match(r["table_name"] or "")]


@router.get("/schema/{table}")
def schema(table: str, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    if not (m.TABLE_RE.match(table) or table == "log_entries"):
        raise HTTPException(404, "Unknown table")
    cur = raw_cursor(db)
    cur.execute("""SELECT column_name, data_type FROM information_schema.columns
                   WHERE table_schema = 'public' AND table_name = %s ORDER BY ordinal_position""", (table,))
    cols = [dict(r) for r in cur.fetchall()]
    if not cols:
        raise HTTPException(404, "Unknown table")
    cur.execute(sql.SQL("SELECT COUNT(*) AS n, MIN(ts) AS oldest, MAX(ts) AS newest FROM {}").format(sql.Identifier(table)))
    s = cur.fetchone()
    return {"columns": cols, "rows": s["n"], "oldest": s["oldest"].isoformat() if s["oldest"] else None,
            "newest": s["newest"].isoformat() if s["newest"] else None}


@router.post("/query")
async def query(body: QueryIn, _: User = Depends(require_admin)):
    try:
        return await run_in_threadpool(sql_terminal.run, body.sql)
    except sql_terminal.TerminalError as e:
        raise HTTPException(e.status, str(e))


class AskIn(BaseModel):
    question: str = Field(max_length=nl_query.MAX_QUESTION)
    table: str | None = Field(default=None, max_length=120)


def _columns(cur, table: str) -> list[tuple[str, str]]:
    cur.execute("""SELECT column_name, data_type FROM information_schema.columns
                   WHERE table_schema = 'public' AND table_name = %s ORDER BY ordinal_position""", (table,))
    return [(r["column_name"], r["data_type"]) for r in cur.fetchall()]


@router.post("/ask")
async def ask(body: AskIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    """Plain-language question → one SELECT written by Gemini → run like a typed query."""
    if not ai_review.configured():
        raise HTTPException(503, "Plain-language questions use Gemini: add GEMINI_API_KEY to the server's .env.")
    machines = tables(db, _)
    cur = raw_cursor(db)
    cols: dict[str, list[tuple[str, str]]] = {}
    sample = body.table if body.table and any(x["table_name"] == body.table for x in machines) else         (machines[0]["table_name"] if machines else None)
    if sample:
        cols[sample + " (other machine_* tables have similar columns)"] = _columns(cur, sample)
    cols["log_entries"] = _columns(cur, "log_entries")
    try:
        return await run_in_threadpool(nl_query.ask, body.question, machines, cols)
    except sql_terminal.TerminalError as e:
        raise HTTPException(e.status, str(e))
