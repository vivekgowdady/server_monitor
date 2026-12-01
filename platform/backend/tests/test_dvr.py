from sqlalchemy import text

from app.models.user import User
from tests.conftest import HDR
from tests.test_auth import login


def add_second_hospital(client):
    login(client, "admin", "Admin@123")
    hid = client.post("/api/dvr/hospitals", json={"name": "Hidden Clinic"}, headers=HDR).json()["id"]
    client.post("/api/auth/logout", headers=HDR)
    return hid


def test_requires_dvr_permission(client, db_session):
    with db_session() as s:
        s.get(User, 2).can_view_dvr = False
        s.commit()
    login(client, "viewer", "Viewer@123")
    assert client.get("/api/dvr").status_code == 403


def test_non_admin_sees_only_assigned_hospitals(client):
    hidden = add_second_hospital(client)
    login(client, "viewer", "Viewer@123")
    d = client.get("/api/dvr").json()
    assert [h["name"] for h in d["hospitals"]] == ["City Hospital"]
    assert d["summary"] == {"total": 2, "online": 1, "offline": 1, "unknown": 0}
    assert "settings" not in d and d["can_manage"] is False
    assert client.get(f"/api/dvr/hospitals/{hidden}").status_code == 403
    assert client.get("/api/dvr/settings").status_code == 403


def test_hospital_detail(client):
    login(client, "viewer", "Viewer@123")
    d = client.get("/api/dvr/hospitals/7").json()
    devs = d["locations"][0]["devices"]
    assert d["locations"][0]["name"] == "Ground Floor"
    assert [(x["name"], x["status"]) for x in devs] == [("DVR-01", "online"), ("DVR-02", "offline")]


def test_admin_crud_flow(client, db_session):
    login(client, "admin", "Admin@123")
    hid = client.post("/api/dvr/hospitals", json={"name": "  Kangaroo Care  "}, headers=HDR).json()["id"]
    assert client.post("/api/dvr/hospitals", json={"name": "Kangaroo Care"}, headers=HDR).status_code == 409
    lid = client.post(f"/api/dvr/hospitals/{hid}/locations", json={"name": "OPD"}, headers=HDR).json()["id"]
    assert client.post(f"/api/dvr/hospitals/{hid}/locations", json={"name": "OPD"}, headers=HDR).status_code == 409
    r = client.post(f"/api/dvr/locations/{lid}/devices", json={"name": "NVR-A", "ip": "192.168.1.50", "port": 8000}, headers=HDR)
    assert r.status_code == 201
    bad = client.post(f"/api/dvr/locations/{lid}/devices", json={"name": "x", "ip": "http://evil/path", "port": 80}, headers=HDR)
    assert bad.status_code == 422
    assert client.post("/api/dvr/locations/9999/devices", json={"name": "x", "ip": "1.2.3.4"}, headers=HDR).status_code == 404
    d = client.get(f"/api/dvr/hospitals/{hid}").json()
    assert d["hospital"]["name"] == "Kangaroo Care" and d["locations"][0]["devices"][0]["port"] == 8000


def test_edit_device_resets_status_when_address_changes(client, db_session):
    login(client, "admin", "Admin@123")
    assert client.patch("/api/dvr/devices/701", json={"ip": "10.1.1.99"}, headers=HDR).status_code == 200
    with db_session() as s:
        row = s.execute(text("SELECT ip, status, fail_count FROM dvr_devices WHERE id = 701")).one()
    assert tuple(row) == ("10.1.1.99", "unknown", 0)
    assert client.patch("/api/dvr/devices/700", json={"name": "Lobby DVR"}, headers=HDR).status_code == 200
    with db_session() as s:
        assert s.execute(text("SELECT status FROM dvr_devices WHERE id = 700")).scalar() == "online"  # name only: kept


def test_delete_hospital_removes_access_rows(client, db_session):
    login(client, "admin", "Admin@123")
    assert client.delete("/api/dvr/hospitals/7", headers=HDR).status_code == 204
    with db_session() as s:
        assert s.execute(text("SELECT COUNT(*) FROM user_hospital_access WHERE hospital_id = 7")).scalar() == 0


def test_settings(client):
    login(client, "admin", "Admin@123")
    s = client.get("/api/dvr/settings").json()
    assert s["alert_emails"] == ["cctv@x.com"] and s["ping_interval_sec"] == 30
    r = client.put("/api/dvr/settings", json={"ping_interval_sec": 60, "alerts_enabled": False,
                                             "alert_emails": ["A@x.com", "a@x.com", "b@y.com"]}, headers=HDR)
    assert r.json() == {"ping_interval_sec": 60, "alerts_enabled": False, "alert_emails": ["a@x.com", "b@y.com"]}
    assert client.put("/api/dvr/settings", json={"ping_interval_sec": 5, "alerts_enabled": True}, headers=HDR).status_code == 422
