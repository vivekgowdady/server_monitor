"""
Reports, ported from the legacy blueprints/reports.py so both apps produce
the same numbers:

* document  — "Infrastructure Report" for any servers and period: summary,
              per-server stats (min/avg/p95/max), charts, coverage + gaps,
              disks, GPUs, alerts.
* table     — raw data table (latest snapshot / every reading in a range /
              alert events) and its CSV export.

Naive datetimes are compared in the DB session timezone (Asia/Kolkata, set in
app.core.db), same as the legacy app.
"""
import math
import re
from datetime import datetime, timedelta

from psycopg2 import sql

from app.services.metrics import json_list

MAX_POINTS = 500
MAX_RANGE_DAYS = 93
MAX_SERVERS = 50
RANGE_ROW_CAP = 1000
EVENT_ROW_CAP = 2000
ALERT_CAP = 500
TABLE_RE = re.compile(r"^[a-z0-9_]{1,63}$")


class ReportError(ValueError):
    pass


# ── metric catalog for the data table ──

METRICS = [
    ("status", "Status (Online/Offline)"), ("last_seen", "Last Seen"), ("hostname", "Hostname"),
    ("public_ip", "Public IP"), ("location", "Location"), ("os", "OS"), ("cpu", "CPU %"),
    ("cpu_temp", "CPU Temp (°C)"), ("cpu_freq", "CPU Freq (MHz)"), ("ram", "RAM %"),
    ("ram_used", "RAM Used / Total (GB)"), ("swap", "Swap %"), ("gpu", "GPU Load / Temp"),
    ("disk", "Disk Usage"), ("network", "Network I/O (sent / recv)"), ("uptime", "Uptime"),
]
METRIC_LABELS = dict(METRICS)

DOC_SECTIONS = [
    ("summary", "Executive summary"), ("availability", "Availability & data gaps"), ("cpu", "CPU"),
    ("memory", "Memory & swap"), ("disk", "Disk"), ("network", "Network"), ("temperature", "Temperature"),
    ("gpu", "GPU"), ("alerts", "Alerts in period"), ("raw", "Raw data table"),
]
DOC_SECTION_IDS = {k for k, _ in DOC_SECTIONS}

INTERVAL_CHOICES = [("auto", "Auto", None), ("1m", "1 minute", 60), ("5m", "5 minutes", 300),
                    ("15m", "15 minutes", 900), ("1h", "1 hour", 3600), ("6h", "6 hours", 21600),
                    ("1d", "1 day", 86400)]
_INTERVAL_SECS = {k: v for k, _, v in INTERVAL_CHOICES}
_BUCKET_LADDER = [60, 300, 900, 3600, 21600, 86400]

_LATEST_ROW_SQL = """
    SELECT cpu_percent, cpu_freq_mhz, cpu_temp, ram_total_gb, ram_used_gb,
           ram_percent, swap_percent, gpu_info, disk_partitions,
           net_bytes_sent, net_bytes_recv, uptime_seconds, os_version, hostname, status
    FROM {} ORDER BY ts DESC LIMIT 1
"""
_RANGE_ROWS_SQL = """
    SELECT ts, cpu_percent, cpu_freq_mhz, cpu_temp, ram_total_gb, ram_used_gb,
           ram_percent, swap_percent, gpu_info, disk_partitions,
           net_bytes_sent, net_bytes_recv, uptime_seconds, os_version, hostname, status
    FROM {} WHERE ts BETWEEN %s AND %s ORDER BY ts ASC LIMIT 1000
"""


def _f(v, fmt):
    try:
        return fmt.format(float(v)) if v is not None else "—"
    except (TypeError, ValueError):
        return "—"


def _fmt_gpu(latest):
    parts = []
    for g in json_list((latest or {}).get("gpu_info")):
        bit = str(g.get("name", "GPU"))
        load, temp = g.get("gpu_percent", g.get("load_percent")), g.get("temperature", g.get("temp_c"))
        if load is not None:
            bit += f" {load}%"
        if temp is not None:
            bit += f" {temp}°C"
        parts.append(bit)
    return "; ".join(parts) or "—"


def _fmt_disk(latest):
    parts = [f"{d.get('mountpoint', '?')}:{d.get('percent', '?')}%" for d in json_list((latest or {}).get("disk_partitions"))]
    return ", ".join(parts) or "—"


def _fmt_net(latest):
    if not latest or (latest.get("net_bytes_sent") is None and latest.get("net_bytes_recv") is None):
        return "—"
    mb = lambda x: f"{(x or 0) / 1e6:.1f} MB"  # noqa: E731
    return f"↑{mb(latest.get('net_bytes_sent'))} / ↓{mb(latest.get('net_bytes_recv'))}"


