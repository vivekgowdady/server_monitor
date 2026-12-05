"""Disk-full prediction: the trend maths and the incident it raises."""
from types import SimpleNamespace

from app.services import forecast as fc
from app.services import incident_engine as eng

H = 3600


def series(hours, start_used, gb_per_hour, total=100.0, step=0.25):
    pts, t, u = [], 1_000_000.0, start_used
    for _ in range(int(hours / step) + 1):
        pts.append((t, u, total))
        t += step * H
        u += gb_per_hour * step
    return pts


def test_learning_until_enough_history():
    f = fc.forecast(series(3, 50, 1))
    assert f["status"] == "learning" and f["days_to_full"] is None and f["percent"] == 53.0


def test_growing_disk_predicts_days_to_full():
    pts = series(48, 40, 0.5)              # 12 GB/day
    f = fc.forecast(pts, now=pts[-1][0])
    assert f["status"] == "growing" and f["confidence"] == "high"
    assert abs(f["growth_gb_per_day"] - 12) < 0.01
    free = 100 - pts[-1][1]
    assert abs(f["days_to_full"] - free / 12) < 0.1
    assert f["full_at"]


def test_flat_disk_is_stable():
    f = fc.forecast(series(48, 60, 0))
    assert f["status"] == "stable" and f["days_to_full"] is None


def test_cleanup_starts_a_new_trend():
    before = series(24, 40, 1.0)                       # fast growth, then 30 GB deleted
    t_end = before[-1][0]
    after = [(t_end + (i + 1) * 0.25 * H, 34.0, 100.0) for i in range(40)]   # flat afterwards
    f = fc.forecast(before + after)
    assert f["status"] == "stable"
    assert f["history_hours"] < 11


def test_full_disk():
    f = fc.forecast(series(10, 99.95, 0))
    assert f["status"] == "full" and f["days_to_full"] == 0.0


class FakeCur:
    def __init__(self, parts):
        self.parts = parts

    def execute(self, *a, **k):
        pass


def _conds(parts, open_keys=()):
    eng._forecast_cache.clear()
    fc._cache.clear()
    orig = fc.server_forecast
    fc.server_forecast = lambda cur, t, now=None: parts
    try:
        rule = SimpleNamespace(threshold=7.0)
        return {c.key: c for c in eng._forecast_conditions(FakeCur(parts), "machine_a", "A (x)", rule,
                                                           set(open_keys), dict(source="server", server_table="machine_a", muted=False))}
    finally:
        fc.server_forecast = orig


def part(mount, status, days, r2=0.9):
    return {"mountpoint": mount, "status": status, "days_to_full": days, "r2": r2, "percent": 80.0,
            "free_gb": 20.0, "growth_gb_per_day": 4.0, "full_at": "2026-12-10T00:00:00+00:00"}


def test_engine_raises_only_for_soon_and_straight_trends():
    c = _conds([part("/", "growing", 3), part("/data", "growing", 30), part("/var", "growing", 2, r2=0.2),
                part("/tmp", "learning", None)])
    assert c["server:machine_a:diskfc:/"].active is True
    assert "3 days" in c["server:machine_a:diskfc:/"].detail
    assert c["server:machine_a:diskfc:/data"].active is False
    assert c["server:machine_a:diskfc:/var"].active is False          # noisy trend
    assert c["server:machine_a:diskfc:/tmp"].active is None           # unknown: leave as is


def test_engine_hysteresis_keeps_incident_open():
    key = "server:machine_a:diskfc:/"
    assert _conds([part("/", "growing", 9)], open_keys=[key])[key].active is True
    assert _conds([part("/", "growing", 12)], open_keys=[key])[key].active is False
    assert _conds([part("/", "stable", None)], open_keys=[key])[key].active is False
