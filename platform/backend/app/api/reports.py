"""
Reports API (M2). Follows the Servers permission and per-server access.

  GET  /api/reports/options    servers you can report on + catalogs
  POST /api/reports/document   full infrastructure report (JSON for the page)
  POST /api/reports/table      raw data table
  POST /api/reports/table.csv  same, as CSV
"""
import csv
import io
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.servers import allowed_tables, raw_cursor, servers_user
from app.core.access import require_page
from app.core.db import get_db
from app.models.user import User
from app.services import reports as r
from app.services.metrics import effective_status

router = APIRouter(prefix="/reports", tags=["reports"], dependencies=[Depends(require_page("reports"))])


class DocumentIn(BaseModel):
    table_names: list[str]
    start: str
    end: str
    sections: list[str]
    interval: str = "auto"


class TableIn(BaseModel):
    table_names: list[str]
    mode: Literal["latest", "range", "events"] = "latest"
    metrics: list[str] = []
    start: str | None = None
    end: str | None = None


def _registry(cur) -> dict:
    cur.execute("SELECT table_name, system_name, location, os_type, hostname, public_ip, status FROM machine_registry")
    return {row["table_name"]: row for row in cur.fetchall()}


@router.get("/options")
def options(db: Session = Depends(get_db), user: User = Depends(servers_user)):
    allowed = allowed_tables(db, user)
    cur = raw_cursor(db)
    cur.execute("SAVEPOINT ro")
    try:
        cur.execute("SELECT table_name, system_name, location, status, organization, department FROM machine_registry "
                    "ORDER BY system_name, location")
        rows = cur.fetchall()                  # read before RELEASE, which replaces the result set
        cur.execute("RELEASE SAVEPOINT ro")
    except Exception:                      # before migration 0013
        cur.execute("ROLLBACK TO SAVEPOINT ro")
        cur.execute("SELECT table_name, system_name, location, status FROM machine_registry ORDER BY system_name, location")
        rows = cur.fetchall()
    servers = [dict(x) for x in rows if allowed is None or x["table_name"] in allowed]
    cur.execute("SELECT table_name, last_seen FROM machine_registry")
    seen = {r["table_name"]: r["last_seen"] for r in cur.fetchall()}
    for s in servers:
        s["status"] = effective_status(seen.get(s["table_name"]))
    return {"servers": servers, "metrics": [{"id": k, "label": v} for k, v in r.METRICS],
            "sections": [{"id": k, "label": v} for k, v in r.DOC_SECTIONS],
            "intervals": [{"id": k, "label": v} for k, v, _ in r.INTERVAL_CHOICES],
            "max_range_days": r.MAX_RANGE_DAYS, "max_servers": r.MAX_SERVERS}


@router.post("/document")
def document(body: DocumentIn, db: Session = Depends(get_db), user: User = Depends(servers_user)):
    cur = raw_cursor(db)
    registry = _registry(cur)
    try:
        names = r.clean_servers(body.table_names, allowed_tables(db, user), registry)
        start, end = r.parse_dt(body.start, "start"), r.parse_dt(body.end, "end")
        r.check_period(start, end)
        sections = [x for x in body.sections if x in r.DOC_SECTION_IDS]
        if not sections:
            raise r.ReportError("Pick at least one section to include.")
        bucket = r.choose_bucket_seconds((end - start).total_seconds(), body.interval)
    except r.ReportError as e:
        raise HTTPException(400, str(e))
    return r.build_document(cur, registry, names, start, end, bucket, body.interval, sections, user.username)


def _table(body: TableIn, db: Session, user: User):
    cur = raw_cursor(db)
    registry = _registry(cur)
    try:
        names = r.clean_servers(body.table_names, allowed_tables(db, user), registry)
        metrics = [m for m in body.metrics if m in r.METRIC_FORMATTERS]
        if body.mode != "events" and not metrics:
            raise r.ReportError("No metrics selected.")
        start = end = None
        if body.mode in ("range", "events"):
            start, end = r.parse_dt(body.start, "start"), r.parse_dt(body.end, "end")
            r.check_period(start, end)
    except r.ReportError as e:
        raise HTTPException(400, str(e))
    return r.build_table(cur, names, metrics, body.mode, start, end)


@router.post("/table")
def table(body: TableIn, db: Session = Depends(get_db), user: User = Depends(servers_user)):
    columns, rows, truncated = _table(body, db, user)
    return {"columns": columns, "rows": rows, "truncated": truncated}


@router.post("/table.csv")
def table_csv(body: TableIn, db: Session = Depends(get_db), user: User = Depends(servers_user)):
    columns, rows, _ = _table(body, db, user)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([r.csv_cell(c) for c in columns])
    for row in rows:
        w.writerow([r.csv_cell(c) for c in row])
    name = f"infrapulse_report_{datetime.now():%Y%m%d_%H%M%S}.csv"
    return Response(buf.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})
