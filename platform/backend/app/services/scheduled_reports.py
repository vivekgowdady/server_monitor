"""
Scheduled reports: a summary emailed daily, weekly or monthly, with a CSV attached.

Each run covers the period since the previous one would have run (24 h, 7 days,
or the calendar month up to the send day) and reuses the Reports page's numbers
(reports.build_document) plus incidents opened in the period.

ReportRunner checks once a minute; a Postgres advisory lock keeps it to one per deployment.
"""
import csv
import html
import io
import logging
import os
import smtplib
import ssl
import threading
from datetime import datetime, time, timedelta, timezone
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formatdate, make_msgid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import DB_TIMEZONE, lock_connection
from app.models.incident import Incident
from app.models.oncall import ReportSchedule
from app.services import notify, oncall
from app.services import reports as rpt

log = logging.getLogger("reports")
RUNNER_LOCK_ID = 74210452
TICK_SECS = 60
SECTIONS = [("summary", "Summary"), ("servers", "Servers"), ("incidents", "Incidents"), ("alerts", "Alert emails")]
SECTION_IDS = [k for k, _ in SECTIONS]
SPAN_LABEL = {"daily": "last 24 hours", "weekly": "last 7 days", "monthly": "last month"}
SEV_ORDER = ["critical", "high", "medium", "low", "info"]
CSV_HEADER = ["Server", "Location", "Status", "Samples", "Coverage %", "CPU avg %", "CPU peak %", "RAM avg %",
              "RAM peak %", "Swap avg %", "Temp peak °C", "Alert emails"]


def _aware(dt: datetime | None) -> datetime | None:
    return None if dt is None else (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc))


# ── when ──

def next_run(s: ReportSchedule, after: datetime) -> datetime:
    """The first send time strictly after `after` (UTC), at s.hour local time."""
    tz = oncall.zone(s.timezone)
    local = _aware(after).astimezone(tz).replace(tzinfo=None)
    at = time(hour=max(0, min(23, s.hour or 0)))
    d = local.date()
    for _ in range(400):
        ok = (s.frequency == "daily" or (s.frequency == "weekly" and d.weekday() == (s.weekday or 0))
              or (s.frequency == "monthly" and d.day == max(1, min(28, s.monthday or 1))))
        cand = datetime.combine(d, at)
        if ok and cand > local:
            return cand.replace(tzinfo=tz).astimezone(timezone.utc)
        d += timedelta(days=1)
    raise ValueError("no next run")                  # unreachable with valid settings


def period(s: ReportSchedule, run_at: datetime) -> tuple[datetime, datetime]:
    """(start, end) as naive local times of the schedule's zone (build() converts them for the metrics query)."""
    end = _aware(run_at).astimezone(oncall.zone(s.timezone)).replace(tzinfo=None, second=0, microsecond=0)
    if s.frequency == "daily":
        return end - timedelta(days=1), end
    if s.frequency == "weekly":
        return end - timedelta(days=7), end
    y, m = (end.year, end.month - 1) if end.month > 1 else (end.year - 1, 12)
    return end.replace(year=y, month=m), end


# ── what ──

def server_document(db: Session, table_names: list[str], start: datetime, end: datetime) -> dict:
    """The Reports page's document for these servers (all when empty). Postgres only."""
    from app.api.servers import raw_cursor
    cur = raw_cursor(db)
    cur.execute("SELECT table_name, system_name, location, os_type, hostname, public_ip, status FROM machine_registry")
    registry = {r["table_name"]: r for r in cur.fetchall()}
    names = [t for t in (table_names or sorted(registry, key=lambda t: (registry[t]["system_name"] or "", t))) if t in registry]
    bucket = rpt.choose_bucket_seconds((end - start).total_seconds(), "auto")
    return rpt.build_document(cur, registry, names, start, end, bucket, "auto", ["summary"], "scheduled report")


def incident_stats(db: Session, table_names: list[str], start_utc: datetime, end_utc: datetime) -> dict:
    q = select(Incident).where(Incident.opened_at >= start_utc, Incident.opened_at < end_utc)
    if table_names:
        q = q.where(Incident.server_table.in_(table_names))
    rows = list(db.scalars(q.order_by(Incident.opened_at.desc())))
    still = select(Incident).where(Incident.status != "resolved")
    if table_names:
        still = still.where(Incident.server_table.in_(table_names))
    fixed = [(_aware(i.resolved_at) - _aware(i.opened_at)).total_seconds() for i in rows if i.resolved_at]
    by_sev = {k: 0 for k in SEV_ORDER}
    by_source: dict[str, int] = {}
    for i in rows:
        by_sev[i.severity] = by_sev.get(i.severity, 0) + 1
        by_source[i.source] = by_source.get(i.source, 0) + 1
    return {"opened": len(rows), "resolved": len(fixed), "open_now": len(list(db.scalars(still))),
            "mttr_minutes": round(sum(fixed) / len(fixed) / 60) if fixed else None,
            "by_severity": by_sev, "by_source": dict(sorted(by_source.items(), key=lambda x: -x[1])),
            "top": [{"id": i.id, "title": i.title, "severity": i.severity, "status": i.status,
                     "opened_at": _aware(i.opened_at).isoformat()} for i in rows[:15]]}


