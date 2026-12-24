from datetime import datetime, timedelta, timezone

from app.models.user import User
from app.services import metrics as m
from tests.conftest import HDR
from tests.test_auth import login


# ── access rules (checked before any machine table is touched) ──

def test_servers_require_login(client):
    assert client.get("/api/servers").status_code == 401
    assert client.get("/api/servers/machine_a_b/live").status_code == 401


def test_bad_table_name_is_404(client):
    login(client, "admin", "Admin@123")
    for bad in ("webapp_users", "machine_x;drop", "machine_" + "a" * 70):
        assert client.get(f"/api/servers/{bad}/live").status_code == 404


def test_non_admin_only_sees_assigned_servers(client):
    login(client, "viewer", "Viewer@123")
    assert client.get("/api/servers/machine_other_one/live").status_code == 403
    assert client.get("/api/servers/machine_other_one/uptime").status_code == 403


def test_user_without_servers_permission(client, db_session):
    with db_session() as s:
        s.get(User, 2).can_view_servers = False
        s.commit()
    login(client, "viewer", "Viewer@123")
    assert client.get("/api/servers").status_code == 403


def test_toggle_alerts_admin_only(client):
    login(client, "viewer", "Viewer@123")
    r = client.post("/api/servers/machine_allowed_one/toggle-alerts", headers=HDR)
    assert r.status_code == 403


def test_unknown_metric_rejected(client):
    login(client, "viewer", "Viewer@123")
    r = client.get("/api/servers/machine_allowed_one/metric-history?metric=evil")
    assert r.status_code == 400


# ── ported calculations ──

def test_parse_pm2_jlist_shape():
    raw = [{"name": "cygnus", "pm_id": 0,
            "monit": {"cpu": 12.34, "memory": 50 * 1024 * 1024},
            "pm2_env": {"status": "online", "restart_time": 3, "exec_mode": "fork_mode",
                        "pm_uptime": (datetime.now().timestamp() - 120) * 1000}},
           {"name": "recorder", "status": "stopped", "memory": 0, "restarts": 7}]
    out = m.parse_pm2(raw)
    assert [p["name"] for p in out] == ["recorder", "cygnus"]  # stopped first
    cyg = out[1]
    assert cyg["memory_mb"] == 50.0 and cyg["cpu"] == 12.3 and cyg["restarts"] == 3
    assert cyg["mode"] == "fork" and 100 <= cyg["uptime_secs"] <= 200
    assert out[0]["uptime_secs"] is None
    assert m.pm2_summary(out) == {"online": 1, "total": 2}


def test_parse_pm2_garbage():
    assert m.parse_pm2("not json") == []
    assert m.parse_pm2(None) == []
    assert m.parse_pm2({"processes": [1, "x"]}) == []


def test_fullest_disk_ignores_pseudo_mounts():
    disks = [{"mountpoint": "/", "percent": 40, "fstype": "ext4"},
             {"mountpoint": "/snap/core", "percent": 100, "fstype": "squashfs"},
             {"mountpoint": "/data", "percent": 81.26, "fstype": "ext4"}]
    assert m.fullest_disk_pct(disks) == 81.3
    assert m.fullest_disk_pct([]) is None


def test_live_snapshot_rates():
    t1 = datetime(2026, 12, 1, 10, 0, 0, tzinfo=timezone.utc)
    t0 = t1 + timedelta(seconds=10)
    rows = [
        {"ts": t0, "cpu_percent": 50, "net_bytes_recv": 20480 + 10240, "net_bytes_sent": 1000,
         "disk_io": {"read_mb": 110, "write_mb": 5}, "cpu_per_core": [10, "20"]},
        {"ts": t1, "cpu_percent": 40, "net_bytes_recv": 20480, "net_bytes_sent": 2000,
         "disk_io": {"read_mb": 100, "write_mb": 5}},
    ]
    s = m.live_snapshot(rows)
    assert s["net_recv_kbs"] == 1.0          # 10 KB over 10 s
    assert s["net_sent_kbs"] == 0.0          # counter went down → clamp, not negative
    assert s["disk_read_mbs"] == 1.0
    assert s["cpu_per_core"] == [10.0, 20.0]
    assert m.live_snapshot([]) == {}


