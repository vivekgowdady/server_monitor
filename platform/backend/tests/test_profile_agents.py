import io
import re
from datetime import datetime, timedelta, timezone

import pyotp
from PIL import Image
from sqlalchemy import text

from app.models.user import User
from tests.conftest import HDR, TOTP_SECRET
from tests.test_auth import login


# ── profile ──

def test_change_password_keeps_me_signed_in(client):
    login(client, "viewer", "Viewer@123")
    bad = client.put("/api/profile", json={"current_password": "wrong", "new_password": "NewPass@123"}, headers=HDR)
    assert bad.status_code == 400
    r = client.put("/api/profile", json={"current_password": "Viewer@123", "new_password": "NewPass@123"}, headers=HDR)
    assert r.status_code == 200
    assert client.get("/api/auth/me").status_code == 200           # cookie re-issued
    client.post("/api/auth/logout", headers=HDR)
    assert login(client, "viewer", "Viewer@123").status_code == 401
    assert login(client, "viewer", "NewPass@123").status_code == 200


def test_change_email_rules(client):
    login(client, "viewer", "Viewer@123")
    taken = client.put("/api/profile", json={"current_password": "Viewer@123", "email": "admin@example.com"}, headers=HDR)
    assert taken.status_code == 409
    short = client.put("/api/profile", json={"current_password": "Viewer@123", "new_password": "short"}, headers=HDR)
    assert short.status_code == 422
    ok = client.put("/api/profile", json={"current_password": "Viewer@123", "email": "Me@New.org"}, headers=HDR)
    assert ok.json()["email"] == "me@new.org"


def test_disable_2fa(client, db_session):
    login(client, "otp", "Otp@12345")
    client.post("/api/auth/2fa", json={"code": pyotp.TOTP(TOTP_SECRET).now()}, headers=HDR)
    bad = client.post("/api/profile/2fa/disable", json={"password": "Otp@12345", "code": "000000"}, headers=HDR)
    assert bad.status_code == 400
    with db_session() as s:
        s.get(User, 4).totp_required = True
        s.commit()
    code = pyotp.TOTP(TOTP_SECRET).now()
    assert client.post("/api/profile/2fa/disable", json={"password": "Otp@12345", "code": code}, headers=HDR).status_code == 400
    with db_session() as s:
        s.get(User, 4).totp_required = False
        s.commit()
    # Use the next code window so the replay guard doesn't reject it.
    later = pyotp.TOTP(TOTP_SECRET).at(datetime.now() + timedelta(seconds=30))
    r = client.post("/api/profile/2fa/disable", json={"password": "Otp@12345", "code": later}, headers=HDR)
    assert r.status_code == 200 and r.json()["totp_enabled"] is False


def _png(w=600, h=400):
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (10, 120, 200)).save(buf, format="JPEG")
    return buf.getvalue()


def test_avatar_upload_is_reencoded(client):
    login(client, "viewer", "Viewer@123")
    r = client.post("/api/profile/avatar", content=_png(), headers={**HDR, "Content-Type": "image/jpeg"})
    assert r.status_code == 200 and r.json()["avatar_ver"] == 1
    img = client.get("/api/users/2/avatar")
    assert img.headers["content-type"] == "image/png"
    assert Image.open(io.BytesIO(img.content)).size == (256, 256)
    evil = client.post("/api/profile/avatar", content=b"<svg onload=alert(1)>", headers={**HDR, "Content-Type": "image/svg+xml"})
    assert evil.status_code == 400
    big = client.post("/api/profile/avatar", content=b"0" * (3 * 1024 * 1024 + 10), headers=HDR)
    assert big.status_code == 413
    assert client.delete("/api/profile/avatar", headers=HDR).json()["avatar_ver"] == 0
    assert client.get("/api/users/2/avatar").status_code == 404


# ── agents ──

def test_agents_admin_only(client):
    login(client, "viewer", "Viewer@123")
    assert client.get("/api/agents").status_code == 403
    assert client.put("/api/agents/settings", json={}, headers=HDR).status_code == 403