def build(db: Session, s: ReportSchedule, run_at: datetime, doc_fn=None) -> dict:
    doc_fn = doc_fn or server_document
    start, end = period(s, run_at)
    tz = oncall.zone(s.timezone)
    sections = [x for x in (s.sections or SECTION_IDS) if x in SECTION_IDS] or SECTION_IDS
    # The metrics query compares naive times with TIMESTAMPTZ in the session's zone: convert to it.
    db_zone = oncall.zone(DB_TIMEZONE)
    q_start, q_end = (x.replace(tzinfo=tz).astimezone(db_zone).replace(tzinfo=None) for x in (start, end))
    doc = doc_fn(db, list(s.table_names or []), q_start, q_end) if {"summary", "servers", "alerts"} & set(sections) or s.attach_csv else None
    inc = incident_stats(db, list(s.table_names or []), start.replace(tzinfo=tz).astimezone(timezone.utc),
                         end.replace(tzinfo=tz).astimezone(timezone.utc)) if {"summary", "incidents"} & set(sections) else None
    return {"name": s.name, "frequency": s.frequency, "start": start, "end": end, "sections": sections, "doc": doc, "incidents": inc}


def _n(v, suffix="") -> str:
    return "—" if v is None else f"{v:g}{suffix}" if isinstance(v, (int, float)) else str(v)


def csv_bytes(report: dict) -> bytes:
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(CSV_HEADER)
    for srv in (report["doc"] or {}).get("servers", []):
        st = srv.get("stats") or {}
        g = lambda k, sub: (st.get(k) or {}).get(sub)  # noqa: E731
        w.writerow([rpt.csv_cell(x) for x in (srv.get("name"), srv.get("location"), srv.get("status") or "", srv.get("samples", 0),
                                              srv.get("coverage_pct"), g("cpu", "avg"), g("cpu", "max"), g("ram", "avg"),
                                              g("ram", "max"), g("swap", "avg"), g("temp", "max"), srv.get("alert_count", 0))])
    return ("﻿" + out.getvalue()).encode("utf-8")      # BOM: Excel opens it as UTF-8