def _fmt_uptime(latest):
    secs = (latest or {}).get("uptime_seconds")
    if not secs:
        return "—"
    return f"{int(secs // 86400)}d {int((secs % 86400) // 3600)}h"


def _fmt_ram_used(latest):
    if latest and latest.get("ram_used_gb") is not None and latest.get("ram_total_gb") is not None:
        return f"{latest['ram_used_gb']:.1f} / {latest['ram_total_gb']:.1f} GB"
    return "—"


METRIC_FORMATTERS = {
    "status": lambda reg, l: str((l or {}).get("status") or reg.get("status") or "unknown").upper(),
    "last_seen": lambda reg, l: str(reg["last_seen"]) if reg.get("last_seen") else "—",
    "hostname": lambda reg, l: reg.get("hostname") or (l or {}).get("hostname") or "—",
    "public_ip": lambda reg, l: reg.get("public_ip") or "—",
    "location": lambda reg, l: reg.get("location") or "—",
    "os": lambda reg, l: reg.get("os_type") or (l or {}).get("os_version") or "—",
    "cpu": lambda reg, l: _f((l or {}).get("cpu_percent"), "{:.1f}%"),
    "cpu_temp": lambda reg, l: _f((l or {}).get("cpu_temp"), "{:.1f}°C"),
    "cpu_freq": lambda reg, l: _f((l or {}).get("cpu_freq_mhz"), "{:.0f} MHz"),
    "ram": lambda reg, l: _f((l or {}).get("ram_percent"), "{:.1f}%"),
    "ram_used": lambda reg, l: _fmt_ram_used(l),
    "swap": lambda reg, l: _f((l or {}).get("swap_percent"), "{:.1f}%"),
    "gpu": lambda reg, l: _fmt_gpu(l),
    "disk": lambda reg, l: _fmt_disk(l),
    "network": lambda reg, l: _fmt_net(l),
    "uptime": lambda reg, l: _fmt_uptime(l),
}


def friendly_event_label(alert_type: str) -> str:
    labels = {"offline": "Went Offline", "online": "Back Online", "cpu": "High CPU",
              "ram": "High RAM", "temp": "High Temperature"}
    if alert_type in labels:
        return labels[alert_type]
    if alert_type.startswith("disk:"):
        return f"High Disk ({alert_type.split(':', 1)[1]})"
    return alert_type.replace("_", " ").title()


def csv_cell(v):
    """Agent-supplied text starting with = + - @ would run as a formula in Excel."""
    v = "" if v is None else v
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    return v


# ── validation ──

def parse_dt(value, field):
    if not value or not isinstance(value, str):
        raise ReportError(f"Pick a {field} date/time.")
    try:
        dt = datetime.fromisoformat(value.strip().replace("Z", ""))
    except ValueError:
        raise ReportError(f"Invalid {field} date/time.")
    return dt.replace(tzinfo=None, microsecond=0)


def check_period(start, end):
    if start >= end:
        raise ReportError("Start must be before end.")
    if end - start > timedelta(days=MAX_RANGE_DAYS):
        raise ReportError(f"The period can be at most {MAX_RANGE_DAYS} days.")


def clean_servers(names, allowed, registry) -> list[str]:
    if not isinstance(names, list):
        raise ReportError("table_names must be a list.")
    clean = []
    for t in names:
        if not isinstance(t, str) or not TABLE_RE.match(t):
            raise ReportError("Invalid server id.")
        if t in registry and (allowed is None or t in allowed) and t not in clean:
            clean.append(t)
    if not clean:
        raise ReportError("Select at least one server you have access to.")
    if len(clean) > MAX_SERVERS:
        raise ReportError(f"Select at most {MAX_SERVERS} servers per report.")
    return clean


def choose_bucket_seconds(span_seconds, interval="auto"):
    if interval not in _INTERVAL_SECS:
        raise ReportError("Unknown interval.")
    wanted = _INTERVAL_SECS[interval]
    ladder = [b for b in _BUCKET_LADDER if wanted is None or b >= wanted]
    for b in ladder:
        if span_seconds / b <= MAX_POINTS:
            return b
    return ladder[-1] if ladder else _BUCKET_LADDER[-1]


# ── data table ──

def _readings(cur, query, args):
    cur.execute("SAVEPOINT rpt")
    try:
        cur.execute(query, args)
        rows = cur.fetchall()
        cur.execute("RELEASE SAVEPOINT rpt")
        return rows
    except Exception:  # machine table missing / broken: that machine shows "—"
        cur.execute("ROLLBACK TO SAVEPOINT rpt")
        return []


