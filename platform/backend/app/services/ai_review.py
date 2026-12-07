"""
AI infrastructure review (legacy blueprints/review.py), via Google Gemini as
before: GEMINI_API_KEY / GEMINI_MODEL from the repo .env.

collect() builds a snapshot from the database (servers and their latest
metrics, open incidents, endpoint checks, disks predicted to fill, log error
counts, DB Monitor feeds, legacy alert emails); prompt() turns it into the
instructions; review() calls Gemini. Only names, numbers and incident titles
are sent: never log messages, credentials or settings.
"""
import os
import threading
import time
from datetime import datetime, timezone

import httpx
from psycopg2 import sql

from app.services import forecast as fc
from app.services import metrics as m

MAX_CONCURRENT = threading.BoundedSemaphore(int(os.getenv("AI_MAX_CONCURRENT", "2")))
TIMEOUT = 90


class ReviewError(Exception):
    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


GEMINI = "https://generativelanguage.googleapis.com/v1beta/models"
BUSY = {429, 500, 503, 504}     # overloaded / rate-limited: worth retrying or another model
GONE = {404}                    # model retired or not offered to this key: try the next one
RETRY_WAIT = 2.0


def model() -> str:
    return os.getenv("GEMINI_MODEL") or "gemini-flash-latest"


def models() -> list[str]:
    """The configured model, then the fallbacks (GEMINI_FALLBACK_MODELS, comma-separated)."""
    fb = os.getenv("GEMINI_FALLBACK_MODELS")
    fb = [x.strip() for x in (fb if fb is not None else "gemini-flash-lite-latest").split(",") if x.strip()]
    return list(dict.fromkeys([model(), *fb]))


def configured() -> bool:
    return bool(os.getenv("GEMINI_API_KEY"))


def _safe(cur, fn, default):
    cur.execute("SAVEPOINT review")
    try:
        out = fn()
        cur.execute("RELEASE SAVEPOINT review")
        return out
    except Exception:
        cur.execute("ROLLBACK TO SAVEPOINT review")
        return default


