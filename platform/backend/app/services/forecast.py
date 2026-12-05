"""
Disk-full prediction.

For every real partition of a server, fit a straight line (least squares) to
the used space over the last FORECAST_DAYS days of 15-minute averages and
extrapolate to the partition size. Only the data since the last clean-up is
used: a drop of more than RESET_DROP_GB / RESET_DROP_PCT between two points
starts a new trend, so deleting old files doesn't hide a disk that is still
filling up.

Results:
  status     learning  not enough history yet (MIN_SPAN_HOURS)
             stable    not growing (or shrinking)
             growing   filling up; days_to_full / full_at are set
             full      already at 100 %
  confidence high / medium / low from the fit's R²
"""
import time
import zlib
from datetime import datetime, timezone

from psycopg2 import sql

from app.services.metrics import _PSEUDO_MOUNTS, num

FORECAST_DAYS = 14
BUCKET_SECS = 900
MIN_SPAN_HOURS = 6
MIN_POINTS = 8
RESET_DROP_GB = 1.0
RESET_DROP_PCT = 2.0
STABLE_GB_PER_DAY = 0.01
MAX_DAYS = 3650            # beyond ~10 years is "not in the foreseeable future"


def disk_series(cur, table_name: str, days: int = FORECAST_DAYS) -> dict[str, dict]:
    """{mount: {"fstype", "points": [(t, used_gb, total_gb), ...]}} in time order."""
    cur.execute(sql.SQL("""
        SELECT FLOOR(EXTRACT(EPOCH FROM ts) / %s) * %s AS t, p->>'mountpoint' AS mount,
               MAX(p->>'fstype') AS fstype,
               AVG(NULLIF(p->>'used_gb', '')::float) AS used,
               MAX(NULLIF(p->>'total_gb', '')::float) AS total
        FROM {t}, jsonb_array_elements(CASE WHEN jsonb_typeof(disk_partitions) = 'array'
                                            THEN disk_partitions ELSE '[]'::jsonb END) p
        WHERE ts > NOW() - make_interval(days => %s)
        GROUP BY 1, 2 ORDER BY 2, 1
    """).format(t=sql.Identifier(table_name)), (BUCKET_SECS, BUCKET_SECS, int(days)))
    out: dict[str, dict] = {}
    for r in cur.fetchall():
        mount = str(r["mount"] or "")
        if not mount or r["fstype"] == "squashfs" or mount.startswith(_PSEUDO_MOUNTS):
            continue
        used, total = num(r["used"]), num(r["total"])
        if used is None or not total:
            continue
        out.setdefault(mount, {"fstype": r["fstype"], "points": []})["points"].append((float(r["t"]), used, total))
    return out


def _since_last_reset(points: list[tuple]) -> list[tuple]:
    start = 0
    for i in range(1, len(points)):
        drop = points[i - 1][1] - points[i][1]
        total = points[i][2] or points[i - 1][2]
        if drop > RESET_DROP_GB and drop / total * 100 > RESET_DROP_PCT:
            start = i
        elif abs(points[i][2] - points[i - 1][2]) / max(points[i - 1][2], 1e-9) > 0.05:
            start = i                       # partition was resized: old points no longer comparable
    return points[start:]


def _fit(points: list[tuple]) -> tuple[float, float, float]:
    """(slope GB/s, intercept, R²) of used_gb over time."""
    n = len(points)
    t0 = points[0][0]
    xs = [p[0] - t0 for p in points]
    ys = [p[1] for p in points]
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx == 0:
        return 0.0, my, 0.0
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    slope = sxy / sxx
    intercept = my - slope * mx
    ss_tot = sum((y - my) ** 2 for y in ys)
    ss_res = sum((y - (intercept + slope * x)) ** 2 for x, y in zip(xs, ys))
    r2 = 1 - ss_res / ss_tot if ss_tot > 0 else 0.0
    return slope, intercept, max(0.0, r2)


def forecast(points: list[tuple], now: float | None = None) -> dict:
    """Prediction for one partition from (t, used_gb, total_gb) points."""
    now = now or time.time()
    last = points[-1] if points else None
    out = {"status": "learning", "used_gb": None, "total_gb": None, "free_gb": None, "percent": None,
           "growth_gb_per_day": None, "days_to_full": None, "full_at": None, "confidence": None,
           "r2": None, "history_hours": 0.0, "trend_since": None}
    if not last:
        return out
    used, total = last[1], last[2]
    out.update(used_gb=round(used, 2), total_gb=round(total, 2), free_gb=round(max(0.0, total - used), 2),
               percent=round(used / total * 100, 1) if total else None)
    pts = _since_last_reset(points)
    span = (pts[-1][0] - pts[0][0]) / 3600
    out["history_hours"] = round(span, 1)
    out["trend_since"] = datetime.fromtimestamp(pts[0][0], timezone.utc).isoformat()
    if used >= total * 0.999:
        out["status"] = "full"
        out["days_to_full"] = 0.0
        return out
    if span < MIN_SPAN_HOURS or len(pts) < MIN_POINTS:
        return out
    slope, _, r2 = _fit(pts)
    per_day = slope * 86400
    out.update(growth_gb_per_day=round(per_day, 3), r2=round(r2, 3),
               confidence="high" if r2 >= 0.8 else "medium" if r2 >= 0.5 else "low")
    if per_day < STABLE_GB_PER_DAY:
        out["status"] = "stable"
        return out
    days = (total - used) / per_day
    out["status"] = "growing"
    if days <= MAX_DAYS:
        out["days_to_full"] = round(days, 1)
        out["full_at"] = datetime.fromtimestamp(now + days * 86400, timezone.utc).isoformat()
    return out


CACHE_SECS = 600     # forecasts use 15-minute buckets over 14 days: 10 minutes old is fine
_cache: dict[str, tuple[float, list[dict]]] = {}


def spread(table_name: str, span: int = 120) -> int:
    """A fixed 0..span-second offset per table, so per-server refreshes that
    share an interval don't all expire in the same cycle."""
    return zlib.crc32(table_name.encode()) % span


def cached_server_forecast(cur, table_name: str, max_age: float = CACHE_SECS) -> list[dict]:
    """server_forecast() reused for about max_age seconds per server, shared by
    the incident engine and the Capacity page (each forecast reads 14 days of
    rows). Errors aren't cached: they propagate to the caller."""
    now = time.time()
    hit = _cache.get(table_name)
    if hit is not None and now - hit[0] < max_age + spread(table_name):
        return hit[1]
    parts = server_forecast(cur, table_name, now=now)
    _cache[table_name] = (now, parts)
    return parts


def server_forecast(cur, table_name: str, days: int = FORECAST_DAYS, now: float | None = None,
                    with_points: bool = False) -> list[dict]:
    """Forecast for every partition of one server, soonest-full first."""
    out = []
    for mount, s in disk_series(cur, table_name, days).items():
        f = forecast(s["points"], now)
        f.update(mountpoint=mount, fstype=s["fstype"])
        if with_points:
            # Hourly used-GB history for the chart (keeps the payload small).
            hourly: dict[int, tuple] = {}
            for t, used, total in s["points"]:
                hourly[int(t // 3600)] = (int(t // 3600) * 3600, round(used, 2))
            f["points"] = [list(v) for v in hourly.values()]
        out.append(f)
    order = {"full": 0, "growing": 1, "stable": 2, "learning": 3}
    out.sort(key=lambda f: (order[f["status"]], f["days_to_full"] if f["days_to_full"] is not None else 1e9,
                            f["mountpoint"]))
    return out