def build_table(cur, table_names, metric_ids, mode, start=None, end=None):
    """Returns (columns, rows, truncated)."""
    if mode == "events":
        return build_events(cur, table_names, start, end)
    cur.execute("""SELECT table_name, system_name, location, os_type, hostname, public_ip, status, last_seen
                   FROM machine_registry WHERE table_name = ANY(%s)""", (table_names,))
    regs = {r["table_name"]: r for r in cur.fetchall()}
    columns = ["Machine"] + (["Timestamp"] if mode == "range" else []) + [METRIC_LABELS[m] for m in metric_ids]
    rows, truncated = [], False
    for tbl in table_names:
        reg = regs.get(tbl)
        if not reg:
            continue
        label = f"{reg['system_name']} ({reg['location']})"
        if mode == "range":
            readings = _readings(cur, sql.SQL(_RANGE_ROWS_SQL).format(sql.Identifier(tbl)), (start, end))
            truncated |= len(readings) >= RANGE_ROW_CAP
            for r in readings:
                rows.append([label, str(r["ts"])] + [METRIC_FORMATTERS[m](reg, r) for m in metric_ids])
        else:
            latest = (_readings(cur, sql.SQL(_LATEST_ROW_SQL).format(sql.Identifier(tbl)), ()) or [None])[0]
            rows.append([label] + [METRIC_FORMATTERS[m](reg, latest) for m in metric_ids])
    return columns, rows, truncated


def build_events(cur, table_names, start, end):
    cur.execute("SELECT system_name, location FROM machine_registry WHERE table_name = ANY(%s)", (table_names,))
    key_to_label = {f"{r['system_name']}@{r['location']}": f"{r['system_name']} ({r['location']})" for r in cur.fetchall()}
    columns = ["Machine", "Timestamp", "Event", "Details"]
    if not key_to_label:
        return columns, [], False
    cur.execute(f"""SELECT sent_at, alert_type, machine_key, body FROM alert_log
                    WHERE machine_key = ANY(%s) AND sent_at BETWEEN %s AND %s
                    ORDER BY sent_at ASC LIMIT {EVENT_ROW_CAP}""", (list(key_to_label), start, end))
    events = cur.fetchall()
    rows = [[key_to_label.get(e["machine_key"], e["machine_key"]), str(e["sent_at"]),
             friendly_event_label(e["alert_type"]), (e.get("body") or "").replace("\n", "; ").strip() or "—"]
            for e in events]
    return columns, rows, len(events) >= EVENT_ROW_CAP


# ── document ──

def num(v, nd=1):
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) or math.isinf(f) else round(f, nd)


def net_rates(buckets, bucket_seconds):
    """Cumulative byte counters (max per bucket) → KB/s. First bucket, counter
    resets and gaps give None, never a negative or inflated rate."""
    up, down, prev = [], [], None
    for b in buckets:
        cur_t, s_, r_ = b["t"], b.get("ns"), b.get("nr")
        if prev is None or s_ is None or r_ is None or prev["ns"] is None or prev["nr"] is None:
            up.append(None)
            down.append(None)
        else:
            dt = (cur_t - prev["t"]).total_seconds() or bucket_seconds
            ds, dr = s_ - prev["ns"], r_ - prev["nr"]
            gap = dt > bucket_seconds * 1.5
            up.append(None if ds < 0 or gap else round(ds / dt / 1024, 1))
            down.append(None if dr < 0 or gap else round(dr / dt / 1024, 1))
        prev = {"t": cur_t, "ns": s_, "nr": r_}
    return up, down


def find_gaps(bucket_times, start, end, bucket_seconds, now=None, min_gap_seconds=180):
    """(coverage_pct, longest 10 silent periods). Clipped to now so a window
    reaching into the future isn't counted as downtime."""
    now = now or datetime.now()
    end_eff = min(end, now)
    if end_eff <= start:
        return None, []
    total = max(1, math.ceil((end_eff - start).total_seconds() / bucket_seconds))
    covered = len({t for t in bucket_times if start <= t < end_eff + timedelta(seconds=bucket_seconds)})
    coverage = round(min(100.0, covered / total * 100), 1)
    threshold = max(min_gap_seconds, bucket_seconds * 2)
    gaps = []
    edges = [start - timedelta(seconds=bucket_seconds)] + sorted(bucket_times) + [end_eff]
    for a, b in zip(edges, edges[1:]):
        silent = (b - a).total_seconds() - bucket_seconds
        if silent >= threshold:
            gaps.append({"start": (a + timedelta(seconds=bucket_seconds)).isoformat(), "end": b.isoformat(),
                         "seconds": int(silent)})
    gaps.sort(key=lambda g: -g["seconds"])
    return coverage, gaps[:10]