def collect(cur, with_forecast: bool = True) -> dict:
    cur.execute("SELECT system_name, location, table_name, last_seen FROM machine_registry ORDER BY system_name, location")
    machines = []
    for r in cur.fetchall():
        t = r["table_name"] or ""
        item = {"name": r["system_name"], "location": r["location"], "status": m.effective_status(r["last_seen"]),
                "last_seen": r["last_seen"].isoformat() if r["last_seen"] else None}
        if m.TABLE_RE.match(t):
            def latest(t=t):
                cur.execute(sql.SQL("SELECT cpu_percent, ram_percent, swap_percent, cpu_temp, disk_partitions "
                                    "FROM {} ORDER BY ts DESC LIMIT 1").format(sql.Identifier(t)))
                return cur.fetchone()
            row = _safe(cur, latest, None)
            if row:
                item.update(cpu=round(m.num(row["cpu_percent"]) or 0, 1), ram=round(m.num(row["ram_percent"]) or 0, 1),
                            temp=round(m.num(row["cpu_temp"]) or 0, 1) or None,
                            disks=[{"mount": d.get("mountpoint"), "pct": m.num(d.get("percent"))}
                                   for d in m.real_disks(row["disk_partitions"])])
            if with_forecast:
                parts = _safe(cur, lambda t=t: fc.server_forecast(cur, t), [])
                item["filling"] = [{"mount": p["mountpoint"], "days": p["days_to_full"], "gb_per_day": p["growth_gb_per_day"]}
                                   for p in parts if p["status"] in ("growing", "full") and (p["days_to_full"] or 0) <= 60]
        machines.append(item)

    def incidents():
        cur.execute("""SELECT severity, status, title, opened_at FROM incidents WHERE status <> 'resolved'
                       ORDER BY opened_at DESC LIMIT 40""")
        return [{"severity": r["severity"], "status": r["status"], "title": r["title"],
                 "since": r["opened_at"].isoformat() if r["opened_at"] else None} for r in cur.fetchall()]

    def checks():
        cur.execute("SELECT name, kind, status, last_message FROM endpoint_checks WHERE enabled ORDER BY name")
        return [dict(r) for r in cur.fetchall()]

    def log_errors():
        cur.execute("""SELECT r.system_name AS name, COUNT(*) AS errors FROM log_entries l
                       JOIN machine_registry r ON r.table_name = l.server_table
                       WHERE l.ts > NOW() - INTERVAL '24 hours' AND l.level IN ('emergency','alert','critical','error')
                       GROUP BY 1 ORDER BY 2 DESC LIMIT 15""")
        return [dict(r) for r in cur.fetchall()]

    def watches():
        cur.execute("""SELECT COALESCE(w.display_name, w.schema_name || '.' || w.table_name) AS name, w.monitoring,
                              w.last_check, c.name AS connection
                       FROM dbmon_watches w JOIN dbmon_connections c ON c.id = w.conn_id ORDER BY 1""")
        out = []
        for r in cur.fetchall():
            chk = m.as_json(r["last_check"]) or {}
            state = "paused" if not r["monitoring"] else "error" if chk.get("error") else "dead" if chk.get("is_dead") else "live"
            out.append({"name": r["name"], "connection": r["connection"], "state": state})
        return out

    def alerts():
        cur.execute("""SELECT COUNT(*) AS n, COUNT(*) FILTER (WHERE NOT success) AS failed FROM alert_log
                       WHERE sent_at >= NOW() - INTERVAL '24 hours'""")
        return dict(cur.fetchone())

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "machines": machines,
        "online": sum(1 for x in machines if x["status"] == "online"),
        "offline": sum(1 for x in machines if x["status"] != "online"),
        "incidents": _safe(cur, incidents, []),
        "checks": _safe(cur, checks, []),
        "log_errors": _safe(cur, log_errors, []),
        "watches": _safe(cur, watches, []),
        "alerts_24h": _safe(cur, alerts, {"n": 0, "failed": 0}),
    }


def prompt(d: dict) -> str:
    L = [
        "You are an infrastructure monitoring assistant for InfraPulse, which monitors a healthcare analytics platform",
        "(hospital sites, camera-processing servers, NVRs, databases). Analyse this snapshot and give a clear, actionable summary.",
        "",
        "## Snapshot",
        f"- Servers: {d['online']} online / {d['offline']} offline (total {len(d['machines'])})",
        f"- Open incidents: {len(d['incidents'])}",
        f"- Endpoint checks: {len(d['checks'])}, down: {sum(1 for c in d['checks'] if c['status'] == 'down')}",
        f"- DB Monitor feeds: {len(d['watches'])}, stopped or failing: {sum(1 for w in d['watches'] if w['state'] in ('dead', 'error'))}",
        f"- Alert emails in the last 24 h: {d['alerts_24h'].get('n', 0)} ({d['alerts_24h'].get('failed', 0)} failed to send)",
        "",
        "## Servers (latest readings)",
    ]
    for x in d["machines"]:
        flag = "OFFLINE" if x["status"] != "online" else "online"
        line = f"- [{flag}] {x['name']} ({x['location']})"
        if "cpu" in x:
            line += f": CPU {x['cpu']}%, RAM {x['ram']}%" + (f", temp {x['temp']}°C" if x.get("temp") else "")
            disks = ", ".join(f"{dk['mount']} {dk['pct']}%" for dk in x.get("disks", []) if dk["pct"] is not None)
            if disks:
                line += f"; disks {disks}"
        if x["status"] != "online" and x.get("last_seen"):
            line += f"; last seen {x['last_seen']}"
        L.append(line)
        for f in x.get("filling", []):
            L.append(f"    disk {f['mount']} predicted full in {f['days']} days (+{f['gb_per_day']} GB/day)")
    if d["incidents"]:
        L += ["", "## Open incidents (newest first)"]
        L += [f"- [{i['severity']}, {i['status']}] {i['title']} (since {i['since']})" for i in d["incidents"][:25]]
    bad = [c for c in d["checks"] if c["status"] in ("down", "warning")]
    if bad:
        L += ["", "## Endpoint checks not healthy"]
        L += [f"- {c['name']} ({c['kind']}): {c['status']} — {str(c['last_message'] or '')[:160]}" for c in bad]
    if d["log_errors"]:
        L += ["", "## Error log entries in the last 24 h, per server"]
        L += [f"- {e['name']}: {e['errors']}" for e in d["log_errors"]]
    if d["watches"]:
        L += ["", "## DB Monitor feeds"]
        L += [f"- {w['connection']}.{w['name']}: {w['state']}" for w in d["watches"]]
    L += [
        "",
        "## Your task",
        "Write a structured summary with these sections:",
        "1. **Overall health**: one sentence verdict (healthy / degraded / critical)",
        "2. **Issues needing attention**: only real problems (offline servers, high CPU/RAM over 80%, disks over 85% or",
        "   predicted full soon, failing checks, stopped feeds, open critical/high incidents, error-log spikes)",
        "3. **Servers**: a brief per-server line, only for servers that are not healthy",
        "4. **Data feeds and endpoints**: stopped feeds and failing checks",
        "5. **Recommendations**: 2–4 specific next steps, most urgent first",
        "",
        "Be concise. Use bullet points and markdown headings (##). Don't repeat data that is normal.",
    ]
    return "\n".join(L)