def render(report: dict, link: str = "") -> tuple[str, str, str]:
    """(subject, text, html)."""
    e = html.escape
    start, end = report["start"], report["end"]
    when = f"{start:%d %b %Y %H:%M} – {end:%d %b %Y %H:%M}"
    subject = f"{report['name']}: {SPAN_LABEL.get(report['frequency'], '')} ({end:%d %b %Y})"
    doc, inc, sec = report["doc"] or {}, report["incidents"], report["sections"]
    tot = doc.get("totals") or {}
    text, parts = [f"{report['name']}", when, ""], []
    cell = 'style="padding:6px 10px;border-bottom:1px solid #e5e7eb;text-align:left"'
    warn = 'style="padding:6px 10px;border-bottom:1px solid #e5e7eb;text-align:left;color:#b45309"'
    head = 'style="padding:6px 10px;border-bottom:2px solid #d1d5db;text-align:left;font-size:12px;color:#6b7280"'

    def kpis(items):
        return ('<table style="border-collapse:collapse;margin:8px 0 16px"><tr>' + "".join(
            f'<td style="padding:10px 16px;border:1px solid #e5e7eb;border-radius:6px"><div style="font-size:12px;color:#6b7280">{e(k)}</div>'
            f'<div style="font-size:20px;font-weight:600">{e(v)}</div></td>' for k, v in items) + "</tr></table>")

    if "summary" in sec:
        items = []
        if doc:
            items += [("Servers", _n(tot.get("servers"))), ("Avg data coverage", _n(tot.get("coverage_avg"), "%")),
                      ("CPU avg / peak", f"{_n(tot.get('cpu_avg'))} / {_n(tot.get('cpu_peak'), '%')}"),
                      ("RAM avg / peak", f"{_n(tot.get('ram_avg'))} / {_n(tot.get('ram_peak'), '%')}")]
        if inc:
            items += [("Incidents opened", _n(inc["opened"])), ("Open now", _n(inc["open_now"])),
                      ("Mean time to resolve", "—" if inc["mttr_minutes"] is None else f"{inc['mttr_minutes']} min")]
        parts.append("<h3>Summary</h3>" + kpis(items))
        text += ["SUMMARY"] + [f"  {k}: {v}" for k, v in items] + [""]

    if "servers" in sec and doc:
        rows = []
        text.append("SERVERS")
        for srv in doc.get("servers", []):
            st = srv.get("stats") or {}
            g = lambda k, sub: (st.get(k) or {}).get(sub)  # noqa: E731
            low = srv.get("samples") and (srv.get("coverage_pct") or 0) < 90
            cov = _n(srv.get("coverage_pct"), "%") if srv.get("samples") else "no data"
            rows.append(f"<tr><td {cell}><b>{e(srv.get('name') or '')}</b><div style=\"font-size:11px;color:#6b7280\">{e(srv.get('location') or '')}</div></td>"
                        f"<td {warn if low else cell}>{e(cov)}</td>"
                        f"<td {cell}>{e(_n(g('cpu', 'avg')))} / {e(_n(g('cpu', 'max'), '%'))}</td>"
                        f"<td {cell}>{e(_n(g('ram', 'avg')))} / {e(_n(g('ram', 'max'), '%'))}</td>"
                        f"<td {cell}>{e(_n(srv.get('alert_count', 0)))}</td></tr>")
            text.append(f"  {srv.get('name')} ({srv.get('location')}): coverage {cov}, CPU {_n(g('cpu', 'avg'))}/{_n(g('cpu', 'max'))}%, "
                        f"RAM {_n(g('ram', 'avg'))}/{_n(g('ram', 'max'))}%, alerts {srv.get('alert_count', 0)}")
        parts.append("<h3>Servers</h3>" + (
            f'<table style="border-collapse:collapse;width:100%;font-size:13px"><tr><th {head}>Server</th><th {head}>Data coverage</th>'
            f'<th {head}>CPU avg / peak</th><th {head}>RAM avg / peak</th><th {head}>Alerts</th></tr>{"".join(rows)}</table>'
            if rows else "<p>No servers.</p>"))
        text.append("")

    if "incidents" in sec and inc:
        sev = ", ".join(f"{k} {v}" for k, v in inc["by_severity"].items() if v) or "none"
        rows = "".join(f"<tr><td {cell}>{e(i['severity'])}</td><td {cell}>{e(i['title'])}</td><td {cell}>{e(i['status'])}</td></tr>"
                       for i in inc["top"])
        parts.append(f"<h3>Incidents</h3><p>{inc['opened']} opened ({e(sev)}), {inc['resolved']} resolved, {inc['open_now']} open now.</p>"
                     + (f'<table style="border-collapse:collapse;width:100%;font-size:13px"><tr><th {head}>Severity</th>'
                        f'<th {head}>Incident</th><th {head}>Status</th></tr>{rows}</table>' if rows else ""))
        text += ["INCIDENTS", f"  {inc['opened']} opened ({sev}), {inc['resolved']} resolved, {inc['open_now']} open now"]
        text += [f"  [{i['severity']}] {i['title']} ({i['status']})" for i in inc["top"]] + [""]

    if "alerts" in sec and doc:
        al = doc.get("alerts") or []
        rows = "".join(f"<tr><td {cell}>{e(a['time'][:16].replace('T', ' '))}</td><td {cell}>{e(a['server'])}</td>"
                       f"<td {cell}>{e(a['label'])}</td></tr>" for a in al[:25])
        parts.append(f"<h3>Alert emails</h3><p>{len(al)} sent in the period{', showing the latest 25' if len(al) > 25 else ''}.</p>"
                     + (f'<table style="border-collapse:collapse;width:100%;font-size:13px"><tr><th {head}>When</th>'
                        f'<th {head}>Server</th><th {head}>Alert</th></tr>{rows}</table>' if rows else ""))
        text += ["ALERT EMAILS", f"  {len(al)} sent"] + [f"  {a['time'][:16]} {a['server']}: {a['label']}" for a in al[:25]] + [""]

    if link:
        parts.append(f'<p style="margin-top:20px"><a href="{e(link)}">Open the full report in InfraPulse</a></p>')
        text.append(f"Full report: {link}")
    body = (f'<div style="font-family:Segoe UI,Arial,sans-serif;color:#111827;max-width:760px">'
            f'<h2 style="margin-bottom:2px">{e(report["name"])}</h2><div style="color:#6b7280;font-size:13px">{e(when)}</div>'
            + "".join(parts) + '<p style="color:#9ca3af;font-size:11px;margin-top:24px">Sent by InfraPulse scheduled reports.</p></div>')
    return subject, "\n".join(text), body


