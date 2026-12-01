import pyotp
from werkzeug.security import generate_password_hash

from app.models.user import User
from tests.conftest import HDR, TOTP_SECRET


def login(client, username, password):
    return client.post("/api/auth/login", json={"username": username, "password": password}, headers=HDR)


def test_health(client):
    assert client.get("/api/health").json() == {"status": "ok"}


def test_me_requires_login(client):
    assert client.get("/api/auth/me").status_code == 401


def test_login_and_me(client):
    r = login(client, "admin", "Admin@123")
    assert r.status_code == 200
    assert r.json()["user"]["is_admin"] is True
    assert "httponly" in r.headers["set-cookie"].lower()
    me = client.get("/api/auth/me").json()
    assert me["username"] == "admin"
    assert all(me["permissions"].values())


def test_login_by_email_case_insensitive(client):
    assert login(client, "VIEWER@example.com", "Viewer@123").status_code == 200


def test_wrong_password_and_unknown_user_same_error(client):
    a = login(client, "admin", "nope")
    b = login(client, "ghost", "nope")
    assert a.status_code == b.status_code == 401
    assert a.json() == b.json()


def test_inactive_user_rejected(client):
    assert login(client, "locked", "Locked@123").status_code == 401


def test_rate_limit(client):
    for _ in range(10):
        login(client, "admin", "bad")
    assert login(client, "admin", "Admin@123").status_code == 429


def test_csrf_header_required(client):
    r = client.post("/api/auth/login", json={"username": "admin", "password": "Admin@123"})
    assert r.status_code == 403


def test_logout(client):
    login(client, "admin", "Admin@123")
    assert client.post("/api/auth/logout", headers=HDR).status_code == 204
    assert client.get("/api/auth/me").status_code == 401


def test_password_change_invalidates_session(client, db_session):
    login(client, "admin", "Admin@123")
    with db_session() as s:
        s.get(User, 1).password_hash = generate_password_hash("Changed@123")
        s.commit()
    assert client.get("/api/auth/me").status_code == 401


def test_two_factor_flow(client):
    r = login(client, "otp", "Otp@12345")
    assert r.json() == {"two_factor_required": True, "user": None}
    assert client.get("/api/auth/me").status_code == 401  # not signed in yet

    assert client.post("/api/auth/2fa", json={"code": "000000"}, headers=HDR).status_code == 401
    code = pyotp.TOTP(TOTP_SECRET).now()
    r = client.post("/api/auth/2fa", json={"code": code}, headers=HDR)
    assert r.status_code == 200 and r.json()["user"]["username"] == "otp"
    assert client.get("/api/auth/me").status_code == 200


def test_two_factor_code_cannot_be_replayed(client):
    code = pyotp.TOTP(TOTP_SECRET).now()
    login(client, "otp", "Otp@12345")
    assert client.post("/api/auth/2fa", json={"code": code}, headers=HDR).status_code == 200
    client.post("/api/auth/logout", headers=HDR)
    login(client, "otp", "Otp@12345")
    assert client.post("/api/auth/2fa", json={"code": code}, headers=HDR).status_code == 401


def test_two_factor_without_password_step(client):
    r = client.post("/api/auth/2fa", json={"code": "123456"}, headers=HDR)
    assert r.status_code == 401


def test_non_admin_permissions(client):
    login(client, "viewer", "Viewer@123")
    me = client.get("/api/auth/me").json()
    assert me["is_admin"] is False
    assert me["permissions"]["dbmon"] is False


def test_overview_requires_login(client):
    assert client.get("/api/overview").status_code == 401


# ── admin-required 2FA ──

def test_required_2fa_blocks_app_until_set_up(client, db_session):
    with db_session() as s:
        s.get(User, 2).totp_required = True
        s.commit()
    login(client, "viewer", "Viewer@123")
    me = client.get("/api/auth/me").json()
    assert me["totp_required"] is True and me["totp_enabled"] is False
    r = client.get("/api/overview")
    assert r.status_code == 403 and r.json()["detail"] == "two_factor_setup_required"

    setup = client.post("/api/auth/2fa/setup", headers=HDR).json()
    assert setup["qr_svg"].startswith("<") and "otpauth://" in setup["otpauth_uri"]
    again = client.post("/api/auth/2fa/setup", headers=HDR).json()
    assert again["secret"] == setup["secret"]  # same secret until confirmed

    assert client.post("/api/auth/2fa/confirm", json={"code": "000000"}, headers=HDR).status_code == 400
    code = pyotp.TOTP(setup["secret"]).now()
    r = client.post("/api/auth/2fa/confirm", json={"code": code}, headers=HDR)
    assert r.status_code == 200 and r.json()["totp_enabled"] is True
    # passes the 2FA gate now: reaches the route (bad table name → 404, not 403)
    assert client.get("/api/servers/not_a_machine/live").status_code == 404
    assert client.post("/api/auth/2fa/setup", headers=HDR).status_code == 400  # can't overwrite
