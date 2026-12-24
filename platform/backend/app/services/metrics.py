"""
Server metrics, ported from the legacy blueprints/servers.py so both apps
compute the same numbers from the same per-machine tables (machine_*).

Queries run on the request's psycopg2 connection (RealDictCursor) because the
per-machine tables are dynamic; table names are always validated against
TABLE_RE and passed as sql.Identifier, never formatted in raw.
"""
import json
import os
import re
from datetime import datetime, timezone

from psycopg2 import sql

TABLE_RE = re.compile(r"^machine_[a-z0-9_]{1,60}$")
HISTORY_MAX_DAYS = 93
OFFLINE_AFTER_SECS = int(os.getenv("OFFLINE_AFTER_SECS", "60"))
UPTIME_MAX_HOURS = 24 * 31
UPTIME_MAX_OUTAGES = 2000
TREND_POINTS = 120
RATE_MAX_GAP = 600

# Status zones per metric: [warning, critical(, very high)]
ANALYTICS_THRESHOLDS = {
    "cpu": [60, 85], "ram": [60, 80, 95], "swap": [40, 70, 90],
    "disk": [70, 85, 95], "temp": [65, 80], "core": [60, 80, 95],
}

_DISK_PCT = (
    "(SELECT NULLIF(p->>'percent', '')::float FROM jsonb_array_elements("
    "CASE WHEN jsonb_typeof(disk_partitions) = 'array' THEN disk_partitions ELSE '[]'::jsonb END) p "
    "WHERE p->>'mountpoint' = %s LIMIT 1)"
)
_CORE_PCT = "(CASE WHEN jsonb_typeof(cpu_per_core) = 'array' THEN NULLIF(cpu_per_core->>%s, '')::float END)"

GAUGE_METRICS = {
    "cpu": "cpu_percent", "ram": "ram_percent", "swap": "swap_percent",
    "temp": "NULLIF(cpu_temp, 0)", "disk": _DISK_PCT, "core": _CORE_PCT,
}
RATE_METRICS = {
    "net": {"a": "net_bytes_recv", "b": "net_bytes_sent", "scale": 1 / 1024,
            "cols": ("download_kbs", "upload_kbs")},
    "diskio": {"a": "NULLIF(disk_io->>'read_mb', '')::float",
               "b": "NULLIF(disk_io->>'write_mb', '')::float", "scale": 1,
               "cols": ("read_mbs", "write_mbs")},
}

_PSEUDO_MOUNTS = ("/snap/", "/proc", "/sys", "/dev", "/run")


def offline_after(interval=None) -> int:
    """Seconds without a report before a server counts as offline: OFFLINE_AFTER_SECS, or more for an agent
    that reports less often (it sleeps a full interval after each report, so reports land a bit further apart)."""
    try:
        iv = int(interval or 0)
    except (TypeError, ValueError):
        iv = 0
    return max(OFFLINE_AFTER_SECS, 2 * iv + 15) if 0 < iv <= 3600 else OFFLINE_AFTER_SECS


def status_of(row, now: datetime | None = None) -> str:
    """effective_status for a machine_registry row (uses its report_interval when there is one)."""
    return effective_status(row.get("last_seen"), now, row.get("report_interval"))


def effective_status(last_seen, now: datetime | None = None, interval=None) -> str:
    """Online only if the agent reported within offline_after(interval).

    machine_registry.status is only updated by the legacy checker; when that
    isn't running a disconnected agent stayed "online" forever. Deciding from
    last_seen makes the platform correct on its own."""
    if last_seen is None:
        return "offline"
    if isinstance(last_seen, str):
        try:
            last_seen = datetime.fromisoformat(last_seen)
        except ValueError:
            return "offline"
    if last_seen.tzinfo is None:
        last_seen = last_seen.replace(tzinfo=timezone.utc)
    now = now or datetime.now(timezone.utc)
    return "online" if (now - last_seen).total_seconds() <= offline_after(interval) else "offline"


def num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def as_json(v):
    """JSONB cells arrive parsed; older rows may hold JSON text."""
    if isinstance(v, (str, bytes)):
        try:
            return json.loads(v)
        except (ValueError, TypeError):
            return None
    return v