def _error(r) -> str:
    try:
        return r.json().get("error", {}).get("message") or r.text[:300]
    except ValueError:
        return r.text[:300]


def _call(key: str, name: str, text: str):
    return httpx.post(f"{GEMINI}/{name}:generateContent",
                      headers={"x-goog-api-key": key, "content-type": "application/json"}, timeout=TIMEOUT,
                      json={"contents": [{"role": "user", "parts": [{"text": text}]}],
                            "generationConfig": {"maxOutputTokens": 4096}})


def review_with_model(text: str, sleep=time.sleep) -> tuple[str, str]:
    """(answer, model that gave it). A busy model is retried once, then the fallbacks are tried;
    a retired model (404) goes straight to the next one."""
    key = os.getenv("GEMINI_API_KEY")
    if not key:
        raise ReviewError("AI review isn't set up: add GEMINI_API_KEY to the server's .env (free key at aistudio.google.com/apikey).", 503)
    if not MAX_CONCURRENT.acquire(timeout=5):
        raise ReviewError("AI service busy — try again in a moment.", 429)
    last = None
    try:
        for name in models():
            for attempt in range(2):
                try:
                    r = _call(key, name, text)
                except httpx.HTTPError as e:
                    raise ReviewError(f"Couldn't reach Gemini: {type(e).__name__}") from e
                if r.status_code == 200 or (r.status_code not in BUSY | GONE):
                    break
                last = (name, r)
                if r.status_code in GONE:
                    break
                if attempt == 0:
                    sleep(RETRY_WAIT)
            if r.status_code == 200:
                break
            if r.status_code not in BUSY | GONE:
                raise ReviewError(f"Gemini API error {r.status_code}: {_error(r)}")
        else:
            name, r = last
            raise ReviewError(f"Gemini API error {r.status_code} ({name}): {_error(r)}",
                              503 if r.status_code in BUSY else 502)
    finally:
        MAX_CONCURRENT.release()
    try:
        parts = r.json()["candidates"][0]["content"]["parts"]
        out = "".join(p.get("text", "") for p in parts)
    except (KeyError, IndexError, TypeError, ValueError):
        out = ""
    if not out.strip():
        raise ReviewError("Gemini returned an empty answer; try again.")
    return out, name


def review(text: str) -> str:
    return review_with_model(text)[0]