_BUCKET_SQL = """
    SELECT to_timestamp(floor(extract(epoch FROM ts) / %(b)s) * %(b)s) AS t,
           avg(cpu_percent) AS cpu_avg, max(cpu_percent) AS cpu_max,
           avg(ram_percent) AS ram_avg, max(ram_percent) AS ram_max,
           avg(swap_percent) AS swap_avg,
           avg(cpu_temp) AS temp_avg, max(cpu_temp) AS temp_max,
           max(net_bytes_sent) AS ns, max(net_bytes_recv) AS nr, count(*) AS n
    FROM {tbl} WHERE ts >= %(s)s AND ts < %(e)s GROUP BY 1 ORDER BY 1
"""
_STATS_SQL = """
    SELECT count(*) AS n, min(ts) AS first_ts, max(ts) AS last_ts,
           min(cpu_percent) AS cpu_min, avg(cpu_percent) AS cpu_avg, max(cpu_percent) AS cpu_max,
           percentile_cont(0.95) WITHIN GROUP (ORDER BY cpu_percent) AS cpu_p95,
           min(ram_percent) AS ram_min, avg(ram_percent) AS ram_avg, max(ram_percent) AS ram_max,
           percentile_cont(0.95) WITHIN GROUP (ORDER BY ram_percent) AS ram_p95,
           min(swap_percent) AS swap_min, avg(swap_percent) AS swap_avg, max(swap_percent) AS swap_max,
           percentile_cont(0.95) WITHIN GROUP (ORDER BY swap_percent) AS swap_p95,
           min(cpu_temp) AS temp_min, avg(cpu_temp) AS temp_avg, max(cpu_temp) AS temp_max,
           percentile_cont(0.95) WITHIN GROUP (ORDER BY cpu_temp) AS temp_p95,
           avg(ram_total_gb) AS ram_total_gb
    FROM {tbl} WHERE ts >= %(s)s AND ts < %(e)s
"""
_LAST_IN_RANGE_SQL = """
    SELECT ts, disk_partitions, gpu_info, uptime_seconds, os_version
    FROM {tbl} WHERE ts >= %(s)s AND ts < %(e)s ORDER BY ts DESC LIMIT 1
"""
_SKIP_MOUNTS = ("/snap/", "/proc", "/sys", "/dev", "/run")


def _naive(v):
    return v.replace(tzinfo=None) if v is not None and getattr(v, "tzinfo", None) else v


def _disks(raw):
    out = []
    for d in json_list(raw):
        mount = str(d.get("mountpoint") or "?")
        if d.get("fstype") == "squashfs" or mount.startswith(_SKIP_MOUNTS):
            continue
        out.append({"mount": mount, "percent": num(d.get("percent")), "used_gb": num(d.get("used_gb")),
                    "total_gb": num(d.get("total_gb")), "fstype": d.get("fstype")})
    return out


def _gpus(raw):
    return [{"name": str(g.get("name") or "GPU").split("\n")[0], "type": g.get("type"),
             "load": num(g.get("load_percent", g.get("gpu_percent"))),
             "temp": num(g.get("temperature", g.get("temp_c"))),
             "vram_used_mb": num(g.get("memory_used_mb", g.get("mem_used_mb")), 0),
             "vram_total_mb": num(g.get("memory_total_mb", g.get("mem_total_mb")), 0)} for g in json_list(raw)]


