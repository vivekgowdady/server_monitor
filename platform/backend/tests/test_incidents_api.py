from datetime import datetime, timedelta, timezone

import pytest
from cryptography.fernet import Fernet

from app.models.incident import Incident
from tests.conftest import HDR
from tests.test_auth import login

NOW = datetime.now(timezone.utc)


@pytest.fixture
def seeded(db_session):
    with db_session() as s:
        s.add_all([
            Incident(id=1, key="server:machine_allowed_one:offline", rule="server_offline", source="server",
                     severity="critical", status="open", title="Server offline: srv1", detail="d",
                     server_table="machine_allowed_one", opened_at=NOW - timedelta(minutes=30), last_seen_at=NOW),
            Incident(id=2, key="server:machine_secret:cpu", rule="server_cpu", source="server",
                     severity="high", status="open", title="High CPU on secret box", detail="d",
                     server_table="machine_secret", opened_at=NOW - timedelta(minutes=10), last_seen_at=NOW),
            Incident(id=3, key="dvr:700:offline", rule="dvr_offline", source="dvr", severity="high",
                     status="resolved", title="DVR offline", detail="d", hospital_id=7,
                     opened_at=NOW - timedelta(hours=3), last_seen_at=NOW - timedelta(hours=2),
                     acknowledged_at=NOW - timedelta(hours=2, minutes=50), resolved_at=NOW - timedelta(hours=2)),
            Incident(id=4, key="dbmon:10:stopped", rule="dbmon_stopped", source="dbmon", severity="high",
                     status="open", title="Data stopped: Cameras", detail="d", watch_id=10,
                     opened_at=NOW - timedelta(minutes=5), last_seen_at=NOW),
        ])
        s.commit()


def ids(r):
    return sorted(i["id"] for i in r.json()["items"])


def test_admin_sees_all_active_sorted_by_severity(client, seeded):
    login(client, "admin", "Admin@123")
    r = client.get("/api/incidents")
    assert [i["id"] for i in r.json()["items"]][0] == 1          # critical first
    assert ids(r) == [1, 2, 4]
    assert ids(client.get("/api/incidents?status=all")) == [1, 2, 3, 4]
    assert ids(client.get("/api/incidents?status=all&source=dvr")) == [3]
    assert ids(client.get("/api/incidents?q=cameras")) == [4]


def test_non_admin_sees_only_their_things(client, seeded):
    login(client, "viewer", "Viewer@123")     # server machine_allowed_one, hospital 7, no dbmon
    assert ids(client.get("/api/incidents?status=all")) == [1, 3]
    assert client.get("/api/incidents/2").status_code == 404
    assert client.post("/api/incidents/2/ack", headers=HDR).status_code == 404


def test_lifecycle(client, seeded):
    login(client, "viewer", "Viewer@123")
    r = client.post("/api/incidents/1/ack", headers=HDR)
    assert r.status_code == 200 and r.json()["status"] == "acknowledged" and r.json()["assignee"] == "viewer"
    assert client.post("/api/incidents/1/ack", headers=HDR).status_code == 400
    assert client.post("/api/incidents/1/assign", json={"user_id": 1}, headers=HDR).json()["assignee"] == "admin"
    assert client.post("/api/incidents/1/assign", json={"user_id": 3}, headers=HDR).status_code == 400  # inactive
    assert client.post("/api/incidents/1/note", json={"message": "Rebooting the switch"}, headers=HDR).status_code == 200
    r = client.post("/api/incidents/1/resolve", json={"note": "Switch replaced"}, headers=HDR)
    assert r.json()["status"] == "resolved" and r.json()["resolved_by"] == "viewer" and not r.json()["auto_resolved"]
    d = client.get("/api/incidents/1").json()
    assert [e["kind"] for e in d["events"]] == ["acknowledged", "assigned", "note", "resolved"]
    assert d["events"][2]["message"] == "Rebooting the switch" and d["events"][2]["user"] == "viewer"
    assert client.post("/api/incidents/1/resolve", json={}, headers=HDR).status_code == 400


def test_summary(client, seeded):
    login(client, "admin", "Admin@123")
    s = client.get("/api/incidents/summary").json()
    assert s["open"] == 3 and s["by_severity"]["critical"] == 1 and s["by_source"]["dbmon"] == 1
    assert s["mtta_minutes"] == 10.0 and s["mttr_minutes"] == 60.0 and s["resolved_24h"] == 1


