from datetime import datetime, timedelta

import pytest

from app.models.user import User
from app.services import reports as r
from tests.conftest import HDR
from tests.test_auth import login

T0 = datetime(2026, 12, 1, 10, 0, 0)
REG = {"machine_a": {}, "machine_b": {}}


# ── access ──

def test_reports_require_servers_permission(client, db_session):
    assert client.post("/api/reports/document", json={}, headers=HDR).status_code == 401
    with db_session() as s:
        s.get(User, 2).can_view_servers = False
        s.commit()
    login(client, "viewer", "Viewer@123")
    assert client.post("/api/reports/table", json={"table_names": []}, headers=HDR).status_code == 403


# ── validation ──

def test_clean_servers_filters_to_allowed_and_known():
    assert r.clean_servers(["machine_a", "machine_b", "machine_a", "machine_gone"], {"machine_a"}, REG) == ["machine_a"]
    assert r.clean_servers(["machine_b"], None, REG) == ["machine_b"]       # admin
    with pytest.raises(r.ReportError, match="at least one"):
        r.clean_servers(["machine_b"], {"machine_a"}, REG)                  # not yours
    with pytest.raises(r.ReportError, match="Invalid server id"):
        r.clean_servers(["machine_a; drop"], None, REG)
    with pytest.raises(r.ReportError, match="at most"):
        r.clean_servers([f"m{i}" for i in range(60)], None, {f"m{i}": {} for i in range(60)})


def test_period_rules():
    assert r.parse_dt("2026-12-01T10:30", "start") == datetime(2026, 12, 1, 10, 30)
    assert r.parse_dt("2026-12-01T10:30:00Z", "start") == datetime(2026, 12, 1, 10, 30)
    with pytest.raises(r.ReportError):
        r.parse_dt("yesterday", "start")
    with pytest.raises(r.ReportError, match="before end"):
        r.check_period(T0, T0)
    with pytest.raises(r.ReportError, match="93 days"):
        r.check_period(T0, T0 + timedelta(days=94))


def test_choose_bucket_keeps_points_bounded():
    assert r.choose_bucket_seconds(3600) == 60                    # 1h → 1-minute points
    assert r.choose_bucket_seconds(7 * 86400) == 3600             # 7d → hourly (168 pts)
    assert r.choose_bucket_seconds(3600, "1h") == 3600            # honoured
    assert r.choose_bucket_seconds(30 * 86400, "1m") == 21600     # 1m would be 43k points → coarser
    with pytest.raises(r.ReportError):
        r.choose_bucket_seconds(3600, "7s")


# ── calculations ──

def test_net_rates_handles_resets_and_gaps():
    b = [{"t": T0, "ns": 0, "nr": 0},
         {"t": T0 + timedelta(seconds=60), "ns": 61440, "nr": 122880},   # +60KB / +120KB in 60s
         {"t": T0 + timedelta(seconds=120), "ns": 100, "nr": 100},       # agent restarted → reset
         {"t": T0 + timedelta(seconds=600), "ns": 200, "nr": 200}]       # 8-minute gap
    up, down = r.net_rates(b, 60)
    assert up == [None, 1.0, None, None] and down == [None, 2.0, None, None]


def test_find_gaps_and_coverage():
    times = [T0 + timedelta(minutes=m) for m in range(0, 60) if not 20 <= m < 30]  # 10-minute outage
    cov, gaps = r.find_gaps(times, T0, T0 + timedelta(hours=1), 60, now=T0 + timedelta(days=1))
    assert cov == pytest.approx(83.3, abs=0.1)
    assert gaps[0]["seconds"] == 600 and gaps[0]["start"].endswith("10:20:00")


def test_find_gaps_ignores_the_future():
    times = [T0 + timedelta(minutes=m) for m in range(30)]
    cov, gaps = r.find_gaps(times, T0, T0 + timedelta(hours=10), 60, now=T0 + timedelta(minutes=30))
    assert cov == 100.0 and gaps == []


def test_csv_cells_cannot_become_formulas():
    assert r.csv_cell("=HYPERLINK(\"http://x\")") == "'=HYPERLINK(\"http://x\")"
    assert r.csv_cell("-cmd") == "'-cmd" and r.csv_cell("web-01") == "web-01" and r.csv_cell(None) == ""


def test_formatters_tolerate_missing_and_bad_data():
    reg = {"status": "online", "hostname": "h1", "location": "BLR"}
    latest = {"cpu_percent": 12.345, "disk_partitions": '[{"mountpoint": "/", "percent": 40}]',
              "gpu_info": "not json", "uptime_seconds": 90061}
    assert r.METRIC_FORMATTERS["cpu"](reg, latest) == "12.3%"
    assert r.METRIC_FORMATTERS["disk"](reg, latest) == "/:40%"
    assert r.METRIC_FORMATTERS["gpu"](reg, latest) == "—"
    assert r.METRIC_FORMATTERS["uptime"](reg, latest) == "1d 1h"
    assert all(fn(reg, None) for fn in r.METRIC_FORMATTERS.values())   # no crash without a reading
    assert r.friendly_event_label("disk:/data") == "High Disk (/data)"
