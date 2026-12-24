"""Logs API: filters, access rules, summary."""
from datetime import datetime, timedelta, timezone

from app.models.log import LogEntry
from tests.test_auth import login


def _seed(db_session):
    now = datetime.now(timezone.utc)
    with db_session() as s:
        s.add_all([
            LogEntry(ts=now - timedelta(minutes=5), server_table="machine_allowed_one", source="journal:nginx.service",
                     app="nginx", level="error", message="connect() failed (111: Connection refused)"),
            LogEntry(ts=now - timedelta(minutes=4), server_table="machine_allowed_one", source="pm2:cam",
                     app="cam", level="warning", message="RTSP retrying 100%_done"),
            LogEntry(ts=now - timedelta(minutes=3), server_table="machine_other_one", source="eventlog:System",
                     app="Disk", level="critical", message="[7] bad block on Harddisk0"),
            LogEntry(ts=now - timedelta(days=3), server_table="machine_allowed_one", source="journal",
                     app="kernel", level="error", message="old entry"),
            LogEntry(ts=now - timedelta(minutes=1), server_table="machine_allowed_one", source="journal",
                     app="cron", level="info", message="noise"),
        ])
        s.commit()


def test_requires_login(client):
    assert client.get("/api/logs").status_code == 401


def test_admin_sees_all_recent_warnings_and_worse(client, db_session):
    _seed(db_session)
    login(client, "admin", "Admin@123")
    r = client.get("/api/logs").json()
    msgs = [e["message"] for e in r["entries"]]
    assert len(msgs) == 3 and "noise" not in msgs and "old entry" not in msgs
    assert r["entries"][0]["level"] == "critical"            # newest first
    assert client.get("/api/logs?hours=96").json()["entries"][-1]["message"] == "old entry"


def test_min_level_search_and_source(client, db_session):
    _seed(db_session)
    login(client, "admin", "Admin@123")
    assert {e["level"] for e in client.get("/api/logs?level=error").json()["entries"]} == {"error", "critical"}
    assert len(client.get("/api/logs?level=info").json()["entries"]) == 4
    hit = client.get("/api/logs?q=refused").json()["entries"]
    assert len(hit) == 1 and hit[0]["app"] == "nginx"
    assert client.get("/api/logs?q=100%25_").json()["entries"][0]["app"] == "cam"   # % and _ are literal
    assert len(client.get("/api/logs?q=%25").json()["entries"]) == 1
    assert client.get("/api/logs?source=pm2:cam").json()["entries"][0]["message"].startswith("RTSP")
    assert client.get("/api/logs?level=bogus").status_code == 400


def test_viewer_only_sees_assigned_servers(client, db_session):
    _seed(db_session)
    login(client, "viewer", "Viewer@123")
    r = client.get("/api/logs").json()
    assert {e["server_table"] for e in r["entries"]} == {"machine_allowed_one"}
    assert client.get("/api/logs?server=machine_other_one").status_code == 403
    assert client.get("/api/logs?server=bad;name").status_code == 404
    s = client.get("/api/logs/summary").json()
    assert [x["table_name"] for x in s["servers"]] == ["machine_allowed_one"]
    assert s["total"] == 2 and s["errors"] == 1


def test_paging(client, db_session):
    _seed(db_session)
    login(client, "admin", "Admin@123")
    first = client.get("/api/logs?limit=2").json()
    assert first["has_more"] and len(first["entries"]) == 2
    rest = client.get(f"/api/logs?limit=2&before_id={min(e['id'] for e in first['entries'])}").json()
    assert not rest["has_more"]
    assert {e["id"] for e in rest["entries"]}.isdisjoint({e["id"] for e in first["entries"]})


def test_summary(client, db_session):
    _seed(db_session)
    login(client, "admin", "Admin@123")
    s = client.get("/api/logs/summary").json()
    assert s["total"] == 3 and s["errors"] == 2 and s["warnings"] == 1
    assert s["by_server"][0]["errors"] == 1
    assert sum(p["errors"] + p["warnings"] for p in s["timeline"]) == 3
    assert {a["app"] for a in s["by_app"]} == {"nginx", "cam", "Disk"}


def test_paging_keeps_entries_sent_late(client, db_session):
    """A backfilled entry gets a newer id but an older time: paging on (ts, id) still returns it."""
    now = datetime.now(timezone.utc)
    with db_session() as s:
        for i, mins in enumerate((1, 2, 3)):
            s.add(LogEntry(ts=now - timedelta(minutes=mins), server_table="machine_allowed_one", source="journal",
                           app="a", level="error", message=f"live {i}"))
        s.commit()
        s.add(LogEntry(ts=now - timedelta(minutes=10), server_table="machine_allowed_one", source="journal",
                       app="a", level="error", message="backfilled"))   # inserted last, oldest time
        s.commit()
    login(client, "admin", "Admin@123")
    first = client.get("/api/logs?limit=2").json()["entries"]
    seen = [e["message"] for e in first]
    last = first[-1]
    while True:
        page = client.get("/api/logs", params={"limit": 2, "before_id": last["id"], "before_ts": last["ts"]}).json()
        seen += [e["message"] for e in page["entries"]]
        if not page["has_more"]:
            break
        last = page["entries"][-1]
    assert seen == ["live 0", "live 1", "live 2", "backfilled"]
