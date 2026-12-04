"""Security Center: server-side sessions, audit trail, recovery codes, policies, automation emergency stop."""
from datetime import timedelta

import pyotp
from sqlalchemy import select, text

from app.models.audit import AuditEvent, UserSession
from app.models.user import User
from app.services import app_settings as store
from app.services import policy, sessions
from tests.conftest import HDR, TOTP_SECRET
from tests.test_auth import login


def _events(db_session, action=None):
    with db_session() as s:
        q = select(AuditEvent).order_by(AuditEvent.id)
        if action:
            q = q.where(AuditEvent.action == action)
        return s.scalars(q).all()


def _set(db_session, **kv):
    with db_session() as s:
        for k, v in kv.items():
            store.put(s, k, v)
        s.commit()
    policy.reset_cache()


def test_sign_in_creates_a_revocable_session(client, db_session):
    assert login(client, "admin", "Admin@123").status_code == 200
    mine = client.get("/api/account/sessions").json()["sessions"]
    assert len(mine) == 1 and mine[0]["current"] and mine[0]["method"] == "password"
    sid = mine[0]["id"]
    with db_session() as s:                                   # an admin (or anyone) ends it server-side
        sessions.revoke(s, sid, 1)
        s.commit()
    r = client.get("/api/auth/me")
    assert r.status_code == 401 and "Sign in again" in r.json()["detail"]


def test_logout_ends_the_session_server_side(client, db_session):
    login(client, "admin", "Admin@123")
    cookie = client.cookies.get("rm_session")
    client.post("/api/auth/logout", headers=HDR)
    client.cookies.set("rm_session", cookie, path="/api")    # replaying the old cookie no longer works
    assert client.get("/api/auth/me").status_code == 401
    assert [e.action for e in _events(db_session)][-1] == "auth.logout"


def test_revoke_other_sessions_and_admin_view(client, db_session):
    from fastapi.testclient import TestClient
    from app.main import app
    other = TestClient(app)
    login(other, "admin", "Admin@123")
    login(client, "admin", "Admin@123")
    assert len(client.get("/api/security-center/sessions").json()["sessions"]) == 2
    assert client.post("/api/account/sessions/revoke-others", headers=HDR).json() == {"ended": 1}
    assert other.get("/api/auth/me").status_code == 401
    assert client.get("/api/auth/me").status_code == 200
    login(other, "viewer", "Viewer@123")
    assert other.get("/api/security-center/sessions").status_code == 403


def test_idle_timeout(client, db_session):
    login(client, "admin", "Admin@123")
    _set(db_session, session_idle_minutes="30")
    with db_session() as s:
        sess = s.scalars(select(UserSession)).one()
        sess.last_seen_at = sessions.now() - timedelta(minutes=31)
        s.commit()
    r = client.get("/api/auth/me")
    assert r.status_code == 401 and "inactivity" in r.json()["detail"]


def test_failed_and_successful_logins_are_audited(client, db_session):
    login(client, "admin", "wrong")
    login(client, "nobody", "x")
    login(client, "admin", "Admin@123")
    ev = _events(db_session, "auth.login")
    assert [(e.actor, e.result) for e in ev] == [("admin", "failed"), ("nobody", "failed"), ("admin", "ok")]
    stored = " ".join(f"{e.actor} {e.target} {e.detail}" for e in _events(db_session))
    assert "Admin@123" not in stored and "wrong" not in stored            # typed passwords are never stored


def test_audit_log_access_and_user_change_detail(client, db_session):
    login(client, "admin", "Admin@123")
    u = client.get("/api/users/2").json()
    body = {k: u[k] for k in ("username", "email", "role", "is_active", "totp_required")}
    body.update(role="auditor", server_access=[], hospital_access=[])
    assert client.put("/api/users/2", json=body, headers=HDR).status_code == 200
    ev = client.get("/api/audit?action=user.").json()["events"]
    assert ev[0]["action"] == "user.update" and ev[0]["detail"]["changes"]["role"] == ["user", "auditor"]
    # A generic state-changing call is recorded by the middleware.
    client.post("/api/settings/recipients", json={"email": "ops@example.com", "label": "ops"}, headers=HDR)
    gen = client.get("/api/audit?action=api.").json()["events"]
    assert gen and gen[0]["target"] == "/api/settings/recipients"
    csv = client.get("/api/audit/export?days=0")
    assert csv.status_code == 200 and "user.update" in csv.text
    assert _events(db_session)[-1].action == "audit.export"

    login(client, "viewer", "Viewer@123")                    # now an Auditor: may read
    assert client.get("/api/audit").status_code == 200
    assert client.get("/api/auth/me").json()["can_audit"] is True
    with db_session() as s:
        s.get(User, 2).role = "viewer"
        s.commit()
    assert client.get("/api/audit").status_code == 403


