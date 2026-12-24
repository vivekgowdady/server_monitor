import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from app.models.user import User
from tests.conftest import HDR
from tests.test_auth import login

NEW_USER = {
    "username": "nurse1", "email": "Nurse1@Hospital.local", "password": "Secret@123",
    "role": "user", "permissions": {"can_view_servers": True, "can_view_alerts": False,
                                    "can_view_dvr": True, "can_view_dbmon": False},
    "server_access": ["machine_allowed_one"], "hospital_access": [7],
}


def as_admin(client):
    assert login(client, "admin", "Admin@123").status_code == 200


# ── users ──

def test_users_admin_only(client):
    login(client, "viewer", "Viewer@123")
    assert client.get("/api/users").status_code == 403
    assert client.post("/api/users", json=NEW_USER, headers=HDR).status_code == 403


def test_list_users_with_options(client):
    as_admin(client)
    d = client.get("/api/users").json()
    assert {u["username"] for u in d["users"]} >= {"admin", "viewer"}
    assert d["servers"][0]["table_name"] == "machine_allowed_one"
    assert d["hospitals"] == [{"id": 7, "name": "City Hospital"}]
    assert "password_hash" not in str(d) and "totp_secret" not in str(d)


def test_create_user_and_sign_in(client):
    as_admin(client)
    r = client.post("/api/users", json=NEW_USER, headers=HDR)
    assert r.status_code == 201, r.text
    u = r.json()
    assert u["email"] == "nurse1@hospital.local"       # lower-cased, .local allowed
    assert u["server_access"] == ["machine_allowed_one"] and u["hospital_access"] == [7]
    assert u["permissions"]["can_view_alerts"] is False
    client.post("/api/auth/logout", headers=HDR)
    assert login(client, "nurse1", "Secret@123").status_code == 200


def test_create_duplicate_and_short_password(client):
    as_admin(client)
    dup = {**NEW_USER, "username": "admin"}
    assert client.post("/api/users", json=dup, headers=HDR).status_code == 409
    short = {**NEW_USER, "password": "short"}
    assert client.post("/api/users", json=short, headers=HDR).status_code == 422


def test_admin_role_gets_all_permissions_and_no_item_access(client):
    as_admin(client)
    body = {**NEW_USER, "role": "admin"}
    u = client.post("/api/users", json=body, headers=HDR).json()
    assert all(u["permissions"].values())
    assert u["server_access"] == [] and u["hospital_access"] == []


def test_update_user_keeps_password_when_blank(client):
    as_admin(client)
    uid = client.post("/api/users", json=NEW_USER, headers=HDR).json()["id"]
    upd = {**NEW_USER, "email": "nurse1@hospital.local", "password": "", "server_access": []}
    r = client.put(f"/api/users/{uid}", json=upd, headers=HDR)
    assert r.status_code == 200 and r.json()["server_access"] == []
    client.post("/api/auth/logout", headers=HDR)
    assert login(client, "nurse1", "Secret@123").status_code == 200


def test_last_admin_cannot_be_demoted_or_disabled(client):
    as_admin(client)
    me = {"username": "admin", "email": "admin@example.com", "role": "user"}
    r = client.put("/api/users/1", json=me, headers=HDR)
    assert r.status_code == 400 and "last active admin" in r.json()["detail"]
    r = client.put("/api/users/1", json={**me, "role": "admin", "is_active": False}, headers=HDR)
    assert r.status_code == 400


def test_cannot_delete_self_but_can_delete_others(client):
    as_admin(client)
    assert client.delete("/api/users/1", headers=HDR).status_code == 400
    assert client.delete("/api/users/2", headers=HDR).status_code == 204
    assert client.get("/api/users/2").status_code == 404


def test_reset_2fa(client, db_session):
    as_admin(client)
    r = client.post("/api/users/4/reset-2fa", headers=HDR)
    assert r.status_code == 200 and r.json()["totp_enabled"] is False
    with db_session() as s:
        assert s.get(User, 4).totp_secret is None


# ── settings ──

def test_settings_admin_only(client):
    login(client, "viewer", "Viewer@123")
    assert client.get("/api/settings").status_code == 403