def server_section(cur, reg, start, end, bucket):
    tbl = sql.Identifier(reg["table_name"])
    args = {"s": start, "e": end, "b": bucket}
    cur.execute(sql.SQL(_STATS_SQL).format(tbl=tbl), args)
    st = cur.fetchone() or {}
    cur.execute(sql.SQL(_BUCKET_SQL).format(tbl=tbl), args)
    buckets = [dict(r, t=_naive(r["t"])) for r in cur.fetchall()]
    cur.execute(sql.SQL(_LAST_IN_RANGE_SQL).format(tbl=tbl), args)
    last = cur.fetchone() or {}

    up, down = net_rates(buckets, bucket)
    coverage, gaps = find_gaps([b["t"] for b in buckets], start, end, bucket)
    vu, vd = [v for v in up if v is not None], [v for v in down if v is not None]
    stat = lambda key: {k: num(st.get(f"{key}_{k}")) for k in ("min", "avg", "p95", "max")}  # noqa: E731
    iso = lambda v: _naive(v).isoformat() if v is not None else None  # noqa: E731
    return {
        "table_name": reg["table_name"], "name": reg["system_name"], "location": reg["location"],
        "os": reg.get("os_type") or last.get("os_version"), "hostname": reg.get("hostname"),
        "public_ip": reg.get("public_ip"), "status": reg.get("status"),
        "samples": int(st.get("n") or 0), "first_ts": iso(st.get("first_ts")), "last_ts": iso(st.get("last_ts")),
        "coverage_pct": coverage if st.get("n") else 0.0, "gaps": gaps,
        "ram_total_gb": num(st.get("ram_total_gb")), "uptime_seconds": num(last.get("uptime_seconds"), 0),
        "stats": {k: stat(k) for k in ("cpu", "ram", "swap", "temp")} | {
            "net_up": {"avg": num(sum(vu) / len(vu)) if vu else None, "max": num(max(vu)) if vu else None},
            "net_down": {"avg": num(sum(vd) / len(vd)) if vd else None, "max": num(max(vd)) if vd else None},
        },
        "series": {
            "t": [b["t"].isoformat() for b in buckets],
            "cpu_avg": [num(b["cpu_avg"]) for b in buckets], "cpu_max": [num(b["cpu_max"]) for b in buckets],
            "ram_avg": [num(b["ram_avg"]) for b in buckets], "ram_max": [num(b["ram_max"]) for b in buckets],
            "swap_avg": [num(b["swap_avg"]) for b in buckets],
            "temp_avg": [num(b["temp_avg"]) for b in buckets], "temp_max": [num(b["temp_max"]) for b in buckets],
            "net_up": up, "net_down": down,
        },
        "disks": _disks(last.get("disk_partitions")), "gpus": _gpus(last.get("gpu_info")), "alert_count": 0,
    }


def build_document(cur, registry, table_names, start, end, bucket, interval, sections, username):
    servers = []
    for t in table_names:
        cur.execute("SAVEPOINT rpt_doc")
        try:
            servers.append(server_section(cur, registry[t], start, end, bucket))
            cur.execute("RELEASE SAVEPOINT rpt_doc")
        except Exception:
            cur.execute("ROLLBACK TO SAVEPOINT rpt_doc")
            reg = registry[t]
            servers.append({"table_name": t, "name": reg["system_name"], "location": reg["location"],
                            "error": "No metrics table for this server yet.", "samples": 0})

    keys = {f"{registry[t]['system_name']}@{registry[t]['location']}": t for t in table_names}
    cur.execute(f"""
        SELECT sent_at, alert_type, machine_key, subject, success
        FROM alert_log
        WHERE machine_key = ANY(%s) AND sent_at >= %s AND sent_at < %s
          AND COALESCE(source, 'system') <> 'dvr'
        ORDER BY sent_at DESC LIMIT {ALERT_CAP}
    """, (list(keys), start, end))
    alerts, per_table = [], {}
    for a in cur.fetchall():
        t = keys.get(a["machine_key"])
        per_table[t] = per_table.get(t, 0) + 1
        alerts.append({"time": _naive(a["sent_at"]).isoformat(),
                       "server": registry[t]["system_name"] if t else a["machine_key"],
                       "type": a["alert_type"], "label": friendly_event_label(a["alert_type"]),
                       "subject": a["subject"], "success": bool(a["success"])})
    for srv in servers:
        srv["alert_count"] = per_table.get(srv["table_name"], 0)

    ok = [s for s in servers if s.get("samples")]

    def mean(key, sub):
        vals = [s["stats"][key][sub] for s in ok if s["stats"][key][sub] is not None]
        return num(sum(vals) / len(vals)) if vals else None

    def peak(key):
        vals = [s["stats"][key]["max"] for s in ok if s["stats"][key]["max"] is not None]
        return num(max(vals)) if vals else None

    return {
        "title": "Infrastructure Report",
        "period": {"start": start.isoformat(), "end": end.isoformat(), "bucket_seconds": bucket, "interval": interval},
        "generated_at": datetime.now().replace(microsecond=0).isoformat(), "generated_by": username,
        "sections": sections,
        "totals": {
            "servers": len(servers), "with_data": len(ok), "samples": sum(s.get("samples", 0) for s in servers),
            "alerts": len(alerts), "alerts_failed": sum(1 for a in alerts if not a["success"]),
            "cpu_avg": mean("cpu", "avg"), "cpu_peak": peak("cpu"),
            "ram_avg": mean("ram", "avg"), "ram_peak": peak("ram"),
            "coverage_avg": num(sum(s["coverage_pct"] for s in ok) / len(ok)) if ok else None,
        },
        "servers": servers, "alerts": alerts, "alerts_truncated": len(alerts) >= ALERT_CAP,
    }