def test_recovery_codes(client, db_session):
    login(client, "otp", "Otp@12345")
    client.post("/api/auth/2fa", json={"code": pyotp.TOTP(TOTP_SECRET).now()}, headers=HDR)
    assert client.get("/api/auth/me").json()["recovery_codes_left"] == 0
    codes = client.post("/api/auth/2fa/recovery-codes", json={"code": "000000"}, headers=HDR)
    assert codes.status_code == 400
    from app.core import security
    security._used_codes.clear()
    codes = client.post("/api/auth/2fa/recovery-codes", json={"code": pyotp.TOTP(TOTP_SECRET).now()}, headers=HDR).json()["recovery_codes"]
    assert len(codes) == 10 and len(set(codes)) == 10
    client.post("/api/auth/logout", headers=HDR)

    login(client, "otp", "Otp@12345")
    r = client.post("/api/auth/2fa", json={"code": codes[0].upper()}, headers=HDR)
    assert r.status_code == 200 and r.json()["user"]["recovery_codes_left"] == 9
    client.post("/api/auth/logout", headers=HDR)
    login(client, "otp", "Otp@12345")
    assert client.post("/api/auth/2fa", json={"code": codes[0]}, headers=HDR).status_code == 401   # burned


def test_enabling_2fa_returns_recovery_codes(client, db_session):
    login(client, "viewer", "Viewer@123")
    secret = client.post("/api/auth/2fa/setup", headers=HDR).json()["secret"]
    r = client.post("/api/auth/2fa/confirm", json={"code": pyotp.TOTP(secret).now()}, headers=HDR).json()
    assert r["totp_enabled"] and len(r["recovery_codes"]) == 10 and r["recovery_codes_left"] == 10


def test_ip_allowlist(client, db_session):
    login(client, "admin", "Admin@123")
    pol = client.get("/api/security-center/policies").json()
    base = {k: pol[k] for k in ("require_admin_2fa", "session_idle_minutes", "automation_enabled", "automation_max_per_hour")}
    r = client.put("/api/security-center/policies", json={**base, "ip_allowlist": "10.0.0.0/8"}, headers=HDR)
    assert r.status_code == 422 and "lock you out" in r.json()["detail"]
    assert client.put("/api/security-center/policies", json={**base, "ip_allowlist": "not-an-ip"}, headers=HDR).status_code == 422
    _set(db_session, ip_allowlist="10.0.0.0/8")              # e.g. set while connecting from elsewhere
    assert client.get("/api/auth/me").status_code == 403
    assert login(client, "admin", "Admin@123").status_code == 403
    assert _events(db_session, "auth.login")[-1].result == "denied"


def test_admin_2fa_policy(client, db_session):
    login(client, "admin", "Admin@123")
    body = {"require_admin_2fa": True, "ip_allowlist": "", "session_idle_minutes": 0, "automation_enabled": True,
            "automation_max_per_hour": 0}
    r = client.put("/api/security-center/policies", json=body, headers=HDR)
    assert r.status_code == 422 and "your own account" in r.json()["detail"]
    _set(db_session, require_admin_2fa="1")
    r = client.get("/api/overview")
    assert r.status_code == 403 and r.json()["detail"] == "two_factor_setup_required"
    assert client.get("/api/auth/me").json()["totp_required"] is True      # so the app shows the setup screen


def test_automation_emergency_stop_and_hourly_cap(client, db_session):
    with db_session() as s:
        s.execute(text("UPDATE machine_registry SET actions_allowed = 'pm2_restart' WHERE table_name = 'machine_allowed_one'"))
        s.commit()
    login(client, "admin", "Admin@123")
    req = {"table_name": "machine_allowed_one", "action": "pm2_restart", "target": {"name": "a", "user": "ubuntu"}, "reason": "x"}
    a = client.post("/api/automation/actions", json=req, headers=HDR).json()
    _set(db_session, automation_enabled="0")
    r = client.post(f"/api/automation/actions/{a['id']}/approve", headers=HDR)
    assert r.status_code == 423 and "stopped" in r.json()["detail"]
    _set(db_session, automation_enabled="1", automation_max_per_hour="1")
    assert client.post(f"/api/automation/actions/{a['id']}/approve", headers=HDR).status_code == 200
    b = client.post("/api/automation/actions", json={**req, "target": {"name": "b", "user": "ubuntu"}}, headers=HDR).json()
    assert client.post(f"/api/automation/actions/{b['id']}/approve", headers=HDR).status_code == 429


def test_password_change_ends_other_sessions(client, db_session):
    from fastapi.testclient import TestClient
    from app.main import app
    other = TestClient(app)
    login(other, "viewer", "Viewer@123")
    login(client, "viewer", "Viewer@123")
    r = client.put("/api/profile", json={"current_password": "Viewer@123", "new_password": "Viewer@456!x"}, headers=HDR)
    assert r.status_code == 200
    assert client.get("/api/auth/me").status_code == 200       # this one stays signed in
    assert other.get("/api/auth/me").status_code == 401
    assert len(client.get("/api/account/sessions").json()["sessions"]) == 1


def test_failed_write_is_still_audited(client, db_session):
    """A refused write (duplicate username) is still recorded, with the actor."""
    login(client, "admin", "Admin@123")
    body = {"username": "viewer", "email": "dup@example.com", "role": "viewer", "password": "Passw0rd!x", "is_active": True,
            "totp_required": False, "server_access": [], "hospital_access": []}
    r = client.post("/api/users", json=body, headers=HDR)
    assert r.status_code == 409
    ev = _events(db_session)[-1]
    assert ev.action == "api.post" and ev.actor == "admin" and ev.result == "failed"