def send_email(smtp: dict, to: list[str], subject: str, text: str, body: str,
               attachments: list[tuple[str, bytes, str]] = ()) -> str | None:
    """HTML + text email with attachments. None on success, else an error string."""
    if not smtp.get("host") or not smtp.get("username") or not smtp.get("password"):
        return "SMTP isn't configured. Set it in Settings → Email / SMTP."
    msg = MIMEMultipart("mixed")
    msg["Subject"] = " ".join(subject.splitlines())
    msg["From"] = smtp.get("from") or smtp["username"]
    msg["To"] = ", ".join(to)
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain="infrapulse")
    alt = MIMEMultipart("alternative")
    alt.attach(MIMEText(text, "plain", "utf-8"))
    alt.attach(MIMEText(body, "html", "utf-8"))
    msg.attach(alt)
    for name, data, sub in attachments:
        part = MIMEApplication(data, _subtype=sub)
        part.add_header("Content-Disposition", "attachment", filename=name)
        msg.attach(part)
    try:
        port = int(smtp.get("port") or 465)
        ctx = ssl.create_default_context()
        if port == 465:
            with smtplib.SMTP_SSL(smtp["host"], port, context=ctx, timeout=30) as s:
                s.login(smtp["username"], smtp["password"])
                s.sendmail(msg["From"], to, msg.as_string())
        else:
            with smtplib.SMTP(smtp["host"], port, timeout=30) as s:
                s.starttls(context=ctx)
                s.login(smtp["username"], smtp["password"])
                s.sendmail(msg["From"], to, msg.as_string())
    except Exception as e:
        return str(e)[:500] or e.__class__.__name__
    return None


def run_one(db: Session, s: ReportSchedule, now: datetime | None = None, *, doc_fn=None, mailer=None,
            public_url: str = "") -> str | None:
    """Build and send one report now; records the outcome. None on success."""
    mailer = mailer or send_email
    now = now or datetime.now(timezone.utc)
    try:
        rep = build(db, s, now, doc_fn)
        subject, text, body = render(rep, f"{public_url}/reports" if public_url else "")
        files = [(f"{s.name.lower().replace(' ', '-')}-{rep['end']:%Y%m%d}.csv", csv_bytes(rep), "csv")] if s.attach_csv and rep["doc"] else []
        err = mailer(notify.smtp_settings(db), list(s.recipients or []), subject, text, body, files) if s.recipients else "No recipients."
    except Exception as e:  # a broken report must not stop the others
        db.rollback()
        log.exception("Scheduled report %s failed", s.id)
        err = str(e)[:500] or e.__class__.__name__
    s.last_sent_at, s.last_status, s.last_error = now, "error" if err else "ok", err or ""
    return err


def tick(session_factory, now: datetime | None = None) -> int:
    now = now or datetime.now(timezone.utc)
    public_url = os.getenv("PLATFORM_PUBLIC_URL", "").rstrip("/")
    sent = 0
    with session_factory() as db:
        for s in db.scalars(select(ReportSchedule).where(ReportSchedule.enabled.is_(True))):
            if s.next_run_at is None:
                s.next_run_at = next_run(s, now)
            elif _aware(s.next_run_at) <= now:
                run_one(db, s, now, public_url=public_url)
                s.next_run_at = next_run(s, now)
                sent += 1
            db.commit()
    return sent


class ReportRunner(threading.Thread):
    """Background loop; holds a Postgres advisory lock so only one runs."""

    def __init__(self, engine, session_factory):
        super().__init__(name="reports", daemon=True)
        self.engine, self.session_factory = engine, session_factory
        self.stop_event = threading.Event()

    def run(self):
        lock_conn = None
        while not self.stop_event.is_set():
            try:
                if lock_conn is None:
                    lock_conn = lock_connection(self.engine)
                    cur = lock_conn.cursor()
                    cur.execute("SELECT pg_try_advisory_lock(%s)", (RUNNER_LOCK_ID,))
                    got = cur.fetchone()[0]
                    lock_conn.commit()
                    if not got:
                        lock_conn.close()
                        lock_conn = None
                        self.stop_event.wait(60)
                        continue
                    log.info("Scheduled reports started")
                tick(self.session_factory)
            except Exception:
                log.exception("Scheduled report cycle failed")
                if lock_conn is not None:
                    try:
                        lock_conn.close()
                    except Exception:
                        pass
                    lock_conn = None
            self.stop_event.wait(TICK_SECS)
        if lock_conn is not None:
            lock_conn.close()