def json_list(v) -> list:
    v = as_json(v)
    if isinstance(v, dict):
        v = [v]
    return [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []


def parse_pm2(raw) -> list[dict]:
    """Normalise the agent's pm2_processes cell (see legacy parse_pm2)."""
    raw = as_json(raw)
    if isinstance(raw, dict):
        raw = raw.get("processes") or raw.get("apps") or raw.get("list") or []
    if not isinstance(raw, list):
        return []
    now = datetime.now().timestamp()
    out = []
    for p in raw:
        if not isinstance(p, dict):
            continue
        env = p.get("pm2_env") if isinstance(p.get("pm2_env"), dict) else {}
        monit = p.get("monit") if isinstance(p.get("monit"), dict) else {}
        status = str(p.get("status") or env.get("status") or "unknown").lower()
        cpu = num(p.get("cpu", p.get("cpu_percent", monit.get("cpu"))))
        mem_mb = num(p.get("memory_mb", p.get("mem_mb")))
        if mem_mb is None:
            mem = num(p.get("memory", monit.get("memory")))
            if mem is not None:
                mem_mb = mem / (1024 * 1024) if mem > 100_000 else mem
        uptime = num(p.get("uptime_secs", p.get("uptime_seconds")))
        if uptime is None:
            started = num(p.get("pm_uptime", env.get("pm_uptime")))
            bare = num(p.get("uptime"))
            if started is None and bare is not None:
                if bare > 1e9:
                    started = bare
                else:
                    uptime = bare
            if started is not None:
                started = started / 1000 if started > 1e11 else started
                uptime = max(0.0, now - started)
        if status != "online":
            uptime = None
        out.append({
            "name": str(p.get("name") or env.get("name") or "?")[:120],
            "id": p.get("pm_id", p.get("id")),
            "user": str(p.get("pm2_user") or p.get("user") or env.get("username") or "")[:64] or None,
            "status": status,
            "cpu": round(cpu, 1) if cpu is not None else None,
            "memory_mb": round(mem_mb, 1) if mem_mb is not None else None,
            "restarts": int(num(p.get("restarts", p.get("restart_time", env.get("restart_time")))) or 0),
            "uptime_secs": round(uptime) if uptime is not None else None,
            "mode": str(p.get("exec_mode") or env.get("exec_mode") or p.get("mode") or "").replace("_mode", ""),
            "instances": p.get("instances", env.get("instances")),
        })
    out.sort(key=lambda x: (x["status"] == "online", (x["user"] or ""), x["name"].lower()))
    return out


def pm2_summary(procs):
    if not procs:
        return None
    return {"online": sum(1 for p in procs if p["status"] == "online"), "total": len(procs)}


def real_disks(raw) -> list[dict]:
    return [d for d in json_list(raw) if d.get("fstype") != "squashfs"
            and not str(d.get("mountpoint") or "").startswith(_PSEUDO_MOUNTS)]


def fullest_disk_pct(raw):
    pcts = [num(d.get("percent")) or 0.0 for d in real_disks(raw)]
    return round(max(pcts), 1) if pcts else None


def _rate(cur_row, prev_row, field, secs, scale=1.0, nd=1):
    a, b = num(cur_row.get(field)), num(prev_row.get(field))
    if a is None or b is None or secs <= 0:
        return None
    return round(max(0.0, a - b) * scale / secs, nd)


def live_snapshot(rows: list[dict]) -> dict:
    """Latest reading + rates from the two newest rows (legacy /live)."""
    if not rows:
        return {}
    r0 = rows[0]
    out = {
        "ts": r0["ts"].isoformat() if r0.get("ts") else None,
        "cpu_percent": num(r0.get("cpu_percent")),
        "ram_percent": num(r0.get("ram_percent")),
        "ram_used_gb": num(r0.get("ram_used_gb")),
        "ram_total_gb": num(r0.get("ram_total_gb")),
        "swap_percent": num(r0.get("swap_percent")),
        "swap_used_gb": num(r0.get("swap_used_gb")),
        "swap_total_gb": num(r0.get("swap_total_gb")),
        "cpu_temp": num(r0.get("cpu_temp")) or None,
        "cpu_freq_mhz": num(r0.get("cpu_freq_mhz")),
        "uptime_seconds": num(r0.get("uptime_seconds")),
        "cpu_per_core": [num(c) or 0.0 for c in (as_json(r0.get("cpu_per_core")) or []) if not isinstance(c, (dict, list))],
        "disks": [
            {"mountpoint": d.get("mountpoint"), "device": d.get("device"), "fstype": d.get("fstype"),
             "total_gb": num(d.get("total_gb")), "used_gb": num(d.get("used_gb")),
             "free_gb": num(d.get("free_gb")), "percent": num(d.get("percent"))}
            for d in real_disks(r0.get("disk_partitions"))
        ],
        "gpus": json_list(r0.get("gpu_info")),
        "processes": json_list(r0.get("top_processes"))[:50],
        "pm2": parse_pm2(r0.get("pm2_processes")),
        "system": as_json(r0.get("system_info")) if isinstance(as_json(r0.get("system_info")), dict) else None,
        "net_recv_kbs": None, "net_sent_kbs": None,
        "net_recv_pps": None, "net_sent_pps": None,
        "disk_read_mbs": None, "disk_write_mbs": None,
    }
    if len(rows) >= 2 and r0.get("ts") and rows[1].get("ts"):
        r1 = rows[1]
        secs = (r0["ts"] - r1["ts"]).total_seconds()
        out["net_recv_kbs"] = _rate(r0, r1, "net_bytes_recv", secs, 1 / 1024)
        out["net_sent_kbs"] = _rate(r0, r1, "net_bytes_sent", secs, 1 / 1024)
        out["net_recv_pps"] = _rate(r0, r1, "net_packets_recv", secs)
        out["net_sent_pps"] = _rate(r0, r1, "net_packets_sent", secs)
        io0 = as_json(r0.get("disk_io")) or {}
        io1 = as_json(r1.get("disk_io")) or {}
        if isinstance(io0, dict) and isinstance(io1, dict):
            out["disk_read_mbs"] = _rate(io0, io1, "read_mb", secs, nd=2)
            out["disk_write_mbs"] = _rate(io0, io1, "write_mb", secs, nd=2)
    return out


def uptime_timeline(cur, table_name: str, hours: int) -> dict:
    """Online/offline segments from gaps between metric rows (legacy _uptime_timeline)."""
    t = sql.Identifier(table_name)
    # to_jsonb: still works on a database whose registry has no report_interval column yet.
    cur.execute("SELECT to_jsonb(r)->>'report_interval' AS iv FROM machine_registry r WHERE table_name = %s", (table_name,))
    row = cur.fetchone()
    threshold = offline_after(row["iv"] if row else None)
    cur.execute("SELECT EXTRACT(EPOCH FROM NOW()) AS now")
    now = float(cur.fetchone()["now"])
    start = now - hours * 3600
    cur.execute(sql.SQL("""
        SELECT EXTRACT(EPOCH FROM MIN(ts)) AS first, EXTRACT(EPOCH FROM MAX(ts)) AS last
        FROM {t} WHERE ts > to_timestamp(%s)
    """).format(t=t), (start,))
    bounds = cur.fetchone()
    cur.execute(sql.SQL("""
        SELECT EXTRACT(EPOCH FROM ts) AS ts FROM {t}
        WHERE ts <= to_timestamp(%s) ORDER BY ts DESC LIMIT 1
    """).format(t=t), (start,))
    before = cur.fetchone()
    cur.execute(sql.SQL("""
        SELECT EXTRACT(EPOCH FROM prev_ts) AS s, EXTRACT(EPOCH FROM ts) AS e
        FROM (SELECT ts, LAG(ts) OVER (ORDER BY ts) AS prev_ts FROM {t} WHERE ts > to_timestamp(%s)) x
        WHERE ts - prev_ts > make_interval(secs => %s)
        ORDER BY ts LIMIT %s
    """).format(t=t), (start, threshold, UPTIME_MAX_OUTAGES))
    gaps = [(float(r["s"]), float(r["e"])) for r in cur.fetchall()]

    first = float(bounds["first"]) if bounds and bounds["first"] is not None else None
    last = float(bounds["last"]) if bounds and bounds["last"] is not None else None
    prev = float(before["ts"]) if before else None
    return build_timeline(start, now, first, last, prev, gaps, len(gaps) >= UPTIME_MAX_OUTAGES, threshold)


def build_timeline(start, now, first, last, prev, gaps, truncated=False, threshold=None) -> dict:
    threshold = threshold or OFFLINE_AFTER_SECS
    segments: list[dict] = []

    def add(state, s, e):
        s, e = max(s, start), min(e, now)
        if e <= s:
            return
        if segments and segments[-1]["state"] == state and abs(segments[-1]["end"] - s) < 1e-6:
            segments[-1]["end"] = e
        else:
            segments.append({"state": state, "start": s, "end": e})

    if first is None:
        add("nodata" if prev is None else "offline", start, now)
    else:
        if prev is None:
            add("nodata", start, first)
        elif first - prev > threshold:
            add("offline", start, first)
        else:
            add("online", start, first)
        cursor = first
        for s, e in gaps:
            add("online", cursor, s)
            add("offline", s, e)
            cursor = e
        add("online", cursor, last)
        add("offline" if now - last > threshold else "online", last, now)

    totals = {"online": 0.0, "offline": 0.0, "nodata": 0.0}
    for seg in segments:
        totals[seg["state"]] += seg["end"] - seg["start"]
    offline = [s for s in segments if s["state"] == "offline"]
    observed = totals["online"] + totals["offline"]
    return {
        "window_start": start, "window_end": now, "threshold_secs": threshold,
        "segments": segments,
        "online_secs": round(totals["online"]), "offline_secs": round(totals["offline"]),
        "nodata_secs": round(totals["nodata"]),
        "uptime_pct": round(totals["online"] / observed * 100, 2) if observed else None,
        "outages": len(offline),
        "longest_outage_secs": round(max((s["end"] - s["start"] for s in offline), default=0)),
        "truncated": truncated,
    }


def metric_history(cur, table_name, metric, start=None, end=None, hours=1, mount=None, core=None) -> dict:
    """Bucketed trend for one metric (legacy _metric_history)."""
    t = sql.Identifier(table_name)
    if start is None:
        cur.execute("SELECT EXTRACT(EPOCH FROM NOW()) AS now")
        end = float(cur.fetchone()["now"])
        start = end - hours * 3600
    bucket = max(15, int((end - start) // TREND_POINTS))

    if metric in GAUGE_METRICS:
        extra = [mount or "/"] if metric == "disk" else [int(core or 0)] if metric == "core" else []
        cur.execute(sql.SQL("""
            SELECT FLOOR(EXTRACT(EPOCH FROM ts) / %s) AS b,
                   AVG(v) AS a, MIN(v) AS lo, MAX(v) AS hi, COUNT(v) AS n
            FROM (SELECT ts, {expr} AS v FROM {t}
                  WHERE ts > to_timestamp(%s) AND ts <= to_timestamp(%s)) x
            WHERE v IS NOT NULL GROUP BY 1 ORDER BY 1
        """).format(expr=sql.SQL(GAUGE_METRICS[metric]), t=t), [bucket, *extra, start, end])
    else:
        m = RATE_METRICS[metric]
        cur.execute(sql.SQL("""
            SELECT FLOOR(EXTRACT(EPOCH FROM ts) / %s) AS b,
                   AVG(da / dt) AS aa, MAX(da / dt) AS am, AVG(db / dt) AS ba, MAX(db / dt) AS bm,
                   SUM(da) AS ta, SUM(db) AS tb, COUNT(*) AS n
            FROM (
                SELECT ts, a - LAG(a) OVER w AS da, b - LAG(b) OVER w AS db,
                       EXTRACT(EPOCH FROM ts - LAG(ts) OVER w) AS dt
                FROM (SELECT ts, {a} AS a, {b} AS b FROM {t}
                      WHERE ts > to_timestamp(%s) - INTERVAL '10 minutes' AND ts <= to_timestamp(%s)) r
                WINDOW w AS (ORDER BY ts)
            ) x
            WHERE ts > to_timestamp(%s) AND dt > 0 AND dt <= %s AND da >= 0 AND db >= 0
            GROUP BY 1 ORDER BY 1
        """).format(a=sql.SQL(m["a"]), b=sql.SQL(m["b"]), t=t), [bucket, start, end, start, RATE_MAX_GAP])
    rows = cur.fetchall()

    by_bucket = {int(r["b"]): r for r in rows}
    buckets = range(int(start // bucket), int(end // bucket) + 1)
    out = {"metric": metric, "window_start": start, "window_end": end, "bucket_secs": bucket}

    if metric in GAUGE_METRICS:
        points, lo, hi, total, count = [], None, None, 0.0, 0
        for b in buckets:
            r, ts = by_bucket.get(b), b * bucket
            if not r:
                points.append({"t": ts, "avg": None, "min": None, "max": None})
                continue
            a, mn, mx, n = float(r["a"]), float(r["lo"]), float(r["hi"]), int(r["n"])
            points.append({"t": ts, "avg": round(a, 1), "min": round(mn, 1), "max": round(mx, 1)})
            if lo is None or mn < lo["value"]:
                lo = {"value": round(mn, 1), "t": ts}
            if hi is None or mx > hi["value"]:
                hi = {"value": round(mx, 1), "t": ts}
            total += a * n
            count += n
        filled = [p["avg"] for p in points if p["avg"] is not None]
        out.update({"points": points, "min": lo, "max": hi,
                    "avg": round(total / count, 1) if count else None,
                    "first": filled[0] if filled else None, "last": filled[-1] if filled else None,
                    "samples": count})
        return out

    scale = RATE_METRICS[metric]["scale"]
    points, peaks = [], {"a": None, "b": None}
    sums, totals, count = {"a": 0.0, "b": 0.0}, {"a": 0.0, "b": 0.0}, 0
    for b in buckets:
        r, ts = by_bucket.get(b), b * bucket
        if not r:
            points.append({"t": ts, "a": None, "a_max": None, "b": None, "b_max": None})
            continue
        n = int(r["n"])
        p = {"t": ts}
        for k in ("a", "b"):
            avg, mx = float(r[k + "a"]) * scale, float(r[k + "m"]) * scale
            p[k], p[k + "_max"] = round(avg, 2), round(mx, 2)
            if peaks[k] is None or mx > peaks[k]["value"]:
                peaks[k] = {"value": round(mx, 2), "t": ts}
            sums[k] += avg * n
            totals[k] += float(r["t" + k])
        points.append(p)
        count += n
    out.update({"points": points, "a_peak": peaks["a"], "b_peak": peaks["b"],
                "a_avg": round(sums["a"] / count, 2) if count else None,
                "b_avg": round(sums["b"] / count, 2) if count else None,
                "a_total": round(totals["a"], 2), "b_total": round(totals["b"], 2),
                "samples": count})
    return out


def _fmt_secs(s: float) -> str:
    s = int(s)
    m, sec = divmod(s, 60)
    h, m = divmod(m, 60)
    return f"{h}h {m}m {sec}s" if h else f"{m}m {sec}s"


def gpu_history(cur, table_name: str, minutes: int) -> dict:
    """Per-GPU load (and VRAM %) over the last N minutes, ~200 points, with
    avg/min/max and time spent above 50 % / 80 % (legacy _gpu_history_stats)."""
    cur.execute(sql.SQL("""
        SELECT ts, gpu_info FROM (
            SELECT ts, gpu_info, ROW_NUMBER() OVER (ORDER BY ts) AS rn, COUNT(*) OVER () AS total
            FROM {t} WHERE ts > NOW() - make_interval(mins => %s) AND gpu_info IS NOT NULL
        ) x WHERE rn %% GREATEST(total / 200, 1) = 0 ORDER BY ts
    """).format(t=sql.Identifier(table_name)), (int(minutes),))
    rows = cur.fetchall()
    if not rows:
        return {"labels": [], "gpus": []}
    labels = [r["ts"].isoformat() for r in rows]
    window = max((rows[-1]["ts"] - rows[0]["ts"]).total_seconds(), 1)
    count = max(len(json_list(r["gpu_info"])) for r in rows)
    gpus = []
    for gi in range(count):
        loads, vrams, name, gtype = [], [], None, "unknown"
        engines: dict[str, list] = {}                    # engine name → load per row (3D, Video Decode, Copy ...)
        for ri, r in enumerate(rows):
            arr = json_list(r["gpu_info"])
            if gi >= len(arr):
                loads.append(None)
                vrams.append(None)
                continue
            g = arr[gi]
            eng = g.get("engines") if isinstance(g.get("engines"), dict) else {}
            for ename, v in eng.items():
                engines.setdefault(str(ename), [None] * len(rows))[ri] = num(v)
            gtype = str(g.get("type") or "unknown").lower()
            name = g.get("name") or name
            if gtype == "intel":
                loads.append(num(g.get("gpu_percent")) or 0.0)
                vrams.append(None)
            else:
                loads.append(num(g.get("load_percent") or g.get("gpu_percent")) or 0.0)
                total = num(g.get("memory_total_mb") or g.get("mem_total_mb")) or 0
                used = num(g.get("memory_used_mb") or g.get("mem_used_mb")) or 0
                vrams.append(round(used / total * 100, 1) if total > 0 else None)
        clean = [v for v in loads if v is not None]
        stats = {"avg": 0, "min": 0, "max": 0, "time_above_50": "0m 0s", "time_above_80": "0m 0s"}
        if clean:
            stats = {"avg": round(sum(clean) / len(clean), 1), "min": round(min(clean), 1), "max": round(max(clean), 1),
                     "time_above_50": _fmt_secs(sum(v >= 50 for v in clean) / len(clean) * window),
                     "time_above_80": _fmt_secs(sum(v >= 80 for v in clean) / len(clean) * window)}
        gpus.append({"index": gi, "name": str(name or f"GPU {gi + 1}").split("\n")[0], "type": gtype, "load": loads,
                     "vram_pct": vrams if any(v is not None for v in vrams) else None, "stats": stats,
                     # busiest engines first, so the chart can show the ones that matter
                     "engines": dict(sorted(engines.items(), key=lambda kv: -max((v for v in kv[1] if v is not None), default=0)))})
    return {"labels": labels, "gpus": gpus}