def test_installer_files_are_public_and_unix(client):
    sh = client.get("/api/agent/install.sh")
    assert sh.status_code == 200 and "\r\n" not in sh.text and sh.text.startswith("#!/usr/bin/env bash")
    assert "INFRAPULSE_ACCESS_KEY" in sh.text and "old-key" not in sh.text      # no secrets in the script
    py = client.get("/api/agent/agent.py")
    assert py.status_code == 200 and "def collect_metrics" in py.text
    for mod, marker in (("hwinfo.py", "def gpus"), ("appmon.py", "def docker")):
        r = client.get(f"/api/agent/{mod}")
        assert r.status_code == 200 and marker in r.text and "\r\n" not in r.text
        assert f"/api/agent/{mod}" in sh.text                                 # the installer downloads it
    pp = client.get("/api/agent/privacy")
    assert pp.status_code == 200 and "never collects" in pp.text
    page = client.get("/api/agent/privacy", headers={"Accept": "text/html,application/xhtml+xml"}, follow_redirects=False)
    assert page.status_code == 307 and page.headers["location"] == "/privacy#agent"     # browsers get the formatted page
    ci = client.get("/api/agent/connect-info").json()                      # public, no keys
    assert ci == {"server": "http://testserver:8000", "default_interval": 10}


def test_connection_details_use_settings_keys(client):
    login(client, "admin", "Admin@123")
    r = client.put("/api/agents/settings", json={"ingest_url": "http://monitor.example.com:8000/", "default_interval": 30},
                   headers=HDR)
    assert r.status_code == 200
    d = client.get("/api/agents").json()
    assert d["ingest_url"] == "http://monitor.example.com:8000" and d["default_interval"] == 30
    assert d["secret_key"] == "old-key"                                     # the existing Settings key
    assert re.fullmatch(r"IPAK[A-Z0-9]{16}", d["access_key"])
    assert client.get("/api/agents").json()["access_key"] == d["access_key"]   # stable
    assert client.get("/api/settings").json()["agent_access_key"] == d["access_key"]
    assert "tokens" not in d


def test_regenerate_rotates_both_keys(client):
    login(client, "admin", "Admin@123")
    before = client.get("/api/agents").json()
    k = client.post("/api/settings/agent-key/regenerate", headers=HDR).json()
    assert k["agent_access_key"] != before["access_key"] and k["agent_api_key"] != before["secret_key"]
    after = client.get("/api/agents").json()
    assert (after["access_key"], after["secret_key"]) == (k["agent_access_key"], k["agent_api_key"])


def test_interval_validation(client):
    login(client, "admin", "Admin@123")
    assert client.put("/api/agents/settings", json={"default_interval": 7}, headers=HDR).status_code == 422
    assert client.put("/api/agents/settings", json={"default_interval": 300}, headers=HDR).status_code == 200


def test_ingest_url_validation(client):
    login(client, "admin", "Admin@123")
    assert client.put("/api/agents/settings", json={"ingest_url": "javascript:alert(1)"}, headers=HDR).status_code == 422
    assert client.put("/api/agents/settings", json={"ingest_url": ""}, headers=HDR).status_code == 200
    assert client.get("/api/agents").json()["ingest_url"] == "http://testserver:8000"   # default: this host :8000



def test_ingest_url_from_env_port_and_domain(client, monkeypatch):
    login(client, "admin", "Admin@123")
    assert client.put("/api/agents/settings", json={"ingest_url": ""}, headers=HDR).status_code == 200
    monkeypatch.setenv("API_PORT", "9000")
    assert client.get("/api/agent/connect-info").json()["server"] == "http://testserver:9000"
    # a domain in the address bar is what agents get
    r = client.get("/api/agent/connect-info", headers={"Host": "monitor.example.com"})
    assert r.json()["server"] == "http://monitor.example.com:9000"
    monkeypatch.setenv("PLATFORM_AGENT_URL", "https://ingest.example.com/")
    assert client.get("/api/agent/connect-info").json()["server"] == "https://ingest.example.com"
    # an address saved by an admin on the Agents page still wins
    client.put("/api/agents/settings", json={"ingest_url": "http://10.0.0.5:8000"}, headers=HDR)
    assert client.get("/api/agent/connect-info").json()["server"] == "http://10.0.0.5:8000"
    client.put("/api/agents/settings", json={"ingest_url": ""}, headers=HDR)

def test_home_requires_login(client):
    assert client.get("/api/home").status_code == 401