def test_settings_roundtrip(client):
    as_admin(client)
    assert client.put("/api/settings/general", json={"app_name": "Ops", "home_refresh_secs": 5}, headers=HDR).status_code == 200
    assert client.put("/api/settings/retention", json={"data_retention_days": 30}, headers=HDR).status_code == 200
    assert client.put("/api/settings/retention", json={"data_retention_days": 0}, headers=HDR).status_code == 422
    assert client.put("/api/settings/alerts-master", json={"enabled": False}, headers=HDR).json() == {"enabled": False}
    d = client.get("/api/settings").json()
    assert d["general"] == {"app_name": "Ops", "home_refresh_secs": 5}
    assert d["retention"]["data_retention_days"] == 30
    assert d["alerts_master_enabled"] is False
    assert d["agent_api_key"] == "old-key"


def test_recipients(client):
    as_admin(client)
    r = client.post("/api/settings/recipients", json={"email": "Ops@Example.com", "label": "Ops"}, headers=HDR)
    assert r.status_code == 201 and r.json()["recipients"][0]["email"] == "ops@example.com"
    assert client.post("/api/settings/recipients", json={"email": "ops@example.com"}, headers=HDR).status_code == 409
    rid = r.json()["recipients"][0]["id"]
    assert client.delete(f"/api/settings/recipients/{rid}", headers=HDR).json()["recipients"] == []


def test_smtp_password_encrypted_and_never_returned(client, db_session, monkeypatch):
    monkeypatch.setenv("SETTINGS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    as_admin(client)
    body = {"smtp_host": "smtp.gmail.com", "smtp_port": 465, "alert_from_email": "",
            "smtp_username": "ops@gmail.com", "smtp_password": "app-password-123"}
    assert client.put("/api/settings/email", json=body, headers=HDR).status_code == 200
    d = client.get("/api/settings").json()["email"]
    assert d["smtp_username"] == "ops@gmail.com" and d["smtp_password_set"] is True
    assert "app-password-123" not in str(client.get("/api/settings").json())
    with db_session() as s:
        stored = dict(s.execute(__import__("sqlalchemy").text("SELECT key, value FROM app_settings")).all())
    assert "app-password-123" not in str(stored) and "ops@gmail.com" not in str(stored)


def test_smtp_credentials_refused_without_encryption_key(client, monkeypatch):
    monkeypatch.delenv("SETTINGS_ENCRYPTION_KEY", raising=False)
    as_admin(client)
    body = {"smtp_host": "h", "smtp_port": 465, "smtp_username": "u", "smtp_password": "p"}
    assert client.put("/api/settings/email", json=body, headers=HDR).status_code == 400


def test_regenerate_agent_key(client):
    as_admin(client)
    k = client.post("/api/settings/agent-key/regenerate", headers=HDR).json()["agent_api_key"]
    assert len(k) >= 40 and k != "old-key"
    assert client.get("/api/settings").json()["agent_api_key"] == k


def test_profile_password_guessing_is_rate_limited(client):
    from tests.test_auth import login
    login(client, "viewer", "Viewer@123")
    codes = [client.put("/api/profile", json={"current_password": f"wrong{i}", "email": "v2@example.com"},
                        headers=HDR).status_code for i in range(12)]
    assert codes[0] == 400 and codes[-1] == 429
    # Even the right password waits until the window passes.
    assert client.put("/api/profile", json={"current_password": "Viewer@123", "email": "v2@example.com"},
                      headers=HDR).status_code == 429


@pytest.mark.parametrize("forwarded", [None, "127.0.0.1", "192.168.1.50"])
def test_sign_in_through_a_local_proxy(client, forwarded):
    """The web app's proxy passes the visitor's address on; opened on the same computer that is 127.0.0.1."""
    from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

    from app.main import app
    c = TestClient(ProxyHeadersMiddleware(app, trusted_hosts=["testclient", "127.0.0.1"]))      # "testclient": the proxy
    headers = {**HDR, **({"X-Forwarded-For": forwarded} if forwarded else {})}
    r = c.post("/api/auth/login", json={"username": "admin", "password": "Admin@123"}, headers=headers)
    assert r.status_code == 200, r.text