# ── alerts configuration ──

def test_alerts_admin_only(client):
    login(client, "viewer", "Viewer@123")
    for path in ("/api/alerts/rules", "/api/alerts/channels", "/api/alerts/maintenance", "/api/alerts/delivery"):
        assert client.get(path).status_code == 403


def test_rules(client):
    login(client, "admin", "Admin@123")
    rules = {r["rule"]: r for r in client.get("/api/alerts/rules").json()}
    assert rules["server_cpu"]["threshold"] == 90 and rules["server_offline"]["severity"] == "critical"
    ok = client.put("/api/alerts/rules/server_cpu", json={"enabled": True, "severity": "critical", "threshold": 95, "for_minutes": 10}, headers=HDR)
    assert ok.status_code == 200
    bad = client.put("/api/alerts/rules/server_cpu", json={"enabled": True, "severity": "high", "threshold": 150, "for_minutes": 5}, headers=HDR)
    assert bad.status_code == 422
    assert client.put("/api/alerts/rules/nope", json={"enabled": True, "severity": "high", "for_minutes": 0}, headers=HDR).status_code == 404


def test_channels_need_encryption_key(client, monkeypatch):
    monkeypatch.delenv("SETTINGS_ENCRYPTION_KEY", raising=False)
    login(client, "admin", "Admin@123")
    body = {"name": "Ops", "type": "slack", "config": {"webhook_url": "https://hooks.slack.com/x"}}
    assert client.post("/api/alerts/channels", json=body, headers=HDR).status_code == 400


def test_channel_secrets_are_masked_and_kept(client, monkeypatch):
    monkeypatch.setenv("SETTINGS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    login(client, "admin", "Admin@123")
    body = {"name": "Ops TG", "type": "telegram", "min_severity": "medium",
            "config": {"bot_token": "123456789:AAEsecretTOKENvalue", "chat_id": "-1001234567"}}
    r = client.post("/api/alerts/channels", json=body, headers=HDR)
    assert r.status_code == 201
    ch = r.json()
    assert "secretTOKEN" not in str(ch) and ch["config"]["chat_id"] == "-1001234567"
    # Saving the form back with the masked token keeps the real one.
    upd = {**body, "name": "Ops Telegram", "config": {**ch["config"]}}
    assert client.put(f"/api/alerts/channels/{ch['id']}", json=upd, headers=HDR).status_code == 200
    sent = {}
    monkeypatch.setattr("app.api.alerts.notify.deliver", lambda t, cfg, m, smtp=None, retries=1: sent.update(cfg) or None)
    t = client.post(f"/api/alerts/channels/{ch['id']}/test", headers=HDR).json()
    assert t == {"ok": True, "error": None} and sent["bot_token"] == "123456789:AAEsecretTOKENvalue"
    assert client.post("/api/alerts/channels", json=body, headers=HDR).status_code == 201  # different name now
    assert client.post("/api/alerts/channels", json=body, headers=HDR).status_code == 409  # same name again


def test_maintenance_windows(client):
    login(client, "admin", "Admin@123")
    start = datetime.now(timezone.utc) - timedelta(minutes=5)
    body = {"title": "Router swap", "starts_at": start.isoformat(), "ends_at": (start + timedelta(hours=1)).isoformat(),
            "scope": "server", "server_table": "machine_allowed_one"}
    wid = client.post("/api/alerts/maintenance", json=body, headers=HDR).json()["id"]
    w = client.get("/api/alerts/maintenance").json()[0]
    assert w["state"] == "active" and w["target"] == "srv1 (site1)"
    assert client.post(f"/api/alerts/maintenance/{wid}/end", headers=HDR).status_code == 200
    assert client.get("/api/alerts/maintenance").json()[0]["state"] == "ended"
    bad = {**body, "ends_at": start.isoformat()}
    assert client.post("/api/alerts/maintenance", json=bad, headers=HDR).status_code == 422
    assert client.post("/api/alerts/maintenance", json={**body, "server_table": None}, headers=HDR).status_code == 422


def test_delivery_settings(client):
    login(client, "admin", "Admin@123")
    body = {"alerts_master_enabled": True, "legacy_email_alerts": False, "renotify_minutes": 30, "escalate_minutes": 15}
    d = client.put("/api/alerts/delivery", json=body, headers=HDR).json()
    assert d["legacy_email_alerts"] is False and d["renotify_minutes"] == 30 and d["escalate_minutes"] == 15
