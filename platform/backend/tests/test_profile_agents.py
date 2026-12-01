import io
from datetime import datetime, timedelta, timezone

import pyotp
from PIL import Image
from sqlalchemy import text

from app.api import agents as agents_api
from app.models.agent import EnrollmentToken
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
    assert client.post("/api/agents/tokens", json={}, headers=HDR).status_code == 403


def test_installer_files_are_public_and_unix(client):
    sh = client.get("/api/agent/install.sh")
    assert sh.status_code == 200 and "\r\n" not in sh.text and sh.text.startswith("#!/usr/bin/env bash")
    assert "INFRAPULSE_API_SECRET" in sh.text and "old-key" not in sh.text      # no secrets in the script
    py = client.get("/api/agent/agent.py")
    assert py.status_code == 200 and "def collect_metrics" in py.text


def test_enrollment_flow(client):
    login(client, "admin", "Admin@123")
    client.put("/api/agents/settings", json={"ingest_url": "http://monitor.example.com:8000/"}, headers=HDR)
    tok = client.post("/api/agents/tokens", json={"note": "rack 1", "max_uses": 2}, headers=HDR).json()
    assert tok["token"].startswith("ipt_") and tok["state"] == "active"
    client.post("/api/auth/logout", headers=HDR)

    body = {"token": tok["token"], "name": "web-01", "location": "BLR", "hostname": "web-01.local", "os": "linux"}
    r = client.post("/api/agent/enroll", json=body)                        # no session, no CSRF header
    assert r.status_code == 200
    assert r.json() == {"api_url": "http://monitor.example.com:8000", "api_key": "old-key", "name": "web-01", "location": "BLR"}
    assert client.post("/api/agent/enroll", json=body).status_code == 200
    assert client.post("/api/agent/enroll", json=body).status_code == 401  # max_uses reached
    bad_name = {**body, "name": "rm -rf /;"}
    assert client.post("/api/agent/enroll", json=bad_name).status_code == 422

    login(client, "admin", "Admin@123")
    d = client.get("/api/agents").json()
    assert "token" not in d["tokens"][0] and d["tokens"][0]["state"] == "used up"
    assert tok["token"] not in str(d)                                       # never shown again


def test_expired_and_revoked_tokens(client, db_session):
    login(client, "admin", "Admin@123")
    t1 = client.post("/api/agents/tokens", json={}, headers=HDR).json()
    t2 = client.post("/api/agents/tokens", json={}, headers=HDR).json()
    assert client.delete(f"/api/agents/tokens/{t1['id']}", headers=HDR).status_code == 204
    with db_session() as s:
        s.get(EnrollmentToken, t2["id"]).expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
        s.commit()
    for t in (t1, t2):
        assert client.post("/api/agent/enroll", json={"token": t["token"], "name": "x"}).status_code == 401
    states = {t["id"]: t["state"] for t in client.get("/api/agents").json()["tokens"]}
    assert states[t1["id"]] == "revoked" and states[t2["id"]] == "expired"


def test_enroll_rate_limited(client):
    agents_api.enroll_limiter._hits.clear()
    for _ in range(20):
        client.post("/api/agent/enroll", json={"token": "ipt_guessguessguess", "name": "x"})
    assert client.post("/api/agent/enroll", json={"token": "ipt_guessguessguess", "name": "x"}).status_code == 429
    agents_api.enroll_limiter._hits.clear()


def test_ingest_url_validation(client):
    login(client, "admin", "Admin@123")
    assert client.put("/api/agents/settings", json={"ingest_url": "javascript:alert(1)"}, headers=HDR).status_code == 422
    assert client.put("/api/agents/settings", json={"ingest_url": ""}, headers=HDR).status_code == 200
    assert client.get("/api/agents").json()["ingest_url"] == "http://testserver:8000"   # default: this host :8000


def test_home_requires_login(client):
    assert client.get("/api/home").status_code == 401
