"""Forgot password (email code), Google sign-in, roles / pages / organization scope."""
import json
import re
from datetime import datetime, timezone

import jwt
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import text

from app.api import signin
from app.models.incident import Incident
from app.models.user import User
from app.services import app_settings as store
from tests.conftest import HDR
from tests.test_auth import login


@pytest.fixture
def smtp(db_session, monkeypatch):
    monkeypatch.setenv("SETTINGS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    with db_session() as s:
        store.put(s, "smtp_host", "smtp.example.com")
        store.put_encrypted(s, "smtp_username", "bot@example.com")
        store.put_encrypted(s, "smtp_password", "x")
        s.commit()
    sent = []
    monkeypatch.setattr(signin.notify, "send_plain_email", lambda smtp, to, subject, body: sent.append((to, subject, body)) or None)
    signin.forgot_limiter._hits.clear()
    signin.otp_limiter._hits.clear()
    return sent


def test_options(client):
    assert client.get("/api/auth/options").json() == {"google": False, "password_reset": False, "app_name": "InfraPulse"}


def test_forgot_needs_smtp(client):
    signin.forgot_limiter._hits.clear()
    assert client.post("/api/auth/forgot", json={"email": "viewer@example.com"}, headers=HDR).status_code == 503


def test_forgot_password_flow(client, smtp):
    r = client.post("/api/auth/forgot", json={"email": "nobody@example.com"}, headers=HDR)
    assert r.status_code == 200 and smtp == []                         # same answer, no email
    r = client.post("/api/auth/forgot", json={"email": "Viewer@Example.com"}, headers=HDR)
    assert r.status_code == 200 and len(smtp) == 1 and smtp[0][0] == ["viewer@example.com"]
    code = re.search(r"\b(\d{6})\b", smtp[0][2]).group(1)
    wrong = "000000" if code != "000000" else "111111"
    assert client.post("/api/auth/forgot/verify", json={"email": "viewer@example.com", "code": wrong}, headers=HDR).status_code == 400
    assert client.post("/api/auth/forgot/verify", json={"email": "viewer@example.com", "code": code}, headers=HDR).json()["ok"]
    r = client.post("/api/auth/forgot/reset", json={"email": "viewer@example.com", "code": code, "password": "NewPass@123"}, headers=HDR)
    assert r.status_code == 200
    assert client.post("/api/auth/forgot/reset", json={"email": "viewer@example.com", "code": code, "password": "Again@12345"},
                       headers=HDR).status_code == 400                 # code used up
    assert client.post("/api/auth/login", json={"username": "viewer", "password": "Viewer@123"}, headers=HDR).status_code == 401
    assert client.post("/api/auth/login", json={"username": "viewer", "password": "NewPass@123"}, headers=HDR).status_code == 200


def test_reset_code_burns_after_five_wrong(client, smtp):
    client.post("/api/auth/forgot", json={"email": "viewer@example.com"}, headers=HDR)
    code = re.search(r"\b(\d{6})\b", smtp[0][2]).group(1)
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(5):
        client.post("/api/auth/forgot/verify", json={"email": "viewer@example.com", "code": wrong}, headers=HDR)
    assert client.post("/api/auth/forgot/verify", json={"email": "viewer@example.com", "code": code}, headers=HDR).status_code == 400


# ── Google ──

def _enable_google(client, monkeypatch, domain=""):
    monkeypatch.setenv("SETTINGS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    login(client, "admin", "Admin@123")
    r = client.put("/api/settings/google", json={"enabled": True, "client_id": "cid.apps.googleusercontent.com",
                                                 "client_secret": "sec", "allowed_domain": domain}, headers=HDR)
    assert r.status_code == 200 and r.json()["ready"] is True and "client_secret" not in r.json()
    client.post("/api/auth/logout", headers=HDR)
    client.cookies.clear()


def _google_returns(monkeypatch, **claims):
    base = {"aud": "cid.apps.googleusercontent.com", "iss": "https://accounts.google.com", "exp": datetime.now(timezone.utc).timestamp() + 300,
            "email_verified": True}

    class R:
        def raise_for_status(self):
            pass

        def json(self):
            return {"id_token": jwt.encode({**base, **claims}, "k", algorithm="HS256")}
    monkeypatch.setattr(signin.httpx, "post", lambda *a, **k: R())


def _start(client):
    r = client.get("/api/auth/google/start", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith(signin.GOOGLE_AUTH)
    return re.search(r"state=([^&]+)", r.headers["location"]).group(1)


def test_google_settings_admin_only_and_validated(client, monkeypatch):
    login(client, "viewer", "Viewer@123")
    assert client.get("/api/settings/google").status_code == 403
    login(client, "admin", "Admin@123")
    assert client.put("/api/settings/google", json={"enabled": True, "client_id": ""}, headers=HDR).status_code == 422


def test_google_sign_in(client, monkeypatch):
    _enable_google(client, monkeypatch)
    assert client.get("/api/auth/options").json()["google"] is True
    state = _start(client)
    _google_returns(monkeypatch, email="viewer@example.com")
    r = client.get(f"/api/auth/google/callback?code=abc&state={state}", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/"
    assert client.get("/api/auth/me").json()["username"] == "viewer"


def test_google_refusals(client, monkeypatch):
    _enable_google(client, monkeypatch, domain="example.com")
    state = _start(client)
    _google_returns(monkeypatch, email="stranger@example.com")
    r = client.get(f"/api/auth/google/callback?code=abc&state={state}", follow_redirects=False)
    assert "No%20account" in r.headers["location"] or "No+account" in r.headers["location"]
    state = _start(client)
    _google_returns(monkeypatch, email="viewer@example.com", aud="someone-else")
    assert "error=" in client.get(f"/api/auth/google/callback?code=abc&state={state}", follow_redirects=False).headers["location"]
    _start(client)
    assert "expired" in client.get("/api/auth/google/callback?code=abc&state=forged", follow_redirects=False).headers["location"]
    state = _start(client)
    _google_returns(monkeypatch, email="viewer@gmail.com")
    assert "error=" in client.get(f"/api/auth/google/callback?code=abc&state={state}", follow_redirects=False).headers["location"]


def test_google_respects_2fa(client, monkeypatch):
    _enable_google(client, monkeypatch)
    state = _start(client)
    _google_returns(monkeypatch, email="otp@example.com")
    r = client.get(f"/api/auth/google/callback?code=abc&state={state}", follow_redirects=False)
    assert r.headers["location"] == "/login?step=2fa"
    assert client.get("/api/auth/me").status_code == 401


# ── roles, pages, scope ──

def _make(client, **kw):
    login(client, "admin", "Admin@123")
    body = {"username": "u1", "email": "u1@example.com", "password": "Passw0rd!x", "role": "viewer", **kw}
    r = client.post("/api/users", json=body, headers=HDR)
    assert r.status_code == 201, r.text
    client.post("/api/auth/logout", headers=HDR)
    client.cookies.clear()
    login(client, "u1", "Passw0rd!x")
    return r.json()


def test_viewer_is_read_only_and_limited(client, db_session):
    _make(client, role="viewer", server_access=["machine_allowed_one"])
    me = client.get("/api/auth/me").json()
    assert me["role_label"] == "Viewer" and me["can_act"] is False and "logs" not in me["pages"] and "servers" in me["pages"]
    assert client.get("/api/logs").status_code == 403
    with db_session() as s:
        s.add(Incident(key="k", rule="server_cpu", source="server", severity="high", status="open", title="t",
                       opened_at=datetime.now(timezone.utc), last_seen_at=datetime.now(timezone.utc), server_table="machine_allowed_one"))
        s.commit()
        iid = s.execute(text("SELECT id FROM incidents")).scalar()
    assert client.post(f"/api/incidents/{iid}/ack", headers=HDR).status_code == 403


def test_custom_pages(client):
    u = _make(client, role="devops", pages=["home", "logs"])
    assert u["custom_pages"] is True and u["pages"] == ["home", "logs"]
    me = client.get("/api/auth/me").json()
    assert me["pages"] == ["home", "logs"] and me["can_act"] is True
    assert client.get("/api/logs").status_code == 200
    assert client.get("/api/checks").status_code == 403                  # network page not given
    assert client.get("/api/backups").status_code == 403


def test_preset_pages_stored_as_role(client, db_session):
    from app.core import access
    u = _make(client, role="security_analyst", pages=access.role_pages("security_analyst"))
    assert u["custom_pages"] is False
    with db_session() as s:
        assert s.get(User, u["id"]).pages is None


def test_organization_scope(client, db_session):
    with db_session() as s:
        s.execute(text("INSERT INTO machine_registry (table_name, system_name, location, status, organization) "
                       "VALUES ('machine_org_a', 'a', 'x', 'online', 'City Hospital')"))
        s.commit()
    _make(client, role="infra_admin", org_scope=["City Hospital"])
    from app.api.servers import allowed_tables
    with db_session() as s:
        u = s.scalars(__import__("sqlalchemy").select(User).where(User.username == "u1")).one()
        assert allowed_tables(s, u) == {"machine_org_a"}
        assert json.loads(u.org_scope) == ["City Hospital"]