def test_timeline_with_outage():
    start, now = 0.0, 1000.0
    tl = m.build_timeline(start, now, first=10, last=990, prev=5, gaps=[(300, 500)])
    states = [s["state"] for s in tl["segments"]]
    assert states == ["online", "offline", "online"]
    assert tl["offline_secs"] == 200 and tl["outages"] == 1
    assert tl["uptime_pct"] == 80.0


def test_timeline_no_data():
    tl = m.build_timeline(0.0, 100.0, first=None, last=None, prev=None, gaps=[])
    assert tl["segments"] == [{"state": "nodata", "start": 0.0, "end": 100.0}]
    assert tl["uptime_pct"] is None


def test_status_comes_from_last_seen_not_the_stored_flag():
    """A disconnected agent must not stay "online" just because the stored flag says so."""
    now = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
    assert m.effective_status(now - timedelta(seconds=20), now) == "online"
    assert m.effective_status(now - timedelta(seconds=m.OFFLINE_AFTER_SECS + 1), now) == "offline"
    assert m.effective_status(None, now) == "offline"                          # never reported
    assert m.effective_status((now - timedelta(seconds=5)).isoformat(), now) == "online"
    assert m.effective_status(datetime(2026, 12, 1, 11, 59, 50), now) == "online"   # naive = UTC


def test_offline_threshold_follows_the_report_interval():
    """An agent reporting every 2 minutes isn't offline 70 s after its last report; it is after 5 minutes."""
    now = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
    row = {"last_seen": now - timedelta(seconds=130), "report_interval": 120}
    assert m.status_of(row, now) == "online"
    assert m.status_of({**row, "last_seen": now - timedelta(minutes=5)}, now) == "offline"
    assert m.status_of({**row, "report_interval": None}, now) == "offline"          # unknown: the default 60 s
    assert m.offline_after(10) == m.OFFLINE_AFTER_SECS                              # fast agents keep the default
    assert m.offline_after("junk") == m.offline_after(99999) == m.OFFLINE_AFTER_SECS


def test_edit_and_delete_are_admin_only(client):
    login(client, "viewer", "Viewer@123")
    r = client.put("/api/servers/machine_allowed_one", json={"system_name": "x", "location": "y"}, headers=HDR)
    assert r.status_code == 403
    assert client.delete("/api/servers/machine_allowed_one?confirm=srv1", headers=HDR).status_code == 403


def test_bulk_group(client, db_session):
    from sqlalchemy import text
    login(client, "viewer", "Viewer@123")
    assert client.post("/api/servers/bulk-group", json={"tables": ["machine_allowed_one"], "organization": "X"}, headers=HDR).status_code == 403
    login(client, "admin", "Admin@123")
    r = client.post("/api/servers/bulk-group", json={"tables": ["machine_allowed_one", "machine_nope", "bad;name"],
                                                     "organization": "  City   Hospital ", "department": "Radiology"}, headers=HDR)
    assert r.status_code == 200 and r.json()["updated"] == 1
    with db_session() as s:
        assert s.execute(text("SELECT organization, department FROM machine_registry WHERE table_name = 'machine_allowed_one'")).one() \
            == ("City Hospital", "Radiology")
    client.post("/api/servers/bulk-group", json={"tables": ["machine_allowed_one"], "department": ""}, headers=HDR)
    with db_session() as s:
        assert s.execute(text("SELECT organization, department FROM machine_registry WHERE table_name = 'machine_allowed_one'")).one() \
            == ("City Hospital", "")
    assert client.post("/api/servers/bulk-group", json={"tables": ["machine_allowed_one"]}, headers=HDR).status_code == 422
    assert client.post("/api/servers/bulk-group", json={"tables": ["machine_allowed_one"], "organization": "<script>"}, headers=HDR).status_code == 422
